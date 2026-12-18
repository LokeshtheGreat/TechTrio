from __future__ import annotations

from datetime import timezone
from sqlalchemy import and_, func, or_, select

from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models.types import utcnow
from eventsync.models import (
    AuditLog,
    Checkin,
    CheckinToken,
    CorrectionRequest,
    Event,
    Registration,
    RoleInvitation,
    Session,
    User,
    VolunteerAssignment,
)
from eventsync.repositories.pagination import paginate_items
from eventsync.services.authorization import authorize_operational_actor, ensure_event_access, resolve_actor_id
from eventsync.services.outbox_service import build_authoritative_snapshot


def get_organizer_event_stats(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    event_id: int,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)
    _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
    ensure_event_access(db.session.get(Event, event_id), actor_id=resolved_actor_id, acting_role=role)
    return build_authoritative_snapshot(scope_type=role, user_id=resolved_actor_id, event_id=event_id)


def list_session_registrations_and_attendance(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    session_id: int,
    q: str | None = None,
    status: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)
    _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
    sess = db.session.get(Session, session_id)
    if sess is None:
        raise AppError("SESSION_NOT_FOUND", "Session was not found.", status_code=404)
    ensure_event_access(
        sess.event,
        actor_id=resolved_actor_id,
        acting_role=role,
        forbidden_message="You do not manage this session.",
    )

    all_rows = db.session.execute(
        select(Registration, User)
        .join(User, User.id == Registration.participant_id)
        .where(Registration.session_id == session_id)
        .order_by(Registration.registered_at.desc())
    ).all()

    confirmed_count = 0
    checked_in_count = 0
    filtered_items = []
    search_term = q.strip().lower() if q else None

    for reg, user in all_rows:
        active_ci = db.session.scalar(
            select(Checkin).where(Checkin.registration_id == reg.id, Checkin.is_active.is_(True))
        )
        if reg.status == "confirmed":
            confirmed_count += 1
        if active_ci is not None:
            checked_in_count += 1

        if status == "checked_in":
            if reg.status != "confirmed" or active_ci is None:
                continue
        elif status == "absent":
            if reg.status != "confirmed" or active_ci is not None:
                continue
        elif status and reg.status != status:
            continue
        if search_term:
            haystack = f"{reg.registration_code} {user.full_name} {user.email}".lower()
            if search_term not in haystack:
                continue

        pending_corr = db.session.scalar(
            select(CorrectionRequest).where(
                CorrectionRequest.registration_id == reg.id, CorrectionRequest.status == "pending"
            )
        )
        filtered_items.append(
            {
                "registration_id": reg.id,
                "registration_code": reg.registration_code,
                "participant_id": user.id,
                "full_name": user.full_name,
                "email": user.email,
                "status": reg.status,
                "registered_at": reg.registered_at.isoformat(),
                "cancelled_at": reg.cancelled_at.isoformat() if reg.cancelled_at else None,
                "checked_in": active_ci is not None,
                "active_checkin_id": active_ci.id if active_ci else None,
                "checkin_source": active_ci.source if active_ci else None,
                "checked_in_at": active_ci.checked_in_at.isoformat() if active_ci else None,
                "has_pending_correction": pending_corr is not None,
            }
        )

    paged_items, pagination = paginate_items(filtered_items, page=page, page_size=page_size)
    return {
        "session_id": sess.id,
        "session_title": sess.title,
        "cancellation_deadline": sess.cancellation_deadline.isoformat(),
        "capacity": sess.capacity,
        "confirmed_registrations": confirmed_count,
        "remaining_capacity": max(0, sess.capacity - confirmed_count),
        "active_checkins": checked_in_count,
        "registrations": paged_items,
        "pagination": pagination,
    }


