"""Session lifetime policy for VolunteerConnect.

Single source of truth for the 12-hour inactivity / 7-day absolute lifetime
rules, deadline computation, and interaction classification.

Nothing in this module touches the database or the request/response cycle.
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.urls import resolve, Resolver404
from django.utils import timezone

DEFAULT_IDLE_TIMEOUT_SECONDS = 12 * 60 * 60
DEFAULT_ABSOLUTE_TIMEOUT_SECONDS = 7 * 24 * 60 * 60
DEFAULT_RENEWAL_INTERVAL_SECONDS = 300


def _setting(name: str, default: int) -> int:
    return int(getattr(settings, name, default))


def idle_timeout_seconds() -> int:
    return _setting("SESSION_IDLE_TIMEOUT_SECONDS", DEFAULT_IDLE_TIMEOUT_SECONDS)


def absolute_timeout_seconds() -> int:
    return _setting("SESSION_ABSOLUTE_TIMEOUT_SECONDS", DEFAULT_ABSOLUTE_TIMEOUT_SECONDS)


def renewal_interval_seconds() -> int:
    return _setting("SESSION_ACTIVITY_RENEWAL_INTERVAL_SECONDS", DEFAULT_RENEWAL_INTERVAL_SECONDS)


def now():
    return timezone.now()


def absolute_deadline(created_at):
    return created_at + timedelta(seconds=absolute_timeout_seconds())


def idle_deadline(last_seen_at):
    return last_seen_at + timedelta(seconds=idle_timeout_seconds())


def effective_deadline(session) -> object:
    return min(idle_deadline(session.last_seen_at), absolute_deadline(session.created_at))


def evaluate(session, current_ts=None):
    """Return (allowed: bool, reason: str).

    reason is one of: 'ok', 'revoked', 'idle_timeout', 'absolute_timeout'.
    The absolute deadline is derived from the immutable created_at and can
    never be extended. ``expires_at`` (the mirror column) is also honoured
    so that an explicitly shortened deadline is respected.
    """
    if current_ts is None:
        current_ts = now()
    if getattr(session, "revoked_at", None) is not None:
        return False, "revoked"
    if current_ts >= absolute_deadline(session.created_at):
        return False, "absolute_timeout"
    if current_ts >= idle_deadline(session.last_seen_at):
        return False, "idle_timeout"
    expires_at = getattr(session, "expires_at", None)
    if expires_at is not None and current_ts >= expires_at:
        return False, "idle_timeout"
    return True, "ok"


def rejection_message(reason: str) -> str:
    return {
        "revoked": "Your session has been signed out. Please sign in again.",
        "idle_timeout": "Your session expired after a period of inactivity. Please sign in again.",
        "absolute_timeout": "Your session expired after 7 days. Please sign in again.",
    }.get(reason, "Your session is no longer valid. Please sign in again.")


def background_poll(view_func):
    """Mark a view as an automatic background poller.

    Background requests never extend the session lifetime. The decorator only
    sets attributes (no wrapper), so placement relative to other decorators
    does not matter.
    """
    setattr(view_func, "vc_background_poll", True)
    setattr(view_func, "vc_json_endpoint", True)
    return view_func


def json_endpoint(view_func):
    """Mark a view as returning JSON (used for AJAX-aware expiry responses)."""
    setattr(view_func, "vc_json_endpoint", True)
    return view_func


def is_background_view(view_func) -> bool:
    return bool(getattr(view_func, "vc_background_poll", False))


def is_json_view(view_func) -> bool:
    return bool(getattr(view_func, "vc_json_endpoint", False))


def resolve_view(request):
    """Best-effort resolved view function for a request (pre- or post-view)."""
    resolver_match = getattr(request, "resolver_match", None)
    func = getattr(resolver_match, "func", None) if resolver_match is not None else None
    if func is not None:
        return func
    try:
        return resolve(request.path_info).func
    except Resolver404:
        return None
