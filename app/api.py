"""JSON API for reserve, dispatch, cancel and inspection."""

from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import select

from .errors import ActionError
from .extensions import db
from .models import AuditEvent, IdempotencyRequest
from .services.actions import execute_action
from .services.inventory import (
    active_reservations,
    order_states,
    reconciliation,
    stock_snapshot,
)
from .services.scenario import concurrency_case, get_latest_trace, run_six_events
from .seed import reset_demo

api_bp = Blueprint("api", __name__)


@api_bp.before_request
def api_auth():
    if g.get("user") is None:
        return (
            jsonify(
                {
                    "error": "authentication_required",
                    "message": "Sign in with a session cookie before calling the API.",
                }
            ),
            401,
        )
    return None


def _payload() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    return data


def _run_action(operation: str):
    data = _payload()
    request_id = data.get("request_id") or request.headers.get("Idempotency-Key") or ""
    order_no = data.get("order_no") or ""
    quantity = data.get("quantity")
    allow_partial = data.get("allow_partial", False)
    try:
        result = execute_action(
            operation=operation,
            actor_id=g.user.id,
            request_id=request_id,
            order_no=order_no,
            quantity=quantity,
            allow_partial=allow_partial,
        )
    except ActionError as exc:
        return jsonify(exc.to_dict()), exc.status_code
    return jsonify(result), result["http_status"]


@api_bp.post("/reservations")
def create_reservation():
    return _run_action("reserve")


@api_bp.post("/dispatches")
def create_dispatch():
    return _run_action("dispatch")


@api_bp.post("/cancellations")
def create_cancellation():
    return _run_action("cancel")


@api_bp.get("/stock")
def stock():
    return jsonify(stock_snapshot(db.session))


@api_bp.get("/orders")
def orders():
    return jsonify({"orders": order_states(db.session)})


@api_bp.get("/reservations")
def reservations():
    return jsonify({"active_reservations": active_reservations(db.session)})


@api_bp.get("/reconciliation")
def reconciles():
    return jsonify(reconciliation(db.session))


@api_bp.get("/activity")
def activity():
    try:
        limit = min(max(int(request.args.get("limit", 25)), 1), 200)
    except ValueError:
        limit = 25
    rows = db.session.execute(
        select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
    ).scalars()
    return jsonify(
        {
            "events": [
                {
                    "request_id": row.request_id,
                    "actor": row.actor_username,
                    "role": row.actor_role,
                    "action": row.action,
                    "order_no": row.order_no,
                    "quantity": row.quantity,
                    "outcome": row.outcome,
                    "message": row.message,
                    "balances": row.balances,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                }
                for row in rows
            ]
        }
    )


@api_bp.get("/requests/<request_id>")
def request_record(request_id: str):
    record = db.session.execute(
        select(IdempotencyRequest).where(IdempotencyRequest.request_id == request_id)
    ).scalar_one_or_none()
    if record is None:
        return jsonify({"error": "not_found", "message": "No stored request with this ID."}), 404
    return jsonify(
        {
            "request_id": record.request_id,
            "actor": record.actor.username if record.actor else None,
            "operation": record.operation,
            "order_no": record.order_no,
            "quantity": record.quantity,
            "allow_partial": record.allow_partial,
            "request_hash": record.request_hash,
            "outcome": record.outcome,
            "status_code": record.status_code,
            "created_at": record.created_at.isoformat() if record.created_at else None,
            "original_result": record.result,
            "current_balances": stock_snapshot(db.session),
        }
    )


def _demo_enabled() -> bool:
    return bool(current_app.config["DEMO_ENDPOINTS_ENABLED"])


@api_bp.post("/demo/scenario/run")
def demo_scenario_run():
    if not _demo_enabled():
        return jsonify({"error": "disabled", "message": "Demo endpoints are disabled."}), 404
    db.session.remove()  # release the request read transaction before the reset
    try:
        trace = run_six_events(reset=True)
    except Exception as exc:  # noqa: BLE001
        current_app.logger.exception("Scenario failed")
        return jsonify({"error": "scenario_failed", "message": str(exc)}), 500
    return jsonify(trace)


@api_bp.get("/demo/scenario/latest")
def demo_scenario_latest():
    trace = get_latest_trace()
    if trace is None:
        return jsonify({"error": "not_found", "message": "No scenario run stored."}), 404
    return jsonify(trace)


@api_bp.post("/demo/scenario/reset")
def demo_scenario_reset():
    if not _demo_enabled():
        return jsonify({"error": "disabled", "message": "Demo endpoints are disabled."}), 404
    db.session.remove()
    reset_demo()
    return jsonify({"status": "ok", "message": "Demo data reset."})


@api_bp.post("/demo/concurrency")
def demo_concurrency():
    if not _demo_enabled():
        return jsonify({"error": "disabled", "message": "Demo endpoints are disabled."}), 404
    db.session.remove()
    try:
        return jsonify(concurrency_case())
    except Exception as exc:  # noqa: BLE001
        current_app.logger.exception("Concurrency case failed")
        return jsonify({"error": "concurrency_failed", "message": str(exc)}), 500
