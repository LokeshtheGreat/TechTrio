from __future__ import annotations

from datetime import datetime, timedelta, timezone

from flask import current_app, session
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from eventsync.auth.decorators import resolve_acting_role
from eventsync.auth.security import (
    ensure_csrf_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    verify_password,
)
from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models import AccountActivationToken, PasswordResetToken, User, UserRole
from eventsync.models.types import utcnow
from eventsync.repositories.locks import (
    lock_activation_token_by_hash,
    lock_password_reset_token_by_hash,
    lock_role_invitation_by_id,
    lock_unused_activation_tokens_for_user,
    lock_unused_password_reset_tokens_for_user,
    lock_user_roles_by_user,
    lock_users,
    run_with_deadlock_retry,
)
from eventsync.services.audit_service import record_accepted_audit, record_rejected_audit
from eventsync.services.email_service import send_activation_email, send_password_reset_email
from eventsync.services.invitation_service import (
    complete_bound_invitation_during_activation,
    validate_invitation_for_signup,
)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _default_workspace_role(active_roles: list[str]) -> str | None:
    for candidate in ("admin", "organizer", "volunteer", "participant"):
        if candidate in active_roles:
            return candidate
    return active_roles[0] if active_roles else None


def _serialize_user(user: User, active_roles: list[str], active_role: str | None) -> dict:
    resolved_role = active_role if active_role in active_roles else _default_workspace_role(active_roles)
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "is_active": user.is_active,
        "is_verified": user.email_verified_at is not None,
        "email_verified_at": user.email_verified_at.isoformat() if user.email_verified_at else None,
        "verification_source": user.verification_source,
        "active_roles": active_roles,
        "active_role": resolved_role,
        "created_at": user.created_at.isoformat(),
    }


def signup_participant(
    *,
    email: str,
    password: str,
    full_name: str,
    invitation_token: str | None = None,
) -> dict:
    """Register an unverified Participant account and dispatch a single-use activation email."""
    normalized_email = email.strip().lower()
    existing = db.session.scalar(select(User).where(func.lower(User.email) == normalized_email))
    if existing is not None:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=None,
            actor_role="participant",
            action="PARTICIPANT_SIGNUP",
            entity_type="user",
            reason_code="EMAIL_ALREADY_EXISTS",
            new_state={"email": normalized_email},
        )
        raise AppError("EMAIL_ALREADY_EXISTS", "An account with this email address already exists.", status_code=409)

    pending_invitation_id: int | None = None
    bound_target_role: str | None = None
    if invitation_token:
        bound_inv = validate_invitation_for_signup(
            raw_token=invitation_token,
            normalized_email=normalized_email,
        )
        pending_invitation_id = bound_inv.id
        bound_target_role = bound_inv.target_role

    now = utcnow()
    ttl_hours = int(current_app.config.get("ACTIVATION_TOKEN_TTL_HOURS") or 24)
    raw_token = generate_opaque_token()

    user = User(
        email=normalized_email,
        password_hash=hash_password(password),
        full_name=full_name.strip(),
        is_active=True,
        suspended_at=None,
        email_verified_at=None,
        verification_source=None,
    )
    db.session.add(user)
    try:
        db.session.flush()
    except IntegrityError as exc:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=None,
            actor_role="participant",
            action="PARTICIPANT_SIGNUP",
            entity_type="user",
            reason_code="EMAIL_ALREADY_EXISTS",
        )
        raise AppError("EMAIL_ALREADY_EXISTS", "An account with this email address already exists.", status_code=409) from exc

    db.session.add(UserRole(user_id=user.id, role="participant", is_active=True, assigned_by=None))
    activation_token = AccountActivationToken(
        user_id=user.id,
        token_hash=hash_token(raw_token),
        pending_invitation_id=pending_invitation_id,
        issued_at=now,
        expires_at=now + timedelta(hours=ttl_hours),
    )
    db.session.add(activation_token)

    record_accepted_audit(
        actor_user_id=user.id,
        actor_role="participant",
        action="PARTICIPANT_SIGNUP",
        entity_type="user",
        entity_id=user.id,
        new_state={
            "email": user.email,
            "role": "participant",
            "activation_required": True,
            "has_pending_invitation": pending_invitation_id is not None,
        },
    )
    user_payload = _serialize_user(user, ["participant"], "participant")
    expires_iso = activation_token.expires_at.isoformat()
    recipient_name = user.full_name
    db.session.commit()

    # Do not authenticate the session prior to email activation
    delivery = send_activation_email(
        recipient=normalized_email,
        full_name=recipient_name,
        raw_token=raw_token,
        expires_at_iso=expires_iso,
    )
    signup_msg = (
        "Your Participant account was created. Check your email to activate your account and continue."
        if delivery.accepted
        else "Your Participant account was created, but we could not send the verification email right now. Please request a new verification email from the activation page."
    )
    return {
        "user": user_payload,
        "activation_required": True,
        "pending_invitation_role": bound_target_role,
        "email_accepted": delivery.accepted,
        "email_delivery_status": delivery.status,
        "message": signup_msg,
    }


