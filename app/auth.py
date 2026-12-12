"""Session authentication and server-side role checks."""

from __future__ import annotations

from functools import wraps

from flask import g, redirect, request, session, url_for
from sqlalchemy import select

from .extensions import db
from .models import User


def load_current_user() -> None:
    user_id = session.get("user_id")
    g.user = db.session.get(User, user_id) if user_id else None
    if g.user is not None and not g.user.is_active:
        session.clear()
        g.user = None


def _reset_session_keep_csrf() -> None:
    """Clear the session but keep the CSRF secret.

    Clearing every key would also drop the CSRF token, and the next form post
    from the same page would fail for the wrong reason.
    """
    token = session.get("csrf_token")
    session.clear()
    if token:
        session["csrf_token"] = token


def login_user(user: User) -> None:
    _reset_session_keep_csrf()
    session["user_id"] = user.id
    session["role"] = user.role
    session.permanent = False


def logout_user() -> None:
    _reset_session_keep_csrf()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.get("user") is None:
            if request.path.startswith("/api/"):
                from flask import jsonify

                return jsonify({"error": "authentication_required", "message": "Sign in first."}), 401
            return redirect(url_for("main.login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def role_required(role: str):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            from flask import abort

            if g.user.role != role:
                abort(403, description=f"This action requires the '{role}' role.")
            return view(*args, **kwargs)

        return wrapped

    return decorator


def authenticate(username: str, password: str) -> User | None:
    user = db.session.execute(select(User).where(User.username == username)).scalar_one_or_none()
    if user is None or not user.is_active:
        return None
    if not user.check_password(password):
        return None
    return user
