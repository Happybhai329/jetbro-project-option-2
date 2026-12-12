# Business logic

This page explains what the backend does, in simple words first, then with the
technical detail. The code is in `app/services/actions.py` (transactions and rules)
and `app/services/inventory.py` (read models).

## The one stock rule

```
available = on_hand - quality_held - reserved
```

* **on_hand** — boxes physically in W-01.
* **quality_held** — boxes that are present but blocked by quality. They cannot be
  promised or dispatched.
* **reserved** — boxes promised to orders but not yet dispatched.
* **available** — boxes free to promise to another order.

The database stores `available` as a generated column, so it is always the result
of the other three numbers. It is never typed in by hand and never hardcoded.

One service function reads the four numbers:

```python
from app.services.inventory import stock_snapshot

with Session(bind=db.engine) as session:
    stock_snapshot(session)
# {"product": "M-01", "warehouse": "W-01", "on_hand": 100,
#  "quality_held": 10, "reserved": 30, "available": 60, "version": 1}
```

Database checks stop bad data before it is stored:

| Check | Meaning |
|---|---|
| `ck_inventory_on_hand_non_negative` | on-hand cannot go below zero |
| `ck_inventory_held_non_negative` | quality-held cannot go below zero |
| `ck_inventory_reserved_non_negative` | reserved cannot go below zero |
| `ck_inventory_available_non_negative` | `on_hand >= quality_held + reserved`, so held and reserved cannot overlap and cannot exceed on-hand |

## Common shape of every action

All three actions go through `execute_action`. It does the same steps in the same
order:

1. Check the request shape (request ID, order number, whole positive quantity).
2. Load the actor and check the role on the server.
3. Claim the request ID. A duplicate returns the stored answer instead of running
   again.
4. Open one transaction. Lock the stock row, then the order row, then the
   reservation rows.
5. Run the rule for the operation inside a savepoint.
6. Store the original answer on the request record and write an audit event.
7. Commit. If the rule rejected the action, the savepoint is rolled back first, so
   no stock change remains, but the rejection is still audited and still stored.

`execute_action` never raises for a business rejection. It returns an envelope with
`outcome` (`accepted`, `replayed` or `rejected`), `http_status`, `code`, `message`,
`balances`, `order` and `details`. Only a bad request shape raises `ValidationError`
(HTTP 400), and only a request-ID clash raises `request_id_conflict` (HTTP 409).

---

## Reserve stock

**Input.** Actor (Sales user), order number, quantity, request ID, whether partial
reservation is allowed.

**Simple words.** Sales asks to promise boxes to an order. The service promises the
smallest of three numbers: what was asked, what the order still needs, and what is
free in stock. If partial is not allowed and one number is too small, the whole
request is refused.

**Validation, in order.**

1. Request shape: quantity is a whole number above zero; request ID and order
   number are present (400 otherwise).
2. Role is `sales`, checked in the service, not only in the browser (403).
3. Request ID claim; a different payload with the same ID is a 409.
4. `SELECT ... FOR UPDATE` locks the M-01/W-01 stock row, then the order row.
5. Order exists and belongs to M-01 at W-01 (404). Order has an unreserved
   quantity left (409 `order_fully_covered`).
6. Requested quantity above the open order quantity and partial disabled (409
   `exceeds_order_balance`).
7. Available stock is zero (409 `no_available_stock`). Requested quantity above
   available and partial disabled (409 `insufficient_available_stock`).
8. Applied quantity = `min(requested, open, available)`.

**Records affected.** The stock row gains `applied` in `reserved` and its `version`
goes up by one. One `reservations` row is inserted with the original `quantity` and
zero dispatched and released. The order `status` label is refreshed. One
`idempotency_requests` row is written, then filled with the result. One
`audit_events` row is written.

**Transaction boundary.** Steps 3–6 of the common shape run in one transaction,
opened explicitly with `session.begin()`. The handler runs in a savepoint
(`begin_nested()`); a rejection rolls back only the handler. The request record and
the audit row are written after that rollback and commit with the rest.

**Success response.** HTTP 201 with `outcome: accepted`, `applied_quantity`, `balances`
after the change, the order position and `details.remaining_open_after`.

**Failure response.** HTTP 409 (or 400/403/404) with `outcome: rejected`, a stable
`code`, a plain message and the balances at that moment. No stock changes.

**Audit history.** `audit_events` gets `action = reserve`, the requested and applied
quantity, the actor, the request ID and the balances snapshot. A rejected reserve
gets `outcome = rejected` with the reason code.

---

## Dispatch stock

**Input.** Actor (Warehouse user), order number, quantity, request ID.

**Simple words.** The warehouse ships boxes for an order. It may ship only boxes
that are actively reserved for that order. Shipped boxes leave the building, so
on-hand and reserved go down by the same number.

