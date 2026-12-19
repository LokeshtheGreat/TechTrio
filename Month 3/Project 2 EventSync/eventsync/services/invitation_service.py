from __future__ import annotations

from datetime import datetime, timedelta, timezone

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from eventsync.auth.security import ensure_csrf_token, generate_opaque_token, hash_token
from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models import INVITABLE_ROLES, RoleInvitation, User, UserRole
from eventsync.models.types import utcnow
from eventsync.repositories.locks import (
    lock_role_invitation_by_hash,
    lock_role_invitation_by_id,
    lock_user_role,
    lock_user_roles_by_user,
    lock_users,
    lock_users_mixed,
    run_with_deadlock_retry,
)
from eventsync.repositories.pagination import paginate_items
from eventsync.services.audit_service import record_accepted_audit, record_rejected_audit
from eventsync.services.email_service import send_role_invitation_email

_ALLOWED_INVITE_MATRIX: dict[str, tuple[str, ...]] = {
    "admin": ("organizer", "volunteer"),
    "organizer": ("volunteer",),
}


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _role_display(role: str) -> str:
    if role == "organizer":
        return "Organizer"
    if role == "volunteer":
        return "Volunteer Checker"
    if role == "admin":
        return "Administrator"
    return "Participant"


def serialize_invitation(inv: RoleInvitation, *, inviter_name: str | None = None) -> dict:
    effective_status = inv.status
    if effective_status == "pending" and _as_utc(inv.expires_at) <= utcnow():
        effective_status = "expired"
    if inviter_name is None:
        inviter = db.session.get(User, inv.invited_by)
        inviter_name = inviter.full_name if inviter else _role_display(inv.invited_by_role)
    return {
        "id": inv.id,
        "email": inv.email,
        "target_role": inv.target_role,
        "invited_by": inv.invited_by,
        "invited_by_role": inv.invited_by_role,
        "inviter_name": inviter_name,
        "status": effective_status,
        "expires_at": inv.expires_at.isoformat(),
        "accepted_user_id": inv.accepted_user_id,
        "accepted_at": inv.accepted_at.isoformat() if inv.accepted_at else None,
        "revoked_at": inv.revoked_at.isoformat() if inv.revoked_at else None,
        "resent_count": inv.resent_count,
        "last_resent_at": inv.last_resent_at.isoformat() if inv.last_resent_at else None,
        "created_at": inv.created_at.isoformat(),
    }


def _invite_ttl_hours() -> int:
    hours = current_app.config.get("ROLE_INVITE_TTL_HOURS") or current_app.config.get("VOLUNTEER_INVITE_TTL_HOURS") or 72
    return int(hours)


def is_inviter_still_authorized(inv: RoleInvitation) -> bool:
    """Verify the invitation issuer remains active, verified, and holds the issuing role."""
    inviter = db.session.get(User, inv.invited_by)
    if inviter is None or not inviter.is_active or inviter.email_verified_at is None:
        return False
    active_role_id = db.session.scalar(
        select(UserRole.id).where(
            UserRole.user_id == inviter.id,
            UserRole.role == inv.invited_by_role,
            UserRole.is_active.is_(True),
        )
    )
    return active_role_id is not None


def _invitation_rejection_reason(
    inv: RoleInvitation,
    *,
    now: datetime,
    target_email: str | None = None,
    current_roles: set[str] | None = None,
) -> tuple[str, str, int] | None:
    """Validate lifecycle state, email ownership, role eligibility, and inviter authorization."""
    if inv.target_role not in INVITABLE_ROLES:
        return ("FORBIDDEN", "This invitation role is not permitted.", 403)
    if target_email is not None and inv.email.lower() != target_email.strip().lower():
        return (
            "EMAIL_MISMATCH",
            "This invitation was sent to a different email address.",
            403,
        )
    if inv.status == "accepted":
        return ("INVITATION_ALREADY_ACCEPTED", "This invitation has already been accepted.", 409)
    if inv.status == "revoked":
        return (
            "INVITATION_REVOKED",
            "This invitation has been cancelled by its sender and can no longer be accepted.",
            409,
        )
    if inv.status == "expired" or _as_utc(inv.expires_at) <= now:
        return ("INVITATION_EXPIRED", "This invitation has expired.", 410)
    if not is_inviter_still_authorized(inv):
        return (
            "INVITER_UNAUTHORIZED",
            "This invitation is no longer active because the sender's permissions changed.",
            403,
        )
    if current_roles is not None and inv.target_role in current_roles:
        return (
            "ROLE_ALREADY_ACTIVE",
            f"Your account already holds the {_role_display(inv.target_role)} role.",
            409,
        )
    return None


