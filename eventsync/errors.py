from __future__ import annotations

import uuid
from typing import Any

from flask import Flask, g, jsonify, request
from pydantic import ValidationError
from werkzeug.exceptions import HTTPException


class AppError(Exception):
    """Structured domain/API error with machine-readable code and HTTP status."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        field_errors: dict[str, list[str]] | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.field_errors = field_errors
        self.details = details


def get_request_id() -> str:
    """Return or assign a per-request correlation ID."""
    req_id = getattr(g, "request_id", None)
    if req_id is None:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        g.request_id = req_id
    return req_id


def error_response(
    code: str,
    message: str,
    status_code: int,
    field_errors: dict[str, list[str]] | None = None,
    details: dict[str, Any] | None = None,
):
    """Build standard JSON error payload."""
    payload: dict[str, Any] = {
        "error": {
            "code": code,
            "message": message,
            "request_id": get_request_id(),
        }
    }
    if field_errors:
        payload["error"]["field_errors"] = field_errors
    if details:
        payload["error"]["details"] = details
    response = jsonify(payload)
    response.status_code = status_code
    response.headers["X-Request-ID"] = get_request_id()
    return response


def register_error_handlers(app: Flask) -> None:
    """Register global error handlers without leaking internal stack traces."""

    @app.before_request
    def _attach_request_id() -> None:
        get_request_id()

    @app.after_request
    def _set_request_id_header(response):
        response.headers.setdefault("X-Request-ID", get_request_id())
        return response

    @app.errorhandler(AppError)
    def _handle_app_error(err: AppError):
        return error_response(
            code=err.code,
            message=err.message,
            status_code=err.status_code,
            field_errors=err.field_errors,
            details=err.details,
        )

    @app.errorhandler(ValidationError)
    def _handle_pydantic_error(err: ValidationError):
        field_errors: dict[str, list[str]] = {}
        for item in err.errors():
            loc = ".".join(str(part) for part in item.get("loc", ())) or "_root"
            field_errors.setdefault(loc, []).append(item.get("msg", "Invalid value"))
        return error_response(
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            status_code=422,
            field_errors=field_errors,
        )

    @app.errorhandler(HTTPException)
    def _handle_http_exception(err: HTTPException):
        return error_response(
            code=err.name.upper().replace(" ", "_"),
            message=err.description or err.name,
            status_code=err.code or 500,
        )

    @app.errorhandler(Exception)
    def _handle_unexpected_error(err: Exception):
        app.logger.exception("Unhandled server error [%s]: %s", get_request_id(), err)
        return error_response(
            code="INTERNAL_SERVER_ERROR",
            message="An unexpected internal error occurred.",
            status_code=500,
        )
