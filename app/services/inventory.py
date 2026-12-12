"""Read models for stock, order positions and reconciliation."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Cancellation, Dispatch, InventoryBalance, Product, Reservation, SalesOrder, Warehouse

DEFAULT_PRODUCT_SKU = "M-01"
DEFAULT_WAREHOUSE_CODE = "W-01"


def get_product(session: Session, sku: str = DEFAULT_PRODUCT_SKU) -> Product:
    product = session.execute(select(Product).where(Product.sku == sku)).scalar_one_or_none()
    if product is None:
        raise RuntimeError(f"Product {sku} is not seeded.")
    return product


def get_warehouse(session: Session, code: str = DEFAULT_WAREHOUSE_CODE) -> Warehouse:
    warehouse = session.execute(select(Warehouse).where(Warehouse.code == code)).scalar_one_or_none()
    if warehouse is None:
        raise RuntimeError(f"Warehouse {code} is not seeded.")
    return warehouse


def lock_balance(session: Session, product_id: int, warehouse_id: int) -> InventoryBalance:
    """Lock the single stock row for the product/warehouse pair.

    Every quantity-changing action locks this row first, then the order row.
    A consistent lock order makes deadlocks unlikely; it does not make them
    impossible, so the API also retries on serialization/deadlock errors.
    """
    balance = session.execute(
        select(InventoryBalance)
        .where(
            InventoryBalance.product_id == product_id,
            InventoryBalance.warehouse_id == warehouse_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if balance is None:
        raise RuntimeError("Inventory balance is not seeded.")
    return balance


def lock_order(session: Session, order_no: str) -> SalesOrder | None:
    return session.execute(
        select(SalesOrder).where(SalesOrder.order_no == order_no).with_for_update()
    ).scalar_one_or_none()


def stock_snapshot(session: Session, product_id: int | None = None) -> dict:
    stmt = (
        select(
            Product.sku,
            Warehouse.code,
            InventoryBalance.on_hand,
            InventoryBalance.quality_held,
            InventoryBalance.reserved,
            InventoryBalance.available,
            InventoryBalance.version,
        )
        .join(Product, Product.id == InventoryBalance.product_id)
        .join(Warehouse, Warehouse.id == InventoryBalance.warehouse_id)
    )
    if product_id is not None:
        stmt = stmt.where(InventoryBalance.product_id == product_id)
    row = session.execute(stmt).one()
    return {
        "product": row.sku,
        "warehouse": row.code,
        "on_hand": row.on_hand,
        "quality_held": row.quality_held,
        "reserved": row.reserved,
        "available": row.available,
        "version": row.version,
    }


def _sum_reserved(session: Session, order_id: int) -> int:
    value = session.execute(
        select(
            func.coalesce(
                func.sum(
                    Reservation.quantity
                    - Reservation.dispatched_quantity
                    - Reservation.released_quantity
                ),
                0,
            )
        ).where(Reservation.order_id == order_id)
    ).scalar_one()
    return int(value)


def _sum_dispatched(session: Session, order_id: int) -> int:
    value = session.execute(
        select(func.coalesce(func.sum(Dispatch.quantity), 0)).where(Dispatch.order_id == order_id)
    ).scalar_one()
    return int(value)


def _sum_cancelled(session: Session, order_id: int) -> int:
    value = session.execute(
        select(func.coalesce(func.sum(Cancellation.quantity), 0)).where(
            Cancellation.order_id == order_id
        )
    ).scalar_one()
    return int(value)


def derive_status(ordered: int, active_reserved: int, dispatched: int, cancelled: int) -> str:
    open_unreserved = ordered - active_reserved - dispatched - cancelled
    if dispatched == ordered and open_unreserved == 0:
        return "fulfilled"
    if open_unreserved == 0 and active_reserved == 0 and dispatched + cancelled == ordered:
        return "closed" if dispatched > 0 else "cancelled"
    if dispatched > 0:
        return "partially_dispatched"
    if active_reserved > 0 and open_unreserved == 0 and cancelled == 0:
        return "reserved"
    if active_reserved > 0:
        return "partially_reserved"
    if cancelled > 0 and cancelled + dispatched == ordered:
        return "cancelled" if dispatched == 0 else "partially_cancelled"
    if cancelled > 0:
        return "partially_cancelled"
    return "open"


def order_summary(session: Session, order: SalesOrder) -> dict:
    active_reserved = _sum_reserved(session, order.id)
    dispatched = _sum_dispatched(session, order.id)
    cancelled = _sum_cancelled(session, order.id)
    open_unreserved = order.ordered_qty - active_reserved - dispatched - cancelled
    remaining_undispatched = order.ordered_qty - dispatched - cancelled
    return {
        "order_no": order.order_no,
        "customer": order.customer,
        "ordered": order.ordered_qty,
        "reserved": active_reserved,
        "dispatched": dispatched,
        "cancelled": cancelled,
        "open_unreserved": max(open_unreserved, 0),
        "remaining_undispatched": max(remaining_undispatched, 0),
        "dispatchable": max(min(active_reserved, remaining_undispatched), 0),
        "status": derive_status(order.ordered_qty, active_reserved, dispatched, cancelled),
    }


def order_states(session: Session, warehouse_id: int | None = None) -> list[dict]:
    stmt = select(SalesOrder).order_by(SalesOrder.order_no)
    if warehouse_id is not None:
        stmt = stmt.where(SalesOrder.warehouse_id == warehouse_id)
    return [order_summary(session, order) for order in session.execute(stmt).scalars()]


def reconciliation(session: Session, warehouse_id: int | None = None) -> dict:
    """Prove that the stored balance agrees with active reservation records."""
    snap = stock_snapshot(session)
    stmt = select(
        func.coalesce(
            func.sum(
                Reservation.quantity
                - Reservation.dispatched_quantity
                - Reservation.released_quantity
            ),
            0,
        )
    )
    if warehouse_id is not None:
        stmt = stmt.join(SalesOrder, SalesOrder.id == Reservation.order_id).where(
            SalesOrder.warehouse_id == warehouse_id
        )
    reserved_from_records = int(session.execute(stmt).scalar_one())
    return {
        "inventory_reserved": snap["reserved"],
        "reservation_records_total": reserved_from_records,
        "reconciled": snap["reserved"] == reserved_from_records,
        "on_hand_identity": snap["on_hand"] == snap["quality_held"] + snap["reserved"] + snap["available"],
    }


def active_reservations(session: Session) -> list[dict]:
    rows = session.execute(
        select(Reservation, SalesOrder.order_no)
        .join(SalesOrder, SalesOrder.id == Reservation.order_id)
        .where(
            Reservation.quantity
            - Reservation.dispatched_quantity
            - Reservation.released_quantity
            > 0
        )
        .order_by(Reservation.id)
    ).all()
    return [
        {
            "id": res.id,
            "order_no": order_no,
            "quantity": res.quantity,
            "dispatched": res.dispatched_quantity,
            "released": res.released_quantity,
            "remaining": res.remaining,
            "request_id": res.request_id,
            "created_at": res.created_at.isoformat() if res.created_at else None,
        }
        for res, order_no in rows
    ]
