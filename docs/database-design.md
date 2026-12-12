# Database design

This page explains the database twice: first in simple words, then with the
technical detail (columns, constraints, indexes, history rules).

## ERD

```mermaid
erDiagram
    USERS ||--o{ RESERVATIONS : "creates"
    USERS ||--o{ DISPATCHES : "releases"
    USERS ||--o{ CANCELLATIONS : "cancels"
    USERS ||--o{ IDEMPOTENCY_REQUESTS : "sends"
    USERS ||--o{ AUDIT_EVENTS : "acts"

    PRODUCTS ||--o{ INVENTORY_BALANCES : "stocked as"
    WAREHOUSES ||--o{ INVENTORY_BALANCES : "holds"
    PRODUCTS ||--o{ SALES_ORDERS : "ordered"
    WAREHOUSES ||--o{ SALES_ORDERS : "fulfils"

    SALES_ORDERS ||--o{ RESERVATIONS : "reserves"
    SALES_ORDERS ||--o{ DISPATCHES : "dispatches"
    SALES_ORDERS ||--o{ CANCELLATIONS : "cancels"

    RESERVATIONS ||--o{ DISPATCH_ALLOCATIONS : "consumed by"
    DISPATCHES ||--o{ DISPATCH_ALLOCATIONS : "allocated to"
    RESERVATIONS ||--o{ CANCELLATION_ALLOCATIONS : "released by"
    CANCELLATIONS ||--o{ CANCELLATION_ALLOCATIONS : "releases"

    SCENARIO_RUNS ||--o{ SCENARIO_EVENTS : "traces"
```

## Tables

| Table | Purpose | Key rules |
|---|---|---|
| `users` | Seeded demo identities | `username` unique; `role` check (`sales`, `warehouse`); password hash only |
| `products` | M-01 master data | `sku` unique |
| `warehouses` | W-01 master data | `code` unique |
| `inventory_balances` | One stock position per product and warehouse | `(product_id, warehouse_id)` unique; `on_hand >= quality_held + reserved`; `available` is a stored generated column `on_hand - quality_held - reserved`; non-negative checks; `version` increments on each change |
| `sales_orders` | Ordered quantity and displayed status | `order_no` unique; `ordered_qty > 0`; status check |
| `reservations` | One row per reserve action | `quantity > 0`; `dispatched_quantity + released_quantity <= quantity`; status check; request ID indexed |
| `dispatches` | One row per accepted dispatch | `quantity > 0`; request ID indexed |
| `dispatch_allocations` | Which reservation rows a dispatch consumed | foreign keys to dispatch and reservation; `quantity > 0` |
| `cancellations` | One row per accepted cancellation | `quantity > 0`; request ID indexed |
| `cancellation_allocations` | Which reservation rows a cancellation released | foreign keys; `quantity > 0` |
| `idempotency_requests` | One row per request ID | `request_id` unique; stores actor, operation, order, quantity, partial flag, SHA-256 canonical hash, outcome, HTTP status and the full original result (JSONB) |
| `audit_events` | Accepted and rejected attempts | actor ID, username and role, request ID, action, order, quantity, outcome, explanation, balances snapshot (JSONB), detail (JSONB), timestamp; indexed by request ID and time |
| `scenario_runs`, `scenario_events` | Persisted scenario trace | unique `(run_id, sequence)`; each event stores balances and order positions after the action |

## Every table in simple words

* **users** — the people who sign in. Each person has one role: `sales` or
  `warehouse`. The password is stored only as a hash, never as text.
* **products** — the goods we store. This exercise has one product: M-01, a
  corrugated box.
* **warehouses** — the buildings that hold stock. This exercise has one
  warehouse: W-01.
* **inventory_balances** — one line per product and warehouse that says how many
  boxes exist (`on_hand`), how many are blocked for quality (`quality_held`), how
  many are promised to orders (`reserved`) and how many are free to promise
  (`available`). `available` is computed by the database itself, so it can never
  disagree with the other three numbers.
* **sales_orders** — the customer orders. An order knows its quantity and the
  product and warehouse it belongs to. Its `status` is a label for the screen;
  the real numbers are always computed from the records below.
