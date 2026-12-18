from __future__ import annotations

from datetime import timedelta, timezone

from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models import Checkin, CorrectionRequest, Event, Registration, Session, User
from eventsync.models.types import utcnow
from eventsync.repositories.locks import (
    lock_active_checkin,
    lock_checkin_by_id,
    lock_correction_by_id,
    lock_event,
    lock_pending_correction,
    lock_registration,
    lock_session,
    lock_user_role,
    lock_users,
    lock_volunteer_assignment,
    run_with_deadlock_retry,
)
from eventsync.repositories.pagination import paginate_items
from eventsync.services.audit_service import record_accepted_audit, record_rejected_audit
from eventsync.services.authorization import authorize_operational_actor, ensure_event_access, resolve_actor_id
from eventsync.services.outbox_service import enqueue_outbox_event, fanout_committed_outbox_after_commit


def _as_utc(dt):
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _serialize_correction(c: CorrectionRequest) -> dict:
    reg = db.session.get(Registration, c.registration_id)
    sess = db.session.get(Session, reg.session_id) if reg else None
    event = db.session.get(Event, sess.event_id) if sess else None
    participant = db.session.get(User, reg.participant_id) if reg else None
    requester = db.session.get(User, c.requested_by)
    return {
        "id": c.id,
        "registration_id": c.registration_id,
        "registration_code": reg.registration_code if reg else None,
        "event_id": event.id if event else None,
        "event_title": event.title if event else None,
        "session_id": sess.id if sess else None,
        "session_title": sess.title if sess else None,
        "participant_name": participant.full_name if participant else None,
        "requester_name": requester.full_name if requester else None,
        "target_checkin_id": c.target_checkin_id,
        "correction_type": c.correction_type,
        "reason": c.reason,
        "requested_by": c.requested_by,
        "status": c.status,
        "is_direct": c.is_direct,
        "reviewed_by": c.reviewed_by,
        "requested_at": c.requested_at.isoformat(),
        "reviewed_at": c.reviewed_at.isoformat() if c.reviewed_at else None,
        "review_note": c.review_note,
    }


def _check_correction_window(sess: Session) -> None:
    window_hours = current_app.config.get("CORRECTION_WINDOW_HOURS_AFTER_SESSION")
    if window_hours is not None:
        if utcnow() > _as_utc(sess.ends_at) + timedelta(hours=window_hours):
            raise AppError("CORRECTION_WINDOW_CLOSED", "Attendance correction window has closed.", status_code=409)


