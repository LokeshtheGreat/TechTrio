from __future__ import annotations

from sqlalchemy import func, select, text

from eventsync.auth.security import hash_password, verify_password
from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models import AuditLog, Registration, RoleInvitation, User, UserRole, VolunteerAssignment
from eventsync.models.user import VALID_ROLES
from eventsync.models.types import utcnow
from eventsync.repositories.locks import (
    lock_user_role,
    lock_user_roles_by_user,
    lock_users,
    lock_users_mixed,
    lock_volunteer_assignments_for_user,
    run_with_deadlock_retry,
)
from eventsync.repositories.pagination import paginate_items
from eventsync.services.audit_service import record_accepted_audit, record_rejected_audit
from eventsync.services.outbox_service import enqueue_outbox_event, fanout_committed_outbox_after_commit

_BOOTSTRAP_ADMIN_ADVISORY_LOCK_KEY = 730219481203


def _account_lifecycle_status(user: User) -> str:
    if not user.is_active:
        return "suspended"
    if user.email_verified_at is None:
        return "pending_activation"
    return "active"


def bootstrap_initial_admin(*, email: str, password: str, full_name: str) -> dict:
    """Atomically provision the single initial Administrator account with concurrency protection.

    Uses PostgreSQL transaction advisory lock to serialize concurrent bootstrap CLI attempts.
    Never promotes existing accounts or overwrites passwords.
    """
    normalized_email = email.strip().lower()
    cleaned_name = full_name.strip()
    if not normalized_email or "@" not in normalized_email:
        raise ValueError("A valid email address is required.")
    if not cleaned_name:
        raise ValueError("Full name is required.")
    if len(password) < 12:
        raise ValueError("Administrator password must be at least 12 characters long.")

    try:
        bind = db.session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            db.session.execute(
                select(func.pg_advisory_xact_lock(_BOOTSTRAP_ADMIN_ADVISORY_LOCK_KEY))
            )

        existing_admin = db.session.scalar(
            select(UserRole.id).where(UserRole.role == "admin").limit(1)
        )
        if existing_admin is not None:
            raise RuntimeError("An Administrator account has already been provisioned for this EventSync instance.")

        existing_user = db.session.scalar(
            select(User.id).where(func.lower(User.email) == normalized_email)
        )
        if existing_user is not None:
            raise RuntimeError(
                "An account with this email address already exists. "
                "Initial bootstrap cannot promote existing accounts or overwrite passwords."
            )

        now = utcnow()
        user = User(
            email=normalized_email,
            password_hash=hash_password(password),
            full_name=cleaned_name,
            is_active=True,
            suspended_at=None,
            email_verified_at=now,
            verification_source="admin_bootstrap",
        )
        db.session.add(user)
        db.session.flush()

        db.session.add(UserRole(user_id=user.id, role="admin", is_active=True, assigned_by=None))
        record_accepted_audit(
            actor_user_id=user.id,
            actor_role="admin",
            action="ADMIN_BOOTSTRAP",
            entity_type="user",
            entity_id=user.id,
            new_state={
                "email": user.email,
                "role": "admin",
                "verification_source": "admin_bootstrap",
            },
        )
        db.session.commit()
        return {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "role": "admin",
            "verification_source": user.verification_source,
        }
    except Exception:
        db.session.rollback()
        raise


