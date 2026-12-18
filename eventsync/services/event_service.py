from __future__ import annotations

from flask import current_app
from sqlalchemy import func, select

from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models import Checkin, Event, Registration, Session, User, UserRole
from eventsync.repositories.locks import (
    lock_event,
    lock_session,
    lock_user_role,
    run_with_deadlock_retry,
)
from eventsync.repositories.pagination import paginate_items
from eventsync.services.audit_service import record_accepted_audit, record_rejected_audit
from eventsync.services.authorization import authorize_operational_actor, ensure_event_access, resolve_actor_id
from eventsync.services.outbox_service import enqueue_outbox_event, fanout_committed_outbox_after_commit


def _session_counts(session_id: int) -> tuple[int, int]:
    confirmed = (
        db.session.scalar(
            select(func.count(Registration.id)).where(
                Registration.session_id == session_id,
                Registration.status == "confirmed",
            )
        )
        or 0
    )
    checked_in = (
        db.session.scalar(
            select(func.count(Checkin.id))
            .join(Registration, Registration.id == Checkin.registration_id)
            .where(Registration.session_id == session_id, Checkin.is_active.is_(True))
        )
        or 0
    )
    return int(confirmed), int(checked_in)


def serialize_session(sess: Session, *, include_counts: bool = True) -> dict:
    payload = {
        "id": sess.id,
        "event_id": sess.event_id,
        "title": sess.title,
        "description": sess.description,
        "venue": sess.venue,
        "starts_at": sess.starts_at.isoformat(),
        "ends_at": sess.ends_at.isoformat(),
        "capacity": sess.capacity,
        "cancellation_deadline": sess.cancellation_deadline.isoformat(),
        "status": sess.status,
        "created_at": sess.created_at.isoformat(),
    }
    if include_counts:
        confirmed, checked_in = _session_counts(sess.id)
        payload["confirmed_registrations"] = confirmed
        payload["remaining_capacity"] = max(0, sess.capacity - confirmed)
        payload["active_checkins"] = checked_in
    return payload


def serialize_event(
    event: Event,
    *,
    include_sessions: bool = False,
    include_organizer: bool = False,
) -> dict:
    data = {
        "id": event.id,
        "organizer_id": event.organizer_id,
        "title": event.title,
        "description": event.description,
        "status": event.status,
        "created_at": event.created_at.isoformat(),
    }
    if include_organizer:
        owner = db.session.get(User, event.organizer_id)
        data["organizer_name"] = owner.full_name if owner else None
        data["organizer_email"] = owner.email if owner else None
    if include_sessions:
        sessions_rows = db.session.scalars(
            select(Session).where(Session.event_id == event.id).order_by(Session.starts_at.asc())
        ).all()
        data["sessions"] = [serialize_session(s) for s in sessions_rows]
    return data


def list_public_events(
    *, q: str | None = None, page: int | None = None, page_size: int | None = None
) -> dict:
    events = db.session.scalars(
        select(Event).where(Event.status == "published").order_by(Event.created_at.desc())
    ).all()
    items = [serialize_event(e, include_sessions=True) for e in events]
    if q:
        term = q.strip().lower()
        filtered = []
        for ev in items:
            matching_sessions = [
                s
                for s in ev.get("sessions", [])
                if term in s["title"].lower() or term in (s.get("venue") or "").lower()
            ]
            if term in ev["title"].lower() or term in (ev.get("description") or "").lower():
                filtered.append(ev)
            elif matching_sessions:
                ev_copy = dict(ev)
                ev_copy["sessions"] = matching_sessions
                filtered.append(ev_copy)
        items = filtered
    paged, pagination = paginate_items(items, page=page, page_size=page_size)
    return {"events": paged, "pagination": pagination}


def get_public_session_detail(session_id: int) -> dict:
    sess = db.session.get(Session, session_id)
    if sess is None or sess.event.status != "published":
        raise AppError("SESSION_NOT_FOUND", "Session was not found.", status_code=404)
    data = serialize_session(sess, include_counts=True)
    data["event_title"] = sess.event.title
    return data