def submit_volunteer_correction(
    *,
    volunteer_id: int,
    registration_id: int,
    correction_type: str,
    target_checkin_id: int | None,
    reason: str,
) -> dict:
    if correction_type == "mark_absent" and target_checkin_id is None:
        raise AppError("VALIDATION_ERROR", "target_checkin_id is required for mark_absent.", status_code=422)
    if correction_type == "mark_present" and target_checkin_id is not None:
        raise AppError("VALIDATION_ERROR", "target_checkin_id must be omitted for mark_present.", status_code=422)

    reg_prelim = db.session.get(Registration, registration_id)
    if reg_prelim is None:
        raise AppError("REGISTRATION_NOT_FOUND", "Registration was not found.", status_code=404)
    target_session_id = reg_prelim.session_id

    def _tx() -> dict:
        users = lock_users([volunteer_id], for_update=False)
        vol = users.get(volunteer_id)
        if vol is None or not vol.is_active:
            raise AppError("ACCOUNT_INACTIVE", "Volunteer account is inactive.", status_code=401)
        if lock_user_role(volunteer_id, "volunteer", for_update=False) is None:
            raise AppError("FORBIDDEN", "Active volunteer role required.", status_code=403)

        sess = lock_session(target_session_id, for_update=False)
        if sess is None:
            raise AppError("SESSION_NOT_FOUND", "Session was not found.", status_code=404)
        _check_correction_window(sess)

        if lock_volunteer_assignment(volunteer_id, target_session_id, for_update=False) is None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CORRECTION_REQUEST_CREATE",
                entity_type="registration",
                entity_id=registration_id,
                reason_code="VOLUNTEER_NOT_ASSIGNED",
            )
            raise AppError("VOLUNTEER_NOT_ASSIGNED", "Volunteer is not assigned to this session.", status_code=403)

        reg = lock_registration(registration_id, for_update=True)
        if reg is None:
            raise AppError("REGISTRATION_NOT_FOUND", "Registration was not found.", status_code=404)
        if reg.status != "confirmed":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CORRECTION_REQUEST_CREATE",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="REGISTRATION_NOT_CONFIRMED",
            )
            raise AppError(
                "REGISTRATION_NOT_CONFIRMED",
                "Attendance corrections require a confirmed registration.",
                status_code=409,
            )

        if lock_pending_correction(reg.id, for_update=True) is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CORRECTION_REQUEST_CREATE",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="PENDING_CORRECTION_EXISTS",
            )
            raise AppError(
                "PENDING_CORRECTION_EXISTS",
                "A pending correction request already exists for this registration.",
                status_code=409,
            )

        corr = CorrectionRequest(
            registration_id=reg.id,
            target_checkin_id=target_checkin_id,
            correction_type=correction_type,
            reason=reason.strip(),
            requested_by=volunteer_id,
            status="pending",
            is_direct=False,
        )
        db.session.add(corr)
        try:
            db.session.flush()
        except IntegrityError as exc:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=volunteer_id,
                actor_role="volunteer",
                action="CORRECTION_REQUEST_CREATE",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="CORRECTION_CONFLICT",
            )
            raise AppError("CORRECTION_CONFLICT", "Conflicting or invalid correction request.", status_code=409) from exc

        # Validate current attendance state (lock checkins after correction_requests)
        if correction_type == "mark_present":
            if lock_active_checkin(reg.id, for_update=False) is not None:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=volunteer_id,
                    actor_role="volunteer",
                    action="CORRECTION_REQUEST_CREATE",
                    entity_type="registration",
                    entity_id=reg.id,
                    reason_code="CORRECTION_NO_LONGER_APPLICABLE",
                )
                raise AppError(
                    "CORRECTION_NO_LONGER_APPLICABLE",
                    "Participant already has an active check-in.",
                    status_code=409,
                )
        else:
            assert target_checkin_id is not None
            target_ci = lock_checkin_by_id(target_checkin_id, for_update=False)
            if target_ci is None or target_ci.registration_id != reg.id or not target_ci.is_active:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=volunteer_id,
                    actor_role="volunteer",
                    action="CORRECTION_REQUEST_CREATE",
                    entity_type="registration",
                    entity_id=reg.id,
                    reason_code="CORRECTION_NO_LONGER_APPLICABLE",
                )
                raise AppError(
                    "CORRECTION_NO_LONGER_APPLICABLE",
                    "Target check-in is missing, belongs to another registration, or is already reversed.",
                    status_code=409,
                )

        record_accepted_audit(
            actor_user_id=volunteer_id,
            actor_role="volunteer",
            action="CORRECTION_REQUEST_CREATE",
            entity_type="correction_request",
            entity_id=corr.id,
            new_state={"registration_id": reg.id, "correction_type": correction_type},
        )
        enqueue_outbox_event(
            event_type="correction.requested",
            aggregate_type="correction_request",
            aggregate_id=corr.id,
            scope_event_id=sess.event_id,
            scope_session_id=sess.id,
            scope_participant_id=reg.participant_id,
            payload={"correction_id": corr.id, "registration_id": reg.id, "correction_type": correction_type, "status": "pending"},
        )
        db.session.commit()
        return _serialize_correction(corr)

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def list_volunteer_corrections(volunteer_id: int) -> list[dict]:
    rows = db.session.scalars(
        select(CorrectionRequest)
        .where(CorrectionRequest.requested_by == volunteer_id)
        .order_by(CorrectionRequest.requested_at.desc())
    ).all()
    return [_serialize_correction(r) for r in rows]


