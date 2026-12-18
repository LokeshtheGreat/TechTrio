from __future__ import annotations

import json
import queue

from flask import Blueprint, Response, current_app, g, request, stream_with_context

from eventsync.auth import auth_required
from eventsync.errors import AppError
from eventsync.extensions import db
from eventsync.models.types import utcnow
from eventsync.services.outbox_service import (
    SSESubscriber,
    broker,
    build_authoritative_snapshot,
    verify_stream_authorization,
)

sse_bp = Blueprint("sse", __name__, url_prefix="/api/v1/sse")


def _format_sse(event: str, data: dict, event_id: str | None = None, retry_ms: int | None = None) -> str:
    lines = []
    if retry_ms is not None:
        lines.append(f"retry: {retry_ms}")
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data)}")
    return "\n".join(lines) + "\n\n"


def _stream_response(
    *,
    scope_type: str,
    user_id: int,
    event_id: int | None = None,
    session_id: int | None = None,
    once: bool = False,
) -> Response:
    try:
        authorized = verify_stream_authorization(
            scope_type=scope_type,
            user_id=user_id,
            event_id=event_id,
            session_id=session_id,
        )
    finally:
        # Release the outer request session opened by @auth_required and initial stream
        # authorization before entering the long-lived stream_with_context generator.
        db.session.remove()

    if not authorized:
        raise AppError("FORBIDDEN", "You are not authorized to subscribe to this live stream.", status_code=403)

    retry_ms = int(current_app.config.get("SSE_RETRY_MS", 3000))
    heartbeat_sec = int(current_app.config.get("SSE_HEARTBEAT_SECONDS", 15))
    app = current_app._get_current_object()

    # Subscribe BEFORE reading authoritative snapshot so concurrent committed events are buffered & deduplicated
    subscriber = SSESubscriber(
        scope_type=scope_type,
        user_id=user_id,
        event_id=event_id,
        session_id=session_id,
    )
    broker.register(subscriber)

    def _generate():
        try:
            yield _format_sse(
                "connection_status",
                {"status": "connected", "reason": "initial_sync", "timestamp": utcnow().isoformat()},
                retry_ms=retry_ms,
            )
            with app.app_context():
                try:
                    snapshot = build_authoritative_snapshot(
                        scope_type=scope_type,
                        user_id=user_id,
                        event_id=event_id,
                        session_id=session_id,
                    )
                finally:
                    db.session.remove()
            yield _format_sse("snapshot", snapshot, event_id=str(snapshot["latest_outbox_id"]))

            if once:
                while not subscriber.queue.empty():
                    msg = subscriber.queue.get_nowait()
                    yield _format_sse(msg["event"], msg["data"], event_id=msg.get("id"))
                return

            while True:
                try:
                    msg = subscriber.queue.get(timeout=heartbeat_sec)
                    yield _format_sse(msg["event"], msg["data"], event_id=msg.get("id"))
                except queue.Empty:
                    with app.app_context():
                        try:
                            still_ok = verify_stream_authorization(
                                scope_type=scope_type,
                                user_id=user_id,
                                event_id=event_id,
                                session_id=session_id,
                            )
                        finally:
                            db.session.remove()
                    if not still_ok:
                        yield _format_sse(
                            "connection_status",
                            {
                                "status": "disconnected",
                                "reason": "authorization_revoked",
                                "timestamp": utcnow().isoformat(),
                            },
                        )
                        return
                    yield _format_sse(
                        "connection_status",
                        {"status": "connected", "reason": "heartbeat", "timestamp": utcnow().isoformat()},
                    )
        finally:
            broker.unregister(subscriber)
            db.session.remove()

    return Response(
        stream_with_context(_generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@sse_bp.get("/participant")
@auth_required(role="participant", check_csrf=False)
def participant_stream():
    once = request.args.get("once", "0") == "1"
    return _stream_response(scope_type="participant", user_id=g.current_user.id, once=once)


@sse_bp.get("/volunteer/sessions/<int:session_id>")
@auth_required(role="volunteer", check_csrf=False)
def volunteer_session_stream(session_id: int):
    once = request.args.get("once", "0") == "1"
    return _stream_response(
        scope_type="volunteer",
        user_id=g.current_user.id,
        session_id=session_id,
        once=once,
    )


@sse_bp.get("/organizer/events/<int:event_id>")
@auth_required(role="organizer", check_csrf=False)
def organizer_event_stream(event_id: int):
    once = request.args.get("once", "0") == "1"
    return _stream_response(
        scope_type="organizer",
        user_id=g.current_user.id,
        event_id=event_id,
        once=once,
    )


@sse_bp.get("/admin/events/<int:event_id>")
@auth_required(role="admin", check_csrf=False)
def admin_event_stream(event_id: int):
    once = request.args.get("once", "0") == "1"
    return _stream_response(
        scope_type="admin",
        user_id=g.current_user.id,
        event_id=event_id,
        once=once,
    )
