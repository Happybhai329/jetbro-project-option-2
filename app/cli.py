"""CLI helpers: demo data, scenario tools and hosted user provisioning.

Only the two user commands (``create-user`` and ``set-user-password``) are safe
for a hosted database. The demo commands are guarded by ``app/safety.py`` and are
refused on a non-local host.
"""

from __future__ import annotations

import json

import click
from flask import Flask
from sqlalchemy import select
from sqlalchemy.orm import Session
from werkzeug.security import generate_password_hash

from .extensions import db
from .models import User
from .safety import UnsafeDatabaseError, assert_destructive_allowed
from .seed import (
    DEFAULT_SALES_PASSWORD,
    DEFAULT_WAREHOUSE_PASSWORD,
    STARTING_POSITION,
    reset_demo,
)
from .services.scenario import concurrency_case, get_latest_trace, run_six_events

# Hosted accounts need a long password. The public demo passwords are banned.
MIN_PASSWORD_LENGTH = 16
DEMO_PASSWORDS = frozenset({DEFAULT_SALES_PASSWORD, DEFAULT_WAREHOUSE_PASSWORD})


def password_problem(password: str, username: str = "") -> str | None:
    """Return a clear reason why the password is too weak, or None if it is fine."""
    if password in DEMO_PASSWORDS:
        return "The public demo password cannot be used for a real account. Choose a new one."
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
    if username and username.lower() in password.lower():
        return "Password must not contain the username."
    if not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        return "Password must contain at least one letter and at least one digit."
    return None


def _prompt_new_password(username: str = "") -> str:
    """Read the password twice with hidden input and check its strength.

    The value stays in memory only. It is never echoed, logged or stored.
    """
    password = click.prompt(
        f"New password (at least {MIN_PASSWORD_LENGTH} characters)",
        hide_input=True,
        confirmation_prompt="Repeat the new password",
    )
    problem = password_problem(password, username)
    if problem:
        raise click.ClickException(problem)
    return password


def _find_user_id(username: str) -> int | None:
    with Session(bind=db.engine) as session:
        return session.execute(select(User.id).where(User.username == username)).scalar_one_or_none()



def _print_trace(trace: dict) -> None:
    header = f"{'Event':<38} {'Outcome':<10} {'On hand':>8} {'Held':>6} {'Reserved':>9} {'Avail':>6}"
    click.echo(header)
    click.echo("-" * len(header))
    click.echo(
        f"{'Initial position':<38} {'-':<10} {STARTING_POSITION['on_hand']:>8} "
        f"{STARTING_POSITION['quality_held']:>6} {STARTING_POSITION['reserved']:>9} "
        f"{STARTING_POSITION['available']:>6}"
    )
    for event in trace["events"]:
        bal = event["balances"]
        label = f"{event['request_id']} {event['operation']} {event['order_no']}"
        if event["replayed"]:
            label = "Duplicate " + label
        click.echo(
            f"{label[:38]:<38} {event['outcome']:<10} "
            f"{bal['on_hand']:>8} {bal['quality_held']:>6} {bal['reserved']:>9} {bal['available']:>6}"
        )
    click.echo("")
    click.echo("Order positions after the last event:")
    if trace["events"]:
        for state in trace["events"][-1]["order_states"]:
            click.echo(
                f"  {state['order_no']}: ordered {state['ordered']}, reserved {state['reserved']}, "
                f"dispatched {state['dispatched']}, cancelled {state['cancelled']}, "
                f"open unreserved {state['open_unreserved']} ({state['status']})"
            )