def promote_existing_initial_admin(
    *,
    email: str,
    password: str,
    required_pg_database: str | None = "eventsync",
) -> dict:
    """Atomically grant the initial 'admin' role to an existing verified, active account.

    Preserves the separate account creation safeguards in `bootstrap_initial_admin`,
    verifies the caller's existing password without modifying credentials, preserves
    all existing roles, serializes under PostgreSQL advisory lock, and records an
    atomic `ADMIN_BOOTSTRAP` audit log entry.
    """
    normalized_email = email.strip().lower()
    if not normalized_email or "@" not in normalized_email:
        raise ValueError("A valid email address is required.")
    if not password:
        raise ValueError("Existing account password is required.")

    try:
        bind = db.session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            current_db = db.session.execute(text("SELECT current_database()")).scalar_one()
            if current_db == "defaultdb":
                raise RuntimeError(
                    "SAFETY GUARD: Refusing Administrator promotion against prohibited database 'defaultdb'."
                )
            if current_db == "eventsync_test" and required_pg_database != "eventsync_test":
                raise RuntimeError(
                    "SAFETY GUARD: Refusing Administrator promotion against test database 'eventsync_test'."
                )
            if required_pg_database is not None and current_db != required_pg_database:
                raise RuntimeError(
                    f"SAFETY GUARD: Refusing Administrator promotion against database '{current_db}'; "
                    f"only '{required_pg_database}' is permitted."
                )
            db.session.execute(
                select(func.pg_advisory_xact_lock(_BOOTSTRAP_ADMIN_ADVISORY_LOCK_KEY))
            )
        elif required_pg_database is not None:
            dialect = bind.dialect.name if bind is not None else "unknown"
            raise RuntimeError(
                f"SAFETY GUARD: Refusing Administrator promotion on dialect '{dialect}'; "
                f"expected PostgreSQL database '{required_pg_database}'."
            )

        existing_admin = db.session.scalar(
            select(UserRole.id).where(UserRole.role == "admin").limit(1)
        )
        if existing_admin is not None:
            raise RuntimeError(
                "An Administrator account has already been provisioned for this EventSync instance."
            )

        matches = list(
            db.session.scalars(
                select(User).where(func.lower(User.email) == normalized_email).order_by(User.id.asc())
            ).all()
        )
        if not matches:
            raise RuntimeError("No EventSync account was found matching this email address.")
        if len(matches) > 1:
            raise RuntimeError("Multiple accounts matched this email address; promotion aborted safely.")

        target_id = matches[0].id
        locked_users = lock_users([target_id], for_update=True)
        target = locked_users.get(target_id)
        if target is None:
            raise RuntimeError("No EventSync account was found matching this email address.")

        locked_roles = lock_user_roles_by_user(target.id, for_update=True)

        # Recheck admin existence after locking target user and role rows
        if (
            db.session.scalar(select(UserRole.id).where(UserRole.role == "admin").limit(1)) is not None
            or any(r.role == "admin" and r.is_active for r in locked_roles)
        ):
            raise RuntimeError(
                "An Administrator account has already been provisioned for this EventSync instance."
            )

        if not target.is_active:
            raise RuntimeError("This account is suspended and cannot be promoted to Administrator.")
        if target.email_verified_at is None:
            raise RuntimeError(
                "This account must complete email verification before Administrator promotion."
            )
        if not verify_password(password, target.password_hash):
            raise RuntimeError("Incorrect password for the target EventSync account.")

        prior_active_roles = sorted({r.role for r in locked_roles if r.is_active})

        db.session.add(UserRole(user_id=target.id, role="admin", is_active=True, assigned_by=None))
        db.session.flush()

        updated_active_roles = sorted(set(prior_active_roles) | {"admin"})
        record_accepted_audit(
            actor_user_id=target.id,
            actor_role="admin",
            action="ADMIN_BOOTSTRAP",
            entity_type="user",
            entity_id=target.id,
            old_state={"active_roles": prior_active_roles},
            new_state={
                "email": target.email,
                "role": "admin",
                "promoted_existing_account": True,
                "active_roles": updated_active_roles,
            },
        )
        db.session.commit()
        return {
            "id": target.id,
            "email": target.email,
            "full_name": target.full_name,
            "role": "admin",
            "active_roles": updated_active_roles,
        }
    except Exception:
        db.session.rollback()
        raise