**Validation, in order.**

1. Role is `warehouse` (403). The Sales role cannot dispatch.
2. Stock row, then order row are locked.
3. Order exists for M-01 at W-01 (404).
4. Quantity is not more than ordered − dispatched − cancelled (409
   `exceeds_remaining_order_quantity`).
5. Quantity is not more than the active reserved quantity (409
   `exceeds_active_reservation`).
6. Defensive check: quantity is not more than on-hand (409 `insufficient_on_hand`).
7. Reservation rows with a remaining quantity are locked in ascending ID order and
   consumed until the quantity is covered. A mismatch is refused with
   `reservation_records_inconsistent`.

**Records affected.** `on_hand -= quantity` and `reserved -= quantity` on the stock
row, `version += 1`. One `dispatches` row is inserted. One `dispatch_allocations`
row per consumed reservation, with the amount taken from each. The reservation rows
gain `dispatched_quantity`, and their `status` becomes `dispatched` when nothing is
left. The order `status` is refreshed. Idempotency record and audit row are written.

**Transaction boundary.** One transaction. The stock row lock covers the read of
`available` and the write of `on_hand` and `reserved`, so two dispatches cannot both
pass the check. The savepoint keeps a rejected dispatch from leaving a changed
reservation row behind.

**Success response.** HTTP 201 with `applied_quantity`, the new balances, the order
position and `details.allocations`.

**Failure response.** HTTP 409 with `exceeds_active_reservation`,
`exceeds_remaining_order_quantity`, `insufficient_on_hand` or
`reservation_records_inconsistent`. Stock is unchanged.

**Audit history.** `audit_events` gets `action = dispatch`, the applied quantity, the
actor and the balances after the change. A duplicate dispatch does not write a new
audit row: it replays the stored result instead.

---

## Cancel undispatched quantity

**Input.** Actor (Sales user), order number, quantity, request ID.

**Simple words.** Sales drops part of an order that has not shipped. Reserved boxes
for that order become free again. Boxes that already left the warehouse can never
come back this way.

**Validation, in order.**

1. Role is `sales` (403).
2. Stock row, then order row are locked.
3. Order exists for M-01 at W-01 (404).
4. Undispatched quantity (ordered − dispatched − cancelled) is above zero, otherwise
   409 `nothing_to_cancel`.
5. Quantity is not more than the undispatched quantity. A request that asks for
   already dispatched boxes gets 409 `cancelled_dispatched_quantity`; a request that
   is simply too large gets 409 `exceeds_remaining_undispatched`.
6. Release `min(quantity, active reserved)` from reservation rows in ascending ID
   order; the rest cancels open unreserved order quantity.

**Records affected.** `reserved -= released` on the stock row, `version += 1`. One
`cancellations` row with the full cancelled quantity. One
`cancellation_allocations` row per released reservation. Reservation rows gain
`released_quantity` and become `closed` when nothing is left. The order `status` is
refreshed. Idempotency record and audit row are written. Dispatched stock is never
touched, so `on_hand` does not change.

**Transaction boundary.** One transaction with the stock row locked first, so a
cancellation cannot race a dispatch for the same reservation.

**Success response.** HTTP 201 with `applied_quantity`, `balances`,
`details.released_reservation_quantity` and the order position.

**Failure response.** HTTP 409 with `nothing_to_cancel`,
`cancelled_dispatched_quantity`, `exceeds_remaining_undispatched` or
`reservation_records_inconsistent`. Stock is unchanged.

**Audit history.** `audit_events` gets `action = cancel`, the cancelled quantity, the
released quantity in `detail` and the balances after the change.

---

## Idempotency

Every mutation needs a request ID.

1. The first request with an ID runs normally and its full answer is stored in
   `idempotency_requests.result`.
2. A repeat with the same actor, operation, order, quantity and `allow_partial`
   returns `outcome: replayed` with HTTP 200. The stored answer is under
   `original_result`; the current stock is under `current_balances`. The original
   dispatch result is therefore never mixed with today's balances.
3. A repeat with different details returns HTTP 409 `request_id_conflict`, and the
   original details are shown.
4. Rejected actions are stored too, with `outcome = rejected`, so the same bad
   request gets the same explanation and no new audit row.
5. Simultaneous duplicates are safe: `INSERT ... ON CONFLICT DO NOTHING ... RETURNING
   id` lets exactly one transaction claim the ID. The other waits on
   `SELECT ... FOR UPDATE` until the first commits, then replays it.

## Audit

`audit_events` keeps accepted and rejected attempts, including rejected role
attempts. Each row has the request ID, actor name and role, action, order, quantity,
outcome, message, balances snapshot and a JSONB `detail` field. Rows are inserted,
never updated. A request-ID conflict is the one case that is not audited, because the
request is refused before any action runs.
