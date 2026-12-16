# Jetbro Assessment 02 — Stock reservation and dispatch

Reserve stock. Dispatch it correctly. A small Flask + PostgreSQL application for
one product (M-01, 300 x 200 x 150 mm corrugated box), one warehouse (W-01), whole
boxes, and two roles: Sales and Warehouse.

## Assessment 02 scope

This repository is the submission for Assessment 02, "Reserve stock. Dispatch it
correctly." The scope is fixed:

* One product: M-01, a 300 x 200 x 150 mm corrugated box.
* One warehouse: W-01.
* Whole boxes only. Always the same order balance, never a negative one.
* Two roles: Sales and Warehouse. Sales reserves and cancels. Warehouse dispatches.
* Two dashboards and one shared overview, with the exact reason for every rejection.
* Identical retries must return the original answer, not run the action again.
* Two simultaneous reservations must never oversell the stock.
* Every attempt, accepted or rejected, must be auditable.

## What it does

* Shows on-hand, quality-held, reserved and available stock.
* Reserves stock for O-100, O-101 and O-102, with optional partial reservation.
* Dispatches only actively reserved stock, with hard limits.
* Cancels only undispatched quantities and releases the matching reservation.
* Rejects actions with an explanation and never changes balances on rejection.
* Returns the saved original result for an identical retry and rejects a reused
  request ID with different details.
* Locks the stock row with `SELECT FOR UPDATE` so two simultaneous reservations
  cannot oversell.
* Records every accepted and rejected attempt with actor, request ID, order,
  quantity and time.
* Runs the six-event scenario from actual database state and shows the trace.

Out of scope by design: purchasing, stock receipts, transfers, pricing, credit
approval, tax, invoices, payments, routing and returns.

## Stack and reasons

| Layer | Technology | Reason |
|---|---|---|
| Backend | Python 3.11 + Flask 3.1 | Small synchronous write model; one process for HTML and JSON |
| Database | PostgreSQL 16 (Docker locally, Supabase later) | Real row locks, check constraints, generated columns, JSONB |
| ORM | SQLAlchemy 2.x | Explicit sessions, transactions and `FOR UPDATE` queries |
| Migrations | Flask-Migrate / Alembic | Versioned schema for local and cloud databases |
| Frontend | Jinja, HTML, CSS, a little JavaScript | Separate Sales and Warehouse screens with no build step |
| Auth | Flask session cookie + Werkzeug password hashes | Two seeded demo identities, server-side role checks |
| Forms | Flask-WTF CSRF protection | Every state-changing form and JSON call carries a signed token |
| Tests | Pytest | Service-level and HTTP tests against the test PostgreSQL database |
| Concurrency | PostgreSQL transactions + `SELECT ... FOR UPDATE` | Required behaviour; SQLite cannot demonstrate row locking |

## Project structure

```
.
├── app/
│   ├── __init__.py             Flask factory, CSRF, error handling, headers
│   ├── config.py               Local, test, hosted and Render configs
│   ├── safety.py               Refuses destructive commands on a non-local database
│   ├── extensions.py           SQLAlchemy and Migrate objects
│   ├── models.py               All tables, relationships and constraints
│   ├── auth.py                 Session login, login_required, role_required
│   ├── api.py                  JSON endpoints
│   ├── views.py                HTML dashboards, actions, scenario screens
│   ├── cli.py                  seed, run-scenario, show-trace, concurrency-demo
│   ├── seed.py                 Reset and starting position
│   ├── services/
│   │   ├── actions.py          Atomic reserve, dispatch, cancel + idempotency
│   │   ├── inventory.py        Stock, order positions, reconciliation
│   │   └── scenario.py         Six-event runner and concurrency case
│   ├── templates/              base, login, overview, sales, warehouse, order, demo,
│   │                           scenario, concurrency, request, error
│   └── static/                 style.css, app.js
├── docker/init/                Creates the stock_test database on first start
├── docker-compose.yml          Local PostgreSQL 16 on port 5434
├── migrations/                 Alembic history
├── tests/                      Pytest suite (84 tests)
├── docs/                       Backend architecture, database design, business logic,
│                               API contracts, scenario, concurrency
├── .env.example                Placeholders only
├── render.yaml                 Render blueprint, no secrets
├── requirements.txt
├── pytest.ini
└── wsgi.py                     Flask/Gunicorn entry point
```