def activate_account(*, raw_token: str) -> dict:
    """Verify email activation token, complete any bound invitation atomically, and start a session."""
    digest = hash_token(raw_token)
    tok_lookup = db.session.scalar(
        select(AccountActivationToken).where(AccountActivationToken.token_hash == digest)
    )
    if tok_lookup is None:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=None,
            actor_role="participant",
            action="ACCOUNT_ACTIVATE",
            entity_type="account_activation_token",
            reason_code="INVALID_ACTIVATION_TOKEN",
        )
        raise AppError("INVALID_ACTIVATION_TOKEN", "This activation link is invalid.", status_code=400)

    target_user_id = tok_lookup.user_id
    db.session.rollback()

    def _tx() -> tuple[dict, str, list[str], str | None, dict | None, dict | None]:
        # Canonical lock order: users -> account_activation_tokens -> user_roles -> role_invitations
        locked_users = lock_users([target_user_id], for_update=True)
        user = locked_users.get(target_user_id)
        if user is None:
            db.session.rollback()
            raise AppError("INVALID_ACTIVATION_TOKEN", "This activation link is invalid.", status_code=400)

        if not user.is_active:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role="participant",
                action="ACCOUNT_ACTIVATE",
                entity_type="user",
                entity_id=user.id,
                reason_code="ACCOUNT_INACTIVE",
            )
            raise AppError(
                "ACCOUNT_INACTIVE",
                "This account has been disabled and cannot be activated.",
                status_code=403,
            )

        tok = lock_activation_token_by_hash(digest, for_update=True)
        if tok is None or tok.user_id != user.id:
            db.session.rollback()
            raise AppError("INVALID_ACTIVATION_TOKEN", "This activation link is invalid.", status_code=400)

        if tok.used_at is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role="participant",
                action="ACCOUNT_ACTIVATE",
                entity_type="account_activation_token",
                entity_id=tok.id,
                reason_code="ACTIVATION_TOKEN_ALREADY_USED",
            )
            raise AppError(
                "ACTIVATION_TOKEN_ALREADY_USED",
                "This activation link has already been used.",
                status_code=409,
            )

        if tok.revoked_at is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role="participant",
                action="ACCOUNT_ACTIVATE",
                entity_type="account_activation_token",
                entity_id=tok.id,
                reason_code="ACTIVATION_TOKEN_REVOKED",
            )
            raise AppError(
                "ACTIVATION_TOKEN_REVOKED",
                "This activation link has been replaced by a newer email. Please use the latest link sent to you.",
                status_code=409,
            )

        now = utcnow()
        if _as_utc(tok.expires_at) <= now:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role="participant",
                action="ACCOUNT_ACTIVATE",
                entity_type="account_activation_token",
                entity_id=tok.id,
                reason_code="ACTIVATION_TOKEN_EXPIRED",
            )
            raise AppError(
                "ACTIVATION_TOKEN_EXPIRED",
                "This activation link has expired. Request a new activation email to continue.",
                status_code=410,
            )

        if user.email_verified_at is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role="participant",
                action="ACCOUNT_ACTIVATE",
                entity_type="user",
                entity_id=user.id,
                reason_code="ACCOUNT_ALREADY_VERIFIED",
            )
            raise AppError(
                "ACCOUNT_ALREADY_VERIFIED",
                "Your email address has already been verified. Please sign in.",
                status_code=409,
            )

        tok.used_at = now
        unused_others = lock_unused_activation_tokens_for_user(user.id, for_update=True)
        for other in unused_others:
            if other.id != tok.id:
                other.revoked_at = now

        user.email_verified_at = now
        user.verification_source = "email_token"

        active_role_rows = lock_user_roles_by_user(user.id, for_update=True)
        current_roles = {r.role for r in active_role_rows}
        if "participant" not in current_roles:
            db.session.add(UserRole(user_id=user.id, role="participant", is_active=True, assigned_by=None))
            current_roles.add("participant")

        record_accepted_audit(
            actor_user_id=user.id,
            actor_role="participant",
            action="ACCOUNT_ACTIVATE",
            entity_type="user",
            entity_id=user.id,
            old_state={"email_verified_at": None},
            new_state={"email_verified_at": now.isoformat(), "verification_source": "email_token"},
        )

        invitation_outcome: dict | None = None
        deferred_rejected_audit: dict | None = None
        selected_role = _default_workspace_role(sorted(current_roles))

        if tok.pending_invitation_id is not None:
            inv = lock_role_invitation_by_id(tok.pending_invitation_id, for_update=True)
            invitation_outcome, deferred_rejected_audit = complete_bound_invitation_during_activation(
                user=user,
                current_roles=current_roles,
                inv=inv,
                now=now,
            )
            if invitation_outcome.get("status") == "accepted":
                current_roles.add(str(invitation_outcome["target_role"]))
                selected_role = str(invitation_outcome["target_role"])

        updated_roles = sorted(current_roles)
        if selected_role not in updated_roles:
            selected_role = _default_workspace_role(updated_roles)

        user_payload = _serialize_user(user, updated_roles, selected_role)
        user_email = user.email
        session_version = int(user.session_version or 1)
        db.session.commit()
        return user_payload, user_email, session_version, selected_role, invitation_outcome, deferred_rejected_audit

    user_payload, user_email, session_version, selected_role, invitation_outcome, deferred_rejected_audit = run_with_deadlock_retry(_tx)

    if deferred_rejected_audit is not None:
        record_rejected_audit(**deferred_rejected_audit)

    # Establish an authenticated session for the newly verified account safely.
    prev_user_id = session.get("user_id")
    preserved_csrf = session.get("_csrf_token") if prev_user_id is None else None
    session.clear()
    if preserved_csrf:
        session["_csrf_token"] = preserved_csrf
    session["user_id"] = user_payload["id"]
    session["active_role"] = selected_role
    session["sv"] = session_version
    session.permanent = True
    csrf_token = ensure_csrf_token()

    msg = "Your email address is verified and your account is now active."
    if invitation_outcome and invitation_outcome.get("status") == "accepted":
        role_name = invitation_outcome.get("target_role")
        label = "Organizer" if role_name == "organizer" else "Volunteer Checker" if role_name == "volunteer" else "invited"
        msg = f"Your email is verified and your {label} access is ready."

    return {
        "activated": True,
        "email": user_email,
        "message": msg,
        "user": user_payload,
        "csrf_token": csrf_token,
        "invitation": invitation_outcome,
    }


