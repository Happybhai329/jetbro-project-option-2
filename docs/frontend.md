# Frontend and security

The browser layer is server-rendered Jinja HTML with one small CSS file and one
small JavaScript file. No business rule is calculated in the browser. Every
quantity, every limit and every rejection reason comes from the backend service
that already existed in phase 2.

## Screens

| Path | Who can open it | What it shows |
|---|---|---|
| `/login` | anyone | Username and password form and CSRF token. The development identities appear only while demo endpoints are enabled |
| `/` | any signed-in user | Summary cards for on-hand, quality-held, reserved and available; order summary; recent activity with actor, request ID, action, quantity, time and result |
| `/sales` | `sales` only | The four stock cards, the three orders, a reserve form (quantity, partial authorisation, request ID), a cancel form, the user's own action history and a panel of rejected attempts (shown only when the user has one) |
| `/warehouse` | `warehouse` only | Inventory cards, orders with active reservations (reserved, dispatched, remaining eligible), a dispatch form, dispatch history with an identical-retry button, rejected dispatch attempts |
| `/orders/<order_no>` | any signed-in user | One order: ordered, reserved, dispatched, cancelled, open unreserved, reservation records, action history |
| `/demo` | any signed-in user, development only | Step-by-step six-event demonstration |
| `/scenario` | any signed-in user, development only | Full six-event trace in one run |
| `/concurrency` | any signed-in user, development only | Real two-connection reservation race |
| `/requests/<request_id>` | any signed-in user | Stored original result next to current balances |

Role rules are enforced on the server by `role_required` and, again, by
`execute_action` (`ROLE_FOR_OPERATION`). Hiding a button is never the control. A
Sales session that posts to `/actions/dispatch`, `/api/dispatches` or
`/warehouse` gets a 403 and no quantity changes.

## Forms and quantities

* Each form posts to an existing backend route. The route calls
  `execute_action`, so locking, idempotency, validation and audit are unchanged.
* Quantity fields use `type="number"`, `min="1"` and `step="1"`, but the browser
  attributes are only a convenience. The backend rejects negative, zero,
  fractional and non-numeric values.
* After every accepted or rejected action the user is redirected and the page is
  read again from the database. No balance is cached in the browser.
* `app.js` shows the order limit next to the quantity input, asks for
  confirmation before a dispatch or cancellation, marks the button `Working…`
  while the form is sending, and disables a second submit.
* Tables scroll horizontally on small screens; cards move to two columns below
  860 px. Labels, `aria-describedby` hints, focus outlines and `role="alert"`
  warnings are included for keyboard and screen-reader use.

## CSRF protection

Flask-WTF (`Flask-WTF==1.2.2`, `CSRFProtect`) protects every POST.

* Every form contains `<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">`.
* JSON API calls send the same token in the `X-CSRFToken` header. The token is
  also in `<meta name="csrf-token">` for future JavaScript use.
* A missing or invalid token is refused before the view runs. HTML shows a flash
  message and redirects to the user's dashboard. The API returns HTTP 400 with
  `code: "csrf_failed"`.
* CSRF is enabled in the test configuration too. `tests/conftest.py` uses a test
  client that sends a real token read from the login page. Tests for the failure
  cases pass `csrf=None` or `csrf="invalid-token"`.
* `login_user` and `logout_user` clear the session but keep the CSRF secret, so a
  page that is already open still posts with a valid token after sign-in.

## Demonstration mode

`/demo` runs one real event per click:

1. **Start demo** resets the local database to the assignment position and opens
   a stored run.
2. **Run next event** executes the next entry of `SCENARIO_STEPS` through
   `execute_action`, then stores a `scenario_events` row with the balances read
   from the database.
3. The page lists each step as pending or complete, shows the outcome badge, the
   message, applied quantity and the four balances.
4. The fourth event reuses request ID `D-01`. The page labels it **"This is a
   replay of D-01"**, shows the stored original result and states that no new
   dispatch was made. The dispatch count stays at one.

The full run is also available on `/scenario` and from `flask run-scenario`.
