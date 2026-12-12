"""Authentication and server-side role enforcement."""

from __future__ import annotations

from .helpers import counts, stock


def test_dashboard_requires_login(client):
    response = client.get("/")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_api_requires_login(client):
    response = client.get("/api/stock")
    assert response.status_code == 401
    assert response.get_json()["error"] == "authentication_required"


def test_wrong_password_is_rejected(client):
    response = client.post(
        "/login", data={"username": "sales.demo", "password": "wrong-password"}
    )
    assert response.status_code == 401


def test_login_shows_role_specific_dashboard(client, login, seeded):
    login.sales()
    page = client.get("/sales").get_data(as_text=True)
    assert "Reserve stock" in page
    assert "Dispatch reserved stock" not in page
    assert "Available" in page

    shared = client.get("/").get_data(as_text=True)
    assert "Stock overview" in shared
    assert "Reserve stock" not in shared


def test_warehouse_sees_dispatch_form(client, login, seeded):
    login.warehouse()
    page = client.get("/warehouse").get_data(as_text=True)
    assert "Dispatch reserved stock" in page
    assert "Reserve stock" not in page
    assert "Orders with active reservations" in page


def test_sales_cannot_dispatch_through_the_html_form(client, login, seeded, ids):
    login.sales()
    before = counts()
    response = client.post(
        "/actions/dispatch",
        data={"request_id": "D-HACK", "order_no": "O-101", "quantity": "5"},
    )
    assert response.status_code == 403
    assert counts()["dispatches"] == before["dispatches"]


def test_warehouse_cannot_reserve_through_the_html_form(client, login, seeded):
    login.warehouse()
    before = counts()
    response = client.post(
        "/actions/reserve",
        data={"request_id": "R-HACK", "order_no": "O-101", "quantity": "5"},
    )
    assert response.status_code == 403
    assert counts()["reservations"] == before["reservations"]


def test_warehouse_cannot_reserve_through_api(client, login, seeded):
    login.warehouse()
    response = client.post(
        "/api/reservations",
        json={"request_id": "R-API-HACK", "order_no": "O-101", "quantity": 5},
    )
    assert response.status_code == 403
    body = response.get_json()
    assert body["outcome"] == "rejected"
    assert body["code"] == "forbidden_role"
    assert stock()["reserved"] == 30


def test_sales_cannot_dispatch_through_api(client, login, seeded):
    login.sales()
    response = client.post(
        "/api/dispatches",
        json={"request_id": "D-API-HACK", "order_no": "O-101", "quantity": 5},
    )
    assert response.status_code == 403
    assert response.get_json()["details"]["required_role"] == "warehouse"


def test_sales_can_reserve_and_replay_through_api(client, login, seeded):
    login.sales()
    payload = {
        "request_id": "R-API-1",
        "order_no": "O-101",
        "quantity": 50,
        "allow_partial": False,
    }
    first = client.post("/api/reservations", json=payload)
    assert first.status_code == 201
    assert first.get_json()["applied_quantity"] == 50

    second = client.post("/api/reservations", json=payload)
    assert second.status_code == 200
    assert second.get_json()["outcome"] == "replayed"
    assert second.get_json()["current_balances"]["reserved"] == 80
    assert stock()["reserved"] == 80


def test_api_request_id_conflict_returns_409(client, login, seeded):
    login.sales()
    first = client.post(
        "/api/reservations",
        json={"request_id": "R-API-2", "order_no": "O-102", "quantity": 10},
    )
    assert first.status_code == 201

    conflict = client.post(
        "/api/reservations",
        json={"request_id": "R-API-2", "order_no": "O-102", "quantity": 15},
    )
    assert conflict.status_code == 409
    assert conflict.get_json()["message"].startswith("This request ID was already used")


def test_scenario_runs_from_the_web_route(client, login, seeded):
    login.sales()
    response = client.post("/scenario/run", follow_redirects=True)
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "R-03" in page
    assert "Duplicate D-01" in page


def test_concurrency_runs_from_the_web_route(client, login, seeded):
    login.sales()
    response = client.post("/concurrency/run", follow_redirects=True)
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "Results from the two parallel requests" in page
    assert "Only 5 units are available" in page
    assert stock()["available"] == 5


def test_non_negative_quantity_is_enforced(client, login, seeded):
    login.sales()
    response = client.post(
        "/api/reservations",
        json={"request_id": "R-NEG", "order_no": "O-101", "quantity": -3},
    )
    assert response.status_code == 400
    assert stock()["reserved"] == 30
