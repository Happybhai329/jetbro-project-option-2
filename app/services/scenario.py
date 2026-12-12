"""Six-event scenario runner, step-by-step demo mode and concurrency case.

Every quantity is read from the database at the moment the event runs. Nothing
in the final trace is hardcoded, except the fixed order numbers and the request
IDs that label each event.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..extensions import db
from ..models import ScenarioEvent, ScenarioRun, User
from ..seed import reset_concurrency_case, reset_demo
from .actions import execute_action
from .inventory import active_reservations, order_states, reconciliation, stock_snapshot

# The six events from the assignment. A quantity of None means "derive it from
# the order position at the moment the event runs".
SCENARIO_STEPS: tuple[dict, ...] = (
    {
        "label": "R-01: reserve 50 for O-101",
        "request_id": "R-01",
        "operation": "reserve",
        "order_no": "O-101",
        "quantity": 50,
        "allow_partial": False,
        "actor": "sales.demo",
    },
    {
        "label": "R-02: request 25 for O-102, partial allowed",
        "request_id": "R-02",
        "operation": "reserve",
        "order_no": "O-102",
        "quantity": 25,
        "allow_partial": True,
        "actor": "sales.demo",
    },
    {
        "label": "D-01: dispatch 20 for O-101",
        "request_id": "D-01",
        "operation": "dispatch",
        "order_no": "O-101",
        "quantity": 20,
        "allow_partial": False,
        "actor": "warehouse.demo",
    },
    {
        "label": "Duplicate D-01 after timeout",
        "request_id": "D-01",
        "operation": "dispatch",
        "order_no": "O-101",
        "quantity": 20,
        "allow_partial": False,
        "actor": "warehouse.demo",
    },
    {
        "label": "C-01: cancel undispatched O-101",
        "request_id": "C-01",
        "operation": "cancel",
        "order_no": "O-101",
        "quantity": None,
        "allow_partial": False,
        "actor": "sales.demo",
    },
    {
        "label": "R-03: retry O-102 outstanding quantity",
        "request_id": "R-03",
        "operation": "reserve",
        "order_no": "O-102",
        "quantity": None,
        "allow_partial": True,
        "actor": "sales.demo",
    },
)


def _actor(username: str) -> User:
    with Session(bind=db.engine, expire_on_commit=False) as session:
        user = session.execute(select(User).where(User.username == username)).scalar_one()
        session.expunge(user)
        return user


def _order_summary(order_no: str) -> dict:
    with Session(bind=db.engine, expire_on_commit=False) as session:
        states = {row["order_no"]: row for row in order_states(session)}
        return states[order_no]


def _snapshot() -> tuple[dict, list[dict]]:
    with Session(bind=db.engine, expire_on_commit=False) as session:
        return stock_snapshot(session), order_states(session)


def _event_dict(event: ScenarioEvent) -> dict:
    return {
        "sequence": event.sequence,
        "label": event.label,
        "request_id": event.request_id,
        "operation": event.operation,
        "order_no": event.order_no,
        "quantity_requested": event.quantity_requested,
        "quantity_applied": event.quantity_applied,
        "outcome": event.outcome,
        "http_status": event.http_status,
        "replayed": event.replayed,
        "message": event.message,
        "balances": event.balances,
        "order_states": event.order_states,
        "created_at": event.created_at.isoformat() if event.created_at else None,
    }


def _start_run(name: str) -> int:
    with Session(bind=db.engine, expire_on_commit=False) as session, session.begin():
        run = ScenarioRun(name=name)
        session.add(run)
        session.flush()
        return run.id


def _step_quantity(step: dict, order_no: str) -> int:
    if step["quantity"] is not None:
        return step["quantity"]
    state = _order_summary(order_no)
    quantity = (
        state["remaining_undispatched"] if step["operation"] == "cancel" else state["open_unreserved"]
    )
    if quantity <= 0:
        raise RuntimeError(f"Event {step['request_id']} has no quantity left to act on.")
    return quantity


def _execute_step(run_id: int, sequence: int, step: dict) -> dict:
    """Run one scenario event through the real action service and store its row."""
    actor = _actor(step["actor"])
    quantity = _step_quantity(step, step["order_no"])
    result = execute_action(
        operation=step["operation"],
        actor_id=actor.id,
        request_id=step["request_id"],
        order_no=step["order_no"],
        quantity=quantity,
        allow_partial=step["allow_partial"],
    )

    balances = result.get("current_balances") or result["balances"]
    _current_balances, current_orders = _snapshot()
    with Session(bind=db.engine, expire_on_commit=False) as session, session.begin():
        session.add(
            ScenarioEvent(
                run_id=run_id,
                sequence=sequence,
                label=step["label"],
                request_id=step["request_id"],
                operation=step["operation"],
                order_no=step["order_no"],
                quantity_requested=result.get("requested_quantity", quantity),
                quantity_applied=result.get("applied_quantity", 0),
                outcome=result["outcome"],
                http_status=result["http_status"],
                replayed=bool(result.get("replayed")),
                message=result["message"],
                balances=balances,
                order_states=current_orders,
            )
        )
    if result["outcome"] == "rejected":
        raise RuntimeError(f"Scenario event {step['request_id']} was rejected: {result['message']}")
    return {
        "sequence": sequence,
        "label": step["label"],
        "request_id": step["request_id"],
        "operation": step["operation"],
        "order_no": step["order_no"],
        "quantity_requested": result.get("requested_quantity", quantity),
        "quantity_applied": result.get("applied_quantity", 0),
        "outcome": result["outcome"],
        "http_status": result["http_status"],
        "replayed": bool(result.get("replayed")),
        "message": result["message"],
        "balances": balances,
        "order_states": current_orders,
    }


def run_six_events(reset: bool = True) -> dict:
    """Run R-01, R-02, D-01, duplicate D-01, C-01 and R-03.

    Returns the persisted run with balances after every event. Raises if any
    event is unexpectedly rejected, because that means the scenario is invalid.
    """
    if reset:
        reset_demo()

    run_id = _start_run("six-event-scenario")
    for sequence, step in enumerate(SCENARIO_STEPS, start=1):
        _execute_step(run_id, sequence, step)
    return get_latest_trace()


# ---------------------------------------------------------------------------
# step-by-step demonstration (the "Demo" screen)
# ---------------------------------------------------------------------------


def start_stepwise_run() -> int:
    """Reset to the starting position and open an empty run for the demo screen."""
    reset_demo()
    return _start_run("stepwise-demo")


def run_next_step(run_id: int) -> dict | None:
    """Run the next unexecuted event. Returns None when all six have run."""
    with Session(bind=db.engine, expire_on_commit=False) as session:
        done = session.execute(
            select(func.count()).select_from(ScenarioEvent).where(ScenarioEvent.run_id == run_id)
        ).scalar_one()
    if done >= len(SCENARIO_STEPS):
        return None
    return _execute_step(run_id, done + 1, SCENARIO_STEPS[done])


def get_run(run_id: int) -> dict | None:
    with Session(bind=db.engine, expire_on_commit=False) as session:
        run = session.get(ScenarioRun, run_id)
        if run is None:
            return None
        events = [_event_dict(event) for event in run.events]
        return {
            "run_id": run.id,
            "name": run.name,
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "events": events,
        }


def get_latest_trace() -> dict | None:
    with Session(bind=db.engine, expire_on_commit=False) as session:
        run = session.execute(
            select(ScenarioRun).order_by(ScenarioRun.id.desc()).limit(1)
        ).scalar_one_or_none()
        if run is None:
            return None
        events = [_event_dict(event) for event in run.events]
        return {
            "run_id": run.id,
            "name": run.name,
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "events": events,
        }


def concurrency_case(hold_lock_ms: int = 250) -> dict:
    """Run two real concurrent reservations with 15 units available.

    Each worker opens its own connection and its own transaction. A barrier
    releases both workers at the same moment. The first transaction locks the
    inventory row; the second waits, then re-reads the committed balance.
    """
    ids = reset_concurrency_case()
    # Read the starting balance from the database that was just reset, so the
    # screen never shows a made-up "available before" value.
    with Session(bind=db.engine, expire_on_commit=False) as session:
        before = stock_snapshot(session)
    app = current_app._get_current_object()
    barrier = threading.Barrier(2)
    results: dict[str, dict] = {}
    errors: list[str] = []

    def worker(order_no: str, request_id: str) -> None:
        try:
            with app.app_context():
                barrier.wait(timeout=10)
                results[order_no] = execute_action(
                    operation="reserve",
                    actor_id=ids["sales_id"],
                    request_id=request_id,
                    order_no=order_no,
                    quantity=10,
                    allow_partial=False,
                    lock_hold_ms=hold_lock_ms,
                )
        except Exception as exc:  # pragma: no cover - diagnostic path
            errors.append(f"{order_no}: {exc!r}")

    threads = [
        threading.Thread(target=worker, args=("O-201", "K-201"), name="reserve-201"),
        threading.Thread(target=worker, args=("O-202", "K-202"), name="reserve-202"),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    with Session(bind=db.engine, expire_on_commit=False) as session:
        balances = stock_snapshot(session)
        orders = order_states(session)
        reservations = active_reservations(session)
        reconciles = reconciliation(session)

    return {
        "case": {
            "available_before": before["available"],
            "order_a": "O-201 wants 10",
            "order_b": "O-202 wants 10",
            "partial_reservation": "disabled",
            "hold_lock_ms": hold_lock_ms,
        },
        "results": results,
        "errors": errors,
        "balances": balances,
        "orders": orders,
        "reservations": reservations,
        "reconciliation": reconciles,
        "ran_at": datetime.now(timezone.utc).isoformat(),
    }