## Local setup

Prerequisites: Docker Desktop and Python 3.11 or newer. Docker Desktop must be
running. Port 5434 is used because it is commonly free; if it is taken, change
`POSTGRES_PORT` in `docker-compose.yml` and the two URLs in `.env`.

All commands below are run in the project folder: `D:\job projects\jetbro assignment 2`.

### Windows PowerShell (recommended on this machine)

```powershell
# 1. Python environment
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt

# 2. Environment file (placeholders, never commit it)
Copy-Item .env.example .env
#    Edit .env and replace the CHANGE_ME values. The docker-compose.yml defaults
#    are user jetbro, password jetbro_local_dev, stock_dev and stock_test on
#    127.0.0.1:5434.

# 3. PostgreSQL
docker compose up -d
docker compose ps                      # wait for "healthy"

# 4. Schema and seed
$env:FLASK_APP = "wsgi"
flask db upgrade
flask seed-demo

# 5. Application
flask run --host 127.0.0.1 --port 5000
```

If PowerShell blocks the activation script, run this once in the same window:
`Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`. Then activate again.

### Windows CMD

```bat
py -3.11 -m venv .venv
.venv\Scripts\activate.bat
pip install -r requirements.txt
copy .env.example .env

docker compose up -d
set FLASK_APP=wsgi
flask db upgrade
flask seed-demo
flask run --host 127.0.0.1 --port 5000
```

### Git Bash or macOS / Linux

```bash
python -m venv .venv
source .venv/Scripts/activate          # Git Bash on Windows
# source .venv/bin/activate            # macOS / Linux
pip install -r requirements.txt
cp .env.example .env

docker compose up -d
export FLASK_APP=wsgi
flask db upgrade
flask seed-demo
flask run --host 127.0.0.1 --port 5000
```

Open http://127.0.0.1:5000. The `export` / `$env:` / `set` line only lasts for the
current terminal window. Run the same `flask` commands from that window, or set the
variable again in a new one.

If you prefer not to activate the environment, the same commands work with
`.venv\Scripts\python.exe -m flask ...` in place of `flask ...`.

### Database configuration

The application keeps three targets apart. Each one has its own variable, so a
hosted URL in the environment can never replace the local database by accident.

| Target | Config name | Variable | Value in this project |
|---|---|---|---|
| Local development | `development` | `LOCAL_DATABASE_URL` | `stock_dev` on `127.0.0.1:5434` |
| Automated tests | `testing` | `TEST_DATABASE_URL` | `stock_test` on `127.0.0.1:5434` |
| Hosted (Supabase) | `hosted` | `HOSTED_DATABASE_URL` | not used in this phase |
| Render | `production` | `DATABASE_URL`, `SECRET_KEY` | set in the Render dashboard only |

The development config never reads `DATABASE_URL`. Tests refuse a database whose
name does not contain `test` and whose host is not local. An unknown `APP_ENV`
stops the application with an error instead of falling back to the development
config, and on Render (`RENDER=true`) an empty `APP_ENV` is refused too. The login
page shows the demo identities only while demo endpoints are enabled, so a hosted
deployment never prints the demo passwords.

**Destructive command guard.** `flask seed-demo`, `flask reset-demo`,
`flask run-scenario`, `flask concurrency-demo` and the demo/scenario web buttons
all delete every row before they rebuild the starting position. `app/safety.py`
checks the target first and stops with a clear error if the host is not local.
Only an administrator may override this, for one session, by setting
`ALLOW_REMOTE_DESTRUCTIVE=1` in that shell and running the command again. The
override is never written to a file by the application, and the hosted config
also disables the demo endpoints.

### Demo identities (development only)

| Username | Password | Role |
|---|---|---|
| `sales.demo` | `SalesDemo!2026` | Sales |
| `warehouse.demo` | `WarehouseDemo!2026` | Warehouse |

These passwords are for **local demonstration only**. Do not use them as
production credentials. The seed stores only Werkzeug password hashes; the plain
text is a development fixture that you can replace with `DEMO_SALES_PASSWORD` and
`DEMO_WAREHOUSE_PASSWORD` before seeding. The login page shows them only while
demo endpoints are enabled, which is the development and testing configurations
only.