def resend_activation(*, email: str) -> dict:
    """Issue a fresh activation token while revoking prior unused tokens, without leaking email existence."""
    normalized_email = email.strip().lower()
    generic_response = {
        "message": "If an eligible account matches that email address, a new activation email has been sent."
    }
    user_id = db.session.scalar(select(User.id).where(func.lower(User.email) == normalized_email))
    db.session.rollback()
    if user_id is None:
        return generic_response

    ttl_hours = int(current_app.config.get("ACTIVATION_TOKEN_TTL_HOURS") or 24)
    raw_cd = current_app.config.get("ACTIVATION_RESEND_COOLDOWN_SECONDS")
    cooldown_sec = 60 if raw_cd is None else int(raw_cd)

    def _tx() -> tuple[str, str, str] | None:
        locked_users = lock_users([user_id], for_update=True)
        user = locked_users.get(user_id)
        if user is None or not user.is_active or user.email_verified_at is not None:
            db.session.rollback()
            return None

        unused_tokens = lock_unused_activation_tokens_for_user(user.id, for_update=True)
        now = utcnow()
        carried_invitation_id: int | None = None
        if unused_tokens:
            latest = max(unused_tokens, key=lambda t: _as_utc(t.issued_at))
            carried_invitation_id = latest.pending_invitation_id
            elapsed = (now - _as_utc(latest.issued_at)).total_seconds()
            if elapsed < cooldown_sec:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=user.id,
                    actor_role="participant",
                    action="ACTIVATION_RESEND",
                    entity_type="user",
                    entity_id=user.id,
                    reason_code="RESEND_THROTTLED",
                )
                return None
            for old_tok in unused_tokens:
                old_tok.revoked_at = now
        else:
            latest_any = db.session.scalar(
                select(AccountActivationToken)
                .where(AccountActivationToken.user_id == user.id)
                .order_by(AccountActivationToken.issued_at.desc())
            )
            if latest_any is not None:
                carried_invitation_id = latest_any.pending_invitation_id

        raw_token = generate_opaque_token()
        new_tok = AccountActivationToken(
            user_id=user.id,
            token_hash=hash_token(raw_token),
            pending_invitation_id=carried_invitation_id,
            issued_at=now,
            expires_at=now + timedelta(hours=ttl_hours),
        )
        db.session.add(new_tok)
        record_accepted_audit(
            actor_user_id=user.id,
            actor_role="participant",
            action="ACTIVATION_RESEND",
            entity_type="user",
            entity_id=user.id,
            new_state={"expires_at": new_tok.expires_at.isoformat()},
        )
        full_name = user.full_name
        expires_iso = new_tok.expires_at.isoformat()
        db.session.commit()
        return raw_token, full_name, expires_iso

    dispatch_info = run_with_deadlock_retry(_tx)
    if dispatch_info is not None:
        raw_token, full_name, expires_iso = dispatch_info
        delivery = send_activation_email(
            recipient=normalized_email,
            full_name=full_name,
            raw_token=raw_token,
            expires_at_iso=expires_iso,
        )
        if not delivery.accepted:
            return {
                "message": "We could not send a verification email right now. Please try again in a moment.",
                "email_accepted": False,
                "email_delivery_status": delivery.status,
            }
    return generic_response


