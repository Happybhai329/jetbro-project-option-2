"""Quantity rules, rejection reasons and unchanged balances."""

from __future__ import annotations

import pytest

from app.errors import ActionError
from app.services.actions import execute_action

from .helpers import counts, orders, stock


def reserve(ids, request_id: str, order_no: str, quantity: int, partial: bool = False):
    return execute_action(
        operation="reserve",
        actor_id=ids["sales"],
        request_id=request_id,
        order_no=order_no,
        quantity=quantity,
        allow_partial=partial,
    )


def dispatch(ids, request_id: str, order_no: str, quantity: int):
    return execute_action(
        operation="dispatch",
        actor_id=ids["warehouse"],
        request_id=request_id,
        order_no=order_no,
        quantity=quantity,
    )


def cancel(ids, request_id: str, order_no: str, quantity: int):
    return execute_action(
        operation="cancel",
        actor_id=ids["sales"],
        request_id=request_id,
        order_no=order_no,
        quantity=quantity,
    )


def test_starting_inventory_matches_the_assignment(app, stock):
    assert stock() == {
        "product": "M-01",
        "warehouse": "W-01",
        "on_hand": 100,
        "quality_held": 10,
        "reserved": 30,
        "available": 60,
        "version": 1,
    }
    states = orders()
    assert states["O-100"]["ordered"] == 30
    assert states["O-100"]["reserved"] == 30
    assert states["O-100"]["status"] == "reserved"
    assert states["O-101"]["ordered"] == 50
    assert states["O-101"]["status"] == "open"
    assert states["O-102"]["ordered"] == 25
    assert states["O-102"]["status"] == "open"


def test_negative_and_fractional_quantities_are_rejected(app, ids, stock):
    before = stock()
    for index, bad in enumerate((-5, 0, 2.5, "10", True)):
        with pytest.raises(ActionError) as excinfo:
            reserve(ids, f"R-BAD-{index}", "O-101", bad)
        assert excinfo.value.status_code == 400
    assert stock() == before
    assert counts()["reservations"] == 1  # only the seeded O-100 reservation


def test_fractional_quantity_through_api_is_rejected(client, login, seeded, stock):
    login.sales()
    before = stock()
    for quantity in (2.5, -5, "2.5", 0):
        response = client.post(
            "/api/reservations",
            json={"request_id": f"R-FRAC-{quantity}", "order_no": "O-101", "quantity": quantity},
        )
        assert response.status_code == 400
        assert response.get_json()["code"] == "invalid_request"
    assert stock() == before


def test_excessive_dispatch_is_rejected_and_changes_nothing(app, ids, stock):
    reserve(ids, "R-X", "O-101", 50)
    before_stock = stock()
    before = counts()

    too_much = dispatch(ids, "D-X", "O-101", 51)
    assert too_much["outcome"] == "rejected"
    assert too_much["http_status"] == 409
    assert too_much["code"] in (
        "exceeds_active_reservation",
        "exceeds_remaining_order_quantity",
    )
    assert stock() == before_stock
    assert counts()["dispatches"] == before["dispatches"]

    # A valid dispatch changes stock and the reservation together.
    ok = dispatch(ids, "D-OK", "O-101", 20)
    assert ok["outcome"] == "accepted"
    after = stock()
    assert after["on_hand"] == 80
    assert after["reserved"] == 60
    assert after["available"] == 10

    # 31 is more than the 30 undispatched units left on the order.
    second = dispatch(ids, "D-Y", "O-101", 31)
    assert second["outcome"] == "rejected"
    assert second["code"] == "exceeds_remaining_order_quantity"
    assert stock() == after

    # An open unreserved quantity is not dispatchable: only the active
    # reservation can be dispatched.
    partial = reserve(ids, "R-PART", "O-102", 10, partial=True)
    assert partial["outcome"] == "accepted"
    assert partial["applied_quantity"] == 10
    overshoot = dispatch(ids, "D-OPEN", "O-102", 20)
    assert overshoot["outcome"] == "rejected"
    assert overshoot["code"] == "exceeds_active_reservation"
    assert stock()["on_hand"] == 80