def validate_invitation_for_signup(*, raw_token: str, normalized_email: str) -> RoleInvitation:
    """Validate a raw invitation token prior to binding it to a newly registered account."""
    digest = hash_token(raw_token)
    inv = db.session.scalar(select(RoleInvitation).where(RoleInvitation.token_hash == digest))
    if inv is None:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=None,
            actor_role="participant",
            action="ROLE_INVITE_SIGNUP_BIND",
            entity_type="role_invitation",
            reason_code="INVALID_INVITATION_TOKEN",
            new_state={"email": normalized_email},
        )
        raise AppError("INVALID_INVITATION_TOKEN", "This invitation link is invalid.", status_code=400)

    rejection = _invitation_rejection_reason(inv, now=utcnow(), target_email=normalized_email)
    if rejection is not None:
        code, message, status_code = rejection
        inv_id = inv.id
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=None,
            actor_role="participant",
            action="ROLE_INVITE_SIGNUP_BIND",
            entity_type="role_invitation",
            entity_id=inv_id,
            reason_code=code,
            new_state={"email": normalized_email},
        )
        raise AppError(code, message, status_code=status_code)
    return inv


def complete_bound_invitation_during_activation(
    *,
    user: User,
    current_roles: set[str],
    inv: RoleInvitation | None,
    now: datetime,
) -> tuple[dict, dict | None]:
    """Complete or safely reject a signup-bound invitation during atomic email verification.

    Returns (invitation_outcome_payload, deferred_rejected_audit_kwargs).
    """
    if inv is None:
        return (
            {
                "status": "error",
                "code": "INVALID_INVITATION_TOKEN",
                "message": "The associated invitation could not be found.",
            },
            {
                "actor_user_id": user.id,
                "actor_role": "participant",
                "action": "ROLE_INVITE_ACCEPT",
                "entity_type": "role_invitation",
                "reason_code": "INVALID_INVITATION_TOKEN",
            },
        )

    actor_role_for_audit = "participant"
    rejection = _invitation_rejection_reason(
        inv,
        now=now,
        target_email=user.email,
        current_roles=current_roles,
    )
    if rejection is not None:
        code, message, _ = rejection
        if code == "INVITATION_EXPIRED" and inv.status == "pending":
            inv.status = "expired"
        return (
            {
                "status": "error",
                "code": code,
                "message": message,
                "target_role": inv.target_role,
            },
            {
                "actor_user_id": user.id,
                "actor_role": actor_role_for_audit,
                "action": "ROLE_INVITE_ACCEPT",
                "entity_type": "role_invitation",
                "entity_id": inv.id,
                "reason_code": code,
            },
        )

    db.session.add(
        UserRole(
            user_id=user.id,
            role=inv.target_role,
            is_active=True,
            assigned_by=inv.invited_by,
        )
    )
    inv.status = "accepted"
    inv.accepted_user_id = user.id
    inv.accepted_at = now
    db.session.flush()

    updated_roles = sorted(current_roles | {inv.target_role})
    record_accepted_audit(
        actor_user_id=user.id,
        actor_role=actor_role_for_audit,
        action="ROLE_INVITE_ACCEPT",
        entity_type="role_invitation",
        entity_id=inv.id,
        old_state={"active_roles": sorted(current_roles)},
        new_state={"target_role": inv.target_role, "active_roles": updated_roles, "via": "account_activation"},
    )
    return (
        {
            "status": "accepted",
            "target_role": inv.target_role,
            "active_roles": updated_roles,
            "message": f"{_role_display(inv.target_role)} access has been added to your account.",
        },
        None,
    )