def login_user(*, email: str, password: str, requested_role: str | None = None) -> dict:
    """Authenticate credentials across shared identity and validate active, verified role assignment."""
    normalized_email = email.strip().lower()
    user = db.session.scalar(select(User).where(func.lower(User.email) == normalized_email))
    if user is None or not verify_password(password, user.password_hash):
        uid = user.id if user else None
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=uid,
            actor_role=None,
            action="AUTH_LOGIN",
            entity_type="user",
            entity_id=uid,
            reason_code="INVALID_CREDENTIALS",
        )
        raise AppError("INVALID_CREDENTIALS", "Incorrect email address or password.", status_code=401)

    if not user.is_active:
        uid = user.id
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=uid,
            actor_role=None,
            action="AUTH_LOGIN",
            entity_type="user",
            entity_id=uid,
            reason_code="ACCOUNT_INACTIVE",
        )
        raise AppError("ACCOUNT_INACTIVE", "This account has been suspended or disabled.", status_code=403)

    if user.email_verified_at is None:
        uid = user.id
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=uid,
            actor_role="participant",
            action="AUTH_LOGIN",
            entity_type="user",
            entity_id=uid,
            reason_code="ACCOUNT_NOT_ACTIVATED",
        )
        raise AppError(
            "ACCOUNT_NOT_ACTIVATED",
            "Please activate your account using the verification link sent to your email before signing in.",
            status_code=403,
        )

    active_roles = sorted(
        db.session.scalars(
            select(UserRole.role).where(UserRole.user_id == user.id, UserRole.is_active.is_(True))
        ).all()
    )
    if not active_roles:
        uid = user.id
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=uid,
            actor_role=None,
            action="AUTH_LOGIN",
            entity_type="user",
            entity_id=uid,
            reason_code="NO_ACTIVE_ROLES",
        )
        raise AppError("FORBIDDEN", "No active workspace permissions are assigned to this account.", status_code=403)

    if requested_role is not None and requested_role not in active_roles:
        uid = user.id
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=uid,
            actor_role=resolve_acting_role(set(active_roles)),
            action="AUTH_LOGIN",
            entity_type="user",
            entity_id=uid,
            reason_code="ROLE_NOT_ACTIVE",
            new_state={"requested_role": requested_role},
        )
        raise AppError(
            "ROLE_NOT_ACTIVE",
            "Your account does not have permission for the selected workspace.",
            status_code=403,
        )

    selected_role = requested_role or _default_workspace_role(active_roles)
    session.clear()
    session["user_id"] = user.id
    session["active_role"] = selected_role
    session["sv"] = int(user.session_version or 1)
    session.permanent = True
    csrf_token = ensure_csrf_token()

    actor_role_for_audit = resolve_acting_role(set(active_roles), session_role=selected_role)
    record_accepted_audit(
        actor_user_id=user.id,
        actor_role=actor_role_for_audit,
        action="AUTH_LOGIN",
        entity_type="user",
        entity_id=user.id,
        new_state={"active_roles": active_roles, "active_role": selected_role},
    )
    db.session.commit()

    data = _serialize_user(user, active_roles, selected_role)
    data["csrf_token"] = csrf_token
    return data