def list_users(
    *,
    admin_id: int,
    q: str | None = None,
    role: str | None = None,
    status: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    """List all platform user accounts with role, verification, and lifecycle filters."""
    users = db.session.scalars(select(User).order_by(User.created_at.desc(), User.id.desc())).all()
    role_rows = db.session.scalars(select(UserRole).where(UserRole.is_active.is_(True))).all()
    roles_by_user: dict[int, list[str]] = {}
    for row in role_rows:
        roles_by_user.setdefault(row.user_id, []).append(row.role)

    wanted_role = role.strip().lower() if role else None
    wanted_status = status.strip().lower() if status else None
    term = q.strip().lower() if q else None

    items: list[dict] = []
    for u in users:
        active_roles = sorted(roles_by_user.get(u.id, []))
        lifecycle = _account_lifecycle_status(u)
        if wanted_role and wanted_role not in active_roles:
            continue
        if wanted_status and lifecycle != wanted_status:
            continue
        if term and term not in u.email.lower() and term not in u.full_name.lower():
            continue
        items.append(
            {
                "id": u.id,
                "email": u.email,
                "full_name": u.full_name,
                "is_active": u.is_active,
                "is_verified": u.email_verified_at is not None,
                "verification_source": u.verification_source,
                "account_status": lifecycle,
                "email_verified_at": u.email_verified_at.isoformat() if u.email_verified_at else None,
                "suspended_at": u.suspended_at.isoformat() if u.suspended_at else None,
                "active_roles": active_roles,
                "created_at": u.created_at.isoformat(),
            }
        )

    paged, pagination = paginate_items(items, page=page, page_size=page_size)
    return {"users": paged, "pagination": pagination}


def get_user_detail(*, admin_id: int, target_user_id: int) -> dict:
    """Return detailed user profile, role history, invitations, assignments summary, and recent audits."""
    user = db.session.get(User, target_user_id)
    if user is None:
        raise AppError("USER_NOT_FOUND", "User account was not found.", status_code=404)

    role_history_rows = db.session.scalars(
        select(UserRole).where(UserRole.user_id == user.id).order_by(UserRole.assigned_at.desc(), UserRole.id.desc())
    ).all()
    active_roles = sorted(r.role for r in role_history_rows if r.is_active)

    invite_rows = db.session.scalars(
        select(RoleInvitation)
        .where(func.lower(RoleInvitation.email) == user.email.lower())
        .order_by(RoleInvitation.created_at.desc())
    ).all()

    active_assignments_count = (
        db.session.scalar(
            select(func.count(VolunteerAssignment.id)).where(
                VolunteerAssignment.volunteer_id == user.id,
                VolunteerAssignment.is_active.is_(True),
            )
        )
        or 0
    )
    confirmed_regs_count = (
        db.session.scalar(
            select(func.count(Registration.id)).where(
                Registration.participant_id == user.id,
                Registration.status == "confirmed",
            )
        )
        or 0
    )

    audit_rows = db.session.scalars(
        select(AuditLog)
        .where((AuditLog.entity_type.in_(["user", "user_role"]) & (AuditLog.entity_id == user.id)) | (AuditLog.actor_user_id == user.id))
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(20)
    ).all()

    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "is_active": user.is_active,
        "is_verified": user.email_verified_at is not None,
        "verification_source": user.verification_source,
        "account_status": _account_lifecycle_status(user),
        "email_verified_at": user.email_verified_at.isoformat() if user.email_verified_at else None,
        "suspended_at": user.suspended_at.isoformat() if user.suspended_at else None,
        "created_at": user.created_at.isoformat(),
        "updated_at": user.updated_at.isoformat(),
        "active_roles": active_roles,
        "role_history": [
            {
                "id": r.id,
                "role": r.role,
                "is_active": r.is_active,
                "assigned_at": r.assigned_at.isoformat(),
                "assigned_by": r.assigned_by,
                "revoked_at": r.revoked_at.isoformat() if r.revoked_at else None,
            }
            for r in role_history_rows
        ],
        "invitations": [
            {
                "id": inv.id,
                "target_role": inv.target_role,
                "invited_by": inv.invited_by,
                "invited_by_role": inv.invited_by_role,
                "status": inv.status,
                "created_at": inv.created_at.isoformat(),
                "accepted_at": inv.accepted_at.isoformat() if inv.accepted_at else None,
                "revoked_at": inv.revoked_at.isoformat() if inv.revoked_at else None,
            }
            for inv in invite_rows
        ],
        "confirmed_registrations_count": int(confirmed_regs_count),
        "active_volunteer_assignments_count": int(active_assignments_count),
        "recent_audit_logs": [
            {
                "id": log.id,
                "action": log.action,
                "actor_user_id": log.actor_user_id,
                "actor_role": log.actor_role,
                "entity_type": log.entity_type,
                "entity_id": log.entity_id,
                "result": log.result,
                "reason_code": log.reason_code,
                "created_at": log.created_at.isoformat(),
            }
            for log in audit_rows
        ],
    }


