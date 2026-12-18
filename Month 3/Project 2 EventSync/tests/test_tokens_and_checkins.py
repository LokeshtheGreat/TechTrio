from __future__ import annotations

from datetime import datetime, timedelta, timezone

from eventsync.extensions import db
from eventsync.models import CheckinToken
from tests.conftest import create_user_with_roles, future_window, login_as


def _setup_checkin_scenario(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        vol = create_user_with_roles("vol@example.com", "Vol", "Password123!", ["volunteer"])
        vol2 = create_user_with_roles("vol2@example.com", "Vol2", "Password123!", ["volunteer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
        vol_id, vol2_id = vol.id, vol2.id

    oc = app.test_client()
    vc = app.test_client()
    vc2 = app.test_client()
    pc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    _, vcsrf = login_as(vc, "vol@example.com")
    _, v2csrf = login_as(vc2, "vol2@example.com")
    _, pcsrf = login_as(pc, "p1@example.com")

    ev_id = oc.post("/api/v1/organizer/events", json={"title": "Checkin Ev"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    starts, ends, cancel_dl = future_window(offset_minutes=10, duration_minutes=60, cancel_before_start_minutes=5)
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "Lab",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 10,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]

    oc.post(f"/api/v1/organizer/sessions/{sess_id}/volunteers", json={"volunteer_id": vol_id}, headers={"X-CSRF-Token": ocsrf})
    reg_res = pc.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": pcsrf}).get_json()
    return oc, ocsrf, vc, vcsrf, vc2, v2csrf, pc, pcsrf, sess_id, vol2_id, reg_res


def test_token_rotation_expiry_unassigned_and_duplicate_checkin(app):
    oc, ocsrf, vc, vcsrf, vc2, v2csrf, pc, pcsrf, sess_id, _, reg_res = _setup_checkin_scenario(app)
    reg_id = reg_res["id"]
    tok1 = reg_res["checkin_token"]["token"]

    # Rotate token -> tok1 becomes superseded/revoked
    rot = pc.post(f"/api/v1/me/registrations/{reg_id}/token", headers={"X-CSRF-Token": pcsrf})
    assert rot.status_code == 200
    tok2 = rot.get_json()["token"]
    tok2_id = rot.get_json()["id"]
    assert tok2 != tok1

    # Old superseded token rejected
    old_scan = vc.post("/api/v1/volunteer/checkins", json={"token": tok1}, headers={"X-CSRF-Token": vcsrf})
    assert old_scan.status_code == 409
    assert old_scan.get_json()["error"]["code"] == "TOKEN_REVOKED"

    # Unassigned volunteer rejected
    unassigned = vc2.post("/api/v1/volunteer/checkins", json={"token": tok2}, headers={"X-CSRF-Token": v2csrf})
    assert unassigned.status_code == 403
    assert unassigned.get_json()["error"]["code"] == "VOLUNTEER_NOT_ASSIGNED"

    # Force tok2 expiry (respecting expires_at > issued_at check constraint) and verify TOKEN_EXPIRED
    with app.app_context():
        row = db.session.get(CheckinToken, tok2_id)
        now = datetime.now(timezone.utc)
        row.issued_at = now - timedelta(seconds=60)
        row.expires_at = now - timedelta(seconds=5)
        db.session.commit()

    exp_scan = vc.post("/api/v1/volunteer/checkins", json={"token": tok2}, headers={"X-CSRF-Token": vcsrf})
    assert exp_scan.status_code == 410
    assert exp_scan.get_json()["error"]["code"] == "TOKEN_EXPIRED"

    tok3 = pc.post(f"/api/v1/me/registrations/{reg_id}/token", headers={"X-CSRF-Token": pcsrf}).get_json()["token"]
    ok_scan = vc.post("/api/v1/volunteer/checkins", json={"token": tok3}, headers={"X-CSRF-Token": vcsrf})
    assert ok_scan.status_code == 201
    assert ok_scan.get_json()["is_active"] is True

    # Re-scanning same token rejected
    dup_scan = vc.post("/api/v1/volunteer/checkins", json={"token": tok3}, headers={"X-CSRF-Token": vcsrf})
    assert dup_scan.status_code == 409
    assert dup_scan.get_json()["error"]["code"] == "TOKEN_ALREADY_USED"

    # Cancellation after active check-in is blocked
    can = pc.post(f"/api/v1/me/registrations/{reg_id}/cancel", headers={"X-CSRF-Token": pcsrf})
    assert can.status_code == 409
    assert can.get_json()["error"]["code"] == "CANCELLATION_BLOCKED_ACTIVE_CHECKIN"
