from __future__ import annotations

from eventsync.errors import AppError
from eventsync.models import Event, User
from eventsync.repositories.locks import lock_user_role, lock_users


def resolve_actor_id(actor_id: int | None, organizer_id: int | None) -> int:
    """Resolve explicit actor_id or legacy organizer_id keyword cleanly."""
    resolved = actor_id if actor_id is not None else organizer_id
    if resolved is None:
        raise AppError("UNAUTHORIZED", "Authentication is required.", status_code=401)
    return resolved


def authorize_operational_actor(
    *,
    actor_id: int,
    acting_role: str,
    allowed_roles: tuple[str, ...] = ("organizer", "admin"),
    extra_user_ids: list[int] | None = None,
) -> tuple[dict[int, User], str]:
    """Verify active account, email verification, and DB-backed role inside an active transaction.

    Never accepts a role outside `allowed_roles` and always preserves `'admin'` attribution.
    """
    clean_role = acting_role.strip().lower()
    if clean_role not in allowed_roles:
        raise AppError("FORBIDDEN", "You are not authorized to perform this action.", status_code=403)

    ids = [actor_id]
    if extra_user_ids:
        ids.extend(extra_user_ids)
    users = lock_users(ids, for_update=False)
    actor = users.get(actor_id)
    if actor is None or not actor.is_active:
        raise AppError("ACCOUNT_INACTIVE", "User account is inactive.", status_code=401)
    if actor.email_verified_at is None:
        raise AppError(
            "ACCOUNT_NOT_ACTIVATED",
            "Please activate your account before performing operational actions.",
            status_code=403,
        )
    if lock_user_role(actor_id, clean_role, for_update=False) is None:
        role_label = "administrator" if clean_role == "admin" else clean_role
        raise AppError("FORBIDDEN", f"Active {role_label} role required.", status_code=403)
    return users, clean_role


def ensure_event_access(
    event: Event | None,
    *,
    actor_id: int,
    acting_role: str,
    forbidden_message: str = "You do not manage this event.",
) -> Event:
    """Verify event exists and actor holds Administrator scope or Organizer ownership."""
    if event is None:
        raise AppError("EVENT_NOT_FOUND", "Event was not found.", status_code=404)
    if acting_role != "admin" and event.organizer_id != actor_id:
        raise AppError("FORBIDDEN", forbidden_message, status_code=403)
    return event
