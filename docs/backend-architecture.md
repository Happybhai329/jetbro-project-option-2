# Backend architecture

This page covers the runtime flow, the layers, the transaction boundary and the
environment setup. The rules of each operation are in
[business-logic.md](business-logic.md); payloads and status codes are in
[api-contracts.md](api-contracts.md).

## Scope

One product (`M-01`, 300 x 200 x 150 mm corrugated box), one warehouse (`W-01`),
whole boxes. Two roles: Sales and Warehouse. Three operations: reserve, dispatch
and cancel an undispatched quantity. Nothing else is implemented: no purchasing,
receipts, transfers, pricing, credit approval, tax, invoices, payments, routing
or returns.

## Runtime view

```mermaid
flowchart LR
    B[Browser\nSales or Warehouse] -->|HTML forms + session cookie| V[Flask views\napp/views.py]
    B -->|JSON + session cookie| A[JSON API\napp/api.py]
    V --> S[Action service\napp/services/actions.py]
    A --> S
    S -->|one transaction| DB[(PostgreSQL\nDocker locally\nSupabase later)]
    V -->|read models| R[Inventory queries\napp/services/inventory.py]
    A --> R
    D[CLI / scenario runner\napp/cli.py, scenario.py] --> S
    D --> DB
```

Request path for a quantity change:

1. Flask checks the session cookie and loads the user. The role is checked again
   in the action service, so hiding a button is not the security boundary.
2. `execute_action` validates the request shape, claims the request ID and locks
   the inventory row, then the order row.
3. Inside a savepoint, the handler validates the quantity rules and applies the
   change. A rejection rolls the savepoint back before the audit event is stored.
4. The handler computes the new stock and order positions from the database,
   stores the original result on the idempotency record and writes an audit event.
5. The transaction commits. Only then does the caller see the result.

## Layers

| Layer | Modules | Responsibility |
|---|---|---|
| Presentation | `app/templates`, `app/static`, `app/views.py` | Login, dashboards, scenario and concurrency screens |
| API | `app/api.py` | JSON endpoints with the same service layer |
| Domain | `app/services/actions.py` | Transactions, locking, idempotency, quantity rules, audit |
| Read models | `app/services/inventory.py` | Stock snapshot, order position, reconciliation |
| Demo tooling | `app/services/scenario.py`, `app/cli.py` | Six-event runner, concurrency case, CLI commands |
| Persistence | `app/models.py`, `migrations/` | Tables, constraints, indexes, Alembic history |
| Configuration | `app/config.py` | Development, testing and production settings |

## Why PostgreSQL

`SELECT ... FOR UPDATE` row locking is the core of the concurrency protection.
SQLite has no row-level lock with this behaviour, so it cannot demonstrate or
test the required case. PostgreSQL also gives us check constraints, a generated
`available` column, `JSONB` results, real transactions and a production path to
Supabase with the same engine.

## Why Flask + SQLAlchemy 2.x + Flask-Migrate

The exercise is a small, explicit write model. Flask keeps the HTML and JSON
interfaces in one process. SQLAlchemy 2.x lets the service choose explicit
transactions and `FOR UPDATE` queries instead of relying on implicit ORM
behaviour. Flask-Migrate/Alembic records the schema for both the local database
and the later Supabase database. Pytest drives the service and the HTTP layer
against PostgreSQL.

## Transaction and lock order

Every action locks in the same order:

1. `inventory_balances` row for `(M-01, W-01)` with `FOR UPDATE`
2. `sales_orders` row for the order with `FOR UPDATE`
3. Active `reservations` rows for the order in ascending `id` order

A consistent order reduces deadlock risk. It does not make deadlocks impossible;
the action wrapper retries up to three times on PostgreSQL `40001`
(serialization failure) and `40P01` (deadlock detected). See
[concurrency.md](concurrency.md).

## Transaction boundary

The commit point is the end of `_execute_once` in `app/services/actions.py`. One
call, one transaction:

```
BEGIN
  INSERT idempotency_requests  ON CONFLICT DO NOTHING RETURNING id   -> claim
  SELECT inventory_balances  FOR UPDATE                              -> lock 1
  SELECT sales_orders        FOR UPDATE                              -> lock 2
  SELECT reservations        FOR UPDATE (ascending id)               -> lock 3
  SAVEPOINT
    validate and apply the change
  RELEASE SAVEPOINT            (or ROLLBACK TO on a business rejection)
  INSERT audit_events
  UPDATE idempotency_requests  (original result, outcome, status code)
COMMIT
```

Nothing is visible to another connection before `COMMIT`. If the transaction fails
for an infrastructure reason, the whole change is gone and the request ID is free
again. If the rule rejects the action, the savepoint is rolled back, the rejection is
audited and stored, and the transaction still commits — with no quantity change.

## Concurrency timeline

Two reservations for the same stock row, 15 units available, 10 each:

```
T1  BEGIN, claim K-201, SELECT inventory FOR UPDATE   lock held
T2  BEGIN, claim K-202, SELECT inventory FOR UPDATE   waits
T1  available = 15, reserve 10, COMMIT                available = 5, lock released
T2  lock granted, re-read: available = 5
T2  10 > 5 and partial disabled -> reject 409, savepoint rollback, COMMIT
```

Both orders ask for 10; only one gets the stock. The blocked transaction does not
use an old value: after the wait it reads the committed row again. See
[concurrency.md](concurrency.md) for the full case and the test.

## Environments

| Concern | Local development | Tests | Hosted (later) |
|---|---|---|---|
| Config name | `development` | `testing` | `hosted` / `production` |
| App | `flask run` on 127.0.0.1:5000 | Pytest test client and direct service calls | Render web service |
| Database | `stock_dev` on Docker port 5434 | `stock_test` on the same container | Supabase PostgreSQL, or Render's `DATABASE_URL` |
| URL variable | `LOCAL_DATABASE_URL` (never `DATABASE_URL`) | `TEST_DATABASE_URL` | `HOSTED_DATABASE_URL` / `DATABASE_URL` |
| Credentials | `.env` (gitignored) | `TEST_DATABASE_URL` | Render environment variables |
| Demo reset endpoints | Enabled | Enabled | Disabled (`DEMO_ENDPOINTS_ENABLED = False`) |
| Seed and reset | Allowed | Allowed | Refused unless `ALLOW_REMOTE_DESTRUCTIVE=1` |
| Migrations | `flask db upgrade` | Applied once per test session | `flask db upgrade` in the start command |

The development and test databases are separate. The test fixture refuses to run
if the database name does not contain `test` or the host is not local.
`app/safety.py` stops every destructive command (seed, reset, scenario,
concurrency) on a non-local database before it connects. The only override is the
environment variable `ALLOW_REMOTE_DESTRUCTIVE=1`, set by an administrator for one
session; see [README.md, "Database configuration"](../README.md#database-configuration).