def create_role_invitation(
    *,
    inviter_id: int,
    acting_role: str,
    email: str,
    target_role: str,
) -> dict:
    """Create a single-use hashed invitation enforcing the server-side role invitation matrix."""
    normalized_email = email.strip().lower()
    cleaned_target_role = (target_role or "").strip().lower()

    if cleaned_target_role == "admin":
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=inviter_id,
            actor_role=acting_role,
            action="ROLE_INVITE",
            entity_type="role_invitation",
            reason_code="ADMIN_INVITE_FORBIDDEN",
            new_state={"email": normalized_email, "target_role": cleaned_target_role},
        )
        raise AppError("FORBIDDEN", "Administrator access cannot be granted through invitations.", status_code=403)

    if cleaned_target_role not in INVITABLE_ROLES:
        raise AppError("VALIDATION_ERROR", "Please select a valid role to invite.", status_code=422)

    allowed_targets = _ALLOWED_INVITE_MATRIX.get(acting_role, ())
    if cleaned_target_role not in allowed_targets:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=inviter_id,
            actor_role=acting_role,
            action="ROLE_INVITE",
            entity_type="role_invitation",
            reason_code="INVITER_ROLE_FORBIDDEN",
            new_state={"email": normalized_email, "target_role": cleaned_target_role},
        )
        raise AppError(
            "FORBIDDEN",
            f"{_role_display(acting_role)} accounts cannot invite {_role_display(cleaned_target_role)} users.",
            status_code=403,
        )

    ttl_hours = _invite_ttl_hours()

    def _tx() -> tuple[dict, str, str, str]:
        # Non-locking pre-lookup so users are always locked in deterministic ascending ID order
        target_lookup = db.session.scalar(select(User.id).where(func.lower(User.email) == normalized_email))
        db.session.rollback()

        user_ids = [inviter_id] + ([target_lookup] if target_lookup is not None else [])
        locked_users = lock_users(user_ids, for_update=False)
        inviter = locked_users.get(inviter_id)
        if inviter is None or not inviter.is_active:
            raise AppError("ACCOUNT_INACTIVE", "Your account is inactive.", status_code=401)
        if inviter.email_verified_at is None:
            raise AppError("ACCOUNT_NOT_ACTIVATED", "Please activate your account before sending invitations.", status_code=403)
        if lock_user_role(inviter_id, acting_role, for_update=False) is None:
            raise AppError("FORBIDDEN", "You no longer hold the required role for this action.", status_code=403)

        target_user = locked_users.get(target_lookup) if target_lookup is not None else None
        if target_user is not None:
            if not target_user.is_active:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=inviter_id,
                    actor_role=acting_role,
                    action="ROLE_INVITE",
                    entity_type="role_invitation",
                    reason_code="TARGET_ACCOUNT_INACTIVE",
                    new_state={"email": normalized_email, "target_role": cleaned_target_role},
                )
                raise AppError(
                    "ACCOUNT_INACTIVE",
                    "This account is currently disabled and cannot receive a role invitation.",
                    status_code=409,
                )
            existing_role = lock_user_role(target_user.id, cleaned_target_role, for_update=False)
            if existing_role is not None:
                db.session.rollback()
                err_code = "ALREADY_VOLUNTEER" if cleaned_target_role == "volunteer" else "ROLE_ALREADY_ACTIVE"
                record_rejected_audit(
                    actor_user_id=inviter_id,
                    actor_role=acting_role,
                    action="ROLE_INVITE",
                    entity_type="role_invitation",
                    reason_code=err_code,
                    new_state={"email": normalized_email, "target_role": cleaned_target_role},
                )
                raise AppError(
                    err_code,
                    f"This user already holds an active {_role_display(cleaned_target_role)} role.",
                    status_code=409,
                )

        now = utcnow()
        stale_pending = db.session.scalars(
            select(RoleInvitation)
            .where(
                func.lower(RoleInvitation.email) == normalized_email,
                RoleInvitation.target_role == cleaned_target_role,
                RoleInvitation.status == "pending",
            )
            .order_by(RoleInvitation.id.asc())
            .with_for_update()
        ).first()
        if stale_pending is not None:
            if _as_utc(stale_pending.expires_at) <= now:
                stale_pending.status = "expired"
                db.session.flush()
            else:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=inviter_id,
                    actor_role=acting_role,
                    action="ROLE_INVITE",
                    entity_type="role_invitation",
                    entity_id=stale_pending.id,
                    reason_code="INVITATION_ALREADY_PENDING",
                )
                raise AppError(
                    "INVITATION_ALREADY_PENDING",
                    f"A pending {_role_display(cleaned_target_role)} invitation already exists for this email address.",
                    status_code=409,
                )

        raw_token = generate_opaque_token()
        inv = RoleInvitation(
            email=normalized_email,
            target_role=cleaned_target_role,
            invited_by=inviter_id,
            invited_by_role=acting_role,
            token_hash=hash_token(raw_token),
            status="pending",
            expires_at=now + timedelta(hours=ttl_hours),
            resent_count=0,
            last_resent_at=None,
            created_at=now,
        )
        db.session.add(inv)
        try:
            db.session.flush()
        except IntegrityError as exc:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=inviter_id,
                actor_role=acting_role,
                action="ROLE_INVITE",
                entity_type="role_invitation",
                reason_code="INVITATION_ALREADY_PENDING",
            )
            raise AppError(
                "INVITATION_ALREADY_PENDING",
                f"A pending {_role_display(cleaned_target_role)} invitation already exists for this email address.",
                status_code=409,
            ) from exc

        record_accepted_audit(
            actor_user_id=inviter_id,
            actor_role=acting_role,
            action="ROLE_INVITE",
            entity_type="role_invitation",
            entity_id=inv.id,
            new_state={
                "email": normalized_email,
                "target_role": cleaned_target_role,
                "invited_by_role": acting_role,
                "expires_at": inv.expires_at.isoformat(),
            },
        )
        inviter_name = inviter.full_name
        recipient_name = target_user.full_name if target_user is not None else None
        expires_iso = inv.expires_at.isoformat()
        payload = serialize_invitation(inv, inviter_name=inviter_name)
        db.session.commit()
        return payload, raw_token, inviter_name, recipient_name, expires_iso

    payload, raw_token, inviter_name, recipient_name, expires_iso = run_with_deadlock_retry(_tx)
    delivery = send_role_invitation_email(
        recipient=normalized_email,
        target_role=cleaned_target_role,
        inviter_name=inviter_name,
        inviter_role_label=_role_display(acting_role),
        raw_token=raw_token,
        expires_at_iso=expires_iso,
        recipient_name=recipient_name,
    )
    payload["email_accepted"] = delivery.accepted
    payload["email_delivery_status"] = delivery.status
    return payload