def create_event(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    title: str,
    description: str | None,
    target_organizer_id: int | None = None,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)

    def _tx() -> dict:
        extra_ids = [target_organizer_id] if target_organizer_id is not None and target_organizer_id != resolved_actor_id else None
        users, role = authorize_operational_actor(
            actor_id=resolved_actor_id,
            acting_role=acting_role,
            extra_user_ids=extra_ids,
        )
        owner_id = resolved_actor_id
        if role == "admin" and target_organizer_id is not None:
            target_owner = users.get(target_organizer_id)
            if target_owner is None or not target_owner.is_active:
                raise AppError("USER_NOT_FOUND", "Target organizer account was not found or is inactive.", status_code=404)
            if lock_user_role(target_organizer_id, "organizer", for_update=False) is None:
                raise AppError("FORBIDDEN", "Target user does not hold an active Organizer role.", status_code=409)
            owner_id = target_organizer_id

        event = Event(organizer_id=owner_id, title=title, description=description, status="draft")
        db.session.add(event)
        db.session.flush()
        record_accepted_audit(
            actor_user_id=resolved_actor_id,
            actor_role=role,
            action="EVENT_CREATE",
            entity_type="event",
            entity_id=event.id,
            new_state={"title": event.title, "status": event.status, "organizer_id": owner_id},
        )
        db.session.commit()
        return serialize_event(event, include_organizer=(role == "admin"))

    return run_with_deadlock_retry(_tx)


