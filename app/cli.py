"""CLI helpers for the local demo."""

from __future__ import annotations

import json

import click
from flask import Flask

from .safety import UnsafeDatabaseError, assert_destructive_allowed
from .seed import STARTING_POSITION, reset_demo
from .services.scenario import concurrency_case, get_latest_trace, run_six_events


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
