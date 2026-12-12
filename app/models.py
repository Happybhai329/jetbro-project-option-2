"""Database models for the stock reservation and dispatch exercise.

Quantity invariants
-------------------
* inventory_balances.on_hand is the physical stock at a warehouse.
* quality_held units are physically present but unavailable for reservation.
* reserved units are physically present, promised to an order and not dispatched.
* available is a stored generated column: on_hand - quality_held - reserved.
* A reservation row keeps its original quantity. Its remaining active quantity is
  quantity - dispatched_quantity - released_quantity. The sum of those remaining
  quantities for a product/warehouse must equal inventory_balances.reserved.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .extensions import db

ROLES = ("sales", "warehouse")


class User(db.Model):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def check_password(self, password: str) -> bool:
        from werkzeug.security import check_password_hash

        return check_password_hash(self.password_hash, password)

    @property
    def is_sales(self) -> bool:
        return self.role == "sales"

    @property
    def is_warehouse(self) -> bool:
        return self.role == "warehouse"

    __table_args__ = (CheckConstraint("role IN ('sales', 'warehouse')", name="ck_users_role"),)


class Warehouse(db.Model):
    __tablename__ = "warehouses"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)


class Product(db.Model):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    dimensions_mm: Mapped[str] = mapped_column(String(64), nullable=False)
    unit: Mapped[str] = mapped_column(String(16), nullable=False, default="box")


class InventoryBalance(db.Model):
    """One stock position per product and warehouse."""

    __tablename__ = "inventory_balances"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", name="fk_inventory_product"), nullable=False, index=True
    )
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_inventory_warehouse"), nullable=False, index=True
    )
    on_hand: Mapped[int] = mapped_column(Integer, nullable=False)
    quality_held: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reserved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available: Mapped[int] = mapped_column(
        Integer,
        Computed("on_hand - quality_held - reserved", persisted=True),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    product: Mapped[Product] = relationship()
    warehouse: Mapped[Warehouse] = relationship()

    __table_args__ = (
        UniqueConstraint("product_id", "warehouse_id", name="uq_inventory_product_warehouse"),
        CheckConstraint("on_hand >= 0", name="ck_inventory_on_hand_non_negative"),
        CheckConstraint("quality_held >= 0", name="ck_inventory_held_non_negative"),
        CheckConstraint("reserved >= 0", name="ck_inventory_reserved_non_negative"),
        CheckConstraint(
            "on_hand >= quality_held + reserved", name="ck_inventory_available_non_negative"
        ),
    )


class SalesOrder(db.Model):
    __tablename__ = "sales_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    customer: Mapped[str] = mapped_column(String(120), nullable=False)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", name="fk_orders_product"), nullable=False, index=True
    )
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_orders_warehouse"), nullable=False, index=True
    )
    ordered_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("ordered_qty > 0", name="ck_orders_ordered_positive"),
        CheckConstraint(
            "status IN ('open','partially_reserved','reserved','partially_dispatched',"
            "'fulfilled','partially_cancelled','cancelled','closed')",
            name="ck_orders_status",
        ),
    )


class Reservation(db.Model):
    """A reservation action. Immutable original quantity, tracked consumption."""

    __tablename__ = "reservations"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("sales_orders.id", name="fk_reservations_order"), nullable=False, index=True
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    dispatched_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    released_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_by_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_reservations_user"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    order: Mapped[SalesOrder] = relationship()
    created_by: Mapped[User] = relationship()

    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_reservations_quantity_positive"),
        CheckConstraint("dispatched_quantity >= 0", name="ck_reservations_dispatched_non_negative"),
        CheckConstraint("released_quantity >= 0", name="ck_reservations_released_non_negative"),
        CheckConstraint(
            "dispatched_quantity + released_quantity <= quantity",
            name="ck_reservations_not_over_consumed",
        ),
        CheckConstraint(
            "status IN ('active','dispatched','closed')", name="ck_reservations_status"
        ),
        Index("ix_reservations_order_status", "order_id", "status"),
    )

    @property
    def remaining(self) -> int:
        return self.quantity - self.dispatched_quantity - self.released_quantity


class Dispatch(db.Model):
    __tablename__ = "dispatches"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("sales_orders.id", name="fk_dispatches_order"), nullable=False, index=True
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_dispatches_user"), nullable=False, index=True
    )
    dispatched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    order: Mapped[SalesOrder] = relationship()
    allocations: Mapped[list["DispatchAllocation"]] = relationship(
        back_populates="dispatch", cascade="all, delete-orphan"
    )

    __table_args__ = (CheckConstraint("quantity > 0", name="ck_dispatches_quantity_positive"),)


class DispatchAllocation(db.Model):
    """Links a dispatch to the reservation rows it consumed."""

    __tablename__ = "dispatch_allocations"

    id: Mapped[int] = mapped_column(primary_key=True)
    dispatch_id: Mapped[int] = mapped_column(
        ForeignKey("dispatches.id", name="fk_dispatch_alloc_dispatch"),
        nullable=False,
        index=True,
    )
    reservation_id: Mapped[int] = mapped_column(
        ForeignKey("reservations.id", name="fk_dispatch_alloc_reservation"),
        nullable=False,
        index=True,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)

    dispatch: Mapped[Dispatch] = relationship(back_populates="allocations")
    reservation: Mapped[Reservation] = relationship()

    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_dispatch_alloc_quantity_positive"),
    )


class Cancellation(db.Model):
    __tablename__ = "cancellations"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("sales_orders.id", name="fk_cancellations_order"), nullable=False, index=True
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_cancellations_user"), nullable=False, index=True
    )
    cancelled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    order: Mapped[SalesOrder] = relationship()
    allocations: Mapped[list["CancellationAllocation"]] = relationship(
        back_populates="cancellation", cascade="all, delete-orphan"
    )

    __table_args__ = (CheckConstraint("quantity > 0", name="ck_cancellations_quantity_positive"),)


class CancellationAllocation(db.Model):
    """Links a cancellation to the reservation rows it released."""

    __tablename__ = "cancellation_allocations"

    id: Mapped[int] = mapped_column(primary_key=True)
    cancellation_id: Mapped[int] = mapped_column(
        ForeignKey("cancellations.id", name="fk_cancel_alloc_cancellation"),
        nullable=False,
        index=True,
    )
    reservation_id: Mapped[int] = mapped_column(
        ForeignKey("reservations.id", name="fk_cancel_alloc_reservation"),
        nullable=False,
        index=True,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)

    cancellation: Mapped[Cancellation] = relationship(back_populates="allocations")
    reservation: Mapped[Reservation] = relationship()

    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_cancel_alloc_quantity_positive"),
    )


class IdempotencyRequest(db.Model):
    """A claim on a request ID plus the original result of that action."""

    __tablename__ = "idempotency_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_idempotency_user"), nullable=False, index=True
    )
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    order_no: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    allow_partial: Mapped[bool] = mapped_column(default=False, nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    result: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    actor: Mapped[User] = relationship()

    __table_args__ = (
        CheckConstraint(
            "operation IN ('reserve','dispatch','cancel')", name="ck_idempotency_operation"
        ),
        CheckConstraint("quantity > 0", name="ck_idempotency_quantity_positive"),
    )


class AuditEvent(db.Model):
    """Every accepted or rejected quantity-changing attempt."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="fk_audit_user"), nullable=True, index=True
    )
    actor_username: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    order_no: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    balances: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    detail: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("outcome IN ('accepted','rejected')", name="ck_audit_outcome"),
        Index("ix_audit_created_at", "created_at"),
    )


class ScenarioRun(db.Model):
    __tablename__ = "scenario_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    events: Mapped[list["ScenarioEvent"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="ScenarioEvent.sequence"
    )


class ScenarioEvent(db.Model):
    """Persisted trace row computed from the action result and database state."""

    __tablename__ = "scenario_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("scenario_runs.id", name="fk_scenario_event_run"),
        nullable=False,
        index=True,
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    order_no: Mapped[str | None] = mapped_column(String(32), nullable=True)
    quantity_requested: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quantity_applied: Mapped[int | None] = mapped_column(Integer, nullable=True)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    http_status: Mapped[int] = mapped_column(Integer, nullable=False)
    replayed: Mapped[bool] = mapped_column(default=False, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    balances: Mapped[dict] = mapped_column(JSONB, nullable=False)
    order_states: Mapped[list] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    run: Mapped[ScenarioRun] = relationship(back_populates="events")

    __table_args__ = (
        UniqueConstraint("run_id", "sequence", name="uq_scenario_event_run_sequence"),
    )
