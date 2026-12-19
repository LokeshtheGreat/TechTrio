from __future__ import annotations

from flask import Blueprint, jsonify, request, session

from eventsync.auth import csrf_required
from eventsync.errors import AppError
from eventsync.schemas import AcceptInvitationRequest
from eventsync.services import invitation_service

invitations_bp = Blueprint("invitations", __name__, url_prefix="/api/v1/invitations")


@invitations_bp.get("/preview")
def preview_invitation():
    raw_token = request.args.get("token", default="", type=str).strip()
    if len(raw_token) < 16:
        raise AppError("INVALID_INVITATION_TOKEN", "This invitation link is invalid.", status_code=400)
    return jsonify(
        invitation_service.preview_invitation(
            raw_token,
            authenticated_user_id=session.get("user_id"),
        )
    ), 200


@invitations_bp.post("/preview")
@csrf_required
def preview_invitation_post():
    payload = AcceptInvitationRequest.model_validate(request.get_json(silent=True) or {})
    return jsonify(
        invitation_service.preview_invitation(
            payload.token,
            authenticated_user_id=session.get("user_id"),
        )
    ), 200


@invitations_bp.post("/accept")
@csrf_required
def accept_invitation():
    payload = AcceptInvitationRequest.model_validate(request.get_json(silent=True) or {})
    data = invitation_service.accept_invitation(
        raw_token=payload.token,
        authenticated_user_id=session.get("user_id"),
    )
    return jsonify(data), 200
