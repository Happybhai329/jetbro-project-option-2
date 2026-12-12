"""Frontend behaviour: CSRF, both role dashboards, forms and the demo screen."""

from __future__ import annotations

import re

from app.seed import DEFAULT_SALES_PASSWORD, DEFAULT_WAREHOUSE_PASSWORD

from .helpers import counts, orders, stock

CARD = '<strong class="card-value">{}<'


def _page(response) -> str:
    return response.get_data(as_text=True)


def _login_sales(client) -> None:
    response = client.post(
        "/login", data={"username": "sales.demo", "password": DEFAULT_SALES_PASSWORD}
    )
    assert response.status_code == 302


def _login_warehouse(client) -> None:
    response = client.post(
        "/login", data={"username": "warehouse.demo", "password": DEFAULT_WAREHOUSE_PASSWORD}
    )
    assert response.status_code == 302


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------


def test_valid_csrf_token_permits_login_and_logout(client):
    response = client.post(
        "/login",
        data={"username": "sales.demo", "password": DEFAULT_SALES_PASSWORD},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Signed in as Sam Sales" in _page(response)

    client.get("/sales")
    logged_out = client.post("/logout", follow_redirects=True)
    assert "Signed out." in _page(logged_out)
    assert client.get("/").status_code == 302


def test_missing_csrf_token_is_rejected(client):
    before = counts()
    response = client.post(
        "/actions/reserve",
        data={"request_id": "R-NO-CSRF", "order_no": "O-101", "quantity": "5"},
        csrf=None,
        follow_redirects=True,
    )
    page = _page(response)
    assert "token is missing or invalid" in page
    assert counts()["reservations"] == before["reservations"]
    assert stock()["reserved"] == 30

    login_without_token = client.post(
        "/login",
        data={"username": "sales.demo", "password": DEFAULT_SALES_PASSWORD},
        csrf=None,
        follow_redirects=True,
    )
    assert "token is missing or invalid" in _page(login_without_token)
    assert client.get("/").status_code == 302


def test_invalid_csrf_token_is_rejected(client):
    _login_sales(client)
    before = counts()
    response = client.post(
        "/actions/reserve",
        data={"request_id": "R-BAD-CSRF", "order_no": "O-101", "quantity": "5"},
        csrf="not-a-valid-token",
        follow_redirects=True,
    )
    assert "token is missing or invalid" in _page(response)
    assert counts()["reservations"] == before["reservations"]

    api = client.post(
        "/api/reservations",
        json={"request_id": "R-API-NO-CSRF", "order_no": "O-101", "quantity": 5},
        csrf=None,
    )
    assert api.status_code == 400
    assert api.get_json()["code"] == "csrf_failed"
    assert stock()["reserved"] == 30


def test_csrf_token_is_present_on_every_state_changing_form(client):
    _login_sales(client)
    page = _page(client.get("/sales"))
    forms = re.findall(r"<form method=\"post\".*?</form>", page, re.S)
    assert len(forms) >= 3
    for form in forms:
        assert 'name="csrf_token"' in form

    _login_warehouse(client)
    warehouse = _page(client.get("/warehouse"))
    for form in re.findall(r"<form method=\"post\".*?</form>", warehouse, re.S):
        assert 'name="csrf_token"' in form


# ---------------------------------------------------------------------------
# Sales
# ---------------------------------------------------------------------------


def test_sales_reservation_through_the_form(client):
    _login_sales(client)
    response = client.post(
        "/actions/reserve",
        data={"request_id": "R-FORM-1", "order_no": "O-101", "quantity": "50"},
        follow_redirects=True,
    )
    page = _page(response)
    assert response.status_code == 200
    assert "Accepted [R-FORM-1]" in page
    assert "Available is now 10." in page
    assert stock()["reserved"] == 80
    assert orders()["O-101"]["reserved"] == 50


def test_sales_partial_reservation(client):
    _login_sales(client)
    client.post(
        "/actions/reserve",
        data={"request_id": "R-FILL", "order_no": "O-101", "quantity": "50"},
    )
    response = client.post(
        "/actions/reserve",
        data={
            "request_id": "R-PARTIAL",
            "order_no": "O-102",
            "quantity": "25",
            "allow_partial": "on",
        },
        follow_redirects=True,
    )
    page = _page(response)
    assert "Partially reserved 10 of 25 units for O-102" in page
    assert stock()["available"] == 0
    assert orders()["O-102"]["open_unreserved"] == 15


def test_sales_rejected_reservation_shows_the_reason(client):
    _login_sales(client)
    before = stock()
    response = client.post(
        "/actions/reserve",
        data={"request_id": "R-TOO-BIG", "order_no": "O-102", "quantity": "26"},
        follow_redirects=True,
    )
    page = _page(response)
    assert "Rejected [R-TOO-BIG]" in page
    assert "Only 25 units remain unreserved on O-102." in page
    assert stock() == before


def test_sales_cancellation_through_the_form(client):
    _login_sales(client)
    client.post(
        "/actions/reserve",
        data={"request_id": "R-CANCEL-BASE", "order_no": "O-101", "quantity": "50"},
    )
    response = client.post(
        "/actions/cancel",
        data={"request_id": "C-FORM-1", "order_no": "O-101", "quantity": "30"},
        follow_redirects=True,
    )
    page = _page(response)
    assert "Cancelled 30 units on O-101" in page
    assert stock()["reserved"] == 50
    assert stock()["available"] == 40
    assert orders()["O-101"]["cancelled"] == 30


def test_sales_dashboard_quantities_match_the_database(client):
    _login_sales(client)
    page = _page(client.get("/sales"))
    current = stock()
    for label, value in (
        ("On-hand", current["on_hand"]),
        ("Quality-held", current["quality_held"]),
        ("Reserved", current["reserved"]),
        ("Available", current["available"]),
    ):
        assert label in page
        assert CARD.format(value) in page
    assert "O-100" in page and "O-101" in page and "O-102" in page
    assert "M-01" in page and "W-01" in page


def test_sales_cannot_open_the_warehouse_screen(client):
    _login_sales(client)
    assert client.get("/warehouse").status_code == 403
    assert client.post(
        "/actions/dispatch",
        data={"request_id": "D-SALES", "order_no": "O-101", "quantity": "5"},
    ).status_code == 403


# ---------------------------------------------------------------------------
# Warehouse
# ---------------------------------------------------------------------------


def test_warehouse_dispatch_through_the_form(client):
    _login_sales(client)
    client.post(
        "/actions/reserve",
        data={"request_id": "R-DISPATCH-BASE", "order_no": "O-101", "quantity": "50"},
    )
    client.post("/logout")
    _login_warehouse(client)

    page = _page(client.get("/warehouse"))
    assert "Orders with active reservations" in page
    assert "O-101" in page

    response = client.post(
        "/actions/dispatch",
        data={"request_id": "D-FORM-1", "order_no": "O-101", "quantity": "20"},
        follow_redirects=True,
    )
    assert "Dispatched 20 units for O-101." in _page(response)
    assert stock()["on_hand"] == 80
    assert stock()["reserved"] == 60
    assert stock()["available"] == 10
    assert counts()["dispatches"] == 1


def test_excessive_dispatch_shows_the_exact_reason(client):
    _login_sales(client)
    client.post(
        "/actions/reserve",
        data={"request_id": "R-EXCESS-BASE", "order_no": "O-101", "quantity": "30"},
    )
    client.post("/logout")
    _login_warehouse(client)
    before = stock()
    response = client.post(
        "/actions/dispatch",
        data={"request_id": "D-TOO-MUCH", "order_no": "O-101", "quantity": "31"},
        follow_redirects=True,
    )
    page = _page(response)
    assert "Rejected [D-TOO-MUCH]" in page
    assert "Only 30 units are actively reserved for O-101." in page
    assert stock() == before
    assert counts()["dispatches"] == 0


def test_duplicate_dispatch_retry_shows_the_original_result(client):
    _login_sales(client)
    client.post(
        "/actions/reserve",
        data={"request_id": "R-DUPE-BASE", "order_no": "O-101", "quantity": "50"},
    )
    client.post("/logout")
    _login_warehouse(client)
    client.post(
        "/actions/dispatch",
        data={"request_id": "D-DUPE", "order_no": "O-101", "quantity": "20"},
    )

    retry = client.post("/actions/retry/D-DUPE", follow_redirects=True)
    page = _page(retry)
    assert "replayed" in page
    assert "Duplicate request [D-DUPE]" in page or "Identical request [D-DUPE]" in page
    assert counts()["dispatches"] == 1
    assert stock()["on_hand"] == 80


def test_warehouse_cannot_cancel_or_reserve(client):
    _login_warehouse(client)
    before = counts()
    assert client.post(
        "/actions/cancel",
        data={"request_id": "C-HACK", "order_no": "O-101", "quantity": "5"},
    ).status_code == 403
    assert client.post(
        "/actions/reserve",
        data={"request_id": "R-HACK", "order_no": "O-101", "quantity": "5"},
    ).status_code == 403
    assert counts()["cancellations"] == before["cancellations"]
    assert counts()["reservations"] == before["reservations"]
    assert client.get("/sales").status_code == 403


def test_warehouse_rejected_dispatch_appears_in_history(client):
    _login_warehouse(client)
    client.post(
        "/actions/dispatch",
        data={"request_id": "D-NO-RES", "order_no": "O-101", "quantity": "5"},
    )
    page = _page(client.get("/warehouse"))
    assert "D-NO-RES" in page
    assert "Only 0 units are actively reserved for O-101." in page


# ---------------------------------------------------------------------------
# Shared dashboard and order screen
# ---------------------------------------------------------------------------


def test_shared_dashboard_shows_cards_orders_and_activity(client):
    _login_sales(client)
    client.post(
        "/actions/reserve",
        data={"request_id": "R-OVERVIEW", "order_no": "O-101", "quantity": "10"},
    )
    page = _page(client.get("/"))
    assert "Stock overview" in page
    assert "Order summary" in page
    assert "Recent activity" in page
    assert "R-OVERVIEW" in page
    assert "sales.demo" in page
    assert CARD.format(stock()["available"]) in page
    assert "Balances reconcile" in page


def test_order_screen_shows_positions_and_records(client):
    _login_sales(client)
    page = _page(client.get("/orders/O-101"))
    assert "Order O-101" in page
    assert "Ordered" in page and "Reserved" in page
    assert "Reservation records" in page


def test_unknown_order_returns_a_friendly_404(client):
    _login_sales(client)
    response = client.get("/orders/O-999")
    assert response.status_code == 404
    assert "Back to the overview" in _page(response)


# ---------------------------------------------------------------------------
# Demonstration mode
# ---------------------------------------------------------------------------


def test_demo_mode_runs_the_six_events_one_at_a_time(client):
    _login_sales(client)
    client.post("/demo/start", follow_redirects=True)

    for _ in range(6):
        response = client.post("/demo/next", follow_redirects=True)
        assert response.status_code == 200

    page = _page(client.get("/demo"))
    assert "6 of 6 events completed" in page
    assert "This is a replay of D-01" in page
    assert "replayed" in page
    assert counts()["dispatches"] == 1
    final = stock()
    assert (final["on_hand"], final["quality_held"], final["reserved"], final["available"]) == (
        80,
        10,
        55,
        15,
    )

    extra = client.post("/demo/next", follow_redirects=True)
    assert "All six events have run" in _page(extra)


def test_demo_needs_a_login(client):
    response = client.get("/demo")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
