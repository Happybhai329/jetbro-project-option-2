"""Quantity-changing actions with locking, idempotency and audit.

Every action:
1. validates the request shape,
2. loads the actor and enforces the role on the server,
3. claims the request ID (unique index) and detects changed retries,
4. locks the inventory row and the order row inside one transaction,
5. runs the business handler inside a savepoint, so a rejection cannot leave a
   partial stock or order change,
6. stores the original result and an audit event in the same transaction.
"""

from __future__ import annotations

import hashlib
import json
import time

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from ..extensions import db
from ..errors import ActionError, ValidationError
from ..models import (
    AuditEvent,
    Cancellation,
    CancellationAllocation,
    Dispatch,
    DispatchAllocation,
    IdempotencyRequest,
    Reservation,
    SalesOrder,
    User,
)
from .inventory import (
    DEFAULT_PRODUCT_SKU,
    DEFAULT_WAREHOUSE_CODE,
    get_product,
    get_warehouse,
    lock_balance,
    lock_order,
    order_summary,
    stock_snapshot,
)

OPERATIONS = ("reserve", "dispatch", "cancel")
ROLE_FOR_OPERATION = {"reserve": "sales", "dispatch": "warehouse", "cancel": "sales"}
HTTP_CREATED = 201


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=db.engine, expire_on_commit=False, future=True)


def _serializable(value):
    return json.loads(json.dumps(value, default=str))