def logout_current_user(user: User | None, active_roles: set[str] | None, session_role: str | None) -> None:
    if user is not None:
        role_for_audit = (
            resolve_acting_role(active_roles, session_role=session_role)
            if active_roles
            else None
        )
        record_accepted_audit(
            actor_user_id=user.id,
            actor_role=role_for_audit,
            action="AUTH_LOGOUT",
            entity_type="user",
            entity_id=user.id,
        )
        db.session.commit()
    session.clear()


def get_current_profile(user: User, active_roles: set[str]) -> dict:
    roles_sorted = sorted(active_roles)
    raw_role = session.get("active_role")
    active_role = raw_role if raw_role in active_roles else _default_workspace_role(roles_sorted)
    session["active_role"] = active_role
    data = _serialize_user(user, roles_sorted, active_role)
    data["csrf_token"] = ensure_csrf_token()
    return data


def list_active_roles_detail(user_id: int) -> list[dict]:
    rows = db.session.scalars(
        select(UserRole)
        .where(UserRole.user_id == user_id, UserRole.is_active.is_(True))
        .order_by(UserRole.assigned_at.asc())
    ).all()
    return [
        {
            "id": r.id,
            "role": r.role,
            "is_active": r.is_active,
            "assigned_at": r.assigned_at.isoformat(),
            "assigned_by": r.assigned_by,
        }
        for r in rows
    ]


