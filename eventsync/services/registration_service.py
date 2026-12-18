from __future__ import annotations

from datetime import timedelta, timezone

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from eventsync.auth.security import generate_opaque_token, generate_registration_code, hash_token
from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models import Checkin, CheckinToken, Event, Registration, Session
from eventsync.models.types import utcnow
from eventsync.repositories.locks import (
    lock_active_checkin,
    lock_pending_correction,
    lock_registration,
    lock_session,
    lock_unused_tokens_for_registration,
    lock_user_role,
    lock_users,
    run_with_deadlock_retry,
)
from eventsync.services.audit_service import record_accepted_audit, record_rejected_audit
from eventsync.services.outbox_service import enqueue_outbox_event, fanout_committed_outbox_after_commit


def _as_utc(dt):
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _serialize_registration(reg: Registration, sess: Session, *, checked_in: bool, pending_corr: bool) -> dict:
    return {
        "id": reg.id,
        "registration_code": reg.registration_code,
        "participant_id": reg.participant_id,
        "session_id": reg.session_id,
        "session_title": sess.title,
        "event_id": sess.event_id,
        "starts_at": sess.starts_at.isoformat(),
        "ends_at": sess.ends_at.isoformat(),
        "cancellation_deadline": sess.cancellation_deadline.isoformat(),
        "status": reg.status,
        "registered_at": reg.registered_at.isoformat(),
        "cancelled_at": reg.cancelled_at.isoformat() if reg.cancelled_at else None,
        "checked_in": checked_in,
        "has_pending_correction": pending_corr,
    }