* **reservations** — one row for every accepted reserve action. The row keeps the
  quantity that was promised, and counts how much of it was later dispatched or
  released, so the original promise is never overwritten.
* **dispatches** — one row for every accepted dispatch. It says how many boxes
  left the warehouse and for which order.
* **dispatch_allocations** — for each dispatch, which reservation rows it
  consumed and how many boxes from each. This keeps the link between promise and
  physical movement.
* **cancellations** — one row for every accepted cancellation of an undispatched
  quantity.
* **cancellation_allocations** — for each cancellation, which reservation rows it
  released and how many boxes from each.
* **idempotency_requests** — one row for every request ID we have seen. It stores
  who sent it, what it asked for, a hash of the details, the outcome (accepted or
  rejected) and the original answer. A repeat with the same details gets this
  stored answer back; a repeat with different details is refused.
* **audit_events** — a log of every attempt, accepted or rejected, with the
  reason, the actor, the request ID and the stock numbers at that moment.
* **scenario_runs** and **scenario_events** — the saved output of the six-event
  scenario, one row per event, with the balances and order positions after it.

### Columns worth knowing

| Table | Columns | Rule |
|---|---|---|
| `users` | `username`, `display_name`, `role`, `password_hash`, `is_active` | `username` is unique; `role` is limited to `sales` or `warehouse` |
| `products` | `sku`, `name`, `dimensions_mm`, `unit` | `sku` is unique; M-01 is 300 x 200 x 150 mm |
| `warehouses` | `code`, `name` | `code` is unique; W-01 is the only warehouse |
| `inventory_balances` | `on_hand`, `quality_held`, `reserved`, `available`, `version` | one row per product and warehouse; `available` is a generated column; `version` increases on each change |
| `sales_orders` | `order_no`, `customer`, `ordered_qty`, `status` | `order_no` is unique; `ordered_qty > 0` |
| `reservations` | `quantity`, `dispatched_quantity`, `released_quantity`, `status` | `dispatched_quantity + released_quantity <= quantity`; `status` is `active`, `dispatched` or `closed` |
| `dispatches` | `quantity`, `request_id`, `actor_id` | `quantity > 0`; request ID is indexed |
| `cancellations` | `quantity`, `request_id`, `actor_id` | `quantity > 0`; request ID is indexed |
| `dispatch_allocations`, `cancellation_allocations` | `quantity` | `quantity > 0`; one row per consumed or released reservation |
| `idempotency_requests` | `request_id`, `request_hash`, `outcome`, `status_code`, `result` | `request_id` is unique; `result` keeps the original response as JSONB |
| `audit_events` | `request_id`, `actor_username`, `action`, `outcome`, `message`, `balances` | `outcome` is `accepted` or `rejected`; indexed by request ID and time |

## Why there is no sales_order_lines table

An order in this exercise has one product, one warehouse and one quantity. The
quantity that is reserved, dispatched and cancelled is computed from
`reservations`, `dispatches` and `cancellations`. A separate line table would add
a row for every order and carry no extra information, so it is left out on
purpose. If an order later needed several products, a line table would become
necessary; that is explicitly outside this scope.

## Quantity identity

```
available        = on_hand - quality_held - reserved          (database generated column)
reserved         = SUM(reservation.quantity
                       - reservation.dispatched_quantity
                       - reservation.released_quantity)       (all reservation rows)
order reserved   = the same sum restricted to one order
order dispatched = SUM(dispatches.quantity) for the order
order cancelled  = SUM(cancellations.quantity) for the order
order open       = ordered - reserved - dispatched - cancelled
```

`GET /api/reconciliation` and the dashboards compare the stored `reserved` value
with the reservation records and check the on-hand identity. The seeded demo
reservation for O-100 is a real reservation row, so the identity holds from the
first page load.

## Indexes and history

Foreign keys used by lookups are indexed, as are request IDs, order numbers and
`audit_events.created_at`. History is append-only: dispatches, cancellations,
allocations and audit events are inserted, never overwritten. A reservation's
original `quantity` is immutable; consumption is tracked in
`dispatched_quantity`, `released_quantity` and `status`.