def switch_active_role(user_id: int, target_role: str) -> dict:
    def _tx() -> dict:
        users = lock_users([user_id], for_update=False)
        user = users.get(user_id)
        if user is None or not user.is_active:
            raise AppError("ACCOUNT_INACTIVE", "This account is inactive.", status_code=401)
        if user.email_verified_at is None:
            raise AppError("ACCOUNT_NOT_ACTIVATED", "Please verify your email address first.", status_code=403)

        active_role_rows = lock_user_roles_by_user(user_id, for_update=False)
        active_roles = sorted(r.role for r in active_role_rows)
        active_set = set(active_roles)
        current_valid_role = resolve_acting_role(active_set, session_role=session.get("active_role"))

        if target_role not in active_set:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user_id,
                actor_role=current_valid_role,
                action="AUTH_SWITCH_ROLE",
                entity_type="user_role",
                entity_id=user_id,
                reason_code="ROLE_NOT_ACTIVE",
                new_state={"requested_role": target_role},
            )
            raise AppError(
                "FORBIDDEN",
                "Your account does not hold permission for that workspace.",
                status_code=403,
            )

        session["active_role"] = target_role
        record_accepted_audit(
            actor_user_id=user_id,
            actor_role=resolve_acting_role(active_set, session_role=target_role),
            action="AUTH_SWITCH_ROLE",
            entity_type="user",
            entity_id=user_id,
            new_state={"active_role": target_role},
        )
        db.session.commit()
        return _serialize_user(user, active_roles, target_role)

    return run_with_deadlock_retry(_tx)


def request_password_reset(*, email: str) -> dict:
    """Issue a single-use password reset token for eligible active verified accounts without enumeration."""
    normalized_email = email.strip().lower()
    generic_response = {
        "message": "If an eligible account matches that email address, password reset instructions have been sent."
    }
    user_id = db.session.scalar(select(User.id).where(func.lower(User.email) == normalized_email))
    db.session.rollback()
    if user_id is None:
        return generic_response

    ttl_minutes = int(current_app.config.get("PASSWORD_RESET_TOKEN_TTL_MINUTES") or 60)
    raw_cd = current_app.config.get("PASSWORD_RESET_COOLDOWN_SECONDS")
    cooldown_sec = 60 if raw_cd is None else int(raw_cd)

    def _tx() -> tuple[str, str, str] | None:
        locked_users = lock_users([user_id], for_update=True)
        user = locked_users.get(user_id)
        if user is None or not user.is_active or user.email_verified_at is None:
            db.session.rollback()
            return None

        unused_tokens = lock_unused_password_reset_tokens_for_user(user.id, for_update=True)
        now = utcnow()
        if unused_tokens:
            latest = max(unused_tokens, key=lambda t: _as_utc(t.issued_at))
            elapsed = (now - _as_utc(latest.issued_at)).total_seconds()
            if elapsed < cooldown_sec:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=user.id,
                    actor_role=None,
                    action="PASSWORD_RESET_REQUEST",
                    entity_type="user",
                    entity_id=user.id,
                    reason_code="RESET_THROTTLED",
                )
                return None
            for old_tok in unused_tokens:
                old_tok.revoked_at = now

        raw_token = generate_opaque_token()
        new_tok = PasswordResetToken(
            user_id=user.id,
            token_hash=hash_token(raw_token),
            issued_at=now,
            expires_at=now + timedelta(minutes=ttl_minutes),
        )
        db.session.add(new_tok)
        record_accepted_audit(
            actor_user_id=user.id,
            actor_role=None,
            action="PASSWORD_RESET_REQUEST",
            entity_type="user",
            entity_id=user.id,
            new_state={"expires_at": new_tok.expires_at.isoformat()},
        )
        full_name = user.full_name
        expires_iso = new_tok.expires_at.isoformat()
        db.session.commit()
        return raw_token, full_name, expires_iso

    dispatch_info = run_with_deadlock_retry(_tx)
    if dispatch_info is not None:
        raw_token, full_name, expires_iso = dispatch_info
        send_password_reset_email(
            recipient=normalized_email,
            full_name=full_name,
            raw_token=raw_token,
            expires_at_iso=expires_iso,
        )
    return generic_response


