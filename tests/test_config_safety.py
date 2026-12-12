"""Environment selection and production settings, checked without deploying."""

from __future__ import annotations

import pytest

from app.config import DevelopmentConfig, ProductionConfig, get_config
from app.safety import UnsafeDatabaseError, assert_destructive_allowed, is_local_database

REMOTE = "postgresql://user:placeholder@db.invalid:5432/postgres"


def test_production_requires_secret_key(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setenv("DATABASE_URL", REMOTE)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        ProductionConfig()


def test_production_requires_database_url(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "placeholder-secret-value-for-the-test")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        ProductionConfig()


def test_production_settings_are_safe(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "placeholder-secret-value-for-the-test")
    monkeypatch.setenv("DATABASE_URL", REMOTE)
    config = ProductionConfig()
    assert config.DEBUG is False
    assert config.TESTING is False
    assert config.SESSION_COOKIE_SECURE is True
    assert config.SESSION_COOKIE_HTTPONLY is True
    assert config.DEMO_ENDPOINTS_ENABLED is False
    assert is_local_database(config.SQLALCHEMY_DATABASE_URI) is False


def test_production_refuses_a_destructive_reset(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "placeholder-secret-value-for-the-test")
    monkeypatch.setenv("DATABASE_URL", REMOTE)
    monkeypatch.delenv("ALLOW_REMOTE_DESTRUCTIVE", raising=False)
    config = ProductionConfig()
    with pytest.raises(UnsafeDatabaseError):
        assert_destructive_allowed(
            "reset the demo data",
            {
                "SQLALCHEMY_DATABASE_URI": config.SQLALCHEMY_DATABASE_URI,
                "ALLOW_REMOTE_DESTRUCTIVE": False,
            },
        )


def test_unknown_app_env_is_an_error(monkeypatch):
    monkeypatch.setenv("APP_ENV", "prodution")
    with pytest.raises(RuntimeError, match="Unknown APP_ENV"):
        get_config()


def test_render_without_app_env_is_an_error(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("RENDER", "true")
    with pytest.raises(RuntimeError, match="APP_ENV"):
        get_config()


def test_development_ignores_the_render_database_url(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", REMOTE)
    config = DevelopmentConfig()
    assert is_local_database(config.SQLALCHEMY_DATABASE_URI)
