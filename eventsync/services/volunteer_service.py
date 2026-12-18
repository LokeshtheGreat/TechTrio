from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models import Checkin, Event, Registration, Session, User, UserRole, VolunteerAssignment
from eventsync.models.types import utcnow
from eventsync.repositories.locks import (
    lock_event,
    lock_session,
    lock_user_role,
    lock_volunteer_assignment,
    run_with_deadlock_retry,
)
from eventsync.repositories.pagination import paginate_items
from eventsync.services import invitation_service
from eventsync.services.audit_service import record_accepted_audit, record_rejected_audit
from eventsync.services.authorization import authorize_operational_actor, ensure_event_access, resolve_actor_id
from eventsync.services.outbox_service import enqueue_outbox_event, fanout_committed_outbox_after_commit


def _serialize_assignment(a: VolunteerAssignment) -> dict:
    return {
        "id": a.id,
        "volunteer_id": a.volunteer_id,
        "session_id": a.session_id,
        "assigned_by": a.assigned_by,
        "is_active": a.is_active,
        "assigned_at": a.assigned_at.isoformat(),
        "revoked_at": a.revoked_at.isoformat() if a.revoked_at else None,
    }


def _as_utc(dt):
    if dt.tzinfo is None:
        from datetime import timezone

        return dt.replace(tzinfo=timezone.utc)
    return dt


def invite_volunteer(*, organizer_id: int, email: str, target_role: str | None = None) -> dict:
    """Delegate strictly Volunteer-only invitation creation to unified invitation_service."""
    requested = (target_role or "volunteer").strip().lower()
    return invitation_service.create_role_invitation(
        inviter_id=organizer_id,
        acting_role="organizer",
        email=email,
        target_role=requested,
    )


def list_organizer_invitations(
    organizer_id: int,
    *,
    q: str | None = None,
    status: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    """List only Volunteer Checker invitations issued by this Organizer."""
    return invitation_service.list_invitations(
        acting_role="organizer",
        actor_id=organizer_id,
        target_role="volunteer",
        q=q,
        status=status,
        page=page,
        page_size=page_size,
    )


def preview_volunteer_invitation(raw_token: str, *, authenticated_user_id: int | None = None) -> dict:
    """Preview strictly Volunteer Checker invitations on the legacy volunteer preview path."""
    return invitation_service.preview_invitation(
        raw_token,
        authenticated_user_id=authenticated_user_id,
        expected_target_role="volunteer",
    )


def resend_volunteer_invitation(*, organizer_id: int, invitation_id: int) -> dict:
    """Resend an Organizer's own Volunteer Checker invitation."""
    return invitation_service.resend_invitation(
        actor_id=organizer_id,
        acting_role="organizer",
        invitation_id=invitation_id,
    )


def revoke_invitation(*, organizer_id: int, invitation_id: int) -> dict:
    """Revoke an Organizer's own pending Volunteer Checker invitation."""
    return invitation_service.revoke_invitation(
        actor_id=organizer_id,
        acting_role="organizer",
        invitation_id=invitation_id,
    )


def accept_volunteer_invitation(
    *,
    raw_token: str,
    authenticated_user_id: int | None = None,
) -> dict:
    """Accept a Volunteer Checker invitation cleanly (rejecting Organizer-targeted invitations)."""
    return invitation_service.accept_invitation(
        raw_token=raw_token,
        authenticated_user_id=authenticated_user_id,
        expected_target_role="volunteer",
    )


def assign_volunteer_to_session(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    session_id: int,
    volunteer_id: int,
) -> dict:
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)

    def _tx() -> dict:
        users, role = authorize_operational_actor(
            actor_id=resolved_actor_id,
            acting_role=acting_role,
            extra_user_ids=[volunteer_id],
        )
        vol = users.get(volunteer_id)
        if vol is None or not vol.is_active:
            raise AppError("VOLUNTEER_NOT_FOUND", "Target volunteer account is missing or inactive.", status_code=404)

        if lock_user_role(volunteer_id, "volunteer", for_update=False) is None:
            raise AppError("INVALID_VOLUNTEER_ROLE", "Target user does not hold an active volunteer role.", status_code=409)

        sess_prelim = db.session.get(Session, session_id)
        if sess_prelim is None:
            raise AppError("SESSION_NOT_FOUND", "Session was not found.", status_code=404)
        event = ensure_event_access(
            lock_event(sess_prelim.event_id, for_update=False),
            actor_id=resolved_actor_id,
            acting_role=role,
            forbidden_message="You do not manage this session.",
        )
        sess = lock_session(session_id, for_update=False)
        assert sess is not None

        existing = lock_volunteer_assignment(volunteer_id, session_id, for_update=True)
        if existing is not None:
            raise AppError("ALREADY_ASSIGNED", "Volunteer is already assigned to this session.", status_code=409)

        assignment = VolunteerAssignment(
            volunteer_id=volunteer_id,
            session_id=session_id,
            assigned_by=resolved_actor_id,
            is_active=True,
        )
        db.session.add(assignment)
        db.session.flush()
        record_accepted_audit(
            actor_user_id=resolved_actor_id,
            actor_role=role,
            action="VOLUNTEER_ASSIGN",
            entity_type="volunteer_assignment",
            entity_id=assignment.id,
            new_state={"volunteer_id": volunteer_id, "session_id": session_id},
        )
        enqueue_outbox_event(
            event_type="volunteer.assigned",
            aggregate_type="volunteer_assignment",
            aggregate_id=assignment.id,
            scope_event_id=event.id,
            scope_session_id=session_id,
            payload={"volunteer_id": volunteer_id, "session_id": session_id},
        )
        db.session.commit()
        return _serialize_assignment(assignment)

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def revoke_volunteer_assignment(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    session_id: int,
    volunteer_id: int,
) -> dict:
    """Revoke assignment with FOR UPDATE serialization against in-flight check-in FOR SHARE locks."""
    resolved_actor_id = resolve_actor_id(actor_id, organizer_id)

    def _tx() -> dict:
        _, role = authorize_operational_actor(
            actor_id=resolved_actor_id,
            acting_role=acting_role,
            extra_user_ids=[volunteer_id],
        )

        sess_prelim = db.session.get(Session, session_id)
        if sess_prelim is None:
            raise AppError("SESSION_NOT_FOUND", "Session was not found.", status_code=404)
        event = ensure_event_access(
            lock_event(sess_prelim.event_id, for_update=False),
            actor_id=resolved_actor_id,
            acting_role=role,
            forbidden_message="You do not manage this session.",
        )
        lock_session(session_id, for_update=False)

        assignment = lock_volunteer_assignment(volunteer_id, session_id, for_update=True)
        if assignment is None:
            raise AppError("ASSIGNMENT_NOT_FOUND", "Active volunteer assignment not found.", status_code=404)

        now = utcnow()
        assignment.is_active = False
        assignment.revoked_at = now
        record_accepted_audit(
            actor_user_id=resolved_actor_id,
            actor_role=role,
            action="VOLUNTEER_ASSIGNMENT_REVOKE",
            entity_type="volunteer_assignment",
            entity_id=assignment.id,
            old_state={"volunteer_id": volunteer_id, "session_id": session_id, "is_active": True},
            new_state={"volunteer_id": volunteer_id, "session_id": session_id, "is_active": False},
        )
        enqueue_outbox_event(
            event_type="volunteer.assignment_revoked",
            aggregate_type="volunteer_assignment",
            aggregate_id=assignment.id,
            scope_event_id=event.id,
            scope_session_id=session_id,
            payload={"volunteer_id": volunteer_id, "session_id": session_id},
        )
        db.session.commit()
        return _serialize_assignment(assignment)

    res = run_with_deadlock_retry(_tx)
    fanout_committed_outbox_after_commit()
    return res


