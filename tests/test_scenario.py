"""The required six-event scenario and reconciliation."""

from __future__ import annotations

import pytest

from app.services.actions import execute_action
from app.services.inventory import reconciliation
from app.services.scenario import run_six_events

from .helpers import counts, order, orders, stock

EXPECTED_BALANCES = [
    ("R-01", (100, 10, 80, 10)),
    ("R-02", (100, 10, 90, 0)),
    ("D-01", (80, 10, 70, 0)),
    ("D-01", (80, 10, 70, 0)),
    ("C-01", (80, 10, 40, 30)),
    ("R-03", (80, 10, 55, 15)),
]


def test_six_event_scenario_matches_expected_table(app, seeded):
    trace = run_six_events(reset=True)
    events = trace["events"]
    assert len(events) == 6

    for event, (request_id, expected) in zip(events, EXPECTED_BALANCES):
        balance = event["balances"]
        actual = (
            balance["on_hand"],
            balance["quality_held"],
            balance["reserved"],
            balance["available"],
        )
        assert event["request_id"] == request_id
        assert actual == expected, f"{event['label']}: {actual} != {expected}"

    # The duplicate D-01 is a replay and must not create a second dispatch.
    duplicate = events[3]
    assert duplicate["request_id"] == "D-01"
    assert duplicate["replayed"] is True
    assert duplicate["outcome"] == "replayed"
    assert duplicate["http_status"] == 200

    # R-02 and R-03 are partial reservations that leave quantity unfulfilled.
    assert events[1]["quantity_requested"] == 25
    assert events[1]["quantity_applied"] == 10
    assert events[5]["quantity_applied"] == 15
    assert events[5]["balances"]["reserved"] == 55

    final = stock()
    assert (final["on_hand"], final["quality_held"], final["reserved"], final["available"]) == (
        80,
        10,
        55,
        15,
    )


def test_order_level_quantities_after_scenario(app, seeded):
    run_six_events(reset=True)
    states = orders()

    assert states["O-100"]["ordered"] == 30
    assert states["O-100"]["reserved"] == 30
    assert states["O-100"]["dispatched"] == 0
    assert states["O-100"]["cancelled"] == 0
    assert states["O-100"]["open_unreserved"] == 0

    o101 = states["O-101"]
    assert (o101["ordered"], o101["reserved"], o101["dispatched"], o101["cancelled"]) == (
        50,
        0,
        20,
        30,
    )
    assert o101["open_unreserved"] == 0
    assert o101["status"] == "closed"

    o102 = states["O-102"]
    assert (o102["ordered"], o102["reserved"], o102["dispatched"], o102["cancelled"]) == (
        25,
        25,
        0,
        0,
    )
    assert o102["open_unreserved"] == 0

    for state in states.values():
        assert (
            state["ordered"]
            == state["reserved"] + state["dispatched"] + state["cancelled"] + state["open_unreserved"]
        )


def test_duplicate_d01_returns_original_result_without_new_dispatch(app, seeded, ids):
    run_six_events(reset=True)
    before = counts()

    replay = execute_action(
        operation="dispatch",
        actor_id=ids["warehouse"],
        request_id="D-01",
        order_no="O-101",
        quantity=20,
    )

    after = counts()
    assert replay["outcome"] == "replayed"
    assert replay["replayed"] is True
    assert replay["http_status"] == 200
    assert before["dispatches"] == after["dispatches"] == 1
    assert replay["applied_quantity"] == 20

    # Original result balances differ from current balances.
    original = replay["original_result"]
    assert original["outcome"] == "accepted"
    assert (
        original["balances"]["on_hand"],
        original["balances"]["quality_held"],
        original["balances"]["reserved"],
        original["balances"]["available"],
    ) == (80, 10, 70, 0)
    assert replay["current_balances"]["reserved"] == 55
    assert replay["current_balances"]["available"] == 15
    assert replay["current_balances"] != original["balances"]


def test_reservation_totals_reconcile_with_inventory(app, seeded):
    run_six_events(reset=True)

    with app.app_context():
        from app.extensions import db

        from sqlalchemy.orm import Session

        with Session(bind=db.engine) as session:
            result = reconciliation(session)

    assert result["reconciled"] is True
    assert result["on_hand_identity"] is True
    assert result["inventory_reserved"] == 55
    assert result["reservation_records_total"] == 55
    assert counts()["reserved_total"] == 55

    assert order("O-100")["reserved"] + order("O-101")["reserved"] + order("O-102")[
        "reserved"
    ] == stock()["reserved"]


def test_rejected_action_leaves_balances_and_records_unchanged(app, seeded, ids):
    before_stock = stock()
    before_orders = orders()
    before_counts = counts()

    result = execute_action(
        operation="dispatch",
        actor_id=ids["warehouse"],
        request_id="BAD-D",
        order_no="O-101",
        quantity=5,
    )

    assert result["outcome"] == "rejected"
    assert result["http_status"] == 409
    assert result["applied_quantity"] == 0
    assert stock() == before_stock
    assert orders() == before_orders
    assert counts()["dispatches"] == before_counts["dispatches"]

    # The rejection is still explainable and audited.
    from app.models import AuditEvent

    from app.extensions import db

    from sqlalchemy import select
    from sqlalchemy.orm import Session

    with Session(bind=db.engine) as session:
        audit = session.execute(
            select(AuditEvent).where(AuditEvent.request_id == "BAD-D")
        ).scalar_one()
        assert audit.outcome == "rejected"
        assert "reserved" in audit.message.lower()
