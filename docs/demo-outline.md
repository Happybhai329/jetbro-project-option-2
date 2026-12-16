# 20-minute demonstration outline

Preparation before the call:

```bash
docker compose up -d
export FLASK_APP=wsgi
flask db upgrade
flask seed-demo
flask run --host 127.0.0.1 --port 5000
```

Log in as `sales.demo` in one browser and `warehouse.demo` in a private window.
Keep a terminal ready for `flask concurrency-demo` and `pytest`.

| Minutes | Show | Say |
|---|---|---|
| 0–2 | `/login`, then `/sales` | Fixed scope: M-01, W-01, whole boxes, Sales and Warehouse. Available is on-hand minus held minus reserved. Point at the reconciliation badge. |
| 2–5 | Orders table, `/warehouse` | O-100's 30 reserved units are a real reservation record. Order positions come from reservations, dispatches and cancellations, not stored counters. The Warehouse user has no cancel form, and a sales session gets 403 on `/warehouse`. |
| 5–9 | `/demo`, press **Start demo** then **Run next event** six times (or `/scenario` for one run) | Walk each row: R-01, partial R-02, D-01, duplicate D-01, C-01, R-03. Read the stock columns aloud and compare with the expected table. Then walk the order-position table: O-101 closes at 20 dispatched and 30 cancelled; O-102 ends fully reserved. |
| 9–11 | The duplicate row, `/requests/D-01` | The second D-01 is a replay. Show the original result balances (80/10/70/0) beside current balances, and state that the dispatch table still has one D-01 row. |
| 11–15 | `/concurrency`, press **Run concurrent reservations** | 15 available, two orders for 10, partial off. One accepted, one rejected with "Only 5 units are available". Show the reservation table and final available 5. Mention the barrier, separate connections and `SELECT ... FOR UPDATE`. |
| 15–17 | Reset and re-run the scenario (or `flask seed-demo`), then a rejected action | As Warehouse, dispatch 31 units on O-101 when 30 are reserved (or choose another excessive amount). Show the error, the unchanged balances, and the rejected row in Recent activity with the reason. |
| 17–18 | `pytest` or `pytest tests/test_concurrency.py` | Show the real test run, not a screenshot. |
| 18–19 | Database check | `docker compose exec db psql -U jetbro -d stock_dev -c "select request_id, actor_username, action, order_no, quantity, outcome, created_at from audit_events order by id;"` |
| 19–20 | Limitations and close | CSRF, single product scope, Render deployment with hosted accounts, deadlock retry. Offer the ~1,000-word explanation. |

## Questions to be ready for

* **Why not `UPDATE ... SET reserved = reserved + 10 WHERE available >= 10`?**
  That can work, but the exercise asks for transactions and `SELECT FOR UPDATE`;
  the explicit lock plus a re-read makes the validation and audit in one
  transaction visible and testable. Both approaches must re-check after contention.
* **What stops a duplicate dispatch?** Unique `request_id`, canonical hash, stored
  result, and the dispatch handler never runs for a replay.
* **Can two cancellations race?** Both lock the inventory row first, then the
  reservation rows in ID order, so they serialise.
* **What happens if the process dies mid-action?** The transaction is not committed;
  stock, reservation, dispatch, idempotency record and audit either all exist or
  none do. `test_persistence` proves committed data survives a new app instance.
* **Live quantity change request:** use the Reserve form with a new request ID and
  choose a quantity that crosses a limit. The backend rejection and unchanged
  balances are the point; edit a quantity and show the new balance immediately.

## If the demo database is in the wrong state

* Concurrency shows the 15-unit case: run `flask run-scenario` to restore the
  demo data and trace.
* Scenario page empty: press **Run six-event scenario**.
* Login fails: `flask seed-demo` then use the README credentials.
