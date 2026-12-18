from __future__ import annotations

from datetime import timedelta, timezone

from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from eventsync.auth.security import hash_token
from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models import Checkin, CheckinToken, CorrectionRequest, Registration, Session, User, VolunteerAssignment
from eventsync.models.types import utcnow
from eventsync.repositories.locks import (
    lock_active_checkin,
    lock_registration,
    lock_session,
    lock_token_by_hash,
    lock_user_role,
    lock_users,
    lock_volunteer_assignment,
    run_with_deadlock_retry,
)
from eventsync.repositories.pagination import paginate_items
from eventsync.services.audit_service import record_accepted_audit, record_rejected_audit
from eventsync.services.outbox_service import enqueue_outbox_event, fanout_committed_outbox_after_commit


def _as_utc(dt):
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def list_session_eligible_participants(
    *,
    volunteer_id: int,
    session_id: int,
    q: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    assignment = db.session.scalar(
        select(VolunteerAssignment).where(
            VolunteerAssignment.volunteer_id == volunteer_id,
            VolunteerAssignment.session_id == session_id,
            VolunteerAssignment.is_active.is_(True),
        )
    )
    if assignment is None:
        raise AppError("VOLUNTEER_NOT_ASSIGNED", "You are not assigned to this session.", status_code=403)

    rows = db.session.execute(
        select(Registration, User)
        .join(User, User.id == Registration.participant_id)
        .where(Registration.session_id == session_id, Registration.status == "confirmed")
        .order_by(User.full_name.asc())
    ).all()

    mask_email = bool(current_app.config.get("VOLUNTEER_SSE_MASK_EMAIL", True))
    term = q.strip().lower() if q else None
    results = []
    for reg, participant in rows:
        if term:
            if term not in reg.registration_code.lower() and term not in participant.full_name.lower():
                continue
        active_checkin = db.session.scalar(
            select(Checkin).where(Checkin.registration_id == reg.id, Checkin.is_active.is_(True))
        )
        pending_corr = db.session.scalar(
            select(CorrectionRequest.id).where(
                CorrectionRequest.registration_id == reg.id,
                CorrectionRequest.status == "pending",
            )
        )
        display_email = participant.email
        if mask_email and "@" in display_email:
            local, domain = display_email.split("@", 1)
            display_email = f"{local[:2]}***@{domain}"
        results.append(
            {
                "registration_id": reg.id,
                "registration_code": reg.registration_code,
                "participant_id": participant.id,
                "full_name": participant.full_name,
                "email": display_email,
                "checked_in": active_checkin is not None,
                "active_checkin_id": active_checkin.id if active_checkin else None,
                "has_pending_correction": pending_corr is not None,
            }
        )
    paged, pagination = paginate_items(results, page=page, page_size=page_size)
    return {"participants": paged, "pagination": pagination}


def submit_checkin(*, volunteer_id: int, raw_token: str) -> dict:
    digest = hash_token(raw_token)
    open_mins = current_app.config.get("CHECKIN_WINDOW_OPEN_MINUTES_BEFORE", 30)
    close_mins = current_app.config.get("CHECKIN_WINDOW_CLOSE_MINUTES_AFTER", 0)

    # Non-locking discovery lookup to identify session_id before acquiring locks in strict global hierarchy
    tok_lookup = db.session.scalar(select(CheckinToken).where(CheckinToken.token_hash == digest))
    if tok_lookup is None:
        db.session.rollback()
        record_rejected_audit(
            actor_user_id=volunteer_id,
            actor_role="volunteer",
            action="CHECKIN_EXECUTE",
            entity_type="checkin_token",
            reason_code="INVALID_TOKEN",
        )
        raise AppError("INVALID_TOKEN", "Check-in token is invalid.", status_code=400)

    reg_lookup = db.session.get(Registration, tok_lookup.registration_id)
    assert reg_lookup is not None
    target_session_id = reg_lookup.session_id
    target_reg_id = reg_lookup.id
    db.session.rollback()

    def _tx() -> dict:
        # Strict lock order: users (FOR SHARE) -> user_roles (FOR SHARE) -> sessions (FOR SHARE)
        # -> volunteer_assignments (FOR SHARE) -> registrations (FOR UPDATE)
        # -> checkin_tokens (FOR UPDATE) -> checkins (FOR UPDATE / INSERT)
        users = lock_users([volunteer_id], for_update=False)
        vol = users.get(volunteer_id)
        if vol is None or not vol.is_active:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="registration",
                entity_id=target_reg_id,
                reason_code="ACCOUNT_INACTIVE",
            )
            raise AppError("ACCOUNT_INACTIVE", "Volunteer account is inactive.", status_code=401)

        if lock_user_role(volunteer_id, "volunteer", for_update=False) is None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="registration",
                entity_id=target_reg_id,
                reason_code="VOLUNTEER_ROLE_REVOKED",
            )
            raise AppError("FORBIDDEN", "Active volunteer role required.", status_code=403)

        sess = lock_session(target_session_id, for_update=False)
        if sess is None:
            raise AppError("SESSION_NOT_FOUND", "Session was not found.", status_code=404)

        assignment = lock_volunteer_assignment(volunteer_id, target_session_id, for_update=False)
        if assignment is None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="registration",
                entity_id=target_reg_id,
                reason_code="VOLUNTEER_NOT_ASSIGNED",
            )
            raise AppError(
                "VOLUNTEER_NOT_ASSIGNED",
                "Volunteer is not actively assigned to this session.",
                status_code=403,
            )

        reg = lock_registration(target_reg_id, for_update=True)
        if reg is None or reg.session_id != target_session_id:
            raise AppError("REGISTRATION_NOT_FOUND", "Registration was not found.", status_code=404)

        if reg.participant_id == volunteer_id:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="SELF_CHECKIN_FORBIDDEN",
            )
            raise AppError("FORBIDDEN", "Volunteers cannot check in their own registration.", status_code=403)

        tok = lock_token_by_hash(digest, for_update=True)
        if tok is None or tok.registration_id != reg.id:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="INVALID_TOKEN",
            )
            raise AppError("INVALID_TOKEN", "Check-in token is invalid.", status_code=400)

        if reg.status != "confirmed":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="REGISTRATION_CANCELLED",
            )
            raise AppError("REGISTRATION_CANCELLED", "Registration has been cancelled.", status_code=409)

        if sess.status in ("cancelled", "completed"):
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="session",
                entity_id=sess.id,
                reason_code="SESSION_CLOSED",
            )
            raise AppError("SESSION_CLOSED", f"Session is '{sess.status}'.", status_code=409)

        now = utcnow()
        if open_mins is not None and now < _as_utc(sess.starts_at) - timedelta(minutes=open_mins):
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="CHECKIN_WINDOW_NOT_OPEN",
            )
            raise AppError("CHECKIN_WINDOW_NOT_OPEN", "Check-in window has not opened yet.", status_code=409)

        if close_mins is not None and now > _as_utc(sess.ends_at) + timedelta(minutes=close_mins):
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="CHECKIN_WINDOW_CLOSED",
            )
            raise AppError("CHECKIN_WINDOW_CLOSED", "Check-in window has closed.", status_code=409)

        if tok.revoked_at is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="checkin_token",
                entity_id=tok.id,
                reason_code="TOKEN_REVOKED",
            )
            raise AppError("TOKEN_REVOKED", "Check-in token has been revoked.", status_code=409)

        if tok.used_at is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="checkin_token",
                entity_id=tok.id,
                reason_code="TOKEN_ALREADY_USED",
            )
            raise AppError("TOKEN_ALREADY_USED", "Check-in token has already been used.", status_code=409)

        if _as_utc(tok.expires_at) <= now:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="checkin_token",
                entity_id=tok.id,
                reason_code="TOKEN_EXPIRED",
            )
            raise AppError("TOKEN_EXPIRED", "Check-in token has expired.", status_code=410)

        existing_checkin = lock_active_checkin(reg.id, for_update=True)
        if existing_checkin is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="DUPLICATE_CHECKIN",
                new_state={"existing_checkin_id": existing_checkin.id},
            )
            raise AppError("DUPLICATE_CHECKIN", "Participant is already checked in for this session.", status_code=409)

        tok.used_at = now
        checkin = Checkin(
            registration_id=reg.id,
            checked_in_by=volunteer_id,
            checkin_token_id=tok.id,
            source="volunteer_scan",
            checked_in_at=now,
            is_active=True,
        )
        db.session.add(checkin)
        try:
            db.session.flush()
        except IntegrityError as exc:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CHECKIN_EXECUTE",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="DUPLICATE_CHECKIN",
            )
            raise AppError("DUPLICATE_CHECKIN", "Duplicate check-in rejected.", status_code=409) from exc

        record_accepted_audit(
            actor_user_id=volunteer_id,
            actor_role="volunteer",
            action="CHECKIN_EXECUTE",
            entity_type="checkin",
            entity_id=checkin.id,
            new_state={
                "registration_id": reg.id,
                "session_id": sess.id,
                "token_id": tok.id,
                "source": "volunteer_scan",
            },
        )
        enqueue_outbox_event(
            event_type="checkin.recorded",
            aggregate_type="checkin",
            aggregate_id=checkin.id,
            scope_event_id=sess.event_id,
            scope_session_id=sess.id,
            scope_participant_id=reg.participant_id,
            payload={
                "checkin_id": checkin.id,
                "registration_id": reg.id,
                "registration_code": reg.registration_code,
                "session_id": sess.id,
                "source": "volunteer_scan",
                "checked_in_at": checkin.checked_in_at.isoformat(),
            },
        )
        db.session.commit()
        return {
            "checkin_id": checkin.id,
            "registration_id": reg.id,
            "registration_code": reg.registration_code,
            "session_id": sess.id,
            "participant_id": reg.participant_id,
            "source": checkin.source,
            "is_active": checkin.is_active,
            "checked_in_at": checkin.checked_in_at.isoformat(),
        }

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res