def suspend_user_account(*, admin_id: int, target_user_id: int) -> dict:
    """Administrator-only account suspension maintaining is_active/suspended_at & last-admin invariants."""
    if admin_id == target_user_id:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=admin_id,
            actor_role="admin",
            action="USER_SUSPEND",
            entity_type="user",
            entity_id=target_user_id,
            reason_code="CANNOT_SUSPEND_SELF",
        )
        raise AppError("CANNOT_SUSPEND_SELF", "You cannot suspend your own account.", status_code=409)

    def _tx() -> dict:
        locked = lock_users_mixed(share_ids=[admin_id], update_ids=[target_user_id])
        actor = locked.get(admin_id)
        if actor is None or not actor.is_active or actor.email_verified_at is None:
            raise AppError("ACCOUNT_INACTIVE", "Acting administrator account is unavailable.", status_code=401)
        # Lock active 'admin' roles once in deterministic ASC order (no FOR SHARE -> FOR UPDATE upgrade)
        all_active_admins = list(
            db.session.scalars(
                select(UserRole)
                .where(UserRole.role == "admin", UserRole.is_active.is_(True))
                .order_by(UserRole.id.asc())
                .with_for_update()
            ).all()
        )
        active_admin_user_ids = {r.user_id for r in all_active_admins}
        if admin_id not in active_admin_user_ids:
            raise AppError("FORBIDDEN", "Administrator access is required.", status_code=403)

        target = locked.get(target_user_id)
        if target is None:
            raise AppError("USER_NOT_FOUND", "User account was not found.", status_code=404)

        if not target.is_active:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=admin_id,
                actor_role="admin",
                action="USER_SUSPEND",
                entity_type="user",
                entity_id=target_user_id,
                reason_code="ACCOUNT_ALREADY_SUSPENDED",
            )
            raise AppError("ACCOUNT_ALREADY_SUSPENDED", "This account is already suspended.", status_code=409)

        if target_user_id in active_admin_user_ids and len(active_admin_user_ids) <= 1:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=admin_id,
                actor_role="admin",
                action="USER_SUSPEND",
                entity_type="user",
                entity_id=target_user_id,
                reason_code="LAST_ADMIN_PROTECTED",
            )
            raise AppError(
                "LAST_ADMIN_PROTECTED",
                "Cannot suspend the last remaining active Administrator account.",
                status_code=409,
            )

        now = utcnow()
        old_suspended = target.suspended_at
        target.is_active = False
        target.suspended_at = now

        # Revoke active session volunteer assignments immediately while preserving role & registration history
        assignments = lock_volunteer_assignments_for_user(target_user_id, for_update=True)
        for a in assignments:
            a.is_active = False
            a.revoked_at = now
            enqueue_outbox_event(
                event_type="volunteer.assignment_revoked",
                aggregate_type="volunteer_assignment",
                aggregate_id=a.id,
                scope_session_id=a.session_id,
                payload={"volunteer_id": target_user_id, "session_id": a.session_id, "reason": "account_suspended"},
            )

        record_accepted_audit(
            actor_user_id=admin_id,
            actor_role="admin",
            action="USER_SUSPEND",
            entity_type="user",
            entity_id=target_user_id,
            old_state={
                "is_active": True,
                "suspended_at": old_suspended.isoformat() if old_suspended else None,
            },
            new_state={"is_active": False, "suspended_at": now.isoformat()},
        )
        db.session.commit()
        return {
            "id": target.id,
            "email": target.email,
            "is_active": target.is_active,
            "suspended_at": target.suspended_at.isoformat(),
            "account_status": _account_lifecycle_status(target),
        }

    result = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return result


