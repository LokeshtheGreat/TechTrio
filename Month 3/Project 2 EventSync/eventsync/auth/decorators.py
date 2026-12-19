from __future__ import annotations

from functools import wraps

from flask import g, session
from sqlalchemy import select

from eventsync.auth.security import validate_csrf_request
from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models import User, UserRole


def resolve_acting_role(
    active_roles: set[str],
    *,
    session_role: str | None = None,
    required_role: str | None = None,
) -> str:
    """Determine authoritative server-side actor role without trusting unverified client/session strings.

    Administrators always retain Administrator attribution when acting under admin routes
    or when their active session role is Administrator.
    """
    if required_role == "admin" and "admin" in active_roles:
        return "admin"
    if session_role == "admin" and "admin" in active_roles:
        return "admin"
    if required_role is not None and required_role in active_roles:
        return required_role
    if session_role is not None and session_role in active_roles:
        return session_role
    for candidate in ("admin", "organizer", "volunteer", "participant"):
        if candidate in active_roles:
            return candidate
    return next(iter(active_roles))


def load_current_identity() -> tuple[User, set[str]]:
    """Load authenticated, active, verified user and active roles directly from PostgreSQL."""
    user_id = session.get("user_id")
    if not user_id:
        raise AppError("UNAUTHORIZED", "Authentication is required.", status_code=401)

    user = db.session.get(User, user_id)
    if user is None or not user.is_active:
        session.clear()
        raise AppError("ACCOUNT_INACTIVE", "This account is inactive or unavailable.", status_code=401)

    if session.get("sv") != user.session_version:
        session.clear()
        raise AppError("UNAUTHORIZED", "Your session is no longer valid. Please sign in again.", status_code=401)

    if user.email_verified_at is None:
        session.clear()
        raise AppError(
            "ACCOUNT_NOT_ACTIVATED",
            "Please activate your account via the verification link sent to your email before continuing.",
            status_code=403,
        )

    active_roles = set(
        db.session.scalars(
            select(UserRole.role).where(
                UserRole.user_id == user.id,
                UserRole.is_active.is_(True),
            )
        ).all()
    )
    if not active_roles:
        raise AppError("FORBIDDEN", "No active roles are assigned to this account.", status_code=403)

    raw_session_role = session.get("active_role")
    validated_session_role = raw_session_role if raw_session_role in active_roles else None

    g.current_user = user
    g.active_roles = active_roles
    g.active_role = validated_session_role or resolve_acting_role(active_roles)
    g.acting_role = resolve_acting_role(active_roles, session_role=validated_session_role)
    return user, active_roles


def enforce_csrf() -> None:
    """Reject unsafe HTTP methods lacking a valid CSRF token."""
    if not validate_csrf_request():
        raise AppError("CSRF_INVALID", "Missing or invalid verification token. Please refresh and try again.", status_code=403)


def auth_required(role: str | None = None, *, check_csrf: bool = True):
    """Protect an endpoint with DB-backed session authentication, email activation, and role check."""

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if check_csrf:
                enforce_csrf()
            user, active_roles = load_current_identity()
            if role is not None and role not in active_roles:
                raise AppError(
                    "FORBIDDEN",
                    "You do not have permission to access this workspace.",
                    status_code=403,
                )
            g.acting_role = resolve_acting_role(
                active_roles,
                session_role=g.active_role,
                required_role=role,
            )
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def csrf_required(fn):
    """Enforce CSRF token on unauthenticated state-changing endpoints (e.g. login/signup/activation)."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        enforce_csrf()
        return fn(*args, **kwargs)

    return wrapper