## Demo commands

These commands are for the **local** database only. They refuse a non-local host.
Never run them against Supabase or Render.

```bash
export FLASK_APP=wsgi

flask seed-demo          # reset all data and load the starting position
flask reset-demo         # same reset, no summary message
flask run-scenario       # reset, run R-01 ... R-03, print the trace
flask show-trace         # print the stored trace
flask concurrency-demo   # reset to the independent 15-unit case and race two requests
```

The web pages are:

| Path | Purpose |
|---|---|
| `/` | Shared overview: stock cards, order summary, recent activity, warnings |
| `/sales` | Sales screen: orders, reserve, partial reserve, cancel, own history |
| `/warehouse` | Warehouse screen: reservations, dispatch, dispatch history, retries |
| `/orders/<order_no>` | One order: position, reservation records, action history |
| `/demo` | Step-by-step demo of the six events, one real action per click |
| `/scenario` | Run and inspect the six-event trace |
| `/concurrency` | Run the real concurrent reservation case |
| `/requests/D-01` | Stored original result next to current balances |

## Six-event expected outcome

| Event | On-hand | Held | Reserved | Available |
|---|---:|---:|---:|---:|
| Initial | 100 | 10 | 30 | 60 |
| R-01 | 100 | 10 | 80 | 10 |
| R-02 | 100 | 10 | 90 | 0 |
| D-01 | 80 | 10 | 70 | 0 |
| Duplicate D-01 | 80 | 10 | 70 | 0 |
| C-01 | 80 | 10 | 40 | 30 |
| R-03 | 80 | 10 | 55 | 15 |

Order-level quantities:

| Order | Ordered | Reserved | Dispatched | Cancelled | Open unreserved |
|---|---:|---:|---:|---:|---:|
| O-100 | 30 | 30 | 0 | 0 | 0 |
| O-101 | 50 | 0 | 20 | 30 | 0 |
| O-102 | 25 | 25 | 0 | 0 | 0 |

The runner computes C-01's 30 from the database (ordered 50 − dispatched 20) and
R-03's 15 from O-102's open quantity. See [docs/scenario.md](docs/scenario.md) for
the step-by-step arithmetic and explanations.

## Tests

Tests use the dedicated `stock_test` PostgreSQL database. The conftest asserts
that the database name contains `test` and refuses to run against `stock_dev`.
`pytest` applies migrations automatically on first use.

```powershell
$env:FLASK_APP = "wsgi"
$env:APP_ENV = "testing"; flask db upgrade   # optional; pytest also does this
Remove-Item Env:APP_ENV                      # go back to the development config
python -m pytest                             # entire suite
python -m pytest tests/test_concurrency.py   # independent concurrency test only
```

In Git Bash or macOS / Linux the same commands are `export FLASK_APP=wsgi` and
`APP_ENV=testing flask db upgrade`.

The suite uses the `testing` configuration, so it reads `TEST_DATABASE_URL`
(`stock_test`). It ignores `APP_ENV` and `DATABASE_URL`.

Verified result on this machine: **84 tests collected, 84 passed, exit code 0**
(`python -m pytest`, 77 s, PostgreSQL 16 in Docker, 12 December 2026). The actual
run is the evidence; no test result below is inferred.

| Requirement | Test |
|---|---|
| Full six-event scenario | `test_scenario.py::test_six_event_scenario_matches_expected_table`, `test_order_level_quantities_after_scenario` |
| Duplicate D-01 retry | `test_scenario.py::test_duplicate_d01_returns_original_result_without_new_dispatch` |
| Actual concurrent reservation | `test_concurrency.py::test_two_simultaneous_reservations_only_one_succeeds` |
| Excessive dispatch rejection | `test_rules.py::test_excessive_dispatch_is_rejected_and_changes_nothing` |
| Reservation beyond order balance | `test_rules.py::test_reservation_beyond_order_balance_is_rejected` |
| Cancellation of dispatched quantity | `test_rules.py::test_cancellation_of_dispatched_quantity_is_rejected` |
| Unauthorized operation | `test_auth.py::test_warehouse_cannot_reserve_through_api`, `test_sales_cannot_dispatch_through_api` |
| Request ID reused with different details | `test_idempotency.py::test_same_request_id_with_different_details_returns_conflict`, `test_auth.py::test_api_request_id_conflict_returns_409` |
| Persistence after restart | `test_persistence.py::test_accepted_data_survives_restart` |
| Rejected action leaves balances unchanged | `test_rules.py::test_excessive_dispatch_is_rejected_and_changes_nothing`, `test_scenario.py::test_rejected_action_leaves_balances_and_records_unchanged` |
| Reservation totals reconcile | `test_scenario.py::test_reservation_totals_reconcile_with_inventory` |
| Role checks enforced server-side | `test_auth.py` (form and API denial, plus role-specific dashboards) |