def list_invitations(
    *,
    acting_role: str,
    actor_id: int,
    target_role: str | None = None,
    status: str | None = None,
    inviter_id: int | None = None,
    q: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    """List role invitations respecting strict organizer vs administrator scope."""
    stmt = select(RoleInvitation).order_by(RoleInvitation.created_at.desc(), RoleInvitation.id.desc())
    if acting_role == "organizer":
        stmt = stmt.where(
            RoleInvitation.invited_by == actor_id,
            RoleInvitation.target_role == "volunteer",
        )
    elif acting_role == "admin":
        if target_role:
            stmt = stmt.where(RoleInvitation.target_role == target_role.strip().lower())
        if inviter_id is not None:
            stmt = stmt.where(RoleInvitation.invited_by == inviter_id)
    else:
        raise AppError("FORBIDDEN", "You are not authorized to view invitations.", status_code=403)

    rows = db.session.scalars(stmt).all()
    inviter_ids = {r.invited_by for r in rows}
    inviter_names: dict[int, str] = {}
    if inviter_ids:
        inviter_rows = db.session.execute(select(User.id, User.full_name).where(User.id.in_(inviter_ids))).all()
        inviter_names = {uid: name for uid, name in inviter_rows}

    items = [serialize_invitation(r, inviter_name=inviter_names.get(r.invited_by)) for r in rows]
    if status:
        wanted = status.strip().lower()
        items = [i for i in items if i["status"] == wanted]
    if q:
        term = q.strip().lower()
        items = [i for i in items if term in i["email"].lower() or term in (i["inviter_name"] or "").lower()]
    paged, pagination = paginate_items(items, page=page, page_size=page_size)
    return {"invitations": paged, "pagination": pagination}


def get_invitation_detail(*, acting_role: str, actor_id: int, invitation_id: int) -> dict:
    inv = db.session.get(RoleInvitation, invitation_id)
    if inv is None:
        raise AppError("INVITATION_NOT_FOUND", "Invitation was not found.", status_code=404)
    if acting_role == "organizer":
        if inv.invited_by != actor_id or inv.target_role != "volunteer":
            raise AppError("FORBIDDEN", "You can only inspect Volunteer Checker invitations you sent.", status_code=403)
    elif acting_role != "admin":
        raise AppError("FORBIDDEN", "You are not authorized to view this invitation.", status_code=403)
    return serialize_invitation(inv)


def resend_invitation(*, actor_id: int, acting_role: str, invitation_id: int) -> dict:
    """Rotate token and extend expiry on an eligible pending or expired invitation."""
    ttl_hours = _invite_ttl_hours()

    def _tx() -> tuple[dict, str, str, str, str, str | None, str]:
        inv_lookup = db.session.get(RoleInvitation, invitation_id)
        if inv_lookup is None:
            raise AppError("INVITATION_NOT_FOUND", "Invitation was not found.", status_code=404)
        target_lookup = db.session.scalar(select(User.id).where(func.lower(User.email) == inv_lookup.email.lower()))
        db.session.rollback()

        user_ids = [actor_id] + ([target_lookup] if target_lookup is not None else [])
        locked_users = lock_users(user_ids, for_update=False)
        actor = locked_users.get(actor_id)
        if actor is None or not actor.is_active:
            raise AppError("ACCOUNT_INACTIVE", "Your account is inactive.", status_code=401)
        if actor.email_verified_at is None:
            raise AppError("ACCOUNT_NOT_ACTIVATED", "Please activate your account first.", status_code=403)
        if lock_user_role(actor_id, acting_role, for_update=False) is None:
            raise AppError("FORBIDDEN", "You no longer hold the required role for this action.", status_code=403)

        inv = lock_role_invitation_by_id(invitation_id, for_update=True)
        if inv is None:
            raise AppError("INVITATION_NOT_FOUND", "Invitation was not found.", status_code=404)

        if acting_role == "organizer":
            if inv.invited_by != actor_id or inv.target_role != "volunteer":
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=actor_id,
                    actor_role=acting_role,
                    action="ROLE_INVITE_RESEND",
                    entity_type="role_invitation",
                    entity_id=inv.id,
                    reason_code="FORBIDDEN",
                )
                raise AppError("FORBIDDEN", "You can only resend Volunteer Checker invitations you sent.", status_code=403)
        elif acting_role != "admin":
            raise AppError("FORBIDDEN", "You are not authorized to resend invitations.", status_code=403)

        if inv.status in ("accepted", "revoked"):
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=actor_id,
                actor_role=acting_role,
                action="ROLE_INVITE_RESEND",
                entity_type="role_invitation",
                entity_id=inv.id,
                reason_code=f"INVITATION_{inv.status.upper()}",
            )
            raise AppError(
                "INVITATION_NOT_RESENDABLE",
                f"This invitation has already been {inv.status} and cannot be resent.",
                status_code=409,
            )

        target_user = locked_users.get(target_lookup) if target_lookup is not None else None
        if target_user is not None:
            if not target_user.is_active:
                raise AppError("ACCOUNT_INACTIVE", "This user account is suspended.", status_code=409)
            if lock_user_role(target_user.id, inv.target_role, for_update=False) is not None:
                raise AppError(
                    "ROLE_ALREADY_ACTIVE",
                    f"This user already holds an active {_role_display(inv.target_role)} role.",
                    status_code=409,
                )

        now = utcnow()
        old_status = inv.status
        raw_token = generate_opaque_token()
        inv.token_hash = hash_token(raw_token)
        inv.status = "pending"
        inv.expires_at = now + timedelta(hours=ttl_hours)
        inv.resent_count = int(inv.resent_count or 0) + 1
        inv.last_resent_at = now

        record_accepted_audit(
            actor_user_id=actor_id,
            actor_role=acting_role,
            action="ROLE_INVITE_RESEND",
            entity_type="role_invitation",
            entity_id=inv.id,
            old_state={"status": old_status},
            new_state={
                "status": "pending",
                "resent_count": inv.resent_count,
                "expires_at": inv.expires_at.isoformat(),
            },
        )
        inviter = db.session.get(User, inv.invited_by)
        inviter_name = inviter.full_name if inviter else _role_display(inv.invited_by_role)
        recipient_name = target_user.full_name if target_user is not None else None
        payload = serialize_invitation(inv, inviter_name=inviter_name)
        recipient = inv.email
        target_role = inv.target_role
        sender_name = actor.full_name
        expires_iso = inv.expires_at.isoformat()
        db.session.commit()
        return payload, raw_token, recipient, target_role, sender_name, recipient_name, expires_iso

    payload, raw_token, recipient, target_role, sender_name, recipient_name, expires_iso = run_with_deadlock_retry(_tx)
    delivery = send_role_invitation_email(
        recipient=recipient,
        target_role=target_role,
        inviter_name=sender_name,
        inviter_role_label=_role_display(acting_role),
        raw_token=raw_token,
        expires_at_iso=expires_iso,
        recipient_name=recipient_name,
    )
    payload["email_accepted"] = delivery.accepted
    payload["email_delivery_status"] = delivery.status
    return payload