def approve_correction(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    correction_id: int,
    review_note: str | None = None,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)
    corr_prelim = db.session.get(CorrectionRequest, correction_id)
    if corr_prelim is None:
        raise AppError("CORRECTION_NOT_FOUND", "Correction request was not found.", status_code=404)
    reg_prelim = db.session.get(Registration, corr_prelim.registration_id)
    assert reg_prelim is not None
    sess_prelim = db.session.get(Session, reg_prelim.session_id)
    assert sess_prelim is not None
    prelim_event_id = sess_prelim.event_id
    prelim_session_id = sess_prelim.id
    prelim_reg_id = reg_prelim.id
    db.session.rollback()

    def _tx() -> dict:
        _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
        event = ensure_event_access(
            lock_event(prelim_event_id, for_update=False),
            actor_id=resolved_actor_id,
            acting_role=role,
        )
        sess = lock_session(prelim_session_id, for_update=False)
        assert sess is not None
        _check_correction_window(sess)

        reg = lock_registration(prelim_reg_id, for_update=True)
        assert reg is not None
        corr = lock_correction_by_id(correction_id, for_update=True)
        assert corr is not None

        if corr.requested_by == resolved_actor_id and not corr.is_direct:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=resolved_actor_id,
                actor_role=role,
                action="CORRECTION_APPROVE",
                entity_type="correction_request",
                entity_id=corr.id,
                reason_code="SELF_APPROVAL_FORBIDDEN",
            )
            raise AppError("FORBIDDEN", "A user cannot approve their own correction request.", status_code=403)

        if corr.status != "pending":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=resolved_actor_id,
                actor_role=role,
                action="CORRECTION_APPROVE",
                entity_type="correction_request",
                entity_id=corr.id,
                reason_code="CORRECTION_NOT_PENDING",
            )
            raise AppError("CORRECTION_NO_LONGER_APPLICABLE", f"Correction request is already '{corr.status}'.", status_code=409)

        if reg.status != "confirmed":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=resolved_actor_id,
                actor_role=role,
                action="CORRECTION_APPROVE",
                entity_type="correction_request",
                entity_id=corr.id,
                reason_code="REGISTRATION_NOT_CONFIRMED",
            )
            raise AppError("CORRECTION_NO_LONGER_APPLICABLE", "Registration is no longer confirmed.", status_code=409)

        now = utcnow()
        corr.status = "approved"
        corr.reviewed_by = resolved_actor_id
        corr.reviewed_at = now
        corr.review_note = review_note

        if corr.correction_type == "mark_present":
            existing_active = lock_active_checkin(reg.id, for_update=True)
            if existing_active is not None:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=resolved_actor_id,
                    actor_role=role,
                    action="CORRECTION_APPROVE",
                    entity_type="correction_request",
                    entity_id=corr.id,
                    reason_code="CORRECTION_NO_LONGER_APPLICABLE",
                    new_state={"existing_checkin_id": existing_active.id},
                )
                raise AppError(
                    "CORRECTION_NO_LONGER_APPLICABLE",
                    "An active check-in already exists for this registration; mark_present is obsolete.",
                    status_code=409,
                )
            new_ci = Checkin(
                registration_id=reg.id,
                checked_in_by=resolved_actor_id,
                checkin_token_id=None,
                source="correction",
                checked_in_at=now,
                is_active=True,
                created_by_correction_id=corr.id,
            )
            db.session.add(new_ci)
            db.session.flush()
            old_state = {"checked_in": False}
            new_state = {"checked_in": True, "checkin_id": new_ci.id, "correction_id": corr.id}
        else:
            assert corr.target_checkin_id is not None
            target_ci = lock_checkin_by_id(corr.target_checkin_id, for_update=True)
            if target_ci is None or target_ci.registration_id != reg.id or not target_ci.is_active:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=resolved_actor_id,
                    actor_role=role,
                    action="CORRECTION_APPROVE",
                    entity_type="correction_request",
                    entity_id=corr.id,
                    reason_code="CORRECTION_NO_LONGER_APPLICABLE",
                )
                raise AppError(
                    "CORRECTION_NO_LONGER_APPLICABLE",
                    "Target check-in is already inactive or invalid; mark_absent is obsolete.",
                    status_code=409,
                )
            target_ci.is_active = False
            target_ci.reversed_by_correction_id = corr.id
            old_state = {"checked_in": True, "checkin_id": target_ci.id}
            new_state = {"checked_in": False, "reversed_checkin_id": target_ci.id, "correction_id": corr.id}

        record_accepted_audit(
            actor_user_id=resolved_actor_id,
            actor_role=role,
            action="CORRECTION_APPROVE",
            entity_type="correction_request",
            entity_id=corr.id,
            old_state=old_state,
            new_state=new_state,
        )
        enqueue_outbox_event(
            event_type="correction.approved",
            aggregate_type="correction_request",
            aggregate_id=corr.id,
            scope_event_id=event.id,
            scope_session_id=sess.id,
            scope_participant_id=reg.participant_id,
            payload={
                "correction_id": corr.id,
                "registration_id": reg.id,
                "session_id": sess.id,
                "correction_type": corr.correction_type,
                "status": "approved",
            },
        )
        db.session.commit()
        return _serialize_correction(corr)

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def reject_correction(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    correction_id: int,
    review_note: str | None = None,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)
    corr_prelim = db.session.get(CorrectionRequest, correction_id)
    if corr_prelim is None:
        raise AppError("CORRECTION_NOT_FOUND", "Correction request was not found.", status_code=404)
    reg_prelim = db.session.get(Registration, corr_prelim.registration_id)
    assert reg_prelim is not None
    sess_prelim = db.session.get(Session, reg_prelim.session_id)
    assert sess_prelim is not None
    prelim_event_id = sess_prelim.event_id
    prelim_session_id = sess_prelim.id
    prelim_reg_id = reg_prelim.id
    db.session.rollback()

    def _tx() -> dict:
        _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
        event = ensure_event_access(
            lock_event(prelim_event_id, for_update=False),
            actor_id=resolved_actor_id,
            acting_role=role,
        )
        sess = lock_session(prelim_session_id, for_update=False)
        assert sess is not None

        reg = lock_registration(prelim_reg_id, for_update=True)
        assert reg is not None
        corr = lock_correction_by_id(correction_id, for_update=True)
        assert corr is not None

        if corr.status != "pending":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=resolved_actor_id,
                actor_role=role,
                action="CORRECTION_REJECT",
                entity_type="correction_request",
                entity_id=corr.id,
                reason_code="CORRECTION_NOT_PENDING",
            )
            raise AppError("CORRECTION_NO_LONGER_APPLICABLE", f"Correction request is already '{corr.status}'.", status_code=409)

        now = utcnow()
        corr.status = "rejected"
        corr.reviewed_by = resolved_actor_id
        corr.reviewed_at = now
        corr.review_note = review_note

        record_accepted_audit(
            actor_user_id=resolved_actor_id,
            actor_role=role,
            action="CORRECTION_REJECT",
            entity_type="correction_request",
            entity_id=corr.id,
            old_state={"status": "pending"},
            new_state={"status": "rejected", "review_note": review_note},
        )
        enqueue_outbox_event(
            event_type="correction.rejected",
            aggregate_type="correction_request",
            aggregate_id=corr.id,
            scope_event_id=event.id,
            scope_session_id=sess.id,
            scope_participant_id=reg.participant_id,
            payload={"correction_id": corr.id, "registration_id": reg.id, "session_id": sess.id, "status": "rejected"},
        )
        db.session.commit()
        return _serialize_correction(corr)

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def direct_organizer_correction(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    registration_id: int,
    correction_type: str,
    target_checkin_id: int | None,
    reason: str,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)
    if not reason or not reason.strip():
        raise AppError("VALIDATION_ERROR", "A reason is required for direct attendance corrections.", status_code=422)
    if correction_type == "mark_absent" and target_checkin_id is None:
        raise AppError("VALIDATION_ERROR", "target_checkin_id is required for mark_absent.", status_code=422)
    if correction_type == "mark_present" and target_checkin_id is not None:
        raise AppError("VALIDATION_ERROR", "target_checkin_id must be omitted for mark_present.", status_code=422)

    reg_prelim = db.session.get(Registration, registration_id)
    if reg_prelim is None:
        raise AppError("REGISTRATION_NOT_FOUND", "Registration was not found.", status_code=404)
    sess_prelim = db.session.get(Session, reg_prelim.session_id)
    assert sess_prelim is not None

    def _tx() -> dict:
        _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
        event = ensure_event_access(
            lock_event(sess_prelim.event_id, for_update=False),
            actor_id=resolved_actor_id,
            acting_role=role,
        )
        sess = lock_session(sess_prelim.id, for_update=False)
        assert sess is not None
        _check_correction_window(sess)

        reg = lock_registration(registration_id, for_update=True)
        assert reg is not None
        if reg.status != "confirmed":
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=resolved_actor_id,
                actor_role=role,
                action="CORRECTION_DIRECT",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="REGISTRATION_NOT_CONFIRMED",
            )
            raise AppError("REGISTRATION_NOT_CONFIRMED", "Attendance corrections require a confirmed registration.", status_code=409)

        if lock_pending_correction(reg.id, for_update=True) is not None:
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=resolved_actor_id,
                actor_role=role,
                action="CORRECTION_DIRECT",
                entity_type="registration",
                entity_id=reg.id,
                reason_code="PENDING_CORRECTION_EXISTS",
            )
            raise AppError(
                "PENDING_CORRECTION_EXISTS",
                "Resolve the existing pending correction request before executing a direct override.",
                status_code=409,
            )

        now = utcnow()
        corr = CorrectionRequest(
            registration_id=reg.id,
            target_checkin_id=target_checkin_id,
            correction_type=correction_type,
            reason=reason.strip(),
            requested_by=resolved_actor_id,
            status="approved",
            is_direct=True,
            reviewed_by=resolved_actor_id,
            requested_at=now,
            reviewed_at=now,
        )
        db.session.add(corr)
        db.session.flush()

        if correction_type == "mark_present":
            if lock_active_checkin(reg.id, for_update=True) is not None:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=resolved_actor_id,
                    actor_role=role,
                    action="CORRECTION_DIRECT",
                    entity_type="registration",
                    entity_id=reg.id,
                    reason_code="CORRECTION_NO_LONGER_APPLICABLE",
                )
                raise AppError("CORRECTION_NO_LONGER_APPLICABLE", "Participant already has an active check-in.", status_code=409)
            new_ci = Checkin(
                registration_id=reg.id,
                checked_in_by=resolved_actor_id,
                checkin_token_id=None,
                source="correction",
                checked_in_at=now,
                is_active=True,
                created_by_correction_id=corr.id,
            )
            db.session.add(new_ci)
            db.session.flush()
            old_state = {"checked_in": False}
            new_state = {"checked_in": True, "checkin_id": new_ci.id, "correction_id": corr.id}
        else:
            assert target_checkin_id is not None
            target_ci = lock_checkin_by_id(target_checkin_id, for_update=True)
            if target_ci is None or target_ci.registration_id != reg.id or not target_ci.is_active:
                db.session.rollback()
                record_rejected_audit(
                    actor_user_id=resolved_actor_id,
                    actor_role=role,
                    action="CORRECTION_DIRECT",
                    entity_type="registration",
                    entity_id=reg.id,
                    reason_code="CORRECTION_NO_LONGER_APPLICABLE",
                )
                raise AppError(
                    "CORRECTION_NO_LONGER_APPLICABLE",
                    "Target check-in does not belong to this registration or is already reversed.",
                    status_code=409,
                )
            target_ci.is_active = False
            target_ci.reversed_by_correction_id = corr.id
            old_state = {"checked_in": True, "checkin_id": target_ci.id}
            new_state = {"checked_in": False, "reversed_checkin_id": target_ci.id, "correction_id": corr.id}

        record_accepted_audit(
            actor_user_id=resolved_actor_id,
            actor_role=role,
            action="CORRECTION_DIRECT",
            entity_type="correction_request",
            entity_id=corr.id,
            old_state=old_state,
            new_state=new_state,
        )
        enqueue_outbox_event(
            event_type="correction.direct_applied",
            aggregate_type="correction_request",
            aggregate_id=corr.id,
            scope_event_id=event.id,
            scope_session_id=sess.id,
            scope_participant_id=reg.participant_id,
            payload={
                "correction_id": corr.id,
                "registration_id": reg.id,
                "session_id": sess.id,
                "correction_type": correction_type,
                "status": "approved",
            },
        )
        db.session.commit()
        return _serialize_correction(corr)

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def list_organizer_corrections(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    event_id: int | None = None,
    session_id: int | None = None,
    status: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)
    _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
    stmt = (
        select(CorrectionRequest)
        .join(Registration, Registration.id == CorrectionRequest.registration_id)
        .join(Session, Session.id == Registration.session_id)
        .join(Event, Event.id == Session.event_id)
        .order_by(CorrectionRequest.requested_at.desc())
    )
    if role != "admin":
        stmt = stmt.where(Event.organizer_id == resolved_actor_id)
    if event_id is not None:
        stmt = stmt.where(Event.id == event_id)
    if session_id is not None:
        stmt = stmt.where(Session.id == session_id)
    if status is not None:
        stmt = stmt.where(CorrectionRequest.status == status)
    rows = db.session.scalars(stmt).all()
    items = [_serialize_correction(r) for r in rows]
    paged, pagination = paginate_items(items, page=page, page_size=page_size)
    return {"corrections": paged, "pagination": pagination}
