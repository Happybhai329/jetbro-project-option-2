"""HTML screens: login, shared overview, Sales and Warehouse dashboards, demo."""

from __future__ import annotations

from uuid import uuid4

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import select

from .auth import authenticate, login_required, login_user, logout_user, role_required
from .errors import ActionError
from .extensions import db
from .models import (
    AuditEvent,
    Cancellation,
    Dispatch,
    IdempotencyRequest,
    Reservation,
    SalesOrder,
    User,
)
from .safety import UnsafeDatabaseError
from .seed import STARTING_POSITION
from .services.actions import execute_action
from .services.inventory import (
    active_reservations,
    order_states,
    order_summary,
    reconciliation,
    stock_snapshot,
)
from .services.scenario import (
    SCENARIO_STEPS,
    concurrency_case,
    get_latest_trace,
    get_run,
    run_next_step,
    run_six_events,
    start_stepwise_run,
)

main_bp = Blueprint("main", __name__)


def _request_id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8].upper()}"


def _audit_rows(
    limit: int = 20,
    actor_id: int | None = None,
    operations=None,
    outcome: str | None = None,
) -> list[AuditEvent]:
    stmt = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
    if actor_id is not None:
        stmt = stmt.where(AuditEvent.actor_id == actor_id)
    if operations:
        stmt = stmt.where(AuditEvent.action.in_(operations))
    if outcome:
        stmt = stmt.where(AuditEvent.outcome == outcome)
    return list(db.session.execute(stmt).scalars())


def _dispatch_history(limit: int = 20) -> list[dict]:
    rows = db.session.execute(
        select(Dispatch, SalesOrder.order_no, User.username)
        .join(SalesOrder, SalesOrder.id == Dispatch.order_id)
        .join(User, User.id == Dispatch.actor_id)
        .order_by(Dispatch.id.desc())
        .limit(limit)
    ).all()
    return [
        {
            "id": dispatch.id,
            "order_no": order_no,
            "quantity": dispatch.quantity,
            "request_id": dispatch.request_id,
            "actor": username,
            "dispatched_at": dispatch.dispatched_at,
        }
        for dispatch, order_no, username in rows
    ]


def _cancellation_history(limit: int = 20) -> list[dict]:
    rows = db.session.execute(
        select(Cancellation, SalesOrder.order_no, User.username)
        .join(SalesOrder, SalesOrder.id == Cancellation.order_id)
        .join(User, User.id == Cancellation.actor_id)
        .order_by(Cancellation.id.desc())
        .limit(limit)
    ).all()
    return [
        {
            "order_no": order_no,
            "quantity": cancellation.quantity,
            "request_id": cancellation.request_id,
            "actor": username,
            "cancelled_at": cancellation.cancelled_at,
        }
        for cancellation, order_no, username in rows
    ]


def _warnings(snapshot: dict, states: list[dict], judgment: dict) -> list[str]:
    """Plain-language warnings that the shared screen shows above the tables."""
    warnings: list[str] = []
    if not judgment["reconciled"]:
        warnings.append(
            f"Stock does not reconcile: the inventory row holds {judgment['inventory_reserved']} "
            f"reserved, but reservation records total {judgment['reservation_records_total']}. "
            "Do not dispatch until this is fixed."
        )
    if not judgment["on_hand_identity"]:
        warnings.append(
            "On-hand does not equal quality-held + reserved + available. Check the balance row."
        )
    if snapshot["available"] == 0:
        warnings.append(
            "No stock is available. A reservation will be rejected until reserved quantity is "
            "dispatched or cancelled."
        )
    for order in states:
        if order["dispatchable"] > snapshot["on_hand"]:
            warnings.append(
                f"{order['order_no']} can dispatch {order['dispatchable']} units, which is more "
                f"than the {snapshot['on_hand']} units on hand."
            )
    return warnings


@main_bp.get("/login")
def login():
    if g.get("user") is not None:
        return redirect(url_for("main.dashboard"))
    return render_template("login.html", next=request.args.get("next", ""))