def revoke_invitation(*, actor_id: int, acting_role: str, invitation_id: int) -> dict:
    def _tx() -> dict:
        users = lock_users([actor_id], for_update=False)
        actor = users.get(actor_id)
        if actor is None or not actor.is_active:
            raise AppError("ACCOUNT_INACTIVE", "Your account is inactive.", status_code=401)
        if actor.email_verified_at is None:
            raise AppError("ACCOUNT_NOT_ACTIVATED", "Please activate your account first.", status_code=403)
        if lock_user_role(actor_id, acting_role, for_update=False) is None:
            raise AppError("FORBIDDEN", "You no longer hold the required role for this action.", status_code=403)

        inv = lock_role_invitation_by_id(invitation_id, for_update=True)
        if inv is None:
            raise AppError("INVITATION_NOT_FOUND", "Invitation was not found.", status_code=404)

        if acting_role == "organizer":
            if inv.invited_by != actor_id or inv.target_role != "volunteer":
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=actor_id,
                    actor_role=acting_role,
                    action="ROLE_INVITE_REVOKE",
                    entity_type="role_invitation",
                    entity_id=inv.id,
                    reason_code="FORBIDDEN",
                )
                raise AppError("FORBIDDEN", "You can only revoke Volunteer Checker invitations you sent.", status_code=403)
        elif acting_role != "admin":
            raise AppError("FORBIDDEN", "You are not authorized to revoke invitations.", status_code=403)

        if inv.status != "pending":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=actor_id,
                actor_role=acting_role,
                action="ROLE_INVITE_REVOKE",
                entity_type="role_invitation",
                entity_id=inv.id,
                reason_code="INVITATION_NOT_PENDING",
            )
            raise AppError("INVITATION_NOT_PENDING", f"This invitation has already been {inv.status}.", status_code=409)

        now = utcnow()
        inv.status = "revoked"
        inv.revoked_at = now
        record_accepted_audit(
            actor_user_id=actor_id,
            actor_role=acting_role,
            action="ROLE_INVITE_REVOKE",
            entity_type="role_invitation",
            entity_id=inv.id,
            old_state={"status": "pending"},
            new_state={"status": "revoked", "target_role": inv.target_role},
        )
        payload = serialize_invitation(inv)
        db.session.commit()
        return payload

    return run_with_deadlock_retry(_tx)