def reactivate_user_account(*, admin_id: int, target_user_id: int) -> dict:
    """Re-enable a suspended user account without altering email_verified_at or restoring revoked roles."""
    def _tx() -> dict:
        locked = lock_users_mixed(share_ids=[admin_id], update_ids=[target_user_id])
        actor = locked.get(admin_id)
        if actor is None or not actor.is_active or actor.email_verified_at is None:
            raise AppError("ACCOUNT_INACTIVE", "Acting administrator account is unavailable.", status_code=401)
        if lock_user_role(admin_id, "admin", for_update=False) is None:
            raise AppError("FORBIDDEN", "Administrator access is required.", status_code=403)

        target = locked.get(target_user_id)
        if target is None:
            raise AppError("USER_NOT_FOUND", "User account was not found.", status_code=404)

        if target.is_active:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=admin_id,
                actor_role="admin",
                action="USER_REACTIVATE",
                entity_type="user",
                entity_id=target_user_id,
                reason_code="ACCOUNT_ALREADY_ACTIVE",
            )
            raise AppError("ACCOUNT_ALREADY_ACTIVE", "This account is already active.", status_code=409)

        old_suspended = target.suspended_at
        target.is_active = True
        target.suspended_at = None

        record_accepted_audit(
            actor_user_id=admin_id,
            actor_role="admin",
            action="USER_REACTIVATE",
            entity_type="user",
            entity_id=target_user_id,
            old_state={
                "is_active": False,
                "suspended_at": old_suspended.isoformat() if old_suspended else None,
            },
            new_state={"is_active": True, "suspended_at": None},
        )
        db.session.commit()
        return {
            "id": target.id,
            "email": target.email,
            "is_active": target.is_active,
            "suspended_at": None,
            "account_status": _account_lifecycle_status(target),
        }

    return run_with_deadlock_retry(_tx)


