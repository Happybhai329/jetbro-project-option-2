"""Reset and seed the local demo data.

The seed is deterministic. It is the only place that creates the starting
balances, so the scenario runner always starts from the supplied position.
"""

from __future__ import annotations

import os

from sqlalchemy import text
from sqlalchemy.orm import Session
from werkzeug.security import generate_password_hash

from .extensions import db
from .models import InventoryBalance, Product, Reservation, SalesOrder, User, Warehouse
from .safety import assert_destructive_allowed

DEFAULT_SALES_PASSWORD = "SalesDemo!2026"
DEFAULT_WAREHOUSE_PASSWORD = "WarehouseDemo!2026"

# The starting position from the assignment. It is defined once here, so the
# seed, the scenario screen and the CLI cannot show different starting numbers.
# ``available`` is not stored here: the database computes it.
STARTING_POSITION = {"on_hand": 100, "quality_held": 10, "reserved": 30, "available": 60}

TABLES = (
    "scenario_events",
    "scenario_runs",
    "audit_events",
    "idempotency_requests",
    "cancellation_allocations",
    "cancellations",
    "dispatch_allocations",
    "dispatches",
    "reservations",
    "sales_orders",
    "inventory_balances",
    "products",
    "warehouses",
    "users",
)


def truncate_all(session: Session) -> None:
    session.execute(text("TRUNCATE TABLE " + ", ".join(TABLES) + " RESTART IDENTITY CASCADE"))
    session.flush()


def _seed_identities(session: Session) -> tuple[User, User]:
    sales = User(
        username="sales.demo",
        display_name="Sam Sales",
        role="sales",
        password_hash=generate_password_hash(
            os.environ.get("DEMO_SALES_PASSWORD", DEFAULT_SALES_PASSWORD)
        ),
    )
    warehouse = User(
        username="warehouse.demo",
        display_name="Wendy Warehouse",
        role="warehouse",
        password_hash=generate_password_hash(
            os.environ.get("DEMO_WAREHOUSE_PASSWORD", DEFAULT_WAREHOUSE_PASSWORD)
        ),
    )
    session.add_all([sales, warehouse])
    session.flush()
    return sales, warehouse


def _seed_master_data(session: Session) -> tuple[Product, Warehouse]:
    product = Product(
        sku="M-01",
        name="Corrugated box 300 x 200 x 150 mm",
        dimensions_mm="300 x 200 x 150",
        unit="box",
    )
    warehouse = Warehouse(code="W-01", name="W-01 Main warehouse")
    session.add_all([product, warehouse])
    session.flush()
    return product, warehouse


def seed_demo(session: Session) -> dict:
    """Create the exact starting position from the assignment."""
    truncate_all(session)
    sales, _warehouse_user = _seed_identities(session)
    product, warehouse = _seed_master_data(session)

    session.add(
        InventoryBalance(
            product_id=product.id,
            warehouse_id=warehouse.id,
            on_hand=STARTING_POSITION["on_hand"],
            quality_held=STARTING_POSITION["quality_held"],
            reserved=STARTING_POSITION["reserved"],
            version=1,
        )
    )
    orders = [
        SalesOrder(
            order_no="O-100",
            customer="Existing customer",
            product_id=product.id,
            warehouse_id=warehouse.id,
            ordered_qty=30,
            status="reserved",
        ),
        SalesOrder(
            order_no="O-101",
            customer="Northwind",
            product_id=product.id,
            warehouse_id=warehouse.id,
            ordered_qty=50,
            status="open",
        ),
        SalesOrder(
            order_no="O-102",
            customer="Contoso",
            product_id=product.id,
            warehouse_id=warehouse.id,
            ordered_qty=25,
            status="open",
        ),
    ]
    session.add_all(orders)
    session.flush()

    # O-100's 30 reserved units exist as a real reservation record so the
    # stored balance always reconciles with the reservation history.
    session.add(
        Reservation(
            order_id=orders[0].id,
            quantity=30,
            dispatched_quantity=0,
            released_quantity=0,
            status="active",
            request_id="SEED-O100",
            created_by_id=sales.id,
        )
    )
    session.flush()
    return {
        "sales_id": sales.id,
        "product_id": product.id,
        "warehouse_id": warehouse.id,
    }


def seed_concurrency_case(session: Session) -> dict:
    """Reset to the independent case: 15 available, two orders request 10 each."""
    truncate_all(session)
    sales, warehouse_user = _seed_identities(session)
    product, warehouse = _seed_master_data(session)
    session.add(
        InventoryBalance(
            product_id=product.id,
            warehouse_id=warehouse.id,
            on_hand=15,
            quality_held=0,
            reserved=0,
            version=1,
        )
    )
    session.add_all(
        [
            SalesOrder(
                order_no="O-201",
                customer="Order A",
                product_id=product.id,
                warehouse_id=warehouse.id,
                ordered_qty=10,
                status="open",
            ),
            SalesOrder(
                order_no="O-202",
                customer="Order B",
                product_id=product.id,
                warehouse_id=warehouse.id,
                ordered_qty=10,
                status="open",
            ),
        ]
    )
    session.flush()
    return {
        "sales_id": sales.id,
        "warehouse_id": warehouse_user.id,
        "product_id": product.id,
    }


def _guard(operation: str) -> None:
    """Refuse a destructive command on a non-local database."""
    from flask import current_app

    assert_destructive_allowed(operation, current_app.config)


def reset_demo() -> dict:
    _guard("reset the demo data")
    with Session(bind=db.engine, expire_on_commit=False) as session, session.begin():
        return seed_demo(session)


def reset_concurrency_case() -> dict:
    _guard("reset the concurrency case")
    with Session(bind=db.engine, expire_on_commit=False) as session, session.begin():
        return seed_concurrency_case(session)