Frontend coverage in `tests/test_frontend.py`, environment and production checks in
`tests/test_config_safety.py`:

| Requirement | Test |
|---|---|
| Valid CSRF token permits an action | `test_valid_csrf_token_permits_login_and_logout`, `test_sales_reservation_through_the_form` |
| Missing CSRF token is rejected | `test_missing_csrf_token_is_rejected` |
| Invalid CSRF token is rejected | `test_invalid_csrf_token_is_rejected` |
| Every POST form carries a token | `test_csrf_token_is_present_on_every_state_changing_form` |
| Login and logout | `test_valid_csrf_token_permits_login_and_logout` |
| Role restrictions on screens and forms | `test_sales_cannot_open_the_warehouse_screen`, `test_warehouse_cannot_cancel_or_reserve` |
| Sales reservation and partial reservation | `test_sales_reservation_through_the_form`, `test_sales_partial_reservation` |
| Sales cancellation | `test_sales_cancellation_through_the_form` |
| Warehouse dispatch | `test_warehouse_dispatch_through_the_form` |
| Excessive dispatch rejection and reason | `test_excessive_dispatch_shows_the_exact_reason`, `test_warehouse_rejected_dispatch_appears_in_history` |
| Duplicate dispatch retry | `test_duplicate_dispatch_retry_shows_the_original_result` |
| Dashboard quantity accuracy | `test_sales_dashboard_quantities_match_the_database`, `test_shared_dashboard_shows_cards_orders_and_activity` |
| Step-by-step six-event demo | `test_demo_mode_runs_the_six_events_one_at_a_time` |

Additional coverage: partial reservation, cancellation release, invalid quantity,
unknown order, database check constraint on available stock, concurrent identical
submission and replay through the API. `tests/test_user_cli.py` covers hosted user
creation, password change, duplicate usernames, invalid roles, weak and demo
passwords, missing users, password non-disclosure and unchanged stock.

## Documentation

* [Frontend and security](docs/frontend.md) — screens, forms, CSRF, demo mode.
* [Backend architecture](docs/backend-architecture.md) — runtime flow, layers,
  stack reasons, transaction boundary, environments.
* [Database design](docs/database-design.md) — every table in simple English, ERD,
  constraints, indexes, quantity identities.
* [Business logic](docs/business-logic.md) — reserve, dispatch and cancel: input,
  validation, records, commit point, responses and audit.
* [API contracts](docs/api-contracts.md) — endpoints, payloads, envelopes, error
  codes, validation order, idempotency rules.
* [Scenario trace](docs/scenario.md) — exact six-event results and order positions.
* [Concurrency](docs/concurrency.md) — locking, test method, outcomes, deadlocks.
* [Implementation explanation (~1,000 words)](docs/implementation-explanation.md).
* [20-minute demonstration outline](docs/demo-outline.md).

## Live deployment

The application is deployed on Render with a Supabase PostgreSQL database:

* **URL:** <https://jetbro-stock-dispatch.onrender.com>
* **Hosting:** Render web service `jetbro-stock-dispatch`, free plan, Singapore
  region, two Gunicorn workers, health check `/login`. Auto-deploy is off, so a
  new deploy starts only from the Render dashboard or API.
* **Database:** Supabase PostgreSQL through the Session pooler
  (`aws-0-ap-southeast-2.pooler.supabase.com:5432`, `sslmode=require`).
  The service runs `flask db upgrade` before Gunicorn starts.
