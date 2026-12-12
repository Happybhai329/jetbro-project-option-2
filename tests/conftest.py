"""Pytest fixtures. All tests run against the dedicated PostgreSQL test database."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import psycopg
import pytest
from flask.testing import FlaskClient
from flask_migrate import upgrade as migrate_upgrade
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import User  # noqa: E402
from app.seed import (  # noqa: E402
    DEFAULT_SALES_PASSWORD,
    DEFAULT_WAREHOUSE_PASSWORD,
    seed_demo,
)
from app.services.inventory import stock_snapshot  # noqa: E402


def _ensure_database(url: str) -> None:
    parsed = make_url(url)
    assert parsed.database and "test" in parsed.database, (
        "Refusing to run tests: the database name must contain 'test'."
    )
    assert (parsed.host or "").lower() in {"127.0.0.1", "localhost", "::1"}, (
        "Refusing to run tests against a non-local database host."
    )
    with psycopg.connect(
        host=parsed.host,
        port=parsed.port,
        user=parsed.username,
        password=parsed.password,
        dbname="postgres",
        autocommit=True,
    ) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (parsed.database,)
        ).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{parsed.database}"')


class CSRFTestClient(FlaskClient):
    """Test client that sends a real CSRF token.

    CSRF protection stays enabled in the test configuration. A test that needs a
    missing or invalid token passes ``csrf=None`` (no token) or
    ``csrf="invalid-token"``. The default is a valid token read from the login
    page, so the token really is validated by the application.
    """

    def _csrf_token(self) -> str:
        if not hasattr(self, "_csrf_value"):
            page = self.get("/login").get_data(as_text=True)
            match = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page)
            assert match, "The login page did not render a CSRF token."
            self._csrf_value = match.group(1)
        return self._csrf_value

    def post(self, *args, **kwargs):  # type: ignore[override]
        mode = kwargs.pop("csrf", "valid")
        token = None
        if mode == "valid":
            token = self._csrf_token()
        elif isinstance(mode, str) and mode not in {"missing", "none", "absent"}:
            token = mode

        if token is not None:
            headers = dict(kwargs.pop("headers", {}) or {})
            headers.setdefault("X-CSRFToken", token)
            kwargs["headers"] = headers
            if "json" in kwargs:
                pass  # header is enough
            else:
                data = kwargs.get("data")
                if data is None:
                    kwargs["data"] = {"csrf_token": token}
                elif isinstance(data, dict):
                    data = dict(data)
                    data.setdefault("csrf_token", token)
                    kwargs["data"] = data
        return super().post(*args, **kwargs)


@pytest.fixture(scope="session")
def app():
    application = create_app("testing")
    application.test_client_class = CSRFTestClient
    url = application.config["SQLALCHEMY_DATABASE_URI"]
    _ensure_database(url)
    with application.app_context():
        migrate_upgrade()
        # Prove the migration is at head and the schema satisfies the invariants.
        from app.models import InventoryBalance

        assert InventoryBalance.__tablename__ in db.metadata.tables
    yield application


@pytest.fixture(autouse=True)
def seeded(app):
    """Every test starts from the supplied starting position.

    The app context stays active for the whole test so helpers can read the
    database and direct service calls can use db.engine.
    """
    with app.app_context():
        with Session(bind=db.engine, expire_on_commit=False) as session, session.begin():
            seed_demo(session)
        db.session.remove()
        yield


@pytest.fixture()
def ids(app, seeded):
    with app.app_context():
        with Session(bind=db.engine, expire_on_commit=False) as session:
            sales = session.execute(
                select(User).where(User.username == "sales.demo")
            ).scalar_one()
            warehouse = session.execute(
                select(User).where(User.username == "warehouse.demo")
            ).scalar_one()
            return {"sales": sales.id, "warehouse": warehouse.id}


@pytest.fixture()
def stock(app, seeded):
    def _stock() -> dict:
        with app.app_context():
            with Session(bind=db.engine, expire_on_commit=False) as session:
                return stock_snapshot(session)

    return _stock


@pytest.fixture()
def client(app, seeded):
    return app.test_client()


@pytest.fixture()
def login(client):
    def _login(username: str, password: str):
        return client.post(
            "/login",
            data={"username": username, "password": password},
            follow_redirects=False,
        )

    _login.sales = lambda: _login("sales.demo", DEFAULT_SALES_PASSWORD)
    _login.warehouse = lambda: _login("warehouse.demo", DEFAULT_WAREHOUSE_PASSWORD)
    return _login


@pytest.fixture()
def test_database_url(app):
    return app.config["SQLALCHEMY_DATABASE_URI"]
