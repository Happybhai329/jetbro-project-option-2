"""Small helpers shared by the test modules."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.extensions import db
from app.models import Cancellation, Dispatch, Reservation, SalesOrder
from app.services.inventory import order_summary, order_states, stock_snapshot


def stock() -> dict:
    with Session(bind=db.engine, expire_on_commit=False) as session:
        return stock_snapshot(session)


def orders() -> dict[str, dict]:
    with Session(bind=db.engine, expire_on_commit=False) as session:
        return {state["order_no"]: state for state in order_states(session)}


def counts() -> dict:
    with Session(bind=db.engine, expire_on_commit=False) as session:
        return {
            "dispatches": session.execute(
                select(func.count()).select_from(Dispatch)
            ).scalar_one(),
            "cancellations": session.execute(
                select(func.count()).select_from(Cancellation)
            ).scalar_one(),
            "reservations": session.execute(
                select(func.count()).select_from(Reservation)
            ).scalar_one(),
            "reserved_total": session.execute(
                select(
                    func.coalesce(
                        func.sum(
                            Reservation.quantity
                            - Reservation.dispatched_quantity
                            - Reservation.released_quantity
                        ),
                        0,
                    )
                )
            ).scalar_one(),
        }


def order(order_no: str) -> dict:
    with Session(bind=db.engine, expire_on_commit=False) as session:
        row = session.execute(
            select(SalesOrder).where(SalesOrder.order_no == order_no)
        ).scalar_one()
        return order_summary(session, row)