def preview_invitation(
    raw_token: str,
    *,
    authenticated_user_id: int | None = None,
    expected_target_role: str | None = None,
) -> dict:
    """Safely preview a pending, unexpired invitation without leaking unauthorized details."""
    digest = hash_token(raw_token)
    inv = db.session.scalar(select(RoleInvitation).where(RoleInvitation.token_hash == digest))
    if inv is None:
        raise AppError("INVALID_INVITATION_TOKEN", "This invitation link is invalid.", status_code=400)
    if expected_target_role and inv.target_role != expected_target_role:
        raise AppError("FORBIDDEN", "This invitation link must be opened on the unified invitation page.", status_code=403)
    if inv.status == "revoked":
        raise AppError("INVITATION_REVOKED", "This invitation has been cancelled by its sender.", status_code=409)
    if inv.status == "accepted":
        raise AppError("INVITATION_ALREADY_ACCEPTED", "This invitation has already been accepted.", status_code=409)
    if inv.status == "expired" or _as_utc(inv.expires_at) <= utcnow():
        raise AppError("INVITATION_EXPIRED", "This invitation has expired.", status_code=410)

    if authenticated_user_id is not None:
        auth_user = db.session.get(User, authenticated_user_id)
        if auth_user is not None and auth_user.email.lower() != inv.email.lower():
            raise AppError(
                "EMAIL_MISMATCH",
                "You are signed in with a different email address. Sign out and sign in with the invited email address to open this invitation.",
                status_code=403,
            )

    inviter = db.session.get(User, inv.invited_by)
    existing = db.session.scalar(select(User).where(func.lower(User.email) == inv.email.lower()))
    has_existing = existing is not None
    # Do not disclose suspended status to unauthenticated visitors
    account_verified = bool(
        existing is not None and (existing.email_verified_at is not None or not existing.is_active)
    )
    signed_in_matching = bool(
        authenticated_user_id is not None
        and existing is not None
        and authenticated_user_id == existing.id
        and existing.is_active
        and existing.email_verified_at is not None
    )
    if not has_existing:
        next_step = "signup"
    elif existing is not None and existing.is_active and existing.email_verified_at is None:
        next_step = "activate"
    elif signed_in_matching:
        next_step = "accept"
    else:
        next_step = "signin"

    return {
        "email": inv.email,
        "target_role": inv.target_role,
        "inviter_name": inviter.full_name if inviter else _role_display(inv.invited_by_role),
        "invited_by_role": inv.invited_by_role,
        "expires_at": inv.expires_at.isoformat(),
        "has_existing_account": has_existing,
        "account_verified": account_verified,
        "requires_signup": not has_existing,
        "requires_activation": bool(existing is not None and existing.is_active and existing.email_verified_at is None),
        "next_step": next_step,
    }


