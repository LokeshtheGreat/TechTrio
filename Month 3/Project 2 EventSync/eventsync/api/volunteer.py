from __future__ import annotations

from flask import Blueprint, g, jsonify, request, session

from eventsync.auth import auth_required, csrf_required
from eventsync.errors import AppError
from eventsync.schemas import AcceptInvitationRequest, CheckinSubmitRequest, SubmitCorrectionRequest
from eventsync.services import checkin_service, correction_service, volunteer_service

volunteer_bp = Blueprint("volunteer", __name__, url_prefix="/api/v1/volunteer")


@volunteer_bp.get("/invitations/preview")
def preview_invitation():
    raw_token = request.args.get("token", default="", type=str).strip()
    if len(raw_token) < 16:
        raise AppError("INVALID_INVITATION_TOKEN", "This invitation link is invalid.", status_code=400)
    return jsonify(
        volunteer_service.preview_volunteer_invitation(
            raw_token,
            authenticated_user_id=session.get("user_id"),
        )
    ), 200


@volunteer_bp.post("/invitations/preview")
@csrf_required
def preview_invitation_post():
    payload = AcceptInvitationRequest.model_validate(request.get_json(silent=True) or {})
    return jsonify(
        volunteer_service.preview_volunteer_invitation(
            payload.token,
            authenticated_user_id=session.get("user_id"),
        )
    ), 200


@volunteer_bp.post("/invitations/accept")
@csrf_required
def accept_invitation():
    payload = AcceptInvitationRequest.model_validate(request.get_json(silent=True) or {})
    data = volunteer_service.accept_volunteer_invitation(
        raw_token=payload.token,
        authenticated_user_id=session.get("user_id"),
    )
    return jsonify(data), 200


@volunteer_bp.get("/sessions")
@auth_required(role="volunteer", check_csrf=False)
def assigned_sessions():
    return jsonify({"sessions": volunteer_service.list_volunteer_assigned_sessions(g.current_user.id)}), 200


@volunteer_bp.get("/sessions/<int:session_id>/participants")
@auth_required(role="volunteer", check_csrf=False)
def session_participants(session_id: int):
    q = request.args.get("q", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    data = checkin_service.list_session_eligible_participants(
        volunteer_id=g.current_user.id,
        session_id=session_id,
        q=q,
        page=page,
        page_size=page_size,
    )
    return jsonify(data), 200


@volunteer_bp.post("/checkins")
@auth_required(role="volunteer")
def submit_checkin():
    payload = CheckinSubmitRequest.model_validate(request.get_json(silent=True) or {})
    data = checkin_service.submit_checkin(
        volunteer_id=g.current_user.id,
        raw_token=payload.token,
    )
    return jsonify(data), 201


@volunteer_bp.post("/corrections")
@auth_required(role="volunteer")
def submit_correction():
    payload = SubmitCorrectionRequest.model_validate(request.get_json(silent=True) or {})
    data = correction_service.submit_volunteer_correction(
        volunteer_id=g.current_user.id,
        registration_id=payload.registration_id,
        correction_type=payload.correction_type,
        target_checkin_id=payload.target_checkin_id,
        reason=payload.reason,
    )
    return jsonify(data), 201


@volunteer_bp.get("/corrections")
@auth_required(role="volunteer", check_csrf=False)
def list_corrections():
    return jsonify({"corrections": correction_service.list_volunteer_corrections(g.current_user.id)}), 200
