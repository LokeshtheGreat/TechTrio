from __future__ import annotations

import json

from eventsync.extensions import db
from eventsync.models import OutboxEvent
from eventsync.services.outbox_service import SSESubscriber, dispatch_unpublished_outbox
from tests.conftest import create_user_with_roles, future_window, login_as


def test_sse_authorization_snapshot_and_outbox_deduplication(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        vol = create_user_with_roles("vol@example.com", "Vol", "Password123!", ["volunteer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
        vol_id = vol.id

    oc = app.test_client()
    vc = app.test_client()
    pc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    login_as(vc, "vol@example.com")
    _, pcsrf = login_as(pc, "p1@example.com")

    ev_id = oc.post("/api/v1/organizer/events", json={"title": "SSE Ev"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    starts, ends, cancel_dl = future_window()
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "SSE Session",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 10,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]

    # Volunteer NOT assigned yet -> 403 on volunteer SSE
    assert vc.get(f"/api/v1/sse/volunteer/sessions/{sess_id}?once=1").status_code == 403
    # Participant cannot access organizer SSE -> 403
    assert pc.get(f"/api/v1/sse/organizer/events/{ev_id}?once=1").status_code == 403

    # Assign volunteer and register participant
    oc.post(f"/api/v1/organizer/sessions/{sess_id}/volunteers", json={"volunteer_id": vol_id}, headers={"X-CSRF-Token": ocsrf})
    pc.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": pcsrf})

    # Reconnect snapshot contains authoritative DB state
    sse_res = oc.get(f"/api/v1/sse/organizer/events/{ev_id}?once=1")
    assert sse_res.status_code == 200
    body = sse_res.get_data(as_text=True)
    assert "event: connection_status" in body
    assert "event: snapshot" in body
    assert '"confirmed_registrations": 1' in body

    # Outbox at-least-once deduplication check
    with app.app_context():
        dispatch_unpublished_outbox()
        evt = OutboxEvent(
            event_type="checkin.recorded",
            aggregate_type="checkin",
            aggregate_id=1,
            scope_event_id=ev_id,
            scope_session_id=sess_id,
            payload={"checkin_id": 1},
        )
        db.session.add(evt)
        db.session.commit()
        sub = SSESubscriber(scope_type="organizer", user_id=1, event_id=ev_id)
        sub.push_outbox_event(evt)
        sub.push_outbox_event(evt)  # duplicate delivery simulated
        assert sub.queue.qsize() == 1
        frame = sub.queue.get_nowait()
        assert frame["id"] == str(evt.id)
        assert json.loads(json.dumps(frame["data"]))["outbox_id"] == evt.id
