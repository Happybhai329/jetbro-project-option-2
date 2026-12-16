# Implementation explanation (about 1,000 words)

The exercise is deliberately narrow: one product, M-01, at warehouse W-01, in
whole boxes; two roles, Sales and Warehouse; and three operations, reserve,
dispatch and cancel. I built a Flask application on PostgreSQL that keeps a
single explicit stock position and an append-only record of every reservation,
dispatch, cancellation and rejected attempt. The code is organised around one
write service so that the HTML screens, the JSON API and the scenario runner all
obey the same rules.

## Data model and invariants

The stock row holds `on_hand`, `quality_held` and `reserved`. `available` is a
PostgreSQL generated column: `on_hand - quality_held - reserved`. A check
constraint requires `on_hand >= quality_held + reserved`, so negative available
stock cannot be committed even if application logic makes a mistake. The unique
constraint on product and warehouse guarantees exactly one row per stock position,
which is what makes row locking meaningful.

Order quantities are derived from records rather than overwritten in place. A
reservation keeps its original quantity and tracks how much was dispatched and
released; its remaining quantity is `quantity - dispatched - released`. A
dispatch is stored once, with allocation rows naming the reservations it consumed.
A cancellation does the same for released units. This makes history append-only and
gives the order position a simple formula: ordered = active reserved + dispatched +
cancelled + open unreserved. The seeded 30 reserved units for O-100 are a real
reservation row, so the stored `reserved` value reconciles with reservation records
from the first page load. `/api/reconciliation` and both dashboards prove that
equality.

## Atomic actions

`app/services/actions.py` is the only place that changes stock. A call first
validates the request shape, loads the user and checks the role. The role check is
in the backend even when the button is hidden. It then opens a transaction,
claims the request ID, and locks the inventory row with `SELECT ... FOR UPDATE`,
followed by the order row and any reservation rows.

The handler runs inside a savepoint. It validates the order and stock position
using values read under the lock, then applies the change. If it rejects, the
savepoint rolls back, so no partial stock or order change can survive, and the
service stores an audit event with the reason. If it accepts, the service stores
the new balances, the original result envelope and one audit event in the same
transaction. A failure between the stock update and the audit insert therefore
rolls back everything.

Reserve applies `min(requested, open quantity, available)`. When partial
reservation is disabled, any shortfall is a rejection instead of a
partially-applied success. Dispatch is limited by both the active reservation and
the remaining order quantity, and it consumes reservation rows in ascending ID
order. Cancel is limited by the remaining undispatched quantity; dispatched units
are never cancellable, and the released amount is capped by the active reservation,
so the stock and order balances move together.

The database checks are a second line of defence: non-negative quantities,
`dispatched + released <= reserved quantity`, positive request quantities, role
and status values, and foreign keys on every relation. Rejected attempts leave all
of them untouched.

## Concurrency

Two salespeople can reserve at the same moment. The single inventory row is the
contention point. Transaction one locks it, validates against available stock,
updates the balance, inserts the reservation and commits. Transaction two waits at
the same lock, then reads the committed balance and validates again. With 15
available and two requests for 10, exactly one commits 10 and the other is
rejected with "Only 5 units are available". The test uses two threads, two
sessions, two connections, a start barrier and a deliberate lock hold to prove the
second transaction really waited. It also checks different backend process IDs and
the final available balance of 5. Lock order is always inventory, then order, then
reservation rows by ID. That reduces deadlock risk, but I do not claim deadlocks
are impossible; the service retries PostgreSQL deadlocks and serialization failures
up to three times.

## Duplicate requests

Every action carries a request ID. The idempotency table has a unique constraint on
it and stores the actor, operation, order, quantity, partial flag, a SHA-256 hash
of those details, the HTTP status and the full original result. The first request
inserts the claim with `ON CONFLICT DO NOTHING ... RETURNING id`; a concurrent
duplicate sees no inserted row, selects the committed record `FOR UPDATE` and
returns it. An identical retry gets HTTP 200 with `outcome = replayed`, the
original result and the current balances shown separately. A changed detail, actor
or partial flag gets HTTP 409. Rejected results are stored too, so repeating a bad
request returns the same explanation without changing stock or adding another audit
row. This is why the second D-01 does not create a second dispatch: the dispatch
handler is never reached.

## Evidence and interface

Sales can reserve, authorise partial reservation and cancel; Warehouse can view
active reservations and dispatch up to the displayed limit, and can retry a stored
request. Both see the stock position, order positions, recent activity, rejection
reasons and a reconciliation badge. The scenario screen shows the six-event trace
and each order's position after every event. The concurrency screen runs the
independent case and shows both responses. A request-detail screen places the
original result beside current balances, which is the clearest way to show that a
replay is not a new dispatch.

The automated suite runs against a dedicated PostgreSQL database and covers the
six events, duplicate retry, real concurrency, excessive dispatch, reservation
beyond the order balance, cancellation of dispatched units, role denial, request ID
reuse, restart persistence, unchanged balances after rejection, reservation
reconciliation and server-side role checks. All 84 tests pass.

## Trade-offs and limitations

I chose explicit service transactions over repository abstractions to keep the
locking visible. Order quantities are derived at read time instead of cached, which
costs a few aggregates per page but removes an entire class of drift. The model is
single-product and single-warehouse in behaviour, although the schema has product
and warehouse foreign keys. Flask-WTF CSRF tokens protect every state-changing
form and JSON call, demo reset endpoints are limited to development and test
configurations, and the application is deployed on Render with a Supabase
PostgreSQL database. The hosted site uses separate accounts with strong
passwords, and the public demo accounts are deactivated there.
