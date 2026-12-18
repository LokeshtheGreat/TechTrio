from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from eventsync.auth import auth_required
from eventsync.errors import AppError
from eventsync.schemas import (
    AdminCreateEventRequest,
    AssignVolunteerRequest,
    CreateSessionRequest,
    DirectCorrectionRequest,
    InviteRoleRequest,
    ReviewCorrectionRequest,
    UpdateCapacityRequest,
    UpdateEventRequest,
    UpdateSessionRequest,
)
from eventsync.services import (
    admin_service,
    correction_service,
    dashboard_service,
    event_service,
    invitation_service,
    volunteer_service,
)

admin_bp = Blueprint("admin", __name__, url_prefix="/api/v1/admin")


@admin_bp.get("/users")
@auth_required(role="admin", check_csrf=False)
def list_users():
    q = request.args.get("q", type=str)
    role = request.args.get("role", type=str)
    status = request.args.get("status", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = admin_service.list_users(
        admin_id=g.current_user.id,
        q=q,
        role=role,
        status=status,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@admin_bp.get("/users/<int:user_id>")
@auth_required(role="admin", check_csrf=False)
def get_user(user_id: int):
    data = admin_service.get_user_detail(admin_id=g.current_user.id, target_user_id=user_id)
    return jsonify(data), 200


@admin_bp.post("/users/<int:user_id>/suspend")
@auth_required(role="admin")
def suspend_user(user_id: int):
    data = admin_service.suspend_user_account(admin_id=g.current_user.id, target_user_id=user_id)
    return jsonify(data), 200


@admin_bp.post("/users/<int:user_id>/reactivate")
@auth_required(role="admin")
def reactivate_user(user_id: int):
    data = admin_service.reactivate_user_account(admin_id=g.current_user.id, target_user_id=user_id)
    return jsonify(data), 200


@admin_bp.post("/users/<int:user_id>/roles/<string:role>/revoke")
@auth_required(role="admin")
def revoke_role(user_id: int, role: str):
    data = admin_service.revoke_user_role(admin_id=g.current_user.id, target_user_id=user_id, role=role)
    return jsonify(data), 200


@admin_bp.post("/invitations")
@auth_required(role="admin")
def create_invitation():
    payload = InviteRoleRequest.model_validate(request.get_json(silent=True) or {})
    data = invitation_service.create_role_invitation(
        inviter_id=g.current_user.id,
        acting_role="admin",
        email=payload.email,
        target_role=payload.target_role,
    )
    return jsonify(data), 201


@admin_bp.get("/invitations")
@auth_required(role="admin", check_csrf=False)
def list_invitations():
    target_role = request.args.get("target_role", type=str)
    status = request.args.get("status", type=str)
    inviter_id = request.args.get("inviter_id", type=int)
    q = request.args.get("q", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = invitation_service.list_invitations(
        acting_role="admin",
        actor_id=g.current_user.id,
        target_role=target_role,
        status=status,
        inviter_id=inviter_id,
        q=q,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@admin_bp.get("/invitations/<int:invitation_id>")
@auth_required(role="admin", check_csrf=False)
def get_invitation(invitation_id: int):
    data = invitation_service.get_invitation_detail(
        acting_role="admin",
        actor_id=g.current_user.id,
        invitation_id=invitation_id,
    )
    return jsonify(data), 200


@admin_bp.post("/invitations/<int:invitation_id>/resend")
@auth_required(role="admin")
def resend_invitation(invitation_id: int):
    data = invitation_service.resend_invitation(
        actor_id=g.current_user.id,
        acting_role="admin",
        invitation_id=invitation_id,
    )
    return jsonify(data), 200


@admin_bp.post("/invitations/<int:invitation_id>/revoke")
@auth_required(role="admin")
def revoke_invitation(invitation_id: int):
    data = invitation_service.revoke_invitation(
        actor_id=g.current_user.id,
        acting_role="admin",
        invitation_id=invitation_id,
    )
    return jsonify(data), 200


@admin_bp.get("/audit-logs")
@auth_required(role="admin", check_csrf=False)
def list_audit_logs():
    actor_user_id = request.args.get("actor_user_id", type=int)
    actor_role = request.args.get("actor_role", type=str)
    entity_type = request.args.get("entity_type", type=str)
    action = request.args.get("action", type=str)
    result = request.args.get("result", type=str)
    limit = request.args.get("limit", default=100, type=int)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = admin_service.list_platform_audit_logs(
        admin_id=g.current_user.id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        entity_type=entity_type,
        action=action,
        result=result,
        limit=limit,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@admin_bp.get("/events")
@auth_required(role="admin", check_csrf=False)
def list_events():
    q = request.args.get("q", type=str)
    status = request.args.get("status", type=str)
    organizer_id = request.args.get("organizer_id", type=int)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = event_service.list_events_for_actor(
        actor_id=g.current_user.id,
        acting_role="admin",
        organizer_id=organizer_id,
        q=q,
        status=status,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@admin_bp.post("/events")
@auth_required(role="admin")
def create_event():
    payload = AdminCreateEventRequest.model_validate(request.get_json(silent=True) or {})
    data = event_service.create_event(
        actor_id=g.current_user.id,
        acting_role="admin",
        title=payload.title,
        description=payload.description,
        target_organizer_id=payload.organizer_id,
    )
    return jsonify(data), 201


@admin_bp.get("/events/<int:event_id>")
@auth_required(role="admin", check_csrf=False)
def get_event(event_id: int):
    data = event_service.get_event_detail(
        actor_id=g.current_user.id,
        acting_role="admin",
        event_id=event_id,
    )
    return jsonify(data), 200


@admin_bp.patch("/events/<int:event_id>")
@auth_required(role="admin")
def update_event(event_id: int):
    payload = UpdateEventRequest.model_validate(request.get_json(silent=True) or {})
    data = event_service.update_event(
        actor_id=g.current_user.id,
        acting_role="admin",
        event_id=event_id,
        title=payload.title,
        description=payload.description,
        status=payload.status,
    )
    return jsonify(data), 200


@admin_bp.get("/events/<int:event_id>/stats")
@auth_required(role="admin", check_csrf=False)
def event_stats(event_id: int):
    data = dashboard_service.get_organizer_event_stats(
        actor_id=g.current_user.id,
        acting_role="admin",
        event_id=event_id,
    )
    return jsonify(data), 200


@admin_bp.get("/sessions")
@auth_required(role="admin", check_csrf=False)
def list_sessions():
    event_id = request.args.get("event_id", type=int)
    status = request.args.get("status", type=str)
    q = request.args.get("q", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = event_service.list_sessions_for_actor(
        actor_id=g.current_user.id,
        acting_role="admin",
        event_id=event_id,
        status=status,
        q=q,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@admin_bp.get("/sessions/<int:session_id>")
@auth_required(role="admin", check_csrf=False)
def get_session(session_id: int):
    data = event_service.get_session_detail(
        actor_id=g.current_user.id,
        acting_role="admin",
        session_id=session_id,
    )
    return jsonify(data), 200


@admin_bp.post("/events/<int:event_id>/sessions")
@auth_required(role="admin")
def create_session(event_id: int):
    payload = CreateSessionRequest.model_validate(request.get_json(silent=True) or {})
    data = event_service.create_session(
        actor_id=g.current_user.id,
        acting_role="admin",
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


@admin_bp.patch("/sessions/<int:session_id>")
@auth_required(role="admin")
def update_session(session_id: int):
    payload = UpdateSessionRequest.model_validate(request.get_json(silent=True) or {})
    data = event_service.update_session(
        actor_id=g.current_user.id,
        acting_role="admin",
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


@admin_bp.patch("/sessions/<int:session_id>/capacity")
@auth_required(role="admin")
def update_session_capacity(session_id: int):
    payload = UpdateCapacityRequest.model_validate(request.get_json(silent=True) or {})
    data = event_service.update_session_capacity(
        actor_id=g.current_user.id,
        acting_role="admin",
        session_id=session_id,
        new_capacity=payload.capacity,
    )
    return jsonify(data), 200


@admin_bp.get("/volunteers")
@auth_required(role="admin", check_csrf=False)
def list_volunteers():
    q = request.args.get("q", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    return jsonify(volunteer_service.list_active_volunteers(q=q, page=page, page_size=page_size)), 200


@admin_bp.get("/sessions/<int:session_id>/volunteers")
@auth_required(role="admin", check_csrf=False)
def list_session_volunteers(session_id: int):
    data = volunteer_service.list_session_volunteer_assignments(
        actor_id=g.current_user.id,
        acting_role="admin",
        session_id=session_id,
    )
    return jsonify(data), 200


@admin_bp.post("/sessions/<int:session_id>/volunteers")
@auth_required(role="admin")
def assign_volunteer(session_id: int):
    payload = AssignVolunteerRequest.model_validate(request.get_json(silent=True) or {})
    data = volunteer_service.assign_volunteer_to_session(
        actor_id=g.current_user.id,
        acting_role="admin",
        session_id=session_id,
        volunteer_id=payload.volunteer_id,
    )
    return jsonify(data), 201


@admin_bp.post("/sessions/<int:session_id>/volunteers/<int:volunteer_id>/revoke")
@auth_required(role="admin")
def revoke_volunteer_assignment(session_id: int, volunteer_id: int):
    data = volunteer_service.revoke_volunteer_assignment(
        actor_id=g.current_user.id,
        acting_role="admin",
        session_id=session_id,
        volunteer_id=volunteer_id,
    )
    return jsonify(data), 200


@admin_bp.get("/registrations")
@auth_required(role="admin", check_csrf=False)
def list_registrations():
    event_id = request.args.get("event_id", type=int)
    session_id = request.args.get("session_id", type=int)
    participant_id = request.args.get("participant_id", type=int)
    status = request.args.get("status", type=str)
    q = request.args.get("q", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = dashboard_service.list_platform_registrations(
        actor_id=g.current_user.id,
        acting_role="admin",
        event_id=event_id,
        session_id=session_id,
        participant_id=participant_id,
        status=status,
        q=q,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@admin_bp.get("/sessions/<int:session_id>/registrations")
@auth_required(role="admin", check_csrf=False)
def session_registrations(session_id: int):
    q = request.args.get("q", type=str)
    status = request.args.get("status", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = dashboard_service.list_session_registrations_and_attendance(
        actor_id=g.current_user.id,
        acting_role="admin",
        session_id=session_id,
        q=q,
        status=status,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@admin_bp.get("/registrations/<int:registration_id>")
@auth_required(role="admin", check_csrf=False)
def registration_detail(registration_id: int):
    data = dashboard_service.get_organizer_registration_detail(
        actor_id=g.current_user.id,
        acting_role="admin",
        registration_id=registration_id,
    )
    return jsonify(data), 200


@admin_bp.get("/checkins")
@auth_required(role="admin", check_csrf=False)
def list_checkins():
    event_id = request.args.get("event_id", type=int)
    session_id = request.args.get("session_id", type=int)
    registration_id = request.args.get("registration_id", type=int)
    raw_active = request.args.get("is_active", type=str)
    is_active: bool | None = None
    if raw_active is not None:
        lowered = raw_active.strip().lower()
        if lowered == "true":
            is_active = True
        elif lowered == "false":
            is_active = False
        else:
            raise AppError("VALIDATION_ERROR", "is_active must be 'true' or 'false'.", status_code=422)
    source = request.args.get("source", type=str)
    q = request.args.get("q", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = dashboard_service.list_platform_checkins(
        actor_id=g.current_user.id,
        acting_role="admin",
        event_id=event_id,
        session_id=session_id,
        registration_id=registration_id,
        is_active=is_active,
        source=source,
        q=q,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@admin_bp.get("/corrections")
@auth_required(role="admin", check_csrf=False)
def list_corrections():
    event_id = request.args.get("event_id", type=int)
    session_id = request.args.get("session_id", type=int)
    status = request.args.get("status", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = correction_service.list_organizer_corrections(
        actor_id=g.current_user.id,
        acting_role="admin",
        event_id=event_id,
        session_id=session_id,
        status=status,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@admin_bp.post("/corrections/<int:correction_id>/approve")
@auth_required(role="admin")
def approve_correction(correction_id: int):
    payload = ReviewCorrectionRequest.model_validate(request.get_json(silent=True) or {})
    data = correction_service.approve_correction(
        actor_id=g.current_user.id,
        acting_role="admin",
        correction_id=correction_id,
        review_note=payload.review_note,
    )
    return jsonify(data), 200


@admin_bp.post("/corrections/<int:correction_id>/reject")
@auth_required(role="admin")
def reject_correction(correction_id: int):
    payload = ReviewCorrectionRequest.model_validate(request.get_json(silent=True) or {})
    data = correction_service.reject_correction(
        actor_id=g.current_user.id,
        acting_role="admin",
        correction_id=correction_id,
        review_note=payload.review_note,
    )
    return jsonify(data), 200


@admin_bp.post("/corrections/direct")
@auth_required(role="admin")
def direct_correction():
    payload = DirectCorrectionRequest.model_validate(request.get_json(silent=True) or {})
    data = correction_service.direct_organizer_correction(
        actor_id=g.current_user.id,
        acting_role="admin",
        registration_id=payload.registration_id,
        correction_type=payload.correction_type,
        target_checkin_id=payload.target_checkin_id,
        reason=payload.reason,
    )
    return jsonify(data), 201
