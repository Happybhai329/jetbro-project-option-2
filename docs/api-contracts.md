# API contracts

What the caller sends and receives. The rules behind each action are in
[business-logic.md](business-logic.md); the layers are in
[backend-architecture.md](backend-architecture.md).

All API calls need the session cookie created by `POST /login`. The API does not
accept a role in the request body: the role comes from the signed-in user, and the
server rejects a mismatched operation.

## Endpoints

| Method | Path | Role | Purpose |
|---|---|---|---|
| POST | `/login` | — | Form login (`username`, `password`, optional `next`) |
| POST | `/logout` | any signed-in | Clear the session |
| GET | `/` | any signed-in | Role dashboard |
| POST | `/actions/reserve` | sales | HTML form: `request_id`, `order_no`, `quantity`, optional `allow_partial` |
| POST | `/actions/dispatch` | warehouse | HTML form: `request_id`, `order_no`, `quantity` |
| POST | `/actions/cancel` | sales | HTML form: `request_id`, `order_no`, `quantity` |
| POST | `/actions/retry/<request_id>` | original actor | Re-send a stored request unchanged |
| GET | `/requests/<request_id>` | any signed-in | Original result and current balances |
| GET | `/scenario` | any signed-in | Six-event trace screen (development only) |
| POST | `/scenario/run` | any signed-in | Reset and run the six events (development only) |
| GET/POST | `/concurrency`, `/concurrency/run` | any signed-in | Independent concurrency case (development only) |
| POST | `/api/reservations` | sales | JSON reserve |
| POST | `/api/dispatches` | warehouse | JSON dispatch |
| POST | `/api/cancellations` | sales | JSON cancel |
| GET | `/api/stock` | any signed-in | Inventory snapshot |
| GET | `/api/orders` | any signed-in | Order positions |
| GET | `/api/reservations` | any signed-in | Active reservation records |
| GET | `/api/reconciliation` | any signed-in | Balance vs reservation records |
| GET | `/api/activity?limit=25` | any signed-in | Recent accepted and rejected actions |
| GET | `/api/requests/<request_id>` | any signed-in | Stored idempotency record and current balances |
| POST | `/api/demo/scenario/run` | any signed-in | Reset and run the six events (development only) |
| POST | `/api/demo/scenario/reset` | any signed-in | Reset demo data (development only) |
| POST | `/api/demo/concurrency` | any signed-in | Run the concurrency case (development only) |

## JSON action request

```json
{
  "request_id": "R-01",
  "order_no": "O-101",
  "quantity": 50,
  "allow_partial": false
}
```

* `request_id` is required, trimmed, 1–64 characters. `Idempotency-Key` is
  accepted as a header alternative.
* `order_no` is required, 1–32 characters.
* `quantity` is a positive whole number of boxes. Booleans and strings are
  rejected.
* `allow_partial` is required for reserve (boolean). It is ignored for dispatch
  and cancel.

## Accepted result

HTTP `201 Created`.

```json
{
  "request_id": "R-02",
  "operation": "reserve",
  "order_no": "O-102",
  "outcome": "accepted",
  "http_status": 201,
  "code": null,
  "message": "Partially reserved 10 of 25 units for O-102. 15 units remain unfulfilled.",
  "requested_quantity": 25,
  "applied_quantity": 10,
  "unfulfilled_quantity": 15,
  "allow_partial": true,
  "balances": {
    "product": "M-01",
    "warehouse": "W-01",
    "on_hand": 100,
    "quality_held": 10,
    "reserved": 90,
    "available": 0,
    "version": 3
  },
  "order": {
    "order_no": "O-102",
    "customer": "Contoso",
    "ordered": 25,
    "reserved": 10,
    "dispatched": 0,
    "cancelled": 0,
    "open_unreserved": 15,
    "remaining_undispatched": 25,
    "dispatchable": 10,
    "status": "partially_reserved"
  },
  "details": {"remaining_open_after": 15},
  "replayed": false
}
```

## Replayed result

HTTP `200 OK`. The original result is unchanged inside `original_result`; the
current stock is reported separately. No stock changes.

