from __future__ import annotations

from flask import Blueprint, g, jsonify, request, session

from eventsync.auth import auth_required, csrf_required, ensure_csrf_token
from eventsync.schemas import (
    ActivateAccountRequest,
    ForgotPasswordRequest,
    LoginRequest,
    ResendActivationRequest,
    ResetPasswordRequest,
    SignupRequest,
    SwitchRoleRequest,
)
from eventsync.services import auth_service

auth_bp = Blueprint("auth", __name__, url_prefix="/api/v1/auth")


@auth_bp.get("/csrf")
def get_csrf():
    token = ensure_csrf_token()
    return jsonify({"csrf_token": token}), 200


@auth_bp.post("/signup")
@csrf_required
def signup():
    payload = SignupRequest.model_validate(request.get_json(silent=True) or {})
    data = auth_service.signup_participant(
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
        invitation_token=payload.invitation_token,
    )
    return jsonify(data), 201


@auth_bp.post("/activate")
@csrf_required
def activate():
    payload = ActivateAccountRequest.model_validate(request.get_json(silent=True) or {})
    data = auth_service.activate_account(raw_token=payload.token)
    return jsonify(data), 200


@auth_bp.post("/resend-activation")
@csrf_required
def resend_activation():
    payload = ResendActivationRequest.model_validate(request.get_json(silent=True) or {})
    data = auth_service.resend_activation(email=payload.email)
    return jsonify(data), 200


@auth_bp.post("/forgot-password")
@csrf_required
def forgot_password():
    payload = ForgotPasswordRequest.model_validate(request.get_json(silent=True) or {})
    data = auth_service.request_password_reset(email=payload.email)
    return jsonify(data), 200


@auth_bp.post("/reset-password")
@csrf_required
def reset_password():
    payload = ResetPasswordRequest.model_validate(request.get_json(silent=True) or {})
    data = auth_service.confirm_password_reset(
        raw_token=payload.token,
        new_password=payload.password,
    )
    return jsonify(data), 200


@auth_bp.post("/login")
@csrf_required
def login():
    payload = LoginRequest.model_validate(request.get_json(silent=True) or {})
    data = auth_service.login_user(
        email=payload.email,
        password=payload.password,
        requested_role=payload.requested_role,
    )
    return jsonify(data), 200


@auth_bp.post("/logout")
@auth_required()
def logout():
    auth_service.logout_current_user(g.current_user, g.active_roles, session.get("active_role"))
    return jsonify({"status": "logged_out"}), 200


@auth_bp.get("/me")
@auth_required(check_csrf=False)
def me():
    return jsonify(auth_service.get_current_profile(g.current_user, g.active_roles)), 200


@auth_bp.get("/roles")
@auth_required(check_csrf=False)
def list_roles():
    return jsonify({"roles": auth_service.list_active_roles_detail(g.current_user.id)}), 200


@auth_bp.post("/switch-role")
@auth_required()
def switch_role():
    payload = SwitchRoleRequest.model_validate(request.get_json(silent=True) or {})
    data = auth_service.switch_active_role(g.current_user.id, payload.role)
    return jsonify(data), 200