def test_reservation_beyond_order_balance_is_rejected(app, ids, stock):
    before = stock()
    result = reserve(ids, "R-BIG", "O-102", 26)

    assert result["outcome"] == "rejected"
    assert result["http_status"] == 409
    assert result["code"] == "exceeds_order_balance"
    assert "25" in result["message"]
    assert stock() == before
    assert counts()["reservations"] == 1  # only the seeded O-100 reservation


def test_partial_reservation_disabled_when_stock_is_short(app, ids, stock):
    reserve(ids, "R-FILL", "O-101", 50)  # available is now 10
    before = stock()

    result = reserve(ids, "R-SHORT", "O-102", 11)
    assert result["outcome"] == "rejected"
    assert result["code"] == "insufficient_available_stock"
    assert "10" in result["message"]
    assert result["applied_quantity"] == 0
    assert stock() == before

    partial = reserve(ids, "R-PART", "O-102", 25, partial=True)
    assert partial["outcome"] == "accepted"
    assert partial["applied_quantity"] == 10
    assert partial["unfulfilled_quantity"] == 15
    assert partial["order"]["open_unreserved"] == 15
    assert stock()["available"] == 0
    assert stock()["reserved"] == 90


def test_cancellation_of_dispatched_quantity_is_rejected(app, ids, stock):
    reserve(ids, "R-FILL", "O-101", 50)
    dispatch(ids, "D-ALL", "O-101", 50)
    after_dispatch = stock()
    before = counts()

    result = cancel(ids, "C-BAD", "O-101", 10)
    assert result["outcome"] == "rejected"
    assert result["http_status"] == 409
    assert result["code"] == "nothing_to_cancel"
    assert "dispatched" in result["message"].lower()
    assert stock() == after_dispatch
    assert counts()["cancellations"] == before["cancellations"]


def test_cancel_cannot_exceed_undispatched_quantity(app, ids, stock):
    reserve(ids, "R-FILL", "O-101", 50)
    dispatch(ids, "D-20", "O-101", 20)
    before = stock()

    result = cancel(ids, "C-TOO-MUCH", "O-101", 40)  # only 30 undispatched
    assert result["outcome"] == "rejected"
    assert result["code"] == "exceeds_remaining_undispatched"
    assert "30" in result["message"]
    assert stock() == before
    assert order_state("O-101")["cancelled"] == 0


def test_cancel_releases_active_reservation(app, ids, stock):
    reserve(ids, "R-FILL", "O-101", 50)
    result = cancel(ids, "C-30", "O-101", 30)

    assert result["outcome"] == "accepted"
    assert result["applied_quantity"] == 30
    assert result["details"]["released_reservation_quantity"] == 30
    assert stock()["reserved"] == 50  # seeded 30 + O-101's remaining 20
    assert stock()["available"] == 40
    assert order_state("O-101")["cancelled"] == 30
    assert order_state("O-101")["reserved"] == 20
    assert order_state("O-101")["open_unreserved"] == 0


def test_invalid_quantity_and_order_are_rejected(app, ids):
    with pytest.raises(ActionError) as excinfo:
        reserve(ids, "R-ZERO", "O-101", 0)
    assert excinfo.value.status_code == 400

    result = reserve(ids, "R-NO-ORDER", "O-999", 5)
    assert result["outcome"] == "rejected"
    assert result["code"] == "order_not_found"
    assert result["http_status"] == 404


def test_held_and_reserved_never_overlap_in_violating_update(app, seeded, ids):
    """The database rejects a balance where held + reserved exceeds on-hand."""
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session

    from app.extensions import db

    with pytest.raises(IntegrityError):
        with Session(bind=db.engine) as session, session.begin():
            session.execute(
                text(
                    "UPDATE inventory_balances SET on_hand = 40, quality_held = 10, reserved = 30 "
                    "WHERE id = 1"
                )
            )
            # available would become 0; make it invalid
            session.execute(
                text("UPDATE inventory_balances SET on_hand = 39 WHERE id = 1")
            )


def test_bad_quantity_on_dispatch_form_is_handled(client, login, seeded):
    login.warehouse()
    response = client.post(
        "/actions/dispatch",
        data={"request_id": "D-BAD", "order_no": "O-101", "quantity": "lots"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Quantity must be a whole number of boxes." in response.get_data(as_text=True)
    assert counts()["dispatches"] == 0


def order_state(order_no: str) -> dict:
    return orders()[order_no]