def revoke_user_role(*, admin_id: int, target_user_id: int, role: str) -> dict:
    """Administrator-only global role revocation with self-lockout and last-admin protection."""
    cleaned_role = (role or "").strip().lower()
    if cleaned_role not in VALID_ROLES:
        raise AppError("VALIDATION_ERROR", "Invalid workspace role specified.", status_code=422)

    if admin_id == target_user_id and cleaned_role == "admin":
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=admin_id,
            actor_role="admin",
            action="USER_ROLE_REVOKE",
            entity_type="user_role",
            entity_id=target_user_id,
            reason_code="CANNOT_REVOKE_OWN_ADMIN_ROLE",
            new_state={"role": cleaned_role},
        )
        raise AppError(
            "CANNOT_REVOKE_OWN_ADMIN_ROLE",
            "You cannot remove your own Administrator role.",
            status_code=409,
        )

    def _tx() -> dict:
        users = lock_users([admin_id, target_user_id], for_update=False)
        actor = users.get(admin_id)
        target = users.get(target_user_id)
        if actor is None or not actor.is_active or actor.email_verified_at is None:
            raise AppError("ACCOUNT_INACTIVE", "Acting administrator account is unavailable.", status_code=401)
        if target is None:
            raise AppError("USER_NOT_FOUND", "User account was not found.", status_code=404)

        if cleaned_role == "admin":
            all_active_admins = list(
                db.session.scalars(
                    select(UserRole)
                    .where(UserRole.role == "admin", UserRole.is_active.is_(True))
                    .order_by(UserRole.id.asc())
                    .with_for_update()
                ).all()
            )
            if not any(r.user_id == admin_id for r in all_active_admins):
                raise AppError("FORBIDDEN", "Administrator access is required.", status_code=403)
            target_roles = [r for r in all_active_admins if r.user_id == target_user_id]
            if not target_roles:
                db.session.rollback()
                raise AppError("ROLE_NOT_FOUND", "This user does not hold an active assignment for that role.", status_code=404)
            if len(all_active_admins) <= 1:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=admin_id,
                    actor_role="admin",
                    action="USER_ROLE_REVOKE",
                    entity_type="user_role",
                    entity_id=target_roles[0].id,
                    reason_code="LAST_ADMIN_PROTECTED",
                )
                raise AppError(
                    "LAST_ADMIN_PROTECTED",
                    "Cannot revoke the last remaining active Administrator role.",
                    status_code=409,
                )
        else:
            if lock_user_role(admin_id, "admin", for_update=False) is None:
                raise AppError("FORBIDDEN", "Administrator access is required.", status_code=403)
            target_roles = lock_user_roles_by_user(target_user_id, role=cleaned_role, for_update=True)
            if not target_roles:
                db.session.rollback()
                raise AppError("ROLE_NOT_FOUND", "This user does not hold an active assignment for that role.", status_code=404)

        now = utcnow()
        revoked_row = target_roles[0]
        revoked_row.is_active = False
        revoked_row.revoked_at = now

        if cleaned_role == "volunteer":
            assignments = lock_volunteer_assignments_for_user(target_user_id, for_update=True)
            for a in assignments:
                a.is_active = False
                a.revoked_at = now
                enqueue_outbox_event(
                    event_type="volunteer.assignment_revoked",
                    aggregate_type="volunteer_assignment",
                    aggregate_id=a.id,
                    scope_session_id=a.session_id,
                    payload={"volunteer_id": target_user_id, "session_id": a.session_id, "reason": "role_revoked"},
                )

        record_accepted_audit(
            actor_user_id=admin_id,
            actor_role="admin",
            action="USER_ROLE_REVOKE",
            entity_type="user_role",
            entity_id=revoked_row.id,
            old_state={"user_id": target_user_id, "role": cleaned_role, "is_active": True},
            new_state={"user_id": target_user_id, "role": cleaned_role, "is_active": False},
        )
        db.session.commit()
        return {
            "id": revoked_row.id,
            "user_id": target_user_id,
            "role": cleaned_role,
            "is_active": False,
            "revoked_at": now.isoformat(),
        }

    result = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return result


def list_platform_audit_logs(
    *,
    admin_id: int,
    actor_user_id: int | None = None,
    actor_role: str | None = None,
    entity_type: str | None = None,
    action: str | None = None,
    result: str | None = None,
    limit: int = 100,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    """List unfiltered platform audit logs for authenticated Administrators."""
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    if actor_user_id is not None:
        stmt = stmt.where(AuditLog.actor_user_id == actor_user_id)
    if actor_role:
        stmt = stmt.where(AuditLog.actor_role == actor_role.strip().lower())
    if entity_type:
        stmt = stmt.where(AuditLog.entity_type == entity_type.strip().lower())
    if action:
        stmt = stmt.where(AuditLog.action == action.strip().upper())
    if result:
        stmt = stmt.where(AuditLog.result == result.strip().lower())

    def _ser(r: AuditLog) -> dict:
        return {
            "id": r.id,
            "actor_user_id": r.actor_user_id,
            "actor_role": r.actor_role,
            "action": r.action,
            "entity_type": r.entity_type,
            "entity_id": r.entity_id,
            "result": r.result,
            "reason_code": r.reason_code,
            "old_state": r.old_state,
            "new_state": r.new_state,
            "created_at": r.created_at.isoformat(),
        }

    if page is None and page_size is None:
        eff_limit = max(1, min(limit, 500))
        rows = db.session.scalars(stmt.limit(eff_limit)).all()
        serialized = [_ser(r) for r in rows]
        return {
            "audit_logs": serialized,
            "pagination": {
                "page": 1,
                "page_size": max(1, len(serialized)) if serialized else eff_limit,
                "total": len(serialized),
                "total_pages": 1 if serialized else 0,
            },
        }

    all_rows = db.session.scalars(stmt).all()
    paged_rows, pagination = paginate_items(list(all_rows), page=page, page_size=page_size)
    return {"audit_logs": [_ser(r) for r in paged_rows], "pagination": pagination}