def register_cli(app: Flask) -> None:
    @app.cli.command("seed-demo")
    def seed_demo_command() -> None:
        """Reset the database and load the starting position and demo users."""
        try:
            assert_destructive_allowed("seed the demo data", app.config)
        except UnsafeDatabaseError as exc:
            raise click.ClickException(str(exc)) from exc
        reset_demo()
        click.echo("Seeded demo data. Users: sales.demo and warehouse.demo.")

    @app.cli.command("reset-demo")
    def reset_demo_command() -> None:
        """Delete all data and re-seed the starting position."""
        try:
            assert_destructive_allowed("reset the demo data", app.config)
        except UnsafeDatabaseError as exc:
            raise click.ClickException(str(exc)) from exc
        reset_demo()
        click.echo("Demo database reset.")

    @app.cli.command("run-scenario")
    def run_scenario_command() -> None:
        """Reset the demo data, run the six events and print the trace."""
        try:
            assert_destructive_allowed("run the six-event scenario", app.config)
        except UnsafeDatabaseError as exc:
            raise click.ClickException(str(exc)) from exc
        trace = run_six_events(reset=True)
        _print_trace(trace)

    @app.cli.command("show-trace")
    def show_trace_command() -> None:
        """Print the most recently stored scenario trace."""
        trace = get_latest_trace()
        if trace is None:
            click.echo("No scenario run stored. Run: flask run-scenario")
            return
        _print_trace(trace)

    @app.cli.command("concurrency-demo")
    def concurrency_command() -> None:
        """Reset to the independent case and run two concurrent reservations."""
        try:
            assert_destructive_allowed("run the concurrency case", app.config)
        except UnsafeDatabaseError as exc:
            raise click.ClickException(str(exc)) from exc
        result = concurrency_case()
        click.echo("Concurrency case: 15 available, O-201 and O-202 each request 10.")
        for order_no, envelope in result["results"].items():
            click.echo(
                f"  {order_no} [{envelope['outcome']}] HTTP {envelope['http_status']}: "
                f"{envelope['message']}"
            )
        if result["errors"]:
            click.echo("  Errors: " + "; ".join(result["errors"]))
        bal = result["balances"]
        click.echo(
            f"Final: on_hand {bal['on_hand']}, held {bal['quality_held']}, "
            f"reserved {bal['reserved']}, available {bal['available']}"
        )
        click.echo("Reservation records: " + json.dumps(result["reservations"], default=str))

    # ------------------------------------------------------------------
    # User provisioning. Safe on a hosted database; writing a user is not a
    # destructive command and touches no stock, order or audit record.
    # ------------------------------------------------------------------

    @app.cli.command("create-user")
    @click.option("--username", prompt=True, help="New login name, for example sales.hosted.")
    @click.option("--display-name", prompt="Display name", help="Name shown in the header.")
    @click.option(
        "--role",
        prompt=True,
        type=click.Choice(["sales", "warehouse"], case_sensitive=False),
        help="Either sales or warehouse.",
    )
    def create_user_command(username: str, display_name: str, role: str) -> None:
        """Create a hosted user. The password is read from a hidden prompt."""
        username = (username or "").strip()
        display_name = (display_name or "").strip()
        role = (role or "").strip().lower()
        if not username or len(username) > 64:
            raise click.ClickException("Username must be 1 to 64 characters.")
        if not display_name or len(display_name) > 120:
            raise click.ClickException("Display name must be 1 to 120 characters.")
        if role not in ("sales", "warehouse"):
            raise click.ClickException("Role must be 'sales' or 'warehouse'.")
        if _find_user_id(username) is not None:
            raise click.ClickException(
                f"A user named '{username}' already exists. "
                "Use 'flask set-user-password' to change its password instead."
            )

        password = _prompt_new_password(username)
        with Session(bind=db.engine, expire_on_commit=False) as session, session.begin():
            session.add(
                User(
                    username=username,
                    display_name=display_name,
                    role=role,
                    password_hash=generate_password_hash(password),
                )
            )
        click.echo(
            f"Created {role} user '{username}'. Only a password hash was stored; "
            "the password was not printed."
        )

    @app.cli.command("set-user-password")
    @click.option("--username", prompt=True, help="Existing login name.")
    def set_user_password_command(username: str) -> None:
        """Replace the password of an existing user. Nothing else changes."""
        username = (username or "").strip()
        user_id = _find_user_id(username)
        if user_id is None:
            raise click.ClickException(
                f"No user named '{username}'. Create one with 'flask create-user'."
            )

        password = _prompt_new_password(username)
        with Session(bind=db.engine, expire_on_commit=False) as session, session.begin():
            user = session.execute(
                select(User).where(User.id == user_id).with_for_update()
            ).scalar_one()
            user.password_hash = generate_password_hash(password)
            role = user.role
        click.echo(
            f"Password updated for '{username}' ({role}). Only the password hash changed; "
            "the password was not printed."
        )