def accept_invitation(
    *,
    raw_token: str,
    authenticated_user_id: int | None,
    expected_target_role: str | None = None,
) -> dict:
    """Accept a role invitation strictly on an existing active, email-verified owned account."""
    from flask import session as flask_session

    digest = hash_token(raw_token)

    # Step 1: Non-locking pre-lookup so canonical lock order (users -> user_roles -> role_invitations) is preserved
    inv_lookup = db.session.scalar(select(RoleInvitation).where(RoleInvitation.token_hash == digest))
    if inv_lookup is None:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=authenticated_user_id,
            actor_role=None,
            action="ROLE_INVITE_ACCEPT",
            entity_type="role_invitation",
            reason_code="INVALID_INVITATION_TOKEN",
        )
        raise AppError("INVALID_INVITATION_TOKEN", "This invitation link is invalid.", status_code=400)

    if expected_target_role and inv_lookup.target_role != expected_target_role:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=authenticated_user_id,
            actor_role=None,
            action="ROLE_INVITE_ACCEPT",
            entity_type="role_invitation",
            entity_id=inv_lookup.id,
            reason_code="TARGET_ROLE_MISMATCH",
        )
        raise AppError("FORBIDDEN", "This invitation is not valid for the Volunteer onboarding path.", status_code=403)

    target_user_id = db.session.scalar(select(User.id).where(func.lower(User.email) == inv_lookup.email.lower()))
    if target_user_id is None:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=authenticated_user_id,
            actor_role=None,
            action="ROLE_INVITE_ACCEPT",
            entity_type="role_invitation",
            entity_id=inv_lookup.id,
            reason_code="SIGNUP_AND_ACTIVATION_REQUIRED",
        )
        raise AppError(
            "SIGNUP_AND_ACTIVATION_REQUIRED",
            "Create and activate a Participant account with the invited email address before accepting this invitation.",
            status_code=409,
        )

    db.session.rollback()

    def _tx() -> dict:
        share_ids = [authenticated_user_id] if authenticated_user_id and authenticated_user_id != target_user_id else []
        locked_users = lock_users_mixed(share_ids=share_ids, update_ids=[target_user_id])
        user = locked_users.get(target_user_id)
        if authenticated_user_id is None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=None,
                actor_role=None,
                action="ROLE_INVITE_ACCEPT",
                entity_type="role_invitation",
                entity_id=inv_lookup.id,
                reason_code="UNAUTHORIZED",
            )
            raise AppError(
                "UNAUTHORIZED",
                "Please sign in with the invited email account before accepting this invitation.",
                status_code=401,
            )

        if user is None or not user.is_active:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=authenticated_user_id,
                actor_role=None,
                action="ROLE_INVITE_ACCEPT",
                entity_type="role_invitation",
                entity_id=inv_lookup.id,
                reason_code="ACCOUNT_INACTIVE",
            )
            raise AppError("ACCOUNT_INACTIVE", "This account is currently disabled.", status_code=403)

        if authenticated_user_id != user.id:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=authenticated_user_id,
                actor_role=None,
                action="ROLE_INVITE_ACCEPT",
                entity_type="role_invitation",
                entity_id=inv_lookup.id,
                reason_code="EMAIL_MISMATCH",
            )
            raise AppError(
                "EMAIL_MISMATCH",
                "You are signed in with a different email address. Sign out and sign in with the invited email to accept.",
                status_code=403,
            )

        if user.email_verified_at is None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=None,
                action="ROLE_INVITE_ACCEPT",
                entity_type="role_invitation",
                entity_id=inv_lookup.id,
                reason_code="ACCOUNT_NOT_ACTIVATED",
            )
            raise AppError(
                "ACCOUNT_NOT_ACTIVATED",
                "Please verify your email address before accepting this invitation.",
                status_code=403,
            )

        active_role_rows = lock_user_roles_by_user(user.id, for_update=True)
        current_role_names = {r.role for r in active_role_rows}

        inv = lock_role_invitation_by_hash(digest, for_update=True)
        if inv is None or inv.email.lower() != user.email.lower():
            db.session.rollback()
            raise AppError("INVALID_INVITATION_TOKEN", "This invitation link is invalid.", status_code=400)

        if expected_target_role and inv.target_role != expected_target_role:
            db.session.rollback()
            raise AppError("FORBIDDEN", "This invitation cannot be accepted on the Volunteer-only path.", status_code=403)

        if inv.target_role not in INVITABLE_ROLES:
            db.session.rollback()
            raise AppError("FORBIDDEN", "This invitation role is not permitted.", status_code=403)

        actor_role_for_audit = "admin" if "admin" in current_role_names else (
            "organizer" if "organizer" in current_role_names else (
                "volunteer" if "volunteer" in current_role_names else "participant"
            )
        )

        now = utcnow()
        if inv.status == "accepted":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=actor_role_for_audit,
                action="ROLE_INVITE_ACCEPT",
                entity_type="role_invitation",
                entity_id=inv.id,
                reason_code="INVITATION_ALREADY_ACCEPTED",
            )
            raise AppError("INVITATION_ALREADY_ACCEPTED", "This invitation has already been accepted.", status_code=409)

        if inv.status == "revoked":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=actor_role_for_audit,
                action="ROLE_INVITE_ACCEPT",
                entity_type="role_invitation",
                entity_id=inv.id,
                reason_code="INVITATION_REVOKED",
            )
            raise AppError("INVITATION_REVOKED", "This invitation has been revoked and can no longer be accepted.", status_code=409)

        if inv.status == "expired" or _as_utc(inv.expires_at) <= now:
            if inv.status == "pending":
                inv.status = "expired"
                db.session.commit()
            else:
                db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=actor_role_for_audit,
                action="ROLE_INVITE_ACCEPT",
                entity_type="role_invitation",
                entity_id=inv.id,
                reason_code="INVITATION_EXPIRED",
            )
            raise AppError("INVITATION_EXPIRED", "This invitation has expired.", status_code=410)

        if inv.target_role in current_role_names:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=actor_role_for_audit,
                action="ROLE_INVITE_ACCEPT",
                entity_type="role_invitation",
                entity_id=inv.id,
                reason_code="ROLE_ALREADY_ACTIVE",
            )
            raise AppError(
                "ROLE_ALREADY_ACTIVE",
                f"Your account already holds the {_role_display(inv.target_role)} role.",
                status_code=409,
            )

        if not is_inviter_still_authorized(inv):
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=actor_role_for_audit,
                action="ROLE_INVITE_ACCEPT",
                entity_type="role_invitation",
                entity_id=inv.id,
                reason_code="INVITER_UNAUTHORIZED",
            )
            raise AppError(
                "INVITER_UNAUTHORIZED",
                "This invitation is no longer active because its sender's permissions changed.",
                status_code=403,
            )

        db.session.add(
            UserRole(
                user_id=user.id,
                role=inv.target_role,
                is_active=True,
                assigned_by=inv.invited_by,
            )
        )
        inv.status = "accepted"
        inv.accepted_user_id = user.id
        inv.accepted_at = now
        try:
            db.session.flush()
        except IntegrityError as exc:
            db.session.rollback()
            raise AppError(
                "ROLE_ALREADY_ACTIVE",
                f"Your account already holds the {_role_display(inv.target_role)} role.",
                status_code=409,
            ) from exc

        updated_roles = sorted(current_role_names | {inv.target_role})
        record_accepted_audit(
            actor_user_id=user.id,
            actor_role=actor_role_for_audit,
            action="ROLE_INVITE_ACCEPT",
            entity_type="role_invitation",
            entity_id=inv.id,
            old_state={"active_roles": sorted(current_role_names)},
            new_state={"target_role": inv.target_role, "active_roles": updated_roles},
        )
        inv_payload = serialize_invitation(inv)
        db.session.commit()

        flask_session["active_role"] = inv.target_role
        flask_session["sv"] = user.session_version
        csrf_token = ensure_csrf_token()
        return {
            "user": {
                "id": user.id,
                "email": user.email,
                "full_name": user.full_name,
                "is_active": user.is_active,
                "is_verified": user.email_verified_at is not None,
                "active_roles": updated_roles,
                "active_role": inv.target_role,
                "created_at": user.created_at.isoformat(),
            },
            "invitation": inv_payload,
            "csrf_token": csrf_token,
        }

    return run_with_deadlock_retry(_tx)
