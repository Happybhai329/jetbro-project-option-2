"""The real concurrency check: two connections, two transactions, one row lock."""

from __future__ import annotations

import threading
import time

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.extensions import db
from app.seed import seed_concurrency_case
from app.services.actions import execute_action
from app.services.inventory import reconciliation

from .helpers import counts, orders, stock

HOLD_LOCK_MS = 400


def test_two_simultaneous_reservations_only_one_succeeds(app, seeded, ids):
    with app.app_context():
        with Session(bind=db.engine) as session, session.begin():
            seed_concurrency_case(session)
        db.session.remove()

    assert stock() == {
        "product": "M-01",
        "warehouse": "W-01",
        "on_hand": 15,
        "quality_held": 0,
        "reserved": 0,
        "available": 15,
        "version": 1,
    }

    barrier = threading.Barrier(2)
    results: dict[str, dict] = {}
    durations: dict[str, float] = {}
    errors: list[str] = []
    connections: dict[str, int] = {}

    def worker(order_no: str, request_id: str) -> None:
        try:
            with app.app_context():
                # Hold one pooled connection for the whole action. Two threads
                # cannot then share a connection, and the PID is read from the
                # connection this thread really keeps, not from a later session
                # that the pool may hand the same physical link back to.
                with Session(bind=db.engine) as held:
                    connections[order_no] = held.execute(
                        text("select pg_backend_pid()")
                    ).scalar_one()
                    barrier.wait(timeout=10)
                    started = time.perf_counter()
                    envelope = execute_action(
                        operation="reserve",
                        actor_id=ids["sales"],
                        request_id=request_id,
                        order_no=order_no,
                        quantity=10,
                        allow_partial=False,
                        lock_hold_ms=HOLD_LOCK_MS,
                    )
                    durations[order_no] = time.perf_counter() - started
                    results[order_no] = envelope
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

    assert not errors
    assert len(results) == 2
    assert connections["O-201"] != connections["O-202"], "threads shared a connection"

    accepted = {name: env for name, env in results.items() if env["outcome"] == "accepted"}
    rejected = {name: env for name, env in results.items() if env["outcome"] == "rejected"}
    assert len(accepted) == 1
    assert len(rejected) == 1
    assert set(accepted) | set(rejected) == {"O-201", "O-202"}

    winner, won = next(iter(accepted.items()))
    loser, lost = next(iter(rejected.items()))
    assert won["http_status"] == 201
    assert won["applied_quantity"] == 10
    assert lost["http_status"] == 409
    assert lost["code"] == "insufficient_available_stock"
    assert lost["applied_quantity"] == 0
    assert lost["details"]["available"] == 5
    assert "5" in lost["message"]

    # Both requests overlapped: the loser waited for the winner's transaction.
    assert durations[loser] >= 0.3
    assert durations[winner] >= 0.3

    final = stock()
    assert (final["on_hand"], final["reserved"], final["available"]) == (15, 10, 5)
    assert counts()["reservations"] == 1

    states = orders()
    assert states[winner]["reserved"] == 10
    assert states[loser]["reserved"] == 0
    assert states[loser]["open_unreserved"] == 10

    with Session(bind=db.engine) as session:
        assert reconciliation(session)["reconciled"] is True