* **Accounts:** two hosted users, `ops.sales` and `ops.warehouse`, were created
  with `flask create-user` policy and strong passwords (kept outside this
  repository). The public demo accounts `sales.demo` and `warehouse.demo` were
  deactivated on the hosted database; their login now returns HTTP 401.
* **Checked live:** login for both hosted users returns 302 to the dashboard
  (200), `/api/stock` returns 200 for them and 401 for anonymous callers, and
  the demo logins return 401.

The free plan sleeps after about 15 minutes without traffic, so the first
request after a pause takes some seconds.

No secrets, passwords or Supabase credentials are written to this repository.
The hosted URL is kept as `HOSTED_DATABASE_URL` in the local `.env` (gitignored)
and is read only by the `hosted` config, never by local development, tests or
seed commands.

### Connect Render to the Supabase Session pooler

Use the **Session pooler** connection string from the Supabase dashboard, not the
direct database host. The pooler keeps the connection count small enough for a
free service.

1. Rotate the database password in the Supabase dashboard first. The old password
   is no longer used anywhere.
2. Copy the **Session pooler** string. It looks like
   `postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres`.
3. Add `?sslmode=require` to the end of the string. SSL is mandatory.
4. Paste it into Render as the `DATABASE_URL` secret. Do not put it in any file in
   this repository.

The direct host (`db.<project-ref>.supabase.co`) also works, but it creates one
connection per client and is a poor fit for a free web service.

### Create the hosted users

The demo seed creates local users with public passwords. **Never use those
accounts on the hosted site.** Create separate hosted users with your own
passwords.

Run these commands on your machine, in the project folder, with the hosted
database URL and a secret key in the shell only:

```powershell
$env:APP_ENV = "hosted"
$env:FLASK_APP = "wsgi"
# HOSTED_DATABASE_URL and SECRET_KEY must already be in this shell or in .env.

flask create-user --username sales.hosted --display-name "Sales (hosted)" --role sales
flask create-user --username warehouse.hosted --display-name "Warehouse (hosted)" --role warehouse
flask set-user-password --username sales.hosted
```

In Git Bash or macOS / Linux the same commands start with `export APP_ENV=hosted`
and `export FLASK_APP=wsgi`.

What the commands do:

* `flask create-user` asks for the username, the display name and the role
  (`sales` or `warehouse`), then reads the new password twice from a hidden prompt.
* `flask set-user-password` finds an existing user and replaces only the password
  hash. The role, the username, the stock, the orders and the audit records do not
  change.
* A password needs **at least 16 characters**, at least one letter and at least one
  digit, and it must not contain the username. The two public demo passwords are
  refused.
* Only a Werkzeug password hash is stored. The password is never echoed, logged or
  accepted as a command argument. Put it only in the hidden prompt.
* A duplicate username, an unknown user or a role other than `sales` or `warehouse`
  stops the command with a clear message.
* These commands are CLI only. They are not HTTP routes, so no visitor can create a
  user or change a password through the browser.

Store the new hosted passwords in a password manager. Never commit them and never
reuse the local demo passwords.

### Connection pool

| Environment | `pool_size` | `max_overflow` | Maximum per process |
|---|---:|---:|---:|
| Local development | 10 | 10 | 20 |
| Hosted / production | 2 | 3 | 5 per Gunicorn worker |

Render runs two Gunicorn workers, so the hosted service opens at most
`2 x (2 + 3) = 10` database connections. `pool_pre_ping` stays on, and
`pool_recycle` is 1800 seconds so the pooler does not close idle connections
under us. The local and test pools stay as they are and never read the hosted
settings.

### Never run demo commands on the hosted database

`flask seed-demo`, `flask reset-demo`, `flask run-scenario` and
`flask concurrency-demo` delete rows and rebuild the demonstration position. They
are for the local database only.

The application refuses them on a non-local host before it connects, and the
hosted and production configurations also disable the demo web routes. Keep
`ALLOW_REMOTE_DESTRUCTIVE` unset in Render. If you ever need one of these commands
on a hosted database for a deliberate demonstration, the overwrite is a
one-session environment variable that you set yourself; never store it in a file.

**Render: deployed.** `render.yaml` is a minimal Blueprint: Python runtime,
Gunicorn start command, a `/login` health check, and no secrets. The service
on Render was created through the Render API with these settings:

