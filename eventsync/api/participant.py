from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from eventsync.auth import auth_required
from eventsync.services import event_service, registration_service

participant_bp = Blueprint("participant", __name__, url_prefix="/api/v1")


@participant_bp.get("/events")
def list_published_events():
    q = request.args.get("q", type=str)
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int)
    return jsonify(event_service.list_public_events(q=q, page=page, page_size=page_size)), 200


@participant_bp.get("/sessions/<int:session_id>")
def get_session_detail(session_id: int):
    return jsonify(event_service.get_public_session_detail(session_id)), 200


@participant_bp.post("/sessions/<int:session_id>/registrations")
@auth_required(role="participant")
def register_session(session_id: int):
    data = registration_service.register_for_session(
        participant_id=g.current_user.id,
        session_id=session_id,
    )
    return jsonify(data), 201


@participant_bp.get("/me/registrations")
@auth_required(role="participant", check_csrf=False)
def my_registrations():
    return jsonify({"registrations": registration_service.list_my_registrations(g.current_user.id)}), 200


@participant_bp.get("/me/registrations/<int:registration_id>")
@auth_required(role="participant", check_csrf=False)
def my_registration_detail(registration_id: int):
    data = registration_service.get_my_registration_detail(
        participant_id=g.current_user.id,
        registration_id=registration_id,
    )
    return jsonify(data), 200


@participant_bp.post("/me/registrations/<int:registration_id>/cancel")
@auth_required(role="participant")
def cancel_my_registration(registration_id: int):
    data = registration_service.cancel_registration(
        participant_id=g.current_user.id,
        registration_id=registration_id,
    )
    return jsonify(data), 200


@participant_bp.post("/me/registrations/<int:registration_id>/token")
@auth_required(role="participant")
def refresh_my_token(registration_id: int):
    data = registration_service.refresh_checkin_token(
        participant_id=g.current_user.id,
        registration_id=registration_id,
    )
    return jsonify(data), 200


@participant_bp.get("/me/attendance")
@auth_required(role="participant", check_csrf=False)
def my_attendance_history():
    return jsonify({"attendance": registration_service.list_my_attendance_history(g.current_user.id)}), 200
