"""Hosted user provisioning through the Flask CLI.

Every test runs against the dedicated local test database. No hosted database is
contacted, and no password is ever passed as a command argument.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash

from app.cli import MIN_PASSWORD_LENGTH, password_problem
from app.extensions import db
from app.models import User

from .helpers import orders, stock

STRONG_PASSWORD = "HostedSales!2026x"
OTHER_PASSWORD = "Warehouse!2026Season"
DEMO_PASSWORD = "SalesDemo!2026"


def _user(username: str):
    """Return (role, display_name, password_hash) or None."""
    with Session(bind=db.engine, expire_on_commit=False) as session:
        user = session.execute(select(User).where(User.username == username)).scalar_one_or_none()
        if user is None:
            return None
        return user.role, user.display_name, user.password_hash


def _create(runner, username: str = "sales.hosted", role: str = "sales", password: str = STRONG_PASSWORD):
    return runner.invoke(
        args=[
            "create-user",
            "--username",
            username,
            "--display-name",
            "Hosted User",
            "--role",
            role,
        ],
        input=f"{password}\n{password}\n",
    )


# ---------------------------------------------------------------------------
# create-user
# ---------------------------------------------------------------------------


def test_create_user_stores_only_a_password_hash(app):
    runner = app.test_cli_runner()
    result = _create(runner)
    assert result.exit_code == 0, result.output

    row = _user("sales.hosted")
    assert row is not None
    role, display_name, password_hash = row
    assert role == "sales"
    assert display_name == "Hosted User"
    assert password_hash != STRONG_PASSWORD
    assert STRONG_PASSWORD not in password_hash
    assert password_hash.startswith(("scrypt:", "pbkdf2:"))
    assert check_password_hash(password_hash, STRONG_PASSWORD)
    assert not check_password_hash(password_hash, "wrong-password")


def test_create_user_accepts_the_warehouse_role(app):
    runner = app.test_cli_runner()
    result = _create(runner, username="warehouse.hosted", role="warehouse", password=OTHER_PASSWORD)
    assert result.exit_code == 0, result.output
    role, _, password_hash = _user("warehouse.hosted")
    assert role == "warehouse"
    assert check_password_hash(password_hash, OTHER_PASSWORD)


def test_create_user_rejects_a_duplicate_username(app):
    runner = app.test_cli_runner()
    assert _create(runner).exit_code == 0
    before = _user("sales.hosted")

    duplicate = _create(runner, password=OTHER_PASSWORD)
    assert duplicate.exit_code == 1
    assert "already exists" in duplicate.output
    assert _user("sales.hosted") == before


def test_create_user_rejects_an_invalid_role(app):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=[
            "create-user",
            "--username",
            "admin.user",
            "--display-name",
            "Admin",
            "--role",
            "admin",
        ],
        input=f"{STRONG_PASSWORD}\n{STRONG_PASSWORD}\n",
    )
    assert result.exit_code == 2
    assert _user("admin.user") is None


def test_create_user_rejects_a_weak_password(app):
    runner = app.test_cli_runner()
    result = _create(runner, password="tooshort1")
    assert result.exit_code == 1
    assert f"at least {MIN_PASSWORD_LENGTH} characters" in result.output
    assert _user("sales.hosted") is None


def test_create_user_rejects_the_public_demo_password(app):
    runner = app.test_cli_runner()
    result = _create(runner, password=DEMO_PASSWORD)
    assert result.exit_code == 1
    assert "demo password" in result.output
    assert _user("sales.hosted") is None


def test_create_user_rejects_a_password_without_a_digit(app):
    runner = app.test_cli_runner()
    result = _create(runner, password="OnlyLettersHereNoDigits")
    assert result.exit_code == 1
    assert "letter" in result.output and "digit" in result.output
    assert _user("sales.hosted") is None


def test_create_user_requires_the_confirmation_to_match(app):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=[
            "create-user",
            "--username",
            "sales.hosted",
            "--display-name",
            "Hosted User",
            "--role",
            "sales",
        ],
        input=f"{STRONG_PASSWORD}\n{OTHER_PASSWORD}\n",
    )
    assert result.exit_code == 1
    assert _user("sales.hosted") is None


# ---------------------------------------------------------------------------
# set-user-password
# ---------------------------------------------------------------------------


def test_set_user_password_changes_the_hash_only(app):
    runner = app.test_cli_runner()
    assert _create(runner).exit_code == 0
    room_before = stock()
    orders_before = orders()

    result = runner.invoke(
        args=["set-user-password", "--username", "sales.hosted"],
        input=f"{OTHER_PASSWORD}\n{OTHER_PASSWORD}\n",
    )
    assert result.exit_code == 0, result.output

    role, display_name, password_hash = _user("sales.hosted")
    assert role == "sales"
    assert display_name == "Hosted User"
    assert check_password_hash(password_hash, OTHER_PASSWORD)
    assert not check_password_hash(password_hash, STRONG_PASSWORD)
    assert stock() == room_before
    assert orders() == orders_before


def test_set_user_password_missing_user_is_rejected(app):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=["set-user-password", "--username", "nobody.here"],
        input=f"{STRONG_PASSWORD}\n{STRONG_PASSWORD}\n",
    )
    assert result.exit_code == 1
    assert "No user named" in result.output


def test_set_user_password_rejects_a_weak_password(app):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=["set-user-password", "--username", "warehouse.demo"],
        input="short1\nshort1\n",
    )
    assert result.exit_code == 1
    assert f"at least {MIN_PASSWORD_LENGTH} characters" in result.output
    _, _, password_hash = _user("warehouse.demo")
    assert check_password_hash(password_hash, "WarehouseDemo!2026")


def test_set_user_password_does_not_remove_the_seed_reservation(app):
    runner = app.test_cli_runner()
    with Session(bind=db.engine, expire_on_commit=False) as session:
        from sqlalchemy import func

        from app.models import Reservation

        before = session.execute(select(func.count()).select_from(Reservation)).scalar_one()

    result = runner.invoke(
        args=["set-user-password", "--username", "sales.demo"],
        input=f"{STRONG_PASSWORD}\n{STRONG_PASSWORD}\n",
    )
    assert result.exit_code == 0, result.output

    with Session(bind=db.engine, expire_on_commit=False) as session:
        after = session.execute(select(func.count()).select_from(Reservation)).scalar_one()
    assert before == after
    assert stock()["reserved"] == 30


# ---------------------------------------------------------------------------
# Non-disclosure
# ---------------------------------------------------------------------------


def test_password_is_never_printed_or_passed_as_an_argument(app):
    runner = app.test_cli_runner()
    result = _create(runner)
    assert result.exit_code == 0
    assert STRONG_PASSWORD not in result.output
    assert "password was not printed" in result.output

    change = runner.invoke(
        args=["set-user-password", "--username", "sales.hosted"],
        input=f"{OTHER_PASSWORD}\n{OTHER_PASSWORD}\n",
    )
    assert change.exit_code == 0
    assert OTHER_PASSWORD not in change.output


@pytest.mark.parametrize(
    "password, reason",
    [
        ("short1", "at least 16 characters"),
        ("SalesDemo!2026", "demo password"),
        ("sales.hosted-Password9", "must not contain the username"),
        ("NoDigitsInThisPassword", "letter and at least one digit"),
    ],
)
def test_password_rules(password, reason):
    assert reason in (password_problem(password, "sales.hosted") or "")
