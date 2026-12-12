"""Application configuration for local development, tests and hosted deployment.

Three targets are kept apart on purpose:

* ``development``  -> local PostgreSQL ``stock_dev`` (never a hosted database)
* ``testing``      -> local PostgreSQL ``stock_test`` (refuses a name without "test")
* ``hosted``       -> a managed PostgreSQL such as Supabase, only through
                      ``HOSTED_DATABASE_URL`` and never used for local commands.

``DATABASE_URL`` remains the entry point for the Render blueprint, where the
platform injects it. It is not read by the local development or test configs.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def normalize_database_url(url: str) -> str:
    """Return a SQLAlchemy + psycopg URL from a plain postgres URL."""
    if not url:
        return url
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


# Local URLs. They come from their own variables so a hosted URL in the
# environment can never silently replace the local development database.
LOCAL_DATABASE_URL = normalize_database_url(
    os.environ.get(
        "LOCAL_DATABASE_URL",
        "postgresql+psycopg://jetbro:jetbro_local_dev@127.0.0.1:5434/stock_dev",
    )
)
LOCAL_TEST_DATABASE_URL = normalize_database_url(
    os.environ.get(
        "TEST_DATABASE_URL",
        "postgresql+psycopg://jetbro:jetbro_local_dev@127.0.0.1:5434/stock_test",
    )
)

# The only deliberate way to allow a destructive command on a hosted database.
# It must be set by an administrator in a separate step, never by the app.
REMOTE_DESTRUCTIVE_ENV = "ALLOW_REMOTE_DESTRUCTIVE"


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


class BaseConfig:
    APP_NAME = "Jetbro Stock Reservation and Dispatch"
    TESTING = False
    PRODUCT_SKU = "M-01"
    WAREHOUSE_CODE = "W-01"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True, "pool_size": 10, "max_overflow": 10}
    DEMO_ENDPOINTS_ENABLED = False
    # Test-only hook: hold a row lock for N milliseconds when running the
    # concurrency demonstration. Never enabled by a web request.
    LOCK_HOLD_MS = 0
    # CSRF protection. Do not turn this off for convenience.
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = None
    WTF_CSRF_SSL_STRICT = True
    # Destructive seed/reset commands against a non-local database are refused
    # unless an administrator sets ALLOW_REMOTE_DESTRUCTIVE=1 explicitly.
    ALLOW_REMOTE_DESTRUCTIVE = _flag(REMOTE_DESTRUCTIVE_ENV)


class DevelopmentConfig(BaseConfig):
    DEBUG = True
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-not-a-secret")
    SQLALCHEMY_DATABASE_URI = LOCAL_DATABASE_URL
    SESSION_COOKIE_SECURE = False
    DEMO_ENDPOINTS_ENABLED = True


class TestingConfig(BaseConfig):
    TESTING = True
    DEBUG = False
    SECRET_KEY = "test-only-not-a-secret"
    SQLALCHEMY_DATABASE_URI = LOCAL_TEST_DATABASE_URL
    SESSION_COOKIE_SECURE = False
    DEMO_ENDPOINTS_ENABLED = True


class HostedConfig(BaseConfig):
    """Managed PostgreSQL (for example Supabase). Read-only demo endpoints."""

    DEBUG = False
    SESSION_COOKIE_SECURE = True
    DEMO_ENDPOINTS_ENABLED = False
    # Render runs two Gunicorn workers. Each worker keeps a small pool, so the
    # service stays well inside the Supabase Session pooler client limit:
    # 2 workers x (pool_size 2 + max_overflow 3) = at most 10 connections.
    # pool_recycle closes stale connections before the pooler drops them.
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_size": 2,
        "max_overflow": 3,
        "pool_timeout": 30,
        "pool_recycle": 1800,
    }

    def __init__(self) -> None:
        # Read the environment here, not only at import time, so the values are
        # the ones the process really started with.
        self.SECRET_KEY = os.environ.get("SECRET_KEY")
        self.SQLALCHEMY_DATABASE_URI = normalize_database_url(
            os.environ.get("HOSTED_DATABASE_URL", "")
        )
        if not self.SECRET_KEY:
            raise RuntimeError("SECRET_KEY must be set in the environment for the hosted config.")
        if not self.SQLALCHEMY_DATABASE_URI:
            raise RuntimeError(
                "HOSTED_DATABASE_URL must be set in the environment for the hosted config."
            )


class ProductionConfig(HostedConfig):
    """Render deployment. The platform supplies DATABASE_URL and SECRET_KEY."""

    def __init__(self) -> None:
        self.SECRET_KEY = os.environ.get("SECRET_KEY")
        self.SQLALCHEMY_DATABASE_URI = normalize_database_url(os.environ.get("DATABASE_URL", ""))
        if not self.SECRET_KEY:
            raise RuntimeError("SECRET_KEY must be set in the environment for production.")
        if not self.SQLALCHEMY_DATABASE_URI:
            raise RuntimeError("DATABASE_URL must be set in the environment for production.")


CONFIGS = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "hosted": HostedConfig,
    "production": ProductionConfig,
}


def get_config(name: str | None = None):
    """Return the config class for an environment name.

    An unknown name is an error, never a silent fallback. A misspelled APP_ENV
    must not quietly downgrade a deployment to the development config, which
    would use the local database and the development secret key.
    """
    explicit = name or os.environ.get("APP_ENV")
    key = (explicit or "").strip().lower()
    if not key:
        if _flag("RENDER"):
            raise RuntimeError(
                "APP_ENV must be set when the application runs on Render. "
                "Set APP_ENV=production."
            )
        return DevelopmentConfig
    if key == "supabase":
        return HostedConfig
    config = CONFIGS.get(key)
    if config is None:
        raise RuntimeError(
            f"Unknown APP_ENV '{key}'. Use one of: {', '.join(sorted(CONFIGS))}."
        )
    return config
