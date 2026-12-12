"""Accepted data survives an application restart."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import create_app
from app.extensions import db
from app.models import Dispatch, Reservation
from app.services.actions import execute_action
from app.services.inventory import stock_snapshot

from .helpers import counts


def test_accepted_data_survives_restart(app, seeded, ids):
    with app.app_context():
        reserve = execute_action(
            operation="reserve",
            actor_id=ids["sales"],
            request_id="R-PERSIST",
            order_no="O-101",
            quantity=50,
        )
        dispatch = execute_action(
            operation="dispatch",
            actor_id=ids["warehouse"],
            request_id="D-PERSIST",
            order_no="O-101",
            quantity=20,
        )
        assert reserve["outcome"] == "accepted"
        assert dispatch["outcome"] == "accepted"
        before = stock_snapshot(db.session)
        assert before["on_hand"] == 80
        assert before["reserved"] == 60

        # Close the connection pool: the next read uses a new connection.
        db.engine.dispose()

    restarted = create_app("testing")
    with restarted.app_context():
        after = stock_snapshot(db.session)
        assert after == before

        dispatch_count = db.session.execute(
            select(func.count()).select_from(Dispatch)
        ).scalar_one()
        reservation_count = db.session.execute(
            select(func.count()).select_from(Reservation)
        ).scalar_one()
        assert dispatch_count == 1
        assert reservation_count == 2

        # Idempotency records also survive the restart.
        replay = execute_action(
            operation="dispatch",
            actor_id=ids["warehouse"],
            request_id="D-PERSIST",
            order_no="O-101",
            quantity=20,
        )
        assert replay["outcome"] == "replayed"
        assert replay["original_result"]["applied_quantity"] == 20
        assert counts()["dispatches"] == 1
        assert stock_snapshot(db.session)["on_hand"] == 80
