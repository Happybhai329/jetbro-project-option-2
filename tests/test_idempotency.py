"""Idempotency: saved results, changed details, concurrent duplicates."""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import ActionError
from app.extensions import db
from app.models import AuditEvent
from app.seed import seed_concurrency_case
from app.services.actions import execute_action

from .helpers import counts, stock


def reserve(ids, request_id: str, order_no: str, quantity: int, partial: bool = False, actor=None):
    return execute_action(
        operation="reserve",
        actor_id=actor or ids["sales"],
        request_id=request_id,
        order_no=order_no,
        quantity=quantity,
        allow_partial=partial,
    )


def test_identical_retry_returns_original_result(app, ids):
    first = reserve(ids, "R-SAME", "O-101", 50)
    assert first["outcome"] == "accepted"
    assert stock()["reserved"] == 80

    second = reserve(ids, "R-SAME", "O-101", 50)
    assert second["outcome"] == "replayed"
    assert second["replayed"] is True
    assert second["http_status"] == 200
    assert second["applied_quantity"] == 50
    assert second["original_result"]["outcome"] == "accepted"
    assert second["original_result"]["balances"] == first["balances"]

    assert stock()["reserved"] == 80
    assert counts()["reservations"] == 2  # seeded O-100 + this one


def test_same_request_id_with_different_details_returns_conflict(app, ids):
    reserve(ids, "R-CLASH", "O-102", 10)

    with pytest.raises(ActionError) as excinfo:
        reserve(ids, "R-CLASH", "O-102", 15)
    assert excinfo.value.status_code == 409
    assert excinfo.value.code == "request_id_conflict"

    with pytest.raises(ActionError):
        reserve(ids, "R-CLASH", "O-101", 10)

    with pytest.raises(ActionError):
        reserve(ids, "R-CLASH", "O-102", 10, partial=True)

    assert stock()["reserved"] == 40


def test_rejected_result_is_also_stored_and_replayed(app, ids):
    rejected = reserve(ids, "R-REJECTED", "O-102", 26)
    assert rejected["outcome"] == "rejected"
    assert rejected["code"] == "exceeds_order_balance"

    replay = reserve(ids, "R-REJECTED", "O-102", 26)
    assert replay["outcome"] == "replayed"
    assert replay["original_result"]["code"] == "exceeds_order_balance"
    assert stock()["reserved"] == 30


def test_duplicate_request_changes_stock_once(app, ids):
    for index in range(4):
        result = reserve(ids, "R-DUPE", "O-101", 50)
        assert result["outcome"] == ("accepted" if index == 0 else "replayed")

    assert stock()["reserved"] == 80
    with Session(bind=db.engine) as session:
        accepted = session.execute(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.request_id == "R-DUPE")
        ).scalar_one()
    assert accepted == 1


def test_concurrent_identical_submission_changes_stock_once(app, seeded, ids):
    """Two threads send the same request ID and payload at the same time."""
    with app.app_context():
        with Session(bind=db.engine) as session, session.begin():
            seed_concurrency_case(session)
        db.session.remove()

        barrier = threading.Barrier(2)
        results: list[dict] = []
        errors: list[str] = []

        def worker():
            try:
                with app.app_context():
                    barrier.wait(timeout=10)
                    results.append(
                        execute_action(
                            operation="reserve",
                            actor_id=ids["sales"],
                            request_id="R-CONCURRENT-DUPLICATE",
                            order_no="O-201",
                            quantity=10,
                            allow_partial=False,
                        )
                    )
            except Exception as exc:  # pragma: no cover
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)

        assert not errors
        assert len(results) == 2
        outcomes = sorted(result["outcome"] for result in results)
        assert outcomes == ["accepted", "replayed"]
        assert stock()["reserved"] == 10
        assert stock()["available"] == 5
        assert counts()["reservations"] == 1