def _request_hash(actor: User, operation: str, order_no: str, quantity: int, allow_partial: bool) -> str:
    canonical = json.dumps(
        {
            "actor": actor.username,
            "operation": operation,
            "order_no": order_no,
            "quantity": quantity,
            "allow_partial": bool(allow_partial),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate(operation: str, request_id: str, order_no: str, quantity, allow_partial) -> None:
    if operation not in OPERATIONS:
        raise ValidationError(f"Unknown operation '{operation}'.")
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 64:
        raise ValidationError("request_id is required and must be at most 64 characters.")
    if not isinstance(order_no, str) or not order_no.strip() or len(order_no) > 32:
        raise ValidationError("order_no is required and must be at most 32 characters.")
    if isinstance(quantity, bool) or not isinstance(quantity, int):
        raise ValidationError("quantity must be a whole number of boxes.")
    if quantity <= 0:
        raise ValidationError("quantity must be greater than zero.")
    if operation == "reserve" and not isinstance(allow_partial, bool):
        raise ValidationError("allow_partial must be true or false.")


def _locked_scope(session: Session) -> tuple:
    """Lock the single M-01 at W-01 balance and return its product and warehouse."""
    product = get_product(session, DEFAULT_PRODUCT_SKU)
    warehouse = get_warehouse(session, DEFAULT_WAREHOUSE_CODE)
    balance = lock_balance(session, product.id, warehouse.id)
    return product, warehouse, balance


def _scoped_order(session: Session, order_no: str, product, warehouse) -> SalesOrder:
    """Lock the order and check that it belongs to this product and warehouse."""
    order = lock_order(session, order_no)
    if order is None:
        raise ActionError(404, "order_not_found", f"Order {order_no} does not exist.")
    if order.product_id != product.id or order.warehouse_id != warehouse.id:
        raise ActionError(404, "order_not_found", f"Order {order_no} is not for M-01 at W-01.")
    return order


def _envelope(
    *,
    operation: str,
    request_id: str,
    order_no: str,
    requested: int,
    applied: int,
    message: str,
    balances: dict,
    order: dict | None,
    outcome: str = "accepted",
    http_status: int = HTTP_CREATED,
    code: str | None = None,
    details: dict | None = None,
    allow_partial: bool = False,
) -> dict:
    return {
        "request_id": request_id,
        "operation": operation,
        "order_no": order_no,
        "outcome": outcome,
        "http_status": http_status,
        "code": code,
        "message": message,
        "requested_quantity": requested,
        "applied_quantity": applied,
        "unfulfilled_quantity": max(requested - applied, 0),
        "allow_partial": bool(allow_partial),
        "balances": balances,
        "order": order,
        "details": details or {},
        "replayed": False,
    }


def _safe_order_summary(session: Session, order_no: str) -> dict | None:
    order = session.execute(
        select(SalesOrder).where(SalesOrder.order_no == order_no)
    ).scalar_one_or_none()
    return order_summary(session, order) if order else None


def _audit(
    session: Session,
    *,
    actor: User,
    request_id: str,
    action: str,
    order_no: str | None,
    quantity: int | None,
    outcome: str,
    message: str,
    balances: dict,
    detail: dict | None = None,
) -> None:
    session.add(
        AuditEvent(
            request_id=request_id,
            actor_id=actor.id,
            actor_username=actor.username,
            actor_role=actor.role,
            action=action,
            order_no=order_no,
            quantity=quantity,
            outcome=outcome,
            message=message,
            balances=_serializable(balances),
            detail=_serializable(detail or {}),
        )
    )


def _claim(
    session: Session,
    *,
    request_id: str,
    actor: User,
    operation: str,
    order_no: str,
    quantity: int,
    allow_partial: bool,
    request_hash: str,
) -> IdempotencyRequest | None:
    """Claim the request ID, or return the committed original record.

    INSERT ... ON CONFLICT DO NOTHING races safely with a concurrent duplicate.
    The follow-up SELECT FOR UPDATE waits for the competing transaction, so a
    retry always reads a complete result, never a half-written claim.
    """
    for _attempt in range(3):
        stmt = (
            pg_insert(IdempotencyRequest)
            .values(
                request_id=request_id,
                actor_id=actor.id,
                operation=operation,
                order_no=order_no,
                quantity=quantity,
                allow_partial=allow_partial,
                request_hash=request_hash,
                outcome="in_progress",
                status_code=0,
                result={},
            )
            .on_conflict_do_nothing(index_elements=["request_id"])
            .returning(IdempotencyRequest.id)
        )
        # RETURNING tells us precisely whether this transaction claimed the ID.
        # rowcount is not reliable for ON CONFLICT DO NOTHING in this stack.
        inserted_id = session.execute(stmt).scalar_one_or_none()
        if inserted_id is not None:
            return None
        existing = session.execute(
            select(IdempotencyRequest)
            .where(IdempotencyRequest.request_id == request_id)
            .with_for_update()
        ).scalar_one_or_none()
        if existing is None:
            # The competing transaction rolled back; try to claim again.
            continue
        if existing.request_hash != request_hash:
            raise ActionError(
                409,
                "request_id_conflict",
                "This request ID was already used with different details. "
                "Use a new request ID for a different action.",
                {
                    "request_id": request_id,
                    "original": {
                        "operation": existing.operation,
                        "order_no": existing.order_no,
                        "quantity": existing.quantity,
                        "allow_partial": existing.allow_partial,
                        "actor": existing.actor.username if existing.actor else None,
                    },
                },
            )
        return existing
    raise ActionError(409, "request_id_conflict", "Could not resolve this request ID. Try again.")


# ---------------------------------------------------------------------------
# business handlers (always called with the inventory row locked)
# ---------------------------------------------------------------------------


def _reserve(
    session: Session,
    *,
    actor: User,
    order_no: str,
    quantity: int,
    allow_partial: bool,
    lock_hold_ms: int = 0,
) -> dict:
    product, warehouse, balance = _locked_scope(session)

    if lock_hold_ms:
        # Test-only: widen the lock window so the second request truly waits.
        time.sleep(lock_hold_ms / 1000.0)

    order = _scoped_order(session, order_no, product, warehouse)

    summary = order_summary(session, order)
    open_qty = summary["open_unreserved"]
    if open_qty <= 0:
        raise ActionError(
            409,
            "order_fully_covered",
            f"Order {order_no} has no unreserved quantity left.",
            {"open_unreserved": 0},
        )
    if quantity > open_qty and not allow_partial:
        raise ActionError(
            409,
            "exceeds_order_balance",
            f"Cannot reserve {quantity}. Only {open_qty} units remain unreserved on {order_no}.",
            {"open_unreserved": open_qty, "requested": quantity},
        )

    available = balance.available
    if available <= 0:
        raise ActionError(
            409,
            "no_available_stock",
            "No stock is available at W-01. Nothing was reserved.",
            {"available": 0},
        )
    if quantity > available and not allow_partial:
        raise ActionError(
            409,
            "insufficient_available_stock",
            f"Cannot reserve {quantity}. Only {available} units are available at W-01.",
            {"available": available, "requested": quantity},
        )

    applied = min(quantity, open_qty, available)
    if applied <= 0:
        raise ActionError(
            409,
            "no_available_stock",
            "Nothing could be reserved with the current stock and order position.",
            {"available": available, "open_unreserved": open_qty},
        )

    balance.reserved += applied
    balance.version += 1
    reservation = Reservation(
        order_id=order.id,
        quantity=applied,
        dispatched_quantity=0,
        released_quantity=0,
        status="active",
        request_id=session.info["request_id"],
        created_by_id=actor.id,
    )
    session.add(reservation)
    session.flush()

    updated = order_summary(session, order)
    order.status = updated["status"]
    session.flush()

    if applied < quantity:
        message = (
            f"Partially reserved {applied} of {quantity} units for {order_no}. "
            f"{quantity - applied} units remain unfulfilled."
        )
    else:
        message = f"Reserved {applied} units for {order_no}."

    return _envelope(
        operation="reserve",
        request_id=session.info["request_id"],
        order_no=order_no,
        requested=quantity,
        applied=applied,
        message=message,
        balances=stock_snapshot(session),
        order=updated,
        allow_partial=allow_partial,
        details={"remaining_open_after": updated["open_unreserved"]},
    )


def _reservation_rows(session: Session, order_id: int) -> list[Reservation]:
    return list(
        session.execute(
            select(Reservation)
            .where(
                Reservation.order_id == order_id,
                Reservation.quantity
                - Reservation.dispatched_quantity
                - Reservation.released_quantity
                > 0,
            )
            .order_by(Reservation.id)
            .with_for_update()
        ).scalars()
    )


def _dispatch(
    session: Session, *, actor: User, order_no: str, quantity: int
) -> dict:
    product, warehouse, balance = _locked_scope(session)
    order = _scoped_order(session, order_no, product, warehouse)

    summary = order_summary(session, order)
    remaining_order = summary["remaining_undispatched"]
    active = summary["reserved"]
    if quantity > remaining_order:
        raise ActionError(
            409,
            "exceeds_remaining_order_quantity",
            f"Cannot dispatch {quantity}. Only {remaining_order} undispatched units remain on "
            f"{order_no}.",
            {"remaining_undispatched": remaining_order, "requested": quantity},
        )
    if quantity > active:
        raise ActionError(
            409,
            "exceeds_active_reservation",
            f"Cannot dispatch {quantity}. Only {active} units are actively reserved for {order_no}.",
            {"active_reserved": active, "requested": quantity},
        )
    if balance.on_hand < quantity:
        raise ActionError(
            409,
            "insufficient_on_hand",
            f"Cannot dispatch {quantity}. On-hand stock is {balance.on_hand}.",
            {"on_hand": balance.on_hand},
        )

    needed = quantity
    allocations: list[tuple[Reservation, int]] = []
    for reservation in _reservation_rows(session, order.id):
        if needed <= 0:
            break
        take = min(reservation.remaining, needed)
        reservation.dispatched_quantity += take
        reservation.status = "active" if reservation.remaining > 0 else "dispatched"
        allocations.append((reservation, take))
        needed -= take
    if needed > 0:  # defensive; the active total and row totals must agree
        raise ActionError(
            409,
            "reservation_records_inconsistent",
            "Active reservation records do not cover this dispatch. Nothing was dispatched.",
        )

    balance.on_hand -= quantity
    balance.reserved -= quantity
    balance.version += 1

    dispatch = Dispatch(
        order_id=order.id,
        quantity=quantity,
        request_id=session.info["request_id"],
        actor_id=actor.id,
    )
    session.add(dispatch)
    session.flush()
    for reservation, allocated in allocations:
        session.add(
            DispatchAllocation(
                dispatch_id=dispatch.id, reservation_id=reservation.id, quantity=allocated
            )
        )
    session.flush()

    updated = order_summary(session, order)
    order.status = updated["status"]
    session.flush()

    return _envelope(
        operation="dispatch",
        request_id=session.info["request_id"],
        order_no=order_no,
        requested=quantity,
        applied=quantity,
        message=f"Dispatched {quantity} units for {order_no}.",
        balances=stock_snapshot(session),
        order=updated,
        details={
            "allocations": [
                {"reservation_id": res.id, "quantity": qty} for res, qty in allocations
            ]
        },
    )


def _cancel(session: Session, *, actor: User, order_no: str, quantity: int) -> dict:
    product, warehouse, balance = _locked_scope(session)
    order = _scoped_order(session, order_no, product, warehouse)

    summary = order_summary(session, order)
    remaining = summary["remaining_undispatched"]
    if remaining <= 0:
        raise ActionError(
            409,
            "nothing_to_cancel",
            f"Order {order_no} has no undispatched quantity left to cancel.",
            {"dispatched": summary["dispatched"], "cancelled": summary["cancelled"]},
        )
    if quantity > remaining:
        if quantity - summary["dispatched"] <= 0 and summary["dispatched"] > 0:
            message = (
                f"Cannot cancel {quantity}. {summary['dispatched']} units of {order_no} are "
                f"already dispatched and cannot be cancelled."
            )
            code = "cancelled_dispatched_quantity"
        else:
            message = (
                f"Cannot cancel {quantity}. Only {remaining} undispatched units remain on "
                f"{order_no}."
            )
            code = "exceeds_remaining_undispatched"
        raise ActionError(
            409,
            code,
            message,
            {
                "remaining_undispatched": remaining,
                "dispatched": summary["dispatched"],
                "requested": quantity,
            },
        )

    to_release = min(quantity, summary["reserved"])
    needed = to_release
    allocations: list[tuple[Reservation, int]] = []
    for reservation in _reservation_rows(session, order.id):
        if needed <= 0:
            break
        release = min(reservation.remaining, needed)
        reservation.released_quantity += release
        reservation.status = "active" if reservation.remaining > 0 else "closed"
        allocations.append((reservation, release))
        needed -= release
    if needed > 0:
        raise ActionError(
            409,
            "reservation_records_inconsistent",
            "Active reservation records do not cover this cancellation. Nothing was cancelled.",
        )

    balance.reserved -= to_release
    balance.version += 1

    cancellation = Cancellation(
        order_id=order.id,
        quantity=quantity,
        request_id=session.info["request_id"],
        actor_id=actor.id,
    )
    session.add(cancellation)
    session.flush()
    for reservation, released in allocations:
        session.add(
            CancellationAllocation(
                cancellation_id=cancellation.id,
                reservation_id=reservation.id,
                quantity=released,
            )
        )
    session.flush()

    updated = order_summary(session, order)
    order.status = updated["status"]
    session.flush()

    message = f"Cancelled {quantity} units on {order_no} and released {to_release} reserved units."
    if quantity > to_release:
        message += f" {quantity - to_release} unreserved units were also cancelled."

    return _envelope(
        operation="cancel",
        request_id=session.info["request_id"],
        order_no=order_no,
        requested=quantity,
        applied=quantity,
        message=message,
        balances=stock_snapshot(session),
        order=updated,
        details={"released_reservation_quantity": to_release},
    )


HANDLERS = {"reserve": _reserve, "dispatch": _dispatch, "cancel": _cancel}


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------


def _role_rejection(
    actor: User,
    *,
    operation: str,
    request_id: str,
    order_no: str,
    quantity: int,
    factory: sessionmaker[Session],
) -> dict:
    required = ROLE_FOR_OPERATION[operation]
    message = f"Role '{actor.role}' may not {operation}. This action requires the '{required}' role."
    with factory() as session, session.begin():
        balances = stock_snapshot(session)
        _audit(
            session,
            actor=actor,
            request_id=request_id,
            action=operation,
            order_no=order_no,
            quantity=quantity,
            outcome="rejected",
            message=message,
            balances=balances,
            detail={"required_role": required, "actual_role": actor.role},
        )
    return _envelope(
        operation=operation,
        request_id=request_id,
        order_no=order_no,
        requested=quantity,
        applied=0,
        message=message,
        balances=balances,
        order=None,
        outcome="rejected",
        http_status=403,
        code="forbidden_role",
        details={"required_role": required, "actual_role": actor.role},
    )


def execute_action(
    *,
    operation: str,
    actor_id: int,
    request_id: str,
    order_no: str,
    quantity: int,
    allow_partial: bool = False,
    lock_hold_ms: int = 0,
) -> dict:
    """Run one action atomically and return a result envelope.

    This function never raises for a business rejection; the envelope tells the
    caller what happened and why. It returns the original result for a duplicate
    request and a 409 envelope for a reused ID with different details.
    """
    order_no = (order_no or "").strip()
    request_id = (request_id or "").strip()
    if operation == "reserve":
        allow_partial = bool(allow_partial)
    else:
        allow_partial = False
    _validate(operation, request_id, order_no, quantity, allow_partial)

    factory = _session_factory()
    last_error: OperationalError | None = None

    for attempt in range(3):
        try:
            return _execute_once(
                factory=factory,
                operation=operation,
                actor_id=actor_id,
                request_id=request_id,
                order_no=order_no,
                quantity=quantity,
                allow_partial=allow_partial,
                lock_hold_ms=lock_hold_ms,
            )
        except OperationalError as exc:
            sqlstate = getattr(exc.orig, "sqlstate", None)
            if sqlstate not in ("40001", "40P01") or attempt == 2:
                raise
            last_error = exc
            time.sleep(0.05 * (attempt + 1))
    raise last_error  # pragma: no cover


def _execute_once(
    *,
    factory: sessionmaker[Session],
    operation: str,
    actor_id: int,
    request_id: str,
    order_no: str,
    quantity: int,
    allow_partial: bool,
    lock_hold_ms: int,
) -> dict:
    with factory() as lookup_session:
        lookup_actor = lookup_session.get(User, actor_id)
        if lookup_actor is None or not lookup_actor.is_active:
            raise ActionError(401, "not_authenticated", "Sign in again to perform this action.")
        if lookup_actor.role != ROLE_FOR_OPERATION[operation]:
            return _role_rejection(
                lookup_actor,
                operation=operation,
                request_id=request_id,
                order_no=order_no,
                quantity=quantity,
                factory=factory,
            )

    with factory() as session, session.begin():
        actor = session.get(User, actor_id)
        request_hash = _request_hash(actor, operation, order_no, quantity, allow_partial)
        existing = _claim(
            session,
            request_id=request_id,
            actor=actor,
            operation=operation,
            order_no=order_no,
            quantity=quantity,
            allow_partial=allow_partial,
            request_hash=request_hash,
        )
        if existing is not None:
            original = existing.result
            current_balances = stock_snapshot(session)
            return {
                "request_id": request_id,
                "operation": existing.operation,
                "order_no": existing.order_no,
                "outcome": "replayed",
                "http_status": 200,
                "code": None,
                "message": (
                    f"Duplicate request {request_id}. No new change was made. "
                    "The original result is shown with the current stock balances."
                ),
                "requested_quantity": existing.quantity,
                "applied_quantity": original.get("applied_quantity", 0),
                "unfulfilled_quantity": original.get("unfulfilled_quantity", 0),
                "allow_partial": existing.allow_partial,
                "original_result": original,
                "current_balances": current_balances,
                "current_order": _safe_order_summary(session, existing.order_no),
                "replayed": True,
            }

        session.info["request_id"] = request_id
        try:
            with session.begin_nested():
                if operation == "reserve":
                    result = _reserve(
                        session,
                        actor=actor,
                        order_no=order_no,
                        quantity=quantity,
                        allow_partial=allow_partial,
                        lock_hold_ms=lock_hold_ms,
                    )
                elif operation == "dispatch":
                    result = _dispatch(
                        session, actor=actor, order_no=order_no, quantity=quantity
                    )
                else:
                    result = _cancel(
                        session, actor=actor, order_no=order_no, quantity=quantity
                    )
        except ActionError as exc:
            # Restore any object state changed before the rejection, so the
            # reads below cannot flush a partial change.
            session.expire_all()
            balances = stock_snapshot(session)
            order_state = _safe_order_summary(session, order_no)
            result = _envelope(
                operation=operation,
                request_id=request_id,
                order_no=order_no,
                requested=quantity,
                applied=0,
                message=exc.message,
                balances=balances,
                order=order_state,
                outcome="rejected",
                http_status=exc.status_code,
                code=exc.code,
                details=exc.details,
                allow_partial=allow_partial,
            )
            _audit(
                session,
                actor=actor,
                request_id=request_id,
                action=operation,
                order_no=order_no,
                quantity=quantity,
                outcome="rejected",
                message=exc.message,
                balances=balances,
                detail={"code": exc.code, **exc.details},
            )
            _store_result(
                session,
                request_id=request_id,
                outcome="rejected",
                status_code=exc.status_code,
                result=result,
            )
            return result

        _audit(
            session,
            actor=actor,
            request_id=request_id,
            action=operation,
            order_no=order_no,
            quantity=result["applied_quantity"],
            outcome="accepted",
            message=result["message"],
            balances=result["balances"],
            detail={
                "requested_quantity": quantity,
                "applied_quantity": result["applied_quantity"],
                "allow_partial": allow_partial,
                "actor": actor.username,
            },
        )
        _store_result(
            session,
            request_id=request_id,
            outcome="accepted",
            status_code=result["http_status"],
            result=result,
        )
        return result


def _store_result(
    session: Session, *, request_id: str, outcome: str, status_code: int, result: dict
) -> None:
    record = session.execute(
        select(IdempotencyRequest)
        .where(IdempotencyRequest.request_id == request_id)
        .with_for_update()
    ).scalar_one()
    record.outcome = outcome
    record.status_code = status_code
    record.result = _serializable(result)
    session.flush()