def list_active_volunteers(
    *,
    q: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> dict:
    """List active user accounts holding an active volunteer role for organizer assignment selection."""
    rows = db.session.execute(
        select(User, UserRole)
        .join(UserRole, UserRole.user_id == User.id)
        .where(
            User.is_active.is_(True),
            UserRole.role == "volunteer",
            UserRole.is_active.is_(True),
        )
        .order_by(User.full_name.asc(), User.id.asc())
    ).all()
    items = [
        {
            "id": u.id,
            "full_name": u.full_name,
            "email": u.email,
            "is_active": u.is_active,
            "role_assigned_at": ur.assigned_at.isoformat(),
        }
        for u, ur in rows
    ]
    if q:
        term = q.strip().lower()
        items = [i for i in items if term in i["full_name"].lower() or term in i["email"].lower()]
    paged, pagination = paginate_items(items, page=page, page_size=page_size)
    return {"volunteers": paged, "pagination": pagination}


def list_session_volunteer_assignments(
    *,
    organizer_id: int | None = None,
    actor_id: int | None = None,
    acting_role: str = "organizer",
    session_id: int,
) -> dict:
    """List active and historical volunteer assignments for an authorized session."""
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

    rows = db.session.execute(
        select(VolunteerAssignment, User)
        .join(User, User.id == VolunteerAssignment.volunteer_id)
        .where(VolunteerAssignment.session_id == session_id)
        .order_by(VolunteerAssignment.is_active.desc(), VolunteerAssignment.assigned_at.desc())
    ).all()
    items = [
        {
            "id": a.id,
            "volunteer_id": a.volunteer_id,
            "volunteer_name": u.full_name,
            "volunteer_email": u.email,
            "volunteer_account_active": u.is_active,
            "session_id": a.session_id,
            "assigned_by": a.assigned_by,
            "is_active": a.is_active,
            "assigned_at": a.assigned_at.isoformat(),
            "revoked_at": a.revoked_at.isoformat() if a.revoked_at else None,
        }
        for a, u in rows
    ]
    return {"session_id": session_id, "assignments": items}


def list_volunteer_assigned_sessions(volunteer_id: int) -> list[dict]:
    rows = db.session.execute(
        select(VolunteerAssignment, Session, Event)
        .join(Session, Session.id == VolunteerAssignment.session_id)
        .join(Event, Event.id == Session.event_id)
        .where(VolunteerAssignment.volunteer_id == volunteer_id, VolunteerAssignment.is_active.is_(True))
        .order_by(Session.starts_at.asc())
    ).all()
    results = []
    for a, s, e in rows:
        confirmed = (
            db.session.scalar(
                select(func.count(Registration.id)).where(
                    Registration.session_id == s.id,
                    Registration.status == "confirmed",
                )
            )
            or 0
        )
        active_checkins = (
            db.session.scalar(
                select(func.count(Checkin.id))
                .join(Registration, Registration.id == Checkin.registration_id)
                .where(Registration.session_id == s.id, Checkin.is_active.is_(True))
            )
            or 0
        )
        results.append(
            {
                "assignment_id": a.id,
                "session_id": s.id,
                "event_id": e.id,
                "event_title": e.title,
                "session_title": s.title,
                "venue": s.venue,
                "starts_at": s.starts_at.isoformat(),
                "ends_at": s.ends_at.isoformat(),
                "capacity": s.capacity,
                "confirmed_registrations": int(confirmed),
                "remaining_capacity": max(0, s.capacity - int(confirmed)),
                "active_checkins": int(active_checkins),
                "status": s.status,
                "assigned_at": a.assigned_at.isoformat(),
            }
        )
    return results
