from __future__ import annotations

"""Deterministic locking helpers enforcing EventSync's global lock order.

Canonical Lock Hierarchy:
    users (id ASC)
    -> account_activation_tokens (id ASC)
    -> user_roles (id ASC)
    -> role_invitations (id ASC)
    -> events
    -> sessions
    -> volunteer_assignments
    -> registrations
    -> correction_requests
    -> checkin_tokens
    -> checkins

Token/invitation consumption workflows (checkin submission, account activation,
and role invitation acceptance) must perform an initial non-locking lookup to
discover target user IDs, rollback before acquiring locks, and then lock `users`
before locking token or invitation rows to prevent lock-order inversions.
"""

import random
import time
from collections.abc import Callable
from typing import TypeVar

from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, OperationalError

from eventsync.extensions import db
from eventsync.models import (
    AccountActivationToken,
    Checkin,
    CheckinToken,
    CorrectionRequest,
    Event,
    PasswordResetToken,
    Registration,
    RoleInvitation,
    Session,
    User,
    UserRole,
    VolunteerAssignment,
)

T = TypeVar("T")

RETRYABLE_PG_SQLSTATES = {"40P01", "40001"}  # deadlock_detected, serialization_failure


def _is_retryable_db_error(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", None)
    pgcode = getattr(orig, "pgcode", None)
    if pgcode in RETRYABLE_PG_SQLSTATES:
        return True
    msg = str(exc).lower()
    return "deadlock detected" in msg or "could not serialize access" in msg


def run_with_deadlock_retry(fn: Callable[[], T]) -> T:
    """Execute a transactional unit of work with bounded retry on deadlocks/serialization failures."""
    max_retries = current_app.config.get("DB_LOCK_MAX_RETRIES", 3)
    base_ms = current_app.config.get("DB_LOCK_RETRY_BASE_MS", 25)
    attempt = 0
    while True:
        try:
            return fn()
        except (OperationalError, DBAPIError) as exc:
            db.session.rollback()
            if attempt >= max_retries or not _is_retryable_db_error(exc):
                raise
            attempt += 1
            delay_sec = (base_ms * (2 ** (attempt - 1)) + random.uniform(0, base_ms)) / 1000.0
            time.sleep(delay_sec)


def lock_users(user_ids: list[int], *, for_update: bool = False) -> dict[int, User]:
    """Lock User rows in deterministic ascending ID order, refreshing identity map."""
    unique_ids = sorted(set(user_ids))
    if not unique_ids:
        return {}
    stmt = (
        select(User)
        .where(User.id.in_(unique_ids))
        .order_by(User.id.asc())
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    rows = db.session.scalars(stmt).all()
    return {row.id: row for row in rows}


def lock_users_mixed(*, share_ids: list[int], update_ids: list[int]) -> dict[int, User]:
    """Lock multiple User rows in ascending ID order without FOR SHARE -> FOR UPDATE upgrades."""
    update_set = set(update_ids)
    all_ids = sorted(set(share_ids) | update_set)
    result: dict[int, User] = {}
    for uid in all_ids:
        stmt = (
            select(User)
            .where(User.id == uid)
            .with_for_update(read=(uid not in update_set))
            .execution_options(populate_existing=True)
        )
        row = db.session.scalars(stmt).first()
        if row is not None:
            result[uid] = row
    return result


def lock_user_role(user_id: int, role: str, *, for_update: bool = False) -> UserRole | None:
    """Lock active UserRole row for (user_id, role) in ascending ID order."""
    stmt = (
        select(UserRole)
        .where(UserRole.user_id == user_id, UserRole.role == role, UserRole.is_active.is_(True))
        .order_by(UserRole.id.asc())
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_user_roles_by_user(user_id: int, *, role: str | None = None, for_update: bool = True) -> list[UserRole]:
    """Lock active UserRole rows for a user in deterministic ID order."""
    stmt = select(UserRole).where(UserRole.user_id == user_id, UserRole.is_active.is_(True))
    if role is not None:
        stmt = stmt.where(UserRole.role == role)
    stmt = (
        stmt.order_by(UserRole.id.asc())
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return list(db.session.scalars(stmt).all())


def lock_event(event_id: int, *, for_update: bool = False) -> Event | None:
    stmt = (
        select(Event)
        .where(Event.id == event_id)
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_session(session_id: int, *, for_update: bool = False) -> Session | None:
    stmt = (
        select(Session)
        .where(Session.id == session_id)
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_volunteer_assignment(
    volunteer_id: int, session_id: int, *, for_update: bool = False
) -> VolunteerAssignment | None:
    stmt = (
        select(VolunteerAssignment)
        .where(
            VolunteerAssignment.volunteer_id == volunteer_id,
            VolunteerAssignment.session_id == session_id,
            VolunteerAssignment.is_active.is_(True),
        )
        .order_by(VolunteerAssignment.id.asc())
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_volunteer_assignments_for_user(volunteer_id: int, *, for_update: bool = True) -> list[VolunteerAssignment]:
    stmt = (
        select(VolunteerAssignment)
        .where(
            VolunteerAssignment.volunteer_id == volunteer_id,
            VolunteerAssignment.is_active.is_(True),
        )
        .order_by(VolunteerAssignment.id.asc())
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return list(db.session.scalars(stmt).all())


def lock_registration(registration_id: int, *, for_update: bool = True) -> Registration | None:
    stmt = (
        select(Registration)
        .where(Registration.id == registration_id)
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_pending_correction(registration_id: int, *, for_update: bool = True) -> CorrectionRequest | None:
    stmt = (
        select(CorrectionRequest)
        .where(
            CorrectionRequest.registration_id == registration_id,
            CorrectionRequest.status == "pending",
        )
        .order_by(CorrectionRequest.id.asc())
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_correction_by_id(correction_id: int, *, for_update: bool = True) -> CorrectionRequest | None:
    stmt = (
        select(CorrectionRequest)
        .where(CorrectionRequest.id == correction_id)
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_token_by_hash(token_hash: str, *, for_update: bool = True) -> CheckinToken | None:
    stmt = (
        select(CheckinToken)
        .where(CheckinToken.token_hash == token_hash)
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_unused_tokens_for_registration(registration_id: int, *, for_update: bool = True) -> list[CheckinToken]:
    stmt = (
        select(CheckinToken)
        .where(
            CheckinToken.registration_id == registration_id,
            CheckinToken.used_at.is_(None),
            CheckinToken.revoked_at.is_(None),
        )
        .order_by(CheckinToken.id.asc())
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return list(db.session.scalars(stmt).all())


def lock_active_checkin(registration_id: int, *, for_update: bool = True) -> Checkin | None:
    stmt = (
        select(Checkin)
        .where(Checkin.registration_id == registration_id, Checkin.is_active.is_(True))
        .order_by(Checkin.id.asc())
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_checkin_by_id(checkin_id: int, *, for_update: bool = True) -> Checkin | None:
    stmt = (
        select(Checkin)
        .where(Checkin.id == checkin_id)
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_activation_token_by_hash(token_hash: str, *, for_update: bool = True) -> AccountActivationToken | None:
    stmt = (
        select(AccountActivationToken)
        .where(AccountActivationToken.token_hash == token_hash)
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_unused_activation_tokens_for_user(user_id: int, *, for_update: bool = True) -> list[AccountActivationToken]:
    stmt = (
        select(AccountActivationToken)
        .where(
            AccountActivationToken.user_id == user_id,
            AccountActivationToken.used_at.is_(None),
            AccountActivationToken.revoked_at.is_(None),
        )
        .order_by(AccountActivationToken.id.asc())
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return list(db.session.scalars(stmt).all())


def lock_role_invitation_by_id(invitation_id: int, *, for_update: bool = True) -> RoleInvitation | None:
    stmt = (
        select(RoleInvitation)
        .where(RoleInvitation.id == invitation_id)
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_role_invitation_by_hash(token_hash: str, *, for_update: bool = True) -> RoleInvitation | None:
    stmt = (
        select(RoleInvitation)
        .where(RoleInvitation.token_hash == token_hash)
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_password_reset_token_by_hash(token_hash: str, *, for_update: bool = True) -> PasswordResetToken | None:
    stmt = (
        select(PasswordResetToken)
        .where(PasswordResetToken.token_hash == token_hash)
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return db.session.scalars(stmt).first()


def lock_unused_password_reset_tokens_for_user(
    user_id: int, *, for_update: bool = True
) -> list[PasswordResetToken]:
    stmt = (
        select(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user_id,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.revoked_at.is_(None),
        )
        .order_by(PasswordResetToken.id.asc())
        .with_for_update(read=not for_update)
        .execution_options(populate_existing=True)
    )
    return list(db.session.scalars(stmt).all())
