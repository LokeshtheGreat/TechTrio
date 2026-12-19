from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from eventsync.auth import auth_required
from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.schemas import (
    AssignVolunteerRequest,
    CreateEventRequest,
    CreateSessionRequest,
    DirectCorrectionRequest,
    InviteVolunteerRequest,
    ReviewCorrectionRequest,
    UpdateCapacityRequest,
    UpdateEventRequest,
    UpdateSessionRequest,
)
from eventsync.services import (
    correction_service,
    dashboard_service,
    event_service,
    volunteer_service,
)
from eventsync.services.audit_service import record_rejected_audit

organizer_bp = Blueprint("organizer", __name__, url_prefix="/api/v1/organizer")


@organizer_bp.get("/events")
@auth_required(role="organizer", check_csrf=False)
def list_events():
    q = request.args.get("q", type=str)
    status = request.args.get("status", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    return jsonify(
        event_service.list_organizer_events(
            g.current_user.id,
            q=q,
            status=status,
            page=page,
            page_size=page_size,
        )
    ), 200


@organizer_bp.post("/events")
@auth_required(role="organizer")
def create_event():
    payload = CreateEventRequest.model_validate(request.get_json(silent=True) or {})
    data = event_service.create_event(
        organizer_id=g.current_user.id,
        title=payload.title,
        description=payload.description,
    )
    return jsonify(data), 201


@organizer_bp.patch("/events/<int:event_id>")
@auth_required(role="organizer")
def update_event(event_id: int):
    payload = UpdateEventRequest.model_validate(request.get_json(silent=True) or {})
    data = event_service.update_event(
        organizer_id=g.current_user.id,
        event_id=event_id,
        title=payload.title,
        description=payload.description,
        status=payload.status,
    )
    return jsonify(data), 200


@organizer_bp.post("/events/<int:event_id>/sessions")
@auth_required(role="organizer")
def create_session(event_id: int):
    payload = CreateSessionRequest.model_validate(request.get_json(silent=True) or {})
    data = event_service.create_session(
        organizer_id=g.current_user.id,
        event_id=event_id,
        title=payload.title,
        description=payload.description,
        venue=payload.venue,
        starts_at=payload.starts_at,
        ends_at=payload.ends_at,
        capacity=payload.capacity,
        cancellation_deadline=payload.cancellation_deadline,
    )
    return jsonify(data), 201


@organizer_bp.patch("/sessions/<int:session_id>")
@auth_required(role="organizer")
def update_session(session_id: int):
    payload = UpdateSessionRequest.model_validate(request.get_json(silent=True) or {})
    data = event_service.update_session(
        organizer_id=g.current_user.id,
        session_id=session_id,
        title=payload.title,
        description=payload.description,
        venue=payload.venue,
        starts_at=payload.starts_at,
        ends_at=payload.ends_at,
        cancellation_deadline=payload.cancellation_deadline,
        status=payload.status,
    )
    return jsonify(data), 200


@organizer_bp.patch("/sessions/<int:session_id>/capacity")
@auth_required(role="organizer")
def update_session_capacity(session_id: int):
    payload = UpdateCapacityRequest.model_validate(request.get_json(silent=True) or {})
    data = event_service.update_session_capacity(
        organizer_id=g.current_user.id,
        session_id=session_id,
        new_capacity=payload.capacity,
    )
    return jsonify(data), 200


@organizer_bp.get("/sessions/<int:session_id>/registrations")
@auth_required(role="organizer", check_csrf=False)
def session_registrations(session_id: int):
    q = request.args.get("q", type=str)
    status = request.args.get("status", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = dashboard_service.list_session_registrations_and_attendance(
        organizer_id=g.current_user.id,
        session_id=session_id,
        q=q,
        status=status,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@organizer_bp.get("/registrations/<int:registration_id>")
@auth_required(role="organizer", check_csrf=False)
def registration_detail(registration_id: int):
    data = dashboard_service.get_organizer_registration_detail(
        organizer_id=g.current_user.id,
        registration_id=registration_id,
    )
    return jsonify(data), 200


@organizer_bp.get("/volunteers")
@auth_required(role="organizer", check_csrf=False)
def list_volunteers():
    q = request.args.get("q", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    return jsonify(volunteer_service.list_active_volunteers(q=q, page=page, page_size=page_size)), 200


@organizer_bp.post("/volunteer-invitations")
@auth_required(role="organizer")
def invite_volunteer():
    payload = InviteVolunteerRequest.model_validate(request.get_json(silent=True) or {})
    data = volunteer_service.invite_volunteer(
        organizer_id=g.current_user.id,
        email=payload.email,
        target_role=payload.target_role,
    )
    return jsonify(data), 201


@organizer_bp.get("/volunteer-invitations")
@auth_required(role="organizer", check_csrf=False)
def list_invitations():
    q = request.args.get("q", type=str)
    status = request.args.get("status", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    return jsonify(
        volunteer_service.list_organizer_invitations(
            g.current_user.id,
            q=q,
            status=status,
            page=page,
            page_size=page_size,
        )
    ), 200


@organizer_bp.post("/volunteer-invitations/<int:invitation_id>/resend")
@auth_required(role="organizer")
def resend_invitation(invitation_id: int):
    data = volunteer_service.resend_volunteer_invitation(
        organizer_id=g.current_user.id,
        invitation_id=invitation_id,
    )
    return jsonify(data), 200


@organizer_bp.post("/volunteer-invitations/<int:invitation_id>/revoke")
@auth_required(role="organizer")
def revoke_invitation(invitation_id: int):
    data = volunteer_service.revoke_invitation(organizer_id=g.current_user.id, invitation_id=invitation_id)
    return jsonify(data), 200


@organizer_bp.get("/sessions/<int:session_id>/volunteers")
@auth_required(role="organizer", check_csrf=False)
def list_session_volunteers(session_id: int):
    data = volunteer_service.list_session_volunteer_assignments(
        organizer_id=g.current_user.id,
        session_id=session_id,
    )
    return jsonify(data), 200


@organizer_bp.post("/sessions/<int:session_id>/volunteers")
@auth_required(role="organizer")
def assign_volunteer(session_id: int):
    payload = AssignVolunteerRequest.model_validate(request.get_json(silent=True) or {})
    data = volunteer_service.assign_volunteer_to_session(
        organizer_id=g.current_user.id,
        session_id=session_id,
        volunteer_id=payload.volunteer_id,
    )
    return jsonify(data), 201


@organizer_bp.post("/sessions/<int:session_id>/volunteers/<int:volunteer_id>/revoke")
@auth_required(role="organizer")
def revoke_volunteer_assignment(session_id: int, volunteer_id: int):
    data = volunteer_service.revoke_volunteer_assignment(
        organizer_id=g.current_user.id,
        session_id=session_id,
        volunteer_id=volunteer_id,
    )
    return jsonify(data), 200


@organizer_bp.get("/corrections")
@auth_required(role="organizer", check_csrf=False)
def list_corrections():
    event_id = request.args.get("event_id", type=int)
    status = request.args.get("status", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = correction_service.list_organizer_corrections(
        organizer_id=g.current_user.id,
        event_id=event_id,
        status=status,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@organizer_bp.post("/corrections/<int:correction_id>/approve")
@auth_required(role="organizer")
def approve_correction(correction_id: int):
    payload = ReviewCorrectionRequest.model_validate(request.get_json(silent=True) or {})
    data = correction_service.approve_correction(
        organizer_id=g.current_user.id,
        correction_id=correction_id,
        review_note=payload.review_note,
    )
    return jsonify(data), 200


@organizer_bp.post("/corrections/<int:correction_id>/reject")
@auth_required(role="organizer")
def reject_correction(correction_id: int):
    payload = ReviewCorrectionRequest.model_validate(request.get_json(silent=True) or {})
    data = correction_service.reject_correction(
        organizer_id=g.current_user.id,
        correction_id=correction_id,
        review_note=payload.review_note,
    )
    return jsonify(data), 200


@organizer_bp.post("/corrections/direct")
@auth_required(role="organizer")
def direct_correction():
    payload = DirectCorrectionRequest.model_validate(request.get_json(silent=True) or {})
    data = correction_service.direct_organizer_correction(
        organizer_id=g.current_user.id,
        registration_id=payload.registration_id,
        correction_type=payload.correction_type,
        target_checkin_id=payload.target_checkin_id,
        reason=payload.reason,
    )
    return jsonify(data), 201


@organizer_bp.get("/audit-logs")
@auth_required(role="organizer", check_csrf=False)
def list_audit_logs():
    event_id = request.args.get("event_id", type=int)
    entity_type = request.args.get("entity_type")
    result = request.args.get("result")
    action = request.args.get("action")
    limit = request.args.get("limit", default=100, type=int)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    return (
        jsonify(
            dashboard_service.list_audit_logs(
                organizer_id=g.current_user.id,
                event_id=event_id,
                entity_type=entity_type,
                result=result,
                action=action,
                limit=limit,
                page=page,
                page_size=page_size,
            )
        ),
        200,
    )


@organizer_bp.get("/events/<int:event_id>/stats")
@auth_required(role="organizer", check_csrf=False)
def event_stats(event_id: int):
    data = dashboard_service.get_organizer_event_stats(
        organizer_id=g.current_user.id,
        event_id=event_id,
    )
    return jsonify(data), 200


@organizer_bp.post("/users/<int:user_id>/deactivate")
@auth_required(role="organizer")
def deactivate_user(user_id: int):
    actor_id = g.current_user.id
    db.session.rollback()
    record_rejected_audit(
        actor_user_id=actor_id,
        actor_role="organizer",
        action="USER_SUSPEND",
        entity_type="user",
        entity_id=user_id,
        reason_code="ADMIN_REQUIRED",
    )
    raise AppError(
        "FORBIDDEN",
        "Platform-wide account management requires Administrator access.",
        status_code=403,
    )


@organizer_bp.post("/users/<int:user_id>/roles/<string:role>/revoke")
@auth_required(role="organizer")
def revoke_role(user_id: int, role: str):
    actor_id = g.current_user.id
    db.session.rollback()
    record_rejected_audit(
        actor_user_id=actor_id,
        actor_role="organizer",
        action="USER_ROLE_REVOKE",
        entity_type="user_role",
        entity_id=user_id,
        reason_code="ADMIN_REQUIRED",
        new_state={"role": role},
    )
    raise AppError(
        "FORBIDDEN",
        "Global role revocation requires Administrator access.",
        status_code=403,
    )