| Variable | Source | Purpose |
|---|---|---|
| `APP_ENV` | Set in the Render dashboard, fixed value `production` | Selects the production config |
| `PYTHON_VERSION` | Set in the Render dashboard, `3.11.9` | Fixes the runtime version |
| `SECRET_KEY` | Generated for this service, stored only in Render | Signs the session and CSRF cookie |
| `DATABASE_URL` | Set in the Render dashboard (`sync: false`) | Hosted PostgreSQL; never a local URL |

The production config refuses to start without `SECRET_KEY` and `DATABASE_URL`,
falls back to nothing, disables debug and demo reset endpoints, and runs
`flask db upgrade` before Gunicorn. To redeploy or recreate the service:

1. Put the Supabase Session pooler string (with `sslmode=require`) in Render's
   `DATABASE_URL` in the dashboard. Do not put it in a file or a commit.
2. Deploy the repository with `render.yaml`, or trigger a manual deploy in the
   dashboard.
3. `flask db upgrade` runs in the start command; create hosted users with
   `flask create-user`. Never seed the demo identities on the hosted database.

No secrets, passwords or Supabase credentials are written to this repository.

## Security and permissions

* **Passwords.** Only Werkzeug password hashes are stored. No plain password is
  written to the database or to a log.
* **Sessions.** The user ID lives in a signed session cookie (`HttpOnly`,
  `SameSite=Lax`, and `Secure` in the hosted and production configurations).
  Logout is a POST that needs a CSRF token. Sign-in keeps only the CSRF secret.
* **Roles are checked on the server.** `role_required` guards the screens and the
  action routes, and `execute_action` checks the role again
  (`ROLE_FOR_OPERATION`). Hiding a button is never the control. A Sales session
  that posts to `/actions/dispatch`, `/api/dispatches` or `/warehouse` gets HTTP
  403 and changes nothing.
* **CSRF.** Flask-WTF protects every POST, HTML and JSON. A missing or invalid
  token is refused before any database work runs. CSRF stays enabled in the tests.
* **Destructive commands.** Seed, reset, scenario and concurrency commands check
  the database host first. A non-local host is refused unless an administrator
  sets `ALLOW_REMOTE_DESTRUCTIVE=1` for one session.
* **Production configuration.** `SECRET_KEY` and `DATABASE_URL` are mandatory and
  come from the environment only; there is no fallback. Debug is off, demo
  endpoints are off, cookies are secure, and no web route can reset a production
  database.
* **No secrets in this repository.** `.env` is ignored, `.env.example` holds
  placeholders only, and `render.yaml` carries no credentials.

## Trade-offs and known limitations

* **Single product/warehouse behaviour.** The tables carry product and warehouse
  foreign keys, but the action service resolves the fixed M-01/W-01 position. This
  matches the exercise scope.
* **Derived order quantities.** Aggregates are calculated per read instead of
  cached counters. This is slower on a large data set but eliminates counter drift
  and keeps all history append-only.
* **CSRF.** Flask-WTF protects every state-changing form and JSON call. The token
  lives in the signed session cookie, so a session lasts until the token expires
  or the session is cleared. Requests without a valid token are refused before
  any database work starts.
* **Deadlocks.** Lock order is consistent and deadlocks are retried, but they are
  not impossible, and the application does not claim otherwise.
* **Request-ID conflicts.** A 409 conflict is returned to the caller; unlike
  business rejections, it is not written to the audit table.
* **Environment.** Primary verification uses PostgreSQL 16 in Docker on Windows
  with Python 3.11. The hosted deployment uses PostgreSQL on Supabase (migrated
  with Alembic, two hosted users, live login and `/api/stock` checks on Render).
  The scenario and concurrency commands run only on the local database.
* **UI scope.** The screens are intentionally plain and not a full admin product.

## AI assistance disclosure

Claude Code was not used to build this project. The application, tests and
documentation were written with Freebuff, an AI coding agent running in the
developer's editor, and every reported result comes from commands executed on the
developer's local machine (plus live checks on the deployed Render URL).

**Before submitting:** add your own elapsed-time record here. The assessment asks
for the actual time spent.