@main_bp.post("/login")
def login_post():
    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    user = authenticate(username, password)
    if user is None:
        flash("Wrong username or password.", "error")
        return render_template("login.html", next=request.form.get("next", "")), 401
    login_user(user)
    flash(f"Signed in as {user.display_name} ({user.role}).", "success")
    target = request.form.get("next") or ""
    if target.startswith("/") and not target.startswith("//"):
        return redirect(target)
    return redirect(url_for("main.dashboard"))


@main_bp.post("/logout")
@login_required
def logout():
    logout_user()
    flash("Signed out.", "info")
    return redirect(url_for("main.login"))


# ---------------------------------------------------------------------------
# shared overview
# ---------------------------------------------------------------------------


@main_bp.get("/")
@login_required
def dashboard():
    snapshot = stock_snapshot(db.session)
    states = order_states(db.session)
    judgment = reconciliation(db.session)
    return render_template(
        "dashboard.html",
        snapshot=snapshot,
        orders=states,
        activity=_audit_rows(25),
        reconciliation=judgment,
        warnings=_warnings(snapshot, states, judgment),
        home_for_role="main.sales_dashboard"
        if g.user.role == "sales"
        else "main.warehouse_dashboard",
    )


# ---------------------------------------------------------------------------
# Sales
# ---------------------------------------------------------------------------


@main_bp.get("/sales")
@role_required("sales")
def sales_dashboard():
    snapshot = stock_snapshot(db.session)
    states = order_states(db.session)
    judgment = reconciliation(db.session)
    return render_template(
        "sales.html",
        snapshot=snapshot,
        orders=states,
        activity=_audit_rows(25, actor_id=g.user.id),
        rejections=_audit_rows(
            10, actor_id=g.user.id, operations=["reserve", "cancel"], outcome="rejected"
        ),
        cancellations=_cancellation_history(10),
        reconciliation=judgment,
        warnings=_warnings(snapshot, states, judgment),
        reserve_request_id=_request_id("R"),
        cancel_request_id=_request_id("C"),
    )


# ---------------------------------------------------------------------------
# Warehouse
# ---------------------------------------------------------------------------


@main_bp.get("/warehouse")
@role_required("warehouse")
def warehouse_dashboard():
    snapshot = stock_snapshot(db.session)
    states = order_states(db.session)
    judgment = reconciliation(db.session)
    reservations = active_reservations(db.session)
    by_order: dict[str, list[dict]] = {}
    for reservation in reservations:
        by_order.setdefault(reservation["order_no"], []).append(reservation)
    return render_template(
        "warehouse.html",
        snapshot=snapshot,
        orders=states,
        active_reservations=reservations,
        reservations_by_order=by_order,
        activity=_audit_rows(25, actor_id=g.user.id, operations=["dispatch"]),
        dispatch_history=_dispatch_history(15),
        rejections=_audit_rows(10, operations=["dispatch"], outcome="rejected"),
        reconciliation=judgment,
        warnings=_warnings(snapshot, states, judgment),
        dispatch_request_id=_request_id("D"),
    )


# ---------------------------------------------------------------------------
# actions
# ---------------------------------------------------------------------------


def _action_home(operation: str) -> str:
    return "main.warehouse_dashboard" if operation == "dispatch" else "main.sales_dashboard"


def _handle_action(operation: str):
    return_path = _action_home(operation)
    form = request.form
    try:
        quantity = int(form.get("quantity", ""))
    except (TypeError, ValueError):
        flash("Quantity must be a whole number of boxes.", "error")
        return redirect(url_for(return_path))

    request_id = (form.get("request_id") or "").strip()
    order_no = (form.get("order_no") or "").strip()
    try:
        result = execute_action(
            operation=operation,
            actor_id=g.user.id,
            request_id=request_id,
            order_no=order_no,
            quantity=quantity,
            allow_partial=form.get("allow_partial") == "on",
        )
    except ActionError as exc:
        flash(f"Rejected ({exc.code}): {exc.message}", "error")
        return redirect(url_for(return_path))

    if result["outcome"] == "replayed":
        flash(
            f"Duplicate request [{request_id}] — no new change was made. "
            f"Original result: {result['message']}",
            "warning",
        )
    elif result["outcome"] == "accepted":
        flash(
            f"Accepted [{request_id}]: {result['message']} "
            f"Available is now {result['balances']['available']}.",
            "success",
        )
    else:
        flash(f"Rejected [{request_id}] ({result.get('code')}): {result['message']}", "error")
    return redirect(url_for(return_path))