def get_organizer_registration_detail(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    registration_id: int,
) -> dict:
    """Return actor-scoped registration and attendance detail without exposing raw tokens."""
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)
    _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
    reg = db.session.get(Registration, registration_id)
    if reg is None:
        raise AppError("REGISTRATION_NOT_FOUND", "Registration was not found.", status_code=404)
    sess = db.session.get(Session, reg.session_id)
    assert sess is not None
    event = db.session.get(Event, sess.event_id)
    ensure_event_access(
        event,
        actor_id=resolved_actor_id,
        acting_role=role,
        forbidden_message="You do not manage this registration.",
    )
    assert event is not None

    participant = db.session.get(User, reg.participant_id)
    assert participant is not None
    active_ci = db.session.scalar(
        select(Checkin).where(Checkin.registration_id == reg.id, Checkin.is_active.is_(True))
    )
    ci_actor = db.session.get(User, active_ci.checked_in_by) if active_ci else None
    pending_corr = db.session.scalar(
        select(CorrectionRequest).where(
            CorrectionRequest.registration_id == reg.id,
            CorrectionRequest.status == "pending",
        )
    )
    latest_token = db.session.scalar(
        select(CheckinToken)
        .where(CheckinToken.registration_id == reg.id)
        .order_by(CheckinToken.issued_at.desc())
    )

    return {
        "registration_id": reg.id,
        "registration_code": reg.registration_code,
        "status": reg.status,
        "registered_at": reg.registered_at.isoformat(),
        "cancelled_at": reg.cancelled_at.isoformat() if reg.cancelled_at else None,
        "participant": {
            "id": participant.id,
            "full_name": participant.full_name,
            "email": participant.email,
        },
        "event": {
            "id": event.id,
            "title": event.title,
        },
        "session": {
            "id": sess.id,
            "title": sess.title,
            "venue": sess.venue,
            "starts_at": sess.starts_at.isoformat(),
            "ends_at": sess.ends_at.isoformat(),
            "cancellation_deadline": sess.cancellation_deadline.isoformat(),
        },
        "checked_in": active_ci is not None,
        "active_checkin": (
            {
                "checkin_id": active_ci.id,
                "source": active_ci.source,
                "checked_in_at": active_ci.checked_in_at.isoformat(),
                "checked_in_by": active_ci.checked_in_by,
                "checked_in_by_name": ci_actor.full_name if ci_actor else None,
                "is_active": active_ci.is_active,
            }
            if active_ci
            else None
        ),
        "has_pending_correction": pending_corr is not None,
        "pending_correction_id": pending_corr.id if pending_corr else None,
        "latest_token_metadata": (
            {
                "id": latest_token.id,
                "status": (
                    "used"
                    if latest_token.used_at is not None
                    else (
                        "revoked"
                        if latest_token.revoked_at is not None
                        else (
                            "expired"
                            if (
                                latest_token.expires_at
                                if latest_token.expires_at.tzinfo is not None
                                else latest_token.expires_at.replace(tzinfo=timezone.utc)
                            )
                            <= utcnow()
                            else "active"
                        )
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
        ),
    }


def list_audit_logs(
    *,
    organizer_id: int,
    event_id: int | None = None,
    entity_type: str | None = None,
    result: str | None = None,
    action: str | None = None,
    limit: int = 100,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    """Return audit logs strictly scoped at the SQL level to events/entities managed by organizer_id."""
    if event_id is not None:
        event = db.session.get(Event, event_id)
        if event is None:
            raise AppError("EVENT_NOT_FOUND", "Event was not found.", status_code=404)
        if event.organizer_id != organizer_id:
            raise AppError("FORBIDDEN", "You do not manage this event.", status_code=403)

    def _event_filter():
        return (Event.organizer_id == organizer_id) if event_id is None else and_(
            Event.organizer_id == organizer_id, Event.id == event_id
        )

    event_ids = select(Event.id).where(_event_filter())
    session_ids = select(Session.id).join(Event, Event.id == Session.event_id).where(_event_filter())
    reg_ids = (
        select(Registration.id)
        .join(Session, Session.id == Registration.session_id)
        .join(Event, Event.id == Session.event_id)
        .where(_event_filter())
    )
    checkin_ids = (
        select(Checkin.id)
        .join(Registration, Registration.id == Checkin.registration_id)
        .join(Session, Session.id == Registration.session_id)
        .join(Event, Event.id == Session.event_id)
        .where(_event_filter())
    )
    token_ids = (
        select(CheckinToken.id)
        .join(Registration, Registration.id == CheckinToken.registration_id)
        .join(Session, Session.id == Registration.session_id)
        .join(Event, Event.id == Session.event_id)
        .where(_event_filter())
    )
    corr_ids = (
        select(CorrectionRequest.id)
        .join(Registration, Registration.id == CorrectionRequest.registration_id)
        .join(Session, Session.id == Registration.session_id)
        .join(Event, Event.id == Session.event_id)
        .where(_event_filter())
    )
    assign_ids = (
        select(VolunteerAssignment.id)
        .join(Session, Session.id == VolunteerAssignment.session_id)
        .join(Event, Event.id == Session.event_id)
        .where(_event_filter())
    )

    ownership_clauses = [
        and_(AuditLog.entity_type == "event", AuditLog.entity_id.in_(event_ids)),
        and_(AuditLog.entity_type == "session", AuditLog.entity_id.in_(session_ids)),
        and_(AuditLog.entity_type == "registration", AuditLog.entity_id.in_(reg_ids)),
        and_(AuditLog.entity_type == "checkin", AuditLog.entity_id.in_(checkin_ids)),
        and_(AuditLog.entity_type == "checkin_token", AuditLog.entity_id.in_(token_ids)),
        and_(AuditLog.entity_type == "correction_request", AuditLog.entity_id.in_(corr_ids)),
        and_(AuditLog.entity_type == "volunteer_assignment", AuditLog.entity_id.in_(assign_ids)),
    ]
    if event_id is None:
        invite_ids = select(RoleInvitation.id).where(
            RoleInvitation.invited_by == organizer_id,
            RoleInvitation.target_role == "volunteer",
        )
        ownership_clauses.append(
            and_(
                AuditLog.entity_type.in_(["volunteer_invitation", "role_invitation"]),
                AuditLog.entity_id.in_(invite_ids),
            )
        )
        ownership_clauses.append(
            and_(
                AuditLog.entity_type.in_(["volunteer_invitation", "role_invitation"]),
                AuditLog.entity_id.is_(None),
                AuditLog.actor_user_id == organizer_id,
                AuditLog.actor_role == "organizer",
            )
        )
        ownership_clauses.append(
            and_(
                AuditLog.entity_type.in_(["user", "user_role"]),
                AuditLog.actor_user_id == organizer_id,
            )
        )

    stmt = (
        select(AuditLog)
        .where(or_(*ownership_clauses))
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    )
    if entity_type:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    if result:
        stmt = stmt.where(AuditLog.result == result)
    if action:
        stmt = stmt.where(AuditLog.action == action)

    if page is None and page_size is None:
        eff_limit = max(1, min(limit, 500))
        rows = db.session.scalars(stmt.limit(eff_limit)).all()
        serialized = [_serialize_audit(r) for r in rows]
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
    return {
        "audit_logs": [_serialize_audit(r) for r in paged_rows],
        "pagination": pagination,
    }


def list_platform_registrations(
    *,
    actor_id: int,
    acting_role: str,
    event_id: int | None = None,
    session_id: int | None = None,
    participant_id: int | None = None,
    status: str | None = None,
    q: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    """List registrations across events/sessions for Administrators or owned events for Organizers."""
    _, role = authorize_operational_actor(actor_id=actor_id, acting_role=acting_role)
    stmt = (
        select(Registration, User, Session, Event)
        .join(User, User.id == Registration.participant_id)
        .join(Session, Session.id == Registration.session_id)
        .join(Event, Event.id == Session.event_id)
        .order_by(Registration.registered_at.desc(), Registration.id.desc())
    )
    if role != "admin":
        stmt = stmt.where(Event.organizer_id == actor_id)
    if event_id is not None:
        stmt = stmt.where(Event.id == event_id)
    if session_id is not None:
        stmt = stmt.where(Session.id == session_id)
    if participant_id is not None:
        stmt = stmt.where(Registration.participant_id == participant_id)

    all_rows = db.session.execute(stmt).all()
    filtered_items = []
    search_term = q.strip().lower() if q else None

    for reg, user, sess, ev in all_rows:
        active_ci = db.session.scalar(
            select(Checkin).where(Checkin.registration_id == reg.id, Checkin.is_active.is_(True))
        )
        if status == "checked_in":
            if reg.status != "confirmed" or active_ci is None:
                continue
        elif status == "absent":
            if reg.status != "confirmed" or active_ci is not None:
                continue
        elif status and reg.status != status:
            continue

        if search_term:
            haystack = f"{reg.registration_code} {user.full_name} {user.email} {sess.title} {ev.title}".lower()
            if search_term not in haystack:
                continue

        pending_corr = db.session.scalar(
            select(CorrectionRequest.id).where(
                CorrectionRequest.registration_id == reg.id,
                CorrectionRequest.status == "pending",
            )
        )
        filtered_items.append(
            {
                "registration_id": reg.id,
                "registration_code": reg.registration_code,
                "participant_id": user.id,
                "full_name": user.full_name,
                "email": user.email,
                "event_id": ev.id,
                "event_title": ev.title,
                "session_id": sess.id,
                "session_title": sess.title,
                "status": reg.status,
                "registered_at": reg.registered_at.isoformat(),
                "cancelled_at": reg.cancelled_at.isoformat() if reg.cancelled_at else None,
                "checked_in": active_ci is not None,
                "active_checkin_id": active_ci.id if active_ci else None,
                "checkin_source": active_ci.source if active_ci else None,
                "checked_in_at": active_ci.checked_in_at.isoformat() if active_ci else None,
                "has_pending_correction": pending_corr is not None,
            }
        )

    paged_items, pagination = paginate_items(filtered_items, page=page, page_size=page_size)
    return {"registrations": paged_items, "pagination": pagination}


def list_platform_checkins(
    *,
    actor_id: int,
    acting_role: str,
    event_id: int | None = None,
    session_id: int | None = None,
    registration_id: int | None = None,
    is_active: bool | None = None,
    source: str | None = None,
    q: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    """List check-in oversight history without exposing check-in tokens."""
    _, role = authorize_operational_actor(actor_id=actor_id, acting_role=acting_role)
    stmt = (
        select(Checkin, Registration, Session, Event, User)
        .join(Registration, Registration.id == Checkin.registration_id)
        .join(Session, Session.id == Registration.session_id)
        .join(Event, Event.id == Session.event_id)
        .join(User, User.id == Registration.participant_id)
        .order_by(Checkin.checked_in_at.desc(), Checkin.id.desc())
    )
    if role != "admin":
        stmt = stmt.where(Event.organizer_id == actor_id)
    if event_id is not None:
        stmt = stmt.where(Event.id == event_id)
    if session_id is not None:
        stmt = stmt.where(Session.id == session_id)
    if registration_id is not None:
        stmt = stmt.where(Checkin.registration_id == registration_id)
    if is_active is not None:
        stmt = stmt.where(Checkin.is_active.is_(is_active))
    if source:
        stmt = stmt.where(Checkin.source == source)

    rows = db.session.execute(stmt).all()
    actor_ids = {ci.checked_in_by for ci, _, _, _, _ in rows}
    actor_names: dict[int, str] = {}
    if actor_ids:
        actor_names = {
            uid: name
            for uid, name in db.session.execute(
                select(User.id, User.full_name).where(User.id.in_(actor_ids))
            ).all()
        }

    search_term = q.strip().lower() if q else None
    items = []
    for ci, reg, sess, ev, participant in rows:
        checker_name = actor_names.get(ci.checked_in_by)
        if search_term:
            hay = f"{reg.registration_code} {participant.full_name} {participant.email} {sess.title} {ev.title} {checker_name or ''}".lower()
            if search_term not in hay:
                continue
        items.append(
            {
                "id": ci.id,
                "registration_id": reg.id,
                "registration_code": reg.registration_code,
                "registration_status": reg.status,
                "event_id": ev.id,
                "event_title": ev.title,
                "session_id": sess.id,
                "session_title": sess.title,
                "participant_id": participant.id,
                "participant_name": participant.full_name,
                "participant_email": participant.email,
                "checked_in_by": ci.checked_in_by,
                "checked_in_by_name": checker_name,
                "source": ci.source,
                "is_active": ci.is_active,
                "checked_in_at": ci.checked_in_at.isoformat(),
                "created_by_correction_id": ci.created_by_correction_id,
                "reversed_by_correction_id": ci.reversed_by_correction_id,
            }
        )

    paged, pagination = paginate_items(items, page=page, page_size=page_size)
    return {"checkins": paged, "pagination": pagination}


def _serialize_audit(r: AuditLog) -> dict:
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