def register_for_session(*, participant_id: int, session_id: int) -> dict:
    ttl_seconds = current_app.config.get("CHECKIN_TOKEN_TTL_SECONDS", 900) or 900

    def _tx() -> dict:
        users = lock_users([participant_id], for_update=True)
        user = users.get(participant_id)
        if user is None or not user.is_active:
            raise AppError("ACCOUNT_INACTIVE", "User account is inactive.", status_code=401)
        if lock_user_role(participant_id, "participant", for_update=False) is None:
            raise AppError("FORBIDDEN", "Active participant role required.", status_code=403)

        sess = lock_session(session_id, for_update=True)
        if sess is None:
            raise AppError("SESSION_NOT_FOUND", "Session was not found.", status_code=404)
        event = db.session.get(Event, sess.event_id)
        if event is None or event.status != "published":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=participant_id,
                actor_role="participant",
                action="REGISTRATION_CREATE",
                entity_type="session",
                entity_id=session_id,
                reason_code="EVENT_NOT_PUBLISHED",
            )
            raise AppError("EVENT_NOT_PUBLISHED", "Event is not open for registration.", status_code=409)
        if sess.status not in ("scheduled", "ongoing"):
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=participant_id,
                actor_role="participant",
                action="REGISTRATION_CREATE",
                entity_type="session",
                entity_id=session_id,
                reason_code="SESSION_NOT_OPEN",
            )
            raise AppError("SESSION_NOT_OPEN", f"Session status '{sess.status}' does not accept registrations.", status_code=409)

        # Duplicate active registration check
        existing_confirmed = db.session.scalar(
            select(Registration.id).where(
                Registration.participant_id == participant_id,
                Registration.session_id == session_id,
                Registration.status == "confirmed",
            )
        )
        if existing_confirmed is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=participant_id,
                actor_role="participant",
                action="REGISTRATION_CREATE",
                entity_type="registration",
                entity_id=existing_confirmed,
                reason_code="DUPLICATE_REGISTRATION",
            )
            raise AppError(
                "DUPLICATE_REGISTRATION",
                "You already have a confirmed registration for this session.",
                status_code=409,
            )

        # Half-open [starts_at, ends_at) overlap check across all confirmed registrations
        overlap_session = db.session.scalar(
            select(Session)
            .join(Registration, Registration.session_id == Session.id)
            .where(
                Registration.participant_id == participant_id,
                Registration.status == "confirmed",
                Session.starts_at < sess.ends_at,
                Session.ends_at > sess.starts_at,
            )
        )
        if overlap_session is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=participant_id,
                actor_role="participant",
                action="REGISTRATION_CREATE",
                entity_type="session",
                entity_id=session_id,
                reason_code="TIME_CONFLICT",
                new_state={"conflicting_session_id": overlap_session.id},
            )
            raise AppError(
                "TIME_CONFLICT",
                f"Session overlaps with an existing confirmed registration (session {overlap_session.id}).",
                status_code=409,
                details={"conflicting_session_id": overlap_session.id},
            )

        # Strict capacity check on confirmed registrations
        confirmed_count = (
            db.session.scalar(
                select(func.count(Registration.id)).where(
                    Registration.session_id == session_id,
                    Registration.status == "confirmed",
                )
            )
            or 0
        )
        if confirmed_count >= sess.capacity:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=participant_id,
                actor_role="participant",
                action="REGISTRATION_CREATE",
                entity_type="session",
                entity_id=session_id,
                reason_code="SESSION_FULL",
            )
            raise AppError("SESSION_FULL", "Session has reached maximum capacity.", status_code=409)

        now = utcnow()
        reg = Registration(
            registration_code=generate_registration_code(),
            participant_id=participant_id,
            session_id=session_id,
            status="confirmed",
            registered_at=now,
        )
        db.session.add(reg)
        try:
            db.session.flush()
        except IntegrityError as exc:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=participant_id,
                actor_role="participant",
                action="REGISTRATION_CREATE",
                entity_type="session",
                entity_id=session_id,
                reason_code="DUPLICATE_REGISTRATION",
            )
            raise AppError("DUPLICATE_REGISTRATION", "Duplicate confirmed registration.", status_code=409) from exc

        raw_token = generate_opaque_token()
        token_row = CheckinToken(
            registration_id=reg.id,
            token_hash=hash_token(raw_token),
            issued_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        db.session.add(token_row)
        db.session.flush()

        record_accepted_audit(
            actor_user_id=participant_id,
            actor_role="participant",
            action="REGISTRATION_CREATE",
            entity_type="registration",
            entity_id=reg.id,
            new_state={
                "session_id": session_id,
                "registration_code": reg.registration_code,
                "token_id": token_row.id,
            },
        )
        enqueue_outbox_event(
            event_type="registration.confirmed",
            aggregate_type="registration",
            aggregate_id=reg.id,
            scope_event_id=sess.event_id,
            scope_session_id=sess.id,
            scope_participant_id=participant_id,
            payload={
                "registration_id": reg.id,
                "session_id": sess.id,
                "confirmed_registrations": int(confirmed_count) + 1,
                "remaining_capacity": max(0, sess.capacity - (int(confirmed_count) + 1)),
            },
        )
        db.session.commit()

        data = _serialize_registration(reg, sess, checked_in=False, pending_corr=False)
        data["checkin_token"] = {
            "id": token_row.id,
            "token": raw_token,
            "issued_at": token_row.issued_at.isoformat(),
            "expires_at": token_row.expires_at.isoformat(),
        }
        return data

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def cancel_registration(*, participant_id: int, registration_id: int) -> dict:
    def _tx() -> dict:
        users = lock_users([participant_id], for_update=False)
        user = users.get(participant_id)
        if user is None or not user.is_active:
            raise AppError("ACCOUNT_INACTIVE", "User account is inactive.", status_code=401)
        if lock_user_role(participant_id, "participant", for_update=False) is None:
            raise AppError("FORBIDDEN", "Active participant role required.", status_code=403)

        reg_prelim = db.session.get(Registration, registration_id)
        if reg_prelim is None:
            raise AppError("REGISTRATION_NOT_FOUND", "Registration was not found.", status_code=404)
        if reg_prelim.participant_id != participant_id:
            raise AppError("FORBIDDEN", "You cannot cancel another participant's registration.", status_code=403)

        sess = lock_session(reg_prelim.session_id, for_update=False)
        assert sess is not None
        reg = lock_registration(registration_id, for_update=True)
        assert reg is not None

        if reg.status == "cancelled":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=participant_id,
                actor_role="participant",
                action="REGISTRATION_CANCEL",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="REGISTRATION_ALREADY_CANCELLED",
            )
            raise AppError("REGISTRATION_ALREADY_CANCELLED", "Registration is already cancelled.", status_code=409)

        # Pending correction blocks cancellation (V2.1 rule)
        pending_corr = lock_pending_correction(reg.id, for_update=True)
        if pending_corr is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=participant_id,
                actor_role="participant",
                action="REGISTRATION_CANCEL",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="CANCELLATION_BLOCKED_PENDING_CORRECTION",
                new_state={"pending_correction_id": pending_corr.id},
            )
            raise AppError(
                "CANCELLATION_BLOCKED_PENDING_CORRECTION",
                "Cannot cancel while a pending attendance correction request exists; organizer review is required first.",
                status_code=409,
            )

        # Revoke/check tokens & active check-ins in hierarchy order
        unused_tokens = lock_unused_tokens_for_registration(reg.id, for_update=True)
        active_checkin = lock_active_checkin(reg.id, for_update=False)
        if active_checkin is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=participant_id,
                actor_role="participant",
                action="REGISTRATION_CANCEL",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="CANCELLATION_BLOCKED_ACTIVE_CHECKIN",
                new_state={"checkin_id": active_checkin.id},
            )
            raise AppError(
                "CANCELLATION_BLOCKED_ACTIVE_CHECKIN",
                "Cannot cancel a registration after an active check-in; use the attendance correction workflow.",
                status_code=409,
            )

        now = utcnow()
        if now >= _as_utc(sess.cancellation_deadline):
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=participant_id,
                actor_role="participant",
                action="REGISTRATION_CANCEL",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="CANCELLATION_CUTOFF_PASSED",
            )
            raise AppError(
                "CANCELLATION_CUTOFF_PASSED",
                "The cancellation deadline for this session has passed.",
                status_code=409,
            )

        reg.status = "cancelled"
        reg.cancelled_at = now
        revoked_token_ids = []
        for tok in unused_tokens:
            tok.revoked_at = now
            tok.revoke_reason = "registration_cancelled"
            revoked_token_ids.append(tok.id)

        confirmed_after = (
            db.session.scalar(
                select(func.count(Registration.id)).where(
                    Registration.session_id == sess.id,
                    Registration.status == "confirmed",
                )
            )
            or 0
        )
        # Note: reg.status updated in ORM session; flush before counting
        db.session.flush()
        confirmed_after = (
            db.session.scalar(
                select(func.count(Registration.id)).where(
                    Registration.session_id == sess.id,
                    Registration.status == "confirmed",
                )
            )
            or 0
        )

        record_accepted_audit(
            actor_user_id=participant_id,
            actor_role="participant",
            action="REGISTRATION_CANCEL",
            entity_type="registration",
            entity_id=reg.id,
            old_state={"status": "confirmed"},
            new_state={"status": "cancelled", "revoked_token_ids": revoked_token_ids},
        )
        enqueue_outbox_event(
            event_type="registration.cancelled",
            aggregate_type="registration",
            aggregate_id=reg.id,
            scope_event_id=sess.event_id,
            scope_session_id=sess.id,
            scope_participant_id=participant_id,
            payload={
                "registration_id": reg.id,
                "session_id": sess.id,
                "confirmed_registrations": int(confirmed_after),
                "remaining_capacity": max(0, sess.capacity - int(confirmed_after)),
            },
        )
        db.session.commit()
        return _serialize_registration(reg, sess, checked_in=False, pending_corr=False)

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def refresh_checkin_token(*, participant_id: int, registration_id: int) -> dict:
    ttl_seconds = current_app.config.get("CHECKIN_TOKEN_TTL_SECONDS", 900) or 900
    allow_before_window = current_app.config.get("ALLOW_TOKEN_REFRESH_BEFORE_CHECKIN_WINDOW", True)
    open_mins = current_app.config.get("CHECKIN_WINDOW_OPEN_MINUTES_BEFORE", 30)
    close_mins = current_app.config.get("CHECKIN_WINDOW_CLOSE_MINUTES_AFTER", 0)

    def _tx() -> dict:
        users = lock_users([participant_id], for_update=False)
        user = users.get(participant_id)
        if user is None or not user.is_active:
            raise AppError("ACCOUNT_INACTIVE", "User account is inactive.", status_code=401)
        if lock_user_role(participant_id, "participant", for_update=False) is None:
            raise AppError("FORBIDDEN", "Active participant role required.", status_code=403)

        reg_prelim = db.session.get(Registration, registration_id)
        if reg_prelim is None:
            raise AppError("REGISTRATION_NOT_FOUND", "Registration was not found.", status_code=404)
        if reg_prelim.participant_id != participant_id:
            raise AppError("FORBIDDEN", "You cannot access another participant's check-in token.", status_code=403)

        sess = lock_session(reg_prelim.session_id, for_update=False)
        assert sess is not None
        reg = lock_registration(registration_id, for_update=True)
        assert reg is not None

        if reg.status != "confirmed":
            raise AppError("REGISTRATION_CANCELLED", "Cannot issue token for a cancelled registration.", status_code=409)
        if sess.status in ("cancelled", "completed"):
            raise AppError("SESSION_CLOSED", f"Session is '{sess.status}'.", status_code=409)

        now = utcnow()
        if close_mins is not None and now > _as_utc(sess.ends_at) + timedelta(minutes=close_mins):
            raise AppError("CHECKIN_WINDOW_CLOSED", "Session check-in window has closed.", status_code=409)
        if not allow_before_window and open_mins is not None:
            if now < _as_utc(sess.starts_at) - timedelta(minutes=open_mins):
                raise AppError("CHECKIN_WINDOW_NOT_OPEN", "Check-in token refresh opens closer to session start.", status_code=409)

        unused_tokens = lock_unused_tokens_for_registration(reg.id, for_update=True)
        active_checkin = lock_active_checkin(reg.id, for_update=False)
        if active_checkin is not None:
            raise AppError("ALREADY_CHECKED_IN", "Participant is already checked in for this registration.", status_code=409)

        superseded_ids = []
        for tok in unused_tokens:
            tok.revoked_at = now
            tok.revoke_reason = "superseded"
            superseded_ids.append(tok.id)

        raw_token = generate_opaque_token()
        new_tok = CheckinToken(
            registration_id=reg.id,
            token_hash=hash_token(raw_token),
            issued_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        db.session.add(new_tok)
        db.session.flush()

        record_accepted_audit(
            actor_user_id=participant_id,
            actor_role="participant",
            action="CHECKIN_TOKEN_REFRESH",
            entity_type="checkin_token",
            entity_id=new_tok.id,
            new_state={"registration_id": reg.id, "superseded_token_ids": superseded_ids},
        )
        db.session.commit()
        return {
            "id": new_tok.id,
            "registration_id": reg.id,
            "registration_code": reg.registration_code,
            "token": raw_token,
            "issued_at": new_tok.issued_at.isoformat(),
            "expires_at": new_tok.expires_at.isoformat(),
        }

    return run_with_deadlock_retry(_tx)


def list_my_registrations(participant_id: int) -> list[dict]:
    regs = db.session.scalars(
        select(Registration)
        .where(Registration.participant_id == participant_id)
        .order_by(Registration.registered_at.desc())
    ).all()
    out = []
    for reg in regs:
        sess = db.session.get(Session, reg.session_id)
        assert sess is not None
        checked_in = (
            db.session.scalar(
                select(Checkin.id).where(Checkin.registration_id == reg.id, Checkin.is_active.is_(True))
            )
            is not None
        )
        pending_corr = (
            db.session.scalar(
                select(CorrectionRequest.id).where(
                    CorrectionRequest.registration_id == reg.id, CorrectionRequest.status == "pending"
                )
            )
            is not None
        )
        out.append(_serialize_registration(reg, sess, checked_in=checked_in, pending_corr=pending_corr))
    return out


def get_my_registration_detail(*, participant_id: int, registration_id: int) -> dict:
    reg = db.session.get(Registration, registration_id)
    if reg is None:
        raise AppError("REGISTRATION_NOT_FOUND", "Registration was not found.", status_code=404)
    if reg.participant_id != participant_id:
        raise AppError("FORBIDDEN", "You do not own this registration.", status_code=403)
    sess = db.session.get(Session, reg.session_id)
    assert sess is not None
    active_checkin = db.session.scalar(
        select(Checkin).where(Checkin.registration_id == reg.id, Checkin.is_active.is_(True))
    )
    pending_corr = db.session.scalar(
        select(CorrectionRequest).where(
            CorrectionRequest.registration_id == reg.id, CorrectionRequest.status == "pending"
        )
    )
    latest_token = db.session.scalar(
        select(CheckinToken)
        .where(CheckinToken.registration_id == reg.id)
        .order_by(CheckinToken.issued_at.desc())
    )
    data = _serialize_registration(
        reg,
        sess,
        checked_in=active_checkin is not None,
        pending_corr=pending_corr is not None,
    )
    data["latest_token_metadata"] = (
        {
            "id": latest_token.id,
            "status": (
                "used"
                if latest_token.used_at is not None
                else (
                    "revoked"
                    if latest_token.revoked_at is not None
                    else ("expired" if _as_utc(latest_token.expires_at) <= utcnow() else "active")
                )
            ),
            "issued_at": latest_token.issued_at.isoformat(),
            "expires_at": latest_token.expires_at.isoformat(),
            "used_at": latest_token.used_at.isoformat() if latest_token.used_at else None,
            "revoked_at": latest_token.revoked_at.isoformat() if latest_token.revoked_at else None,
            "revoke_reason": latest_token.revoke_reason,
        }
        if latest_token
        else None
    )
    return data


def list_my_attendance_history(participant_id: int) -> list[dict]:
    rows = db.session.execute(
        select(Checkin, Registration, Session)
        .join(Registration, Registration.id == Checkin.registration_id)
        .join(Session, Session.id == Registration.session_id)
        .where(Registration.participant_id == participant_id)
        .order_by(Checkin.checked_in_at.desc())
    ).all()
    return [
        {
            "checkin_id": c.id,
            "registration_id": r.id,
            "registration_code": r.registration_code,
            "session_id": s.id,
            "session_title": s.title,
            "source": c.source,
            "is_active": c.is_active,
            "checked_in_at": c.checked_in_at.isoformat(),
        }
        for c, r, s in rows
    ]