@main_bp.post("/actions/reserve")
@role_required("sales")
def reserve_action():
    return _handle_action("reserve")


@main_bp.post("/actions/dispatch")
@role_required("warehouse")
def dispatch_action():
    return _handle_action("dispatch")


@main_bp.post("/actions/cancel")
@role_required("sales")
def cancel_action():
    return _handle_action("cancel")


@main_bp.get("/orders/<order_no>")
@login_required
def order_detail(order_no: str):
    order_row = db.session.execute(
        select(SalesOrder).where(SalesOrder.order_no == order_no)
    ).scalar_one_or_none()
    if order_row is None:
        abort(404, description=f"Order {order_no} does not exist.")
    reservations = [
        {
            "id": row.id,
            "request_id": row.request_id,
            "quantity": row.quantity,
            "dispatched": row.dispatched_quantity,
            "released": row.released_quantity,
            "remaining": row.remaining,
            "created_at": row.created_at,
        }
        for row in db.session.execute(
            select(Reservation)
            .where(Reservation.order_id == order_row.id)
            .order_by(Reservation.id)
        ).scalars()
    ]
    activity = list(
        db.session.execute(
            select(AuditEvent)
            .where(AuditEvent.order_no == order_no)
            .order_by(AuditEvent.id.desc())
            .limit(25)
        ).scalars()
    )
    return render_template(
        "order_detail.html",
        order=order_summary(db.session, order_row),
        reservations=reservations,
        activity=activity,
        snapshot=stock_snapshot(db.session),
    )


@main_bp.get("/requests/<request_id>")
@login_required
def request_detail(request_id: str):
    record = db.session.execute(
        select(IdempotencyRequest).where(IdempotencyRequest.request_id == request_id)
    ).scalar_one_or_none()
    if record is None:
        flash(f"No stored action request with ID {request_id}.", "warning")
        return redirect(url_for("main.dashboard"))
    current_order = None
    order_row = db.session.execute(
        select(SalesOrder).where(SalesOrder.order_no == record.order_no)
    ).scalar_one_or_none()
    if order_row is not None:
        from .services.inventory import order_summary

        current_order = order_summary(db.session, order_row)
    return render_template(
        "request_detail.html",
        record=record,
        current_balances=stock_snapshot(db.session),
        current_order=current_order,
    )


@main_bp.post("/actions/retry/<request_id>")
@role_required("warehouse")
def retry_action(request_id: str):
    """Send the identical request again and show that the original result returns."""
    record = db.session.execute(
        select(IdempotencyRequest).where(IdempotencyRequest.request_id == request_id)
    ).scalar_one_or_none()
    if record is None:
        flash(f"No stored request {request_id}.", "error")
        return redirect(url_for("main.warehouse_dashboard"))
    if record.actor_id != g.user.id:
        abort(403, description="Only the original actor can retry this request.")
    if record.operation != "dispatch":
        abort(403, description="This screen only retries dispatch requests.")
    try:
        result = execute_action(
            operation=record.operation,
            actor_id=g.user.id,
            request_id=record.request_id,
            order_no=record.order_no,
            quantity=record.quantity,
            allow_partial=record.allow_partial,
        )
    except ActionError as exc:
        flash(f"Rejected ({exc.code}): {exc.message}", "error")
        return redirect(url_for("main.warehouse_dashboard"))

    if result["outcome"] == "replayed":
        original = result.get("original_result", {})
        flash(
            f"Identical request [{request_id}] replayed. No new dispatch was made. "
            f"Original result: {original.get('message', '')}",
            "warning",
        )
    else:
        flash(f"Request [{request_id}]: {result['message']}", "info")
    return redirect(url_for("main.warehouse_dashboard"))


# ---------------------------------------------------------------------------
# demo / scenario screens (development configuration only)
# ---------------------------------------------------------------------------


def _require_demo() -> None:
    if not current_app.config["DEMO_ENDPOINTS_ENABLED"]:
        abort(404)