```json
{
  "request_id": "D-01",
  "operation": "dispatch",
  "order_no": "O-101",
  "outcome": "replayed",
  "http_status": 200,
  "message": "Duplicate request D-01. No new change was made. ...",
  "applied_quantity": 20,
  "original_result": {
    "outcome": "accepted",
    "http_status": 201,
    "applied_quantity": 20,
    "balances": {"on_hand": 80, "quality_held": 10, "reserved": 70, "available": 0}
  },
  "current_balances": {
    "on_hand": 80, "quality_held": 10, "reserved": 55, "available": 15
  },
  "current_order": {"order_no": "O-101", "reserved": 0, "dispatched": 20, "cancelled": 30},
  "replayed": true
}
```

## Rejected result

Business rejections return a JSON envelope and the matching HTTP status. The
action is audited with the same explanation and no quantity changes.

```json
{
  "request_id": "D-BAD",
  "operation": "dispatch",
  "order_no": "O-101",
  "outcome": "rejected",
  "http_status": 409,
  "code": "exceeds_active_reservation",
  "message": "Cannot dispatch 31. Only 30 units are actively reserved for O-101.",
  "requested_quantity": 31,
  "applied_quantity": 0,
  "unfulfilled_quantity": 31,
  "balances": {"on_hand": 80, "quality_held": 10, "reserved": 60, "available": 10},
  "order": {"order_no": "O-101", "reserved": 30, "dispatched": 20},
  "details": {"active_reserved": 30, "requested": 31}
}
```

## Error codes

| HTTP | Code | Meaning |
|---|---|---|
| 400 | `invalid_request` | Missing or invalid field, unknown operation, quantity ≤ 0 |
| 401 | `not_authenticated`, `authentication_required` | No valid session |
| 403 | `forbidden_role` | Signed-in role may not run this operation |
| 404 | `order_not_found` | Order number is unknown for M-01 at W-01 |
| 409 | `request_id_conflict` | Request ID reused with different details or actor |
| 409 | `exceeds_order_balance` | Reserve quantity exceeds the order's open quantity and partial is disabled |
| 409 | `order_fully_covered` | Order has no unreserved quantity |
| 409 | `insufficient_available_stock` | Reserve exceeds available stock and partial is disabled |
| 409 | `no_available_stock` | Available stock is zero |
| 409 | `exceeds_active_reservation` | Dispatch exceeds the order's active reservation |
| 409 | `exceeds_remaining_order_quantity` | Dispatch exceeds ordered − dispatched − cancelled |
| 409 | `insufficient_on_hand` | Defensive on-hand check |
| 409 | `nothing_to_cancel` | No undispatched quantity remains |
| 409 | `cancelled_dispatched_quantity` | Cancel request includes dispatched units |
| 409 | `exceeds_remaining_undispatched` | Cancel exceeds the undispatched quantity |
| 409 | `reservation_records_inconsistent` | Reservation rows do not match the active total (defensive) |

## Validation order

**Reserve**

1. Request shape (400).
2. Role: Sales (403).
3. Request ID claim / conflict (409).
4. Lock inventory, then order.
5. Order exists (404) and open quantity > 0 (409).
6. Partial disabled and request > open quantity → reject.
7. Available > 0 and (if partial disabled) request ≤ available.
8. Apply `min(request, open, available)`.

**Dispatch**

1. Role: Warehouse.
2. Order exists.
3. Quantity ≤ ordered − dispatched − cancelled.
4. Quantity ≤ active reserved quantity.
5. Quantity ≤ on-hand (defensive).
6. Allocate across active reservation rows in ascending ID order.

**Cancel**

1. Role: Sales.
2. Order exists.
3. Undispatched quantity > 0.
4. Quantity ≤ undispatched quantity (dispatched units are never cancellable).
5. Release `min(quantity, active reserved)` from reservation rows in ascending ID
   order; the remainder cancels open unreserved order quantity.

## Idempotency rules

* The database unique constraint on `idempotency_requests.request_id` is the
  arbiter. A request ID is global, not per operation.
* The canonical hash covers actor username, operation, order, quantity and
  `allow_partial`.
* Identical retry → HTTP 200 replay of the stored result.
* Different details, including a different actor or partial flag → HTTP 409
  `request_id_conflict`.
* Concurrent duplicates insert with `ON CONFLICT DO NOTHING ... RETURNING id`;
  the loser selects the committed row `FOR UPDATE` and replays it.
* Rejected actions store their result too, so a repeated bad request gets the
  same explanation without a new audit row.