def list_events_for_actor(
    *,
    actor_id: int,
    acting_role: str,
    organizer_id: int | None = None,
    q: str | None = None,
    status: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    _, role = authorize_operational_actor(actor_id=actor_id, acting_role=acting_role)
    stmt = select(Event).order_by(Event.created_at.desc())
    if role != "admin":
        stmt = stmt.where(Event.organizer_id == actor_id)
    elif organizer_id is not None:
        stmt = stmt.where(Event.organizer_id == organizer_id)
    if status:
        stmt = stmt.where(Event.status == status)
    events = db.session.scalars(stmt).all()
    items = [serialize_event(e, include_sessions=True, include_organizer=(role == "admin")) for e in events]
    if q:
        term = q.strip().lower()
        items = [
            ev
            for ev in items
            if term in ev["title"].lower()
            or term in (ev.get("description") or "").lower()
            or term in (ev.get("organizer_name") or "").lower()
            or any(term in (s.get("venue") or "").lower() or term in s["title"].lower() for s in ev.get("sessions", []))
        ]
    paged, pagination = paginate_items(items, page=page, page_size=page_size)
    return {"events": paged, "pagination": pagination}


def list_organizer_events(
    organizer_id: int,
    *,
    q: str | None = None,
    status: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    return list_events_for_actor(
        actor_id=organizer_id,
        acting_role="organizer",
        q=q,
        status=status,
        page=page,
        page_size=page_size,
    )


def get_event_detail(*, actor_id: int, acting_role: str, event_id: int) -> dict:
    _, role = authorize_operational_actor(actor_id=actor_id, acting_role=acting_role)
    event = ensure_event_access(db.session.get(Event, event_id), actor_id=actor_id, acting_role=role)
    return serialize_event(event, include_sessions=True, include_organizer=(role == "admin"))


def list_sessions_for_actor(
    *,
    actor_id: int,
    acting_role: str,
    event_id: int | None = None,
    status: str | None = None,
    q: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    _, role = authorize_operational_actor(actor_id=actor_id, acting_role=acting_role)
    stmt = (
        select(Session, Event, User)
        .join(Event, Event.id == Session.event_id)
        .join(User, User.id == Event.organizer_id)
        .order_by(Session.starts_at.asc(), Session.id.asc())
    )
    if role != "admin":
        stmt = stmt.where(Event.organizer_id == actor_id)
    if event_id is not None:
        stmt = stmt.where(Session.event_id == event_id)
    if status:
        stmt = stmt.where(Session.status == status)

    rows = db.session.execute(stmt).all()
    items = []
    term = q.strip().lower() if q else None
    for sess, ev, owner in rows:
        if term:
            hay = f"{sess.title} {sess.venue or ''} {ev.title} {owner.full_name}".lower()
            if term not in hay:
                continue
        payload = serialize_session(sess, include_counts=True)
        payload["event_title"] = ev.title
        payload["event_status"] = ev.status
        payload["organizer_id"] = ev.organizer_id
        payload["organizer_name"] = owner.full_name
        items.append(payload)

    paged, pagination = paginate_items(items, page=page, page_size=page_size)
    return {"sessions": paged, "pagination": pagination}


def get_session_detail(*, actor_id: int, acting_role: str, session_id: int) -> dict:
    _, role = authorize_operational_actor(actor_id=actor_id, acting_role=acting_role)
    sess = db.session.get(Session, session_id)
    if sess is None:
        raise AppError("SESSION_NOT_FOUND", "Session was not found.", status_code=404)
    ev = ensure_event_access(
        sess.event,
        actor_id=actor_id,
        acting_role=role,
        forbidden_message="You do not manage this session.",
    )
    owner = db.session.get(User, ev.organizer_id)
    payload = serialize_session(sess, include_counts=True)
    payload["event_title"] = ev.title
    payload["event_status"] = ev.status
    payload["organizer_id"] = ev.organizer_id
    payload["organizer_name"] = owner.full_name if owner else None
    return payload


def update_event(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    event_id: int,
    title: str | None = None,
    description: str | None = None,
    status: str | None = None,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)

    def _tx() -> dict:
        _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
        event = ensure_event_access(
            lock_event(event_id, for_update=True),
            actor_id=resolved_actor_id,
            acting_role=role,
        )

        old_state = {"title": event.title, "status": event.status}
        if status == "cancelled":
            mode = current_app.config.get("EVENT_CANCELLATION_MODE", "require_sessions_cancelled")
            if mode == "require_sessions_cancelled":
                active_child = db.session.scalar(
                    select(Session.id).where(
                        Session.event_id == event.id,
                        Session.status.in_(["scheduled", "ongoing"]),
                    )
                )
                if active_child is not None:
                    db.session.rollback()
                    record_rejected_audit(
                        actor_user_id=resolved_actor_id,
                        actor_role=role,
                        action="EVENT_UPDATE",
                        entity_type="event",
                        entity_id=event_id,
                        reason_code="ACTIVE_SESSIONS_EXIST",
                    )
                    raise AppError(
                        "ACTIVE_SESSIONS_EXIST",
                        "Cancel or complete all child sessions before cancelling this event.",
                        status_code=409,
                    )

        if title is not None:
            event.title = title
        if description is not None:
            event.description = description
        if status is not None:
            event.status = status

        record_accepted_audit(
            actor_user_id=resolved_actor_id,
            actor_role=role,
            action="EVENT_UPDATE",
            entity_type="event",
            entity_id=event.id,
            old_state=old_state,
            new_state={"title": event.title, "status": event.status},
        )
        enqueue_outbox_event(
            event_type="event.updated",
            aggregate_type="event",
            aggregate_id=event.id,
            scope_event_id=event.id,
            payload={"event_id": event.id, "status": event.status, "title": event.title},
        )
        db.session.commit()
        return serialize_event(event, include_sessions=True, include_organizer=(role == "admin"))

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def create_session(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    event_id: int,
    title: str,
    description: str | None,
    venue: str | None,
    starts_at,
    ends_at,
    capacity: int,
    cancellation_deadline,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)

    def _tx() -> dict:
        _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
        event = ensure_event_access(
            lock_event(event_id, for_update=False),
            actor_id=resolved_actor_id,
            acting_role=role,
        )
        if event.status == "cancelled":
            raise AppError("EVENT_CANCELLED", "Cannot add sessions to a cancelled event.", status_code=409)

        sess = Session(
            event_id=event_id,
            title=title,
            description=description,
            venue=venue,
            starts_at=starts_at,
            ends_at=ends_at,
            capacity=capacity,
            cancellation_deadline=cancellation_deadline,
            status="scheduled",
        )
        db.session.add(sess)
        db.session.flush()
        record_accepted_audit(
            actor_user_id=resolved_actor_id,
            actor_role=role,
            action="SESSION_CREATE",
            entity_type="session",
            entity_id=sess.id,
            new_state={"event_id": event_id, "title": title, "capacity": capacity},
        )
        enqueue_outbox_event(
            event_type="session.created",
            aggregate_type="session",
            aggregate_id=sess.id,
            scope_event_id=event_id,
            scope_session_id=sess.id,
            payload={"event_id": event_id, "session_id": sess.id, "capacity": capacity},
        )
        db.session.commit()
        return serialize_session(sess)

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def update_session(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    session_id: int,
    title: str | None = None,
    description: str | None = None,
    venue: str | None = None,
    starts_at=None,
    ends_at=None,
    cancellation_deadline=None,
    status: str | None = None,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)

    def _tx() -> dict:
        _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
        sess_prelim = db.session.get(Session, session_id)
        if sess_prelim is None:
            raise AppError("SESSION_NOT_FOUND", "Session was not found.", status_code=404)
        ensure_event_access(
            lock_event(sess_prelim.event_id, for_update=False),
            actor_id=resolved_actor_id,
            acting_role=role,
            forbidden_message="You do not manage this session.",
        )

        sess = lock_session(session_id, for_update=True)
        assert sess is not None
        old_state = {
            "title": sess.title,
            "starts_at": sess.starts_at.isoformat(),
            "ends_at": sess.ends_at.isoformat(),
            "cancellation_deadline": sess.cancellation_deadline.isoformat(),
            "status": sess.status,
        }
        new_start = starts_at or sess.starts_at
        new_end = ends_at or sess.ends_at
        new_deadline = cancellation_deadline or sess.cancellation_deadline
        if new_end <= new_start:
            raise AppError("VALIDATION_ERROR", "ends_at must be strictly after starts_at.", status_code=422)
        if new_deadline > new_start:
            raise AppError("VALIDATION_ERROR", "cancellation_deadline cannot be after starts_at.", status_code=422)

        if title is not None:
            sess.title = title
        if description is not None:
            sess.description = description
        if venue is not None:
            sess.venue = venue
        sess.starts_at = new_start
        sess.ends_at = new_end
        sess.cancellation_deadline = new_deadline
        if status is not None:
            sess.status = status

        record_accepted_audit(
            actor_user_id=resolved_actor_id,
            actor_role=role,
            action="SESSION_UPDATE",
            entity_type="session",
            entity_id=sess.id,
            old_state=old_state,
            new_state={
                "title": sess.title,
                "starts_at": sess.starts_at.isoformat(),
                "ends_at": sess.ends_at.isoformat(),
                "cancellation_deadline": sess.cancellation_deadline.isoformat(),
                "status": sess.status,
            },
        )
        enqueue_outbox_event(
            event_type="session.updated",
            aggregate_type="session",
            aggregate_id=sess.id,
            scope_event_id=sess.event_id,
            scope_session_id=sess.id,
            payload={"session_id": sess.id, "status": sess.status},
        )
        db.session.commit()
        return serialize_session(sess)

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def update_session_capacity(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    session_id: int,
    new_capacity: int,
) -> dict:
    """Explicit transactional capacity update: locks session, enforces confirmed count floor, audits."""
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)

    def _tx() -> dict:
        _, role = authorize_operational_actor(actor_id=resolved_actor_id, acting_role=acting_role)
        sess_prelim = db.session.get(Session, session_id)
        if sess_prelim is None:
            raise AppError("SESSION_NOT_FOUND", "Session was not found.", status_code=404)
        ensure_event_access(
            lock_event(sess_prelim.event_id, for_update=False),
            actor_id=resolved_actor_id,
            acting_role=role,
            forbidden_message="You do not manage this session.",
        )

        sess = lock_session(session_id, for_update=True)
        assert sess is not None
        confirmed_count = (
            db.session.scalar(
                select(func.count(Registration.id)).where(
                    Registration.session_id == session_id,
                    Registration.status == "confirmed",
                )
            )
            or 0
        )
        if new_capacity < confirmed_count:
            old_cap = sess.capacity
            db.session.rollback()
            record_rejected_audit(
                actor_user_id=resolved_actor_id,
                actor_role=role,
                action="SESSION_CAPACITY_UPDATE",
                entity_type="session",
                entity_id=session_id,
                reason_code="CAPACITY_REDUCTION_REJECTED",
                old_state={"capacity": old_cap, "confirmed_registrations": int(confirmed_count)},
                new_state={"requested_capacity": new_capacity},
            )
            raise AppError(
                "CAPACITY_REDUCTION_REJECTED",
                f"Cannot reduce capacity to {new_capacity}; {confirmed_count} confirmed registrations exist.",
                status_code=409,
                details={"confirmed_registrations": int(confirmed_count), "requested_capacity": new_capacity},
            )

        old_cap = sess.capacity
        sess.capacity = new_capacity
        record_accepted_audit(
            actor_user_id=resolved_actor_id,
            actor_role=role,
            action="SESSION_CAPACITY_UPDATE",
            entity_type="session",
            entity_id=sess.id,
            old_state={"capacity": old_cap},
            new_state={"capacity": new_capacity},
        )
        enqueue_outbox_event(
            event_type="session.capacity_updated",
            aggregate_type="session",
            aggregate_id=sess.id,
            scope_event_id=sess.event_id,
            scope_session_id=sess.id,
            payload={
                "session_id": sess.id,
                "capacity": new_capacity,
                "confirmed_registrations": int(confirmed_count),
                "remaining_capacity": max(0, new_capacity - int(confirmed_count)),
            },
        )
        db.session.commit()
        return serialize_session(sess)

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res