@main_bp.get("/demo")
@login_required
def demo():
    _require_demo()
    run_id = session.get("demo_run_id")
    run = get_run(run_id) if run_id else None
    events = run["events"] if run else []
    return render_template(
        "demo.html",
        run=run,
        events=events,
        steps=SCENARIO_STEPS,
        completed=len(events),
        total=len(SCENARIO_STEPS),
        snapshot=stock_snapshot(db.session),
        orders=order_states(db.session),
        database_is_local=current_app.config["DATABASE_IS_LOCAL"],
    )


@main_bp.post("/demo/start")
@login_required
def demo_start():
    _require_demo()
    db.session.remove()  # release the request read transaction before the reset
    try:
        session["demo_run_id"] = start_stepwise_run()
        flash("Demo reset to the starting position. Run each event with the button below.", "info")
    except UnsafeDatabaseError as exc:
        flash(str(exc), "error")
    except Exception as exc:  # noqa: BLE001 - show the reason to the operator
        current_app.logger.exception("Demo start failed")
        flash(f"Demo could not start: {exc}", "error")
    return redirect(url_for("main.demo"))


@main_bp.post("/demo/next")
@login_required
def demo_next():
    _require_demo()
    run_id = session.get("demo_run_id")
    if not run_id:
        flash("Start the demo first.", "warning")
        return redirect(url_for("main.demo"))
    try:
        event = run_next_step(int(run_id))
    except UnsafeDatabaseError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.demo"))
    except Exception as exc:  # noqa: BLE001
        current_app.logger.exception("Demo step failed")
        flash(f"Event failed: {exc}", "error")
        return redirect(url_for("main.demo"))

    if event is None:
        flash("All six events have run. Use Restart demo to run them again.", "info")
        return redirect(url_for("main.demo"))

    balances = event["balances"]
    if event["replayed"]:
        flash(
            f"{event['request_id']} was replayed, not executed again. No new dispatch was made. "
            f"The stored original result is shown.",
            "warning",
        )
    else:
        flash(
            f"{event['label']} — {event['outcome'].upper()}. "
            f"Balances: on-hand {balances['on_hand']}, held {balances['quality_held']}, "
            f"reserved {balances['reserved']}, available {balances['available']}.",
            "success" if event["outcome"] == "accepted" else "error",
        )
    return redirect(url_for("main.demo"))


@main_bp.get("/scenario")
@login_required
def scenario():
    _require_demo()
    return render_template(
        "scenario.html",
        trace=get_latest_trace(),
        starting=STARTING_POSITION,
        orders=order_states(db.session),
        snapshot=stock_snapshot(db.session),
        reconciliation=reconciliation(db.session),
    )


@main_bp.post("/scenario/run")
@login_required
def scenario_run():
    _require_demo()
    # Release the request's read transaction so the demo reset can truncate tables.
    db.session.remove()
    try:
        run_six_events(reset=True)
        session.pop("demo_run_id", None)
        flash("Six-event scenario ran from a fresh seed. The trace is below.", "success")
    except UnsafeDatabaseError as exc:
        flash(str(exc), "error")
    except Exception as exc:  # noqa: BLE001 - show the reason to the operator
        current_app.logger.exception("Scenario run failed")
        flash(f"Scenario failed: {exc}", "error")
    return redirect(url_for("main.scenario"))


@main_bp.post("/scenario/reset")
@login_required
def scenario_reset():
    _require_demo()
    from .seed import reset_demo

    db.session.remove()
    try:
        reset_demo()
        session.pop("demo_run_id", None)
        flash("Demo data reset to the starting position.", "info")
    except UnsafeDatabaseError as exc:
        flash(str(exc), "error")
    return redirect(url_for("main.dashboard"))


@main_bp.get("/concurrency")
@login_required
def concurrency():
    _require_demo()
    return render_template("concurrency.html", result=None)


@main_bp.post("/concurrency/run")
@login_required
def concurrency_run():
    _require_demo()
    user_id = g.user.id
    db.session.remove()
    try:
        result = concurrency_case()
    except UnsafeDatabaseError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.concurrency"))
    except Exception as exc:  # noqa: BLE001
        current_app.logger.exception("Concurrency case failed")
        flash(f"Concurrency case failed: {exc}", "error")
        return redirect(url_for("main.concurrency"))
    session.pop("demo_run_id", None)
    g.user = db.session.get(User, user_id)
    return render_template("concurrency.html", result=result)