def confirm_password_reset(*, raw_token: str, new_password: str) -> dict:
    """Validate single-use reset token atomically, update password, and invalidate existing sessions."""
    digest = hash_token(raw_token)
    tok_lookup = db.session.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == digest)
    )
    if tok_lookup is None:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=None,
            actor_role=None,
            action="PASSWORD_RESET_COMPLETE",
            entity_type="password_reset_token",
            reason_code="INVALID_RESET_TOKEN",
        )
        raise AppError("INVALID_RESET_TOKEN", "This password reset link is invalid.", status_code=400)

    target_user_id = tok_lookup.user_id
    db.session.rollback()

    def _tx() -> None:
        locked_users = lock_users([target_user_id], for_update=True)
        user = locked_users.get(target_user_id)
        if user is None:
            db.session.rollback()
            raise AppError("INVALID_RESET_TOKEN", "This password reset link is invalid.", status_code=400)
        if not user.is_active:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=None,
                action="PASSWORD_RESET_COMPLETE",
                entity_type="user",
                entity_id=user.id,
                reason_code="ACCOUNT_INACTIVE",
            )
            raise AppError("ACCOUNT_INACTIVE", "This account is suspended and cannot reset its password.", status_code=403)
        if user.email_verified_at is None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=None,
                action="PASSWORD_RESET_COMPLETE",
                entity_type="user",
                entity_id=user.id,
                reason_code="ACCOUNT_NOT_ACTIVATED",
            )
            raise AppError(
                "ACCOUNT_NOT_ACTIVATED",
                "Please verify your email address before resetting your password.",
                status_code=403,
            )

        tok = lock_password_reset_token_by_hash(digest, for_update=True)
        if tok is None or tok.user_id != user.id:
            db.session.rollback()
            raise AppError("INVALID_RESET_TOKEN", "This password reset link is invalid.", status_code=400)
        if tok.used_at is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=None,
                action="PASSWORD_RESET_COMPLETE",
                entity_type="password_reset_token",
                entity_id=tok.id,
                reason_code="RESET_TOKEN_ALREADY_USED",
            )
            raise AppError("RESET_TOKEN_ALREADY_USED", "This password reset link has already been used.", status_code=409)
        if tok.revoked_at is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=None,
                action="PASSWORD_RESET_COMPLETE",
                entity_type="password_reset_token",
                entity_id=tok.id,
                reason_code="RESET_TOKEN_REVOKED",
            )
            raise AppError("RESET_TOKEN_REVOKED", "This password reset link is no longer valid because a newer reset email was sent.", status_code=409)

        now = utcnow()
        if _as_utc(tok.expires_at) <= now:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=user.id,
                actor_role=None,
                action="PASSWORD_RESET_COMPLETE",
                entity_type="password_reset_token",
                entity_id=tok.id,
                reason_code="RESET_TOKEN_EXPIRED",
            )
            raise AppError("RESET_TOKEN_EXPIRED", "This password reset link has expired. Request a new reset email.", status_code=410)

        tok.used_at = now
        unused_others = lock_unused_password_reset_tokens_for_user(user.id, for_update=True)
        for other in unused_others:
            if other.id != tok.id:
                other.revoked_at = now

        user.password_hash = hash_password(new_password)
        user.session_version = int(user.session_version or 1) + 1

        record_accepted_audit(
            actor_user_id=user.id,
            actor_role=None,
            action="PASSWORD_RESET_COMPLETE",
            entity_type="user",
            entity_id=user.id,
            new_state={"password_reset": True, "session_invalidated": True},
        )
        db.session.commit()

    run_with_deadlock_retry(_tx)
    session.clear()
    csrf_token = ensure_csrf_token()
    return {
        "reset": True,
        "message": "Your password has been updated. Please sign in with your new password.",
        "csrf_token": csrf_token,
    }
