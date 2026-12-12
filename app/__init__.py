"""Flask application factory."""

from __future__ import annotations

import os

from flask import Flask, flash, jsonify, redirect, render_template, request, url_for
from flask_wtf.csrf import CSRFError, CSRFProtect
from werkzeug.exceptions import HTTPException

from .config import get_config
from .extensions import db, migrate
from .safety import is_local_database

csrf = CSRFProtect()


def create_app(config_name: str | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=False)
    config_object = get_config(config_name)()
    app.config.from_object(config_object)

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)

    app.config["DATABASE_IS_LOCAL"] = is_local_database(app.config["SQLALCHEMY_DATABASE_URI"])

    from . import models  # noqa: F401  (register metadata for migrations)

    from .api import api_bp
    from .auth import load_current_user
    from .views import main_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(api_bp, url_prefix="/api")

    app.before_request(load_current_user)

    from .cli import register_cli

    register_cli(app)

    @app.template_filter("dt")
    def format_datetime(value):
        """Render stored timestamps as compact UTC strings."""
        from datetime import datetime, timezone

        if not value:
            return "—"
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                return value
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    @app.context_processor
    def inject_globals():
        from flask import g

        return {
            "app_name": app.config["APP_NAME"],
            "current_user": g.get("user"),
            "demo_enabled": app.config["DEMO_ENDPOINTS_ENABLED"],
            "database_is_local": app.config["DATABASE_IS_LOCAL"],
        }

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error: CSRFError):
        """Explain a missing or invalid CSRF token instead of showing a blank page."""
        message = "The form token is missing or invalid. Reload the page and try again."
        if request.path.startswith("/api/"):
            return (
                jsonify(
                    {
                        "status": "rejected",
                        "error": "csrf_failed",
                        "code": "csrf_failed",
                        "message": message,
                        "reason": error.description,
                        "http_status": 400,
                    }
                ),
                400,
            )
        flash(message, "error")
        from flask import g

        user = g.get("user")
        target = url_for("main.dashboard")
        if user is not None and getattr(user, "role", None) == "sales":
            target = url_for("main.sales_dashboard")
        elif user is not None and getattr(user, "role", None) == "warehouse":
            target = url_for("main.warehouse_dashboard")
        if request.path.startswith("/demo") or request.path.startswith("/scenario"):
            target = url_for("main.dashboard")
        return redirect(target)

    @app.errorhandler(HTTPException)
    def handle_http_error(error: HTTPException):
        if request.path.startswith("/api/"):
            return (
                jsonify(
                    {
                        "error": error.name.lower().replace(" ", "_"),
                        "message": error.description,
                        "http_status": error.code,
                    }
                ),
                error.code,
            )
        return (
            render_template(
                "error.html",
                code=error.code,
                name=error.name,
                description=error.description,
            ),
            error.code,
        )

    return app


def create_app_from_env() -> Flask:
    return create_app(os.environ.get("APP_ENV", "development"))
