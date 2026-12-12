"""Guard rails around destructive database commands.

``flask seed-demo``, ``flask reset-demo``, the scenario runner and the
concurrency demo delete all rows before they build the starting position. Those
commands must never touch a hosted database by accident. They are allowed only
when the target is a local address, or when an administrator deliberately sets
``ALLOW_REMOTE_DESTRUCTIVE=1`` in the environment for one session.
"""

from __future__ import annotations

from sqlalchemy.engine import make_url

from .config import REMOTE_DESTRUCTIVE_ENV

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "host.docker.internal", ""}


class UnsafeDatabaseError(RuntimeError):
    """Raised when a destructive command targets a non-local database."""


def describe_target(url: str) -> dict:
    parsed = make_url(url) if url else None
    return {
        "host": parsed.host if parsed else None,
        "port": parsed.port if parsed else None,
        "database": parsed.database if parsed else None,
    }


def is_local_database(url: str) -> bool:
    if not url:
        return False
    parsed = make_url(url)
    return (parsed.host or "").lower() in LOCAL_HOSTS


def assert_local_test_database(url: str) -> None:
    """The automated tests require a dedicated local database with 'test' in its name."""
    if not url:
        raise UnsafeDatabaseError("TEST_DATABASE_URL is empty.")
    target = describe_target(url)
    if not is_local_database(url):
        raise UnsafeDatabaseError(
            f"Refusing to run tests against non-local host '{target['host']}'."
        )
    if "test" not in (target["database"] or ""):
        raise UnsafeDatabaseError(
            "Refusing to run tests: the database name must contain 'test'."
        )


def assert_destructive_allowed(operation: str, config) -> None:
    """Stop a destructive command on a non-local database unless clearly enabled."""
    url = config.get("SQLALCHEMY_DATABASE_URI", "")
    if is_local_database(url):
        return
    if config.get("ALLOW_REMOTE_DESTRUCTIVE"):
        return
    target = describe_target(url)
    raise UnsafeDatabaseError(
        f"Refusing to {operation} on the non-local database "
        f"'{target['database']}' at '{target['host']}'. "
        "Seed and reset commands are for the local development database only. "
        f"An administrator may set {REMOTE_DESTRUCTIVE_ENV}=1 for one session if this is "
        "deliberate; see README.md, section 'Database configuration'."
    )
