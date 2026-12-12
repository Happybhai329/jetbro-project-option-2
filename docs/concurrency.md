# Concurrency protection

## The case

Reset to a separate case:

* Available stock: 15 (on-hand 15, quality-held 0, reserved 0).
* Order O-201 requests 10.
* Order O-202 requests 10.
* Both requests arrive at the same moment.
* Partial reservation is disabled.

Run it with:

```bash
flask --app wsgi concurrency-demo
```

or open `/concurrency` and press **Run concurrent reservations**. Both reset the
demo data to this case; re-run the six-event scenario afterwards to restore that
trace.

## Mechanism

Every action locks the single `(M-01, W-01)` inventory row with
`SELECT ... FOR UPDATE` before reading `available`. The lock is held until the
transaction commits. The second transaction blocks in the database, then re-reads
the committed row. It does not use a value cached before the wait.

```sql
BEGIN;
SELECT id, on_hand, quality_held, reserved, available
FROM inventory_balances
WHERE product_id = 1 AND warehouse_id = 1
FOR UPDATE;                                   -- second transaction waits here
-- validate against the fresh available value
UPDATE inventory_balances
SET reserved = reserved + 10, version = version + 1
WHERE id = 1;
INSERT INTO reservations (...);
INSERT INTO idempotency_requests (...);
INSERT INTO audit_events (...);
COMMIT;                                       -- lock released, second request proceeds
```

The identification of "the one stock row" is guaranteed by the unique constraint
`uq_inventory_product_warehouse`. `available` is a stored generated column, so the
value that the second transaction re-reads is computed from the committed
`on_hand`, `quality_held` and `reserved` values.

## Valid outcomes

| Outcome | Winner | Loser |
|---|---|---|
| O-201 wins | O-201 reserved 10, HTTP 201 | O-202 rejected 409 `insufficient_available_stock`, "Only 5 units are available at W-01" |
| O-202 wins | O-202 reserved 10, HTTP 201 | O-201 rejected 409 `insufficient_available_stock`, "Only 5 units are available at W-01" |

In both cases:

* Final on-hand 15, held 0, reserved 10, available 5.
* Exactly one reservation row exists.
* The loser's order keeps 10 open and 0 reserved.
* Reservation records reconcile with the stored reserved balance.

Either order may win. The test does not accept only one winner.

## How the test avoids a fake

`tests/test_concurrency.py`:

1. Resets the data to the 15-unit case.
2. Starts two Python threads, each with its own app context and its own
   SQLAlchemy `Session`, which checks out its own database connection.
3. Both threads wait on a `threading.Barrier`, so they enter the action together.
4. The reserve action holds the row lock for 400 ms after acquiring it
   (`lock_hold_ms`, a test-only hook). This guarantees the second transaction is
   actually waiting on the lock rather than merely starting late.
5. Each thread holds its own pooled connection for the whole action, so the two
   threads cannot share one link. The test asserts two different PostgreSQL
   backend PIDs, that the loser's call took at least 300 ms, and the final
   balances.
6. The reservation is performed by the real service and the real database
   transaction, not by two sequential calls.

The 400 ms hook exists only as a parameter of the service call. Web requests never
pass it, and the default is 0.

## Deterministic lock order and deadlocks

All actions lock:

1. the inventory row,
2. the order row,
3. reservation rows for that order in ascending primary-key order.

Consistent order keeps contention predictable. It does not make deadlocks
impossible. The action wrapper retries a transaction up to three times when
PostgreSQL reports `40P01` (deadlock detected) or `40001` (serialization failure).
The default isolation level is `READ COMMITTED`; correctness comes from the
explicit row lock and the re-read, not from a stronger isolation level.

## Other quantity paths

* **Dispatch and cancel** also lock the inventory row first and then lock
  reservation rows, so a dispatch cannot race a cancellation for the same
  reservation.
* **Duplicates** are serialized by the unique request ID. Concurrent identical
  requests are covered by
  `tests/test_idempotency.py::test_concurrent_identical_submission_changes_stock_once`:
  one request executes, the other replays, and stock changes once.
* **Balance invariants** are also enforced by database checks, so a bug that
  computes a negative available value fails the transaction instead of committing
  bad data.
