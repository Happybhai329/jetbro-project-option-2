# Six-event scenario trace

Run:

```bash
flask --app wsgi run-scenario
```

The runner resets to the seed, then sends the events through the same service the
web UI uses. Each row is stored after reading the committed database state. The
scenario is also visible at `/scenario`. Values below were produced by the actual
run on PostgreSQL.

## Warehouse balances after every event

| Event | Request | On-hand | Held | Reserved | Available |
|---|---|---:|---:|---:|---:|
| Initial | — | 100 | 10 | 30 | 60 |
| Reserve 50 for O-101 | R-01 | 100 | 10 | 80 | 10 |
| Partial reserve for O-102 (25 requested) | R-02 | 100 | 10 | 90 | 0 |
| Dispatch 20 for O-101 | D-01 | 80 | 10 | 70 | 0 |
| Identical D-01 retry | D-01 | 80 | 10 | 70 | 0 |
| Cancel remaining O-101 | C-01 | 80 | 10 | 40 | 30 |
| Retry O-102 outstanding | R-03 | 80 | 10 | 55 | 15 |

The four stock columns reconcile: `available = on_hand - held - reserved` in every
row. Reserved is warehouse-wide and includes O-100's 30 units throughout.

## What each event did

| Event | Requested | Applied | Result |
|---|---:|---:|---|
| R-01 | 50 | 50 | O-101 reserved 50; available 10 |
| R-02 | 25 | 10 | Partial allowed. O-102 reserved 10; 15 left open; available 0 |
| D-01 | 20 | 20 | On-hand 80; reserved 70; matching O-101 reservation consumed |
| Duplicate D-01 | 20 | 20 (original) | Replay, HTTP 200. No second dispatch, no balance change |
| C-01 | 30 | 30 | Cancels all undispatched O-101 units and releases 30 from its reservation |
| R-03 | 15 | 15 | O-102's outstanding open quantity; reserved 55, available 15 |

C-01's quantity is calculated at run time as
`ordered 50 - dispatched 20 - cancelled 0 = 30`. R-03's quantity is calculated as
`ordered 25 - active reserved 10 - dispatched 0 - cancelled 0 = 15`.

## Order positions

| Order | Ordered | Reserved | Dispatched | Cancelled | Open unreserved | Status |
|---|---:|---:|---:|---:|---:|---|
| O-100 | 30 | 30 | 0 | 0 | 0 | reserved |
| O-101 | 50 | 0 | 20 | 30 | 0 | closed |
| O-102 | 25 | 25 | 0 | 0 | 0 | reserved |

For every order, `ordered = reserved + dispatched + cancelled + open unreserved`.

### O-101 during the run

| Step | Ordered | Reserved | Dispatched | Cancelled | Open |
|---|---:|---:|---:|---:|---:|
| After R-01 | 50 | 50 | 0 | 0 | 0 |
| After D-01 | 50 | 30 | 20 | 0 | 0 |
| After C-01 | 50 | 0 | 20 | 30 | 0 |

### O-102 during the run

| Step | Ordered | Reserved | Dispatched | Cancelled | Open |
|---|---:|---:|---:|---:|---:|
| After R-02 | 25 | 10 | 0 | 0 | 15 |
| After R-03 | 25 | 25 | 0 | 0 | 0 |

O-100 never changes: 30 ordered, 30 reserved from the seed, nothing dispatched or
cancelled. Its reservation is a real reservation row (`SEED-O100`), which is why
the stored reserved balance reconciles with reservation records before any event.

## The duplicate explained

The second D-01 is an identical request: same request ID, actor, operation, order,
quantity and partial flag. The service finds the unique idempotency row, compares
the canonical hash and returns the saved original result with HTTP 200
`outcome = replayed`. It does not run the dispatch handler, so on-hand stays 80 and
the dispatch table still has one row for D-01.

The original result shows the balances at dispatch time (`80 / 10 / 70 / 0`).
The current balances at the moment of the replay are also returned separately
(`current_balances`). After R-03 the same request would show `80 / 10 / 55 / 15`
while the original result stays `80 / 10 / 70 / 0`. Open
`/requests/D-01` to compare both, or call `GET /api/requests/D-01`.

## Verification

* `tests/test_scenario.py::test_six_event_scenario_matches_expected_table` asserts
  every row above.
* `tests/test_scenario.py::test_duplicate_d01_returns_original_result_without_new_dispatch`
  asserts one dispatch row, a replay and the two balance sets.
* `tests/test_scenario.py::test_reservation_totals_reconcile_with_inventory` checks
  the stored reserved value against reservation records.
