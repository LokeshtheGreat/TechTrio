from __future__ import annotations

import pytest
from sqlalchemy import text

from eventsync.extensions import db
from eventsync.models import AuditLog, Checkin
from tests.conftest import create_user_with_roles, future_window, login_as


def test_corrections_pending_blocks_cancel_stale_approval_and_audit(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        vol = create_user_with_roles("vol@example.com", "Vol", "Password123!", ["volunteer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
        vol_id = vol.id

    oc = app.test_client()
    vc = app.test_client()
    pc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    _, vcsrf = login_as(vc, "vol@example.com")
    _, pcsrf = login_as(pc, "p1@example.com")

    ev_id = oc.post("/api/v1/organizer/events", json={"title": "Corr Ev"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    starts, ends, cancel_dl = future_window(offset_minutes=20, duration_minutes=60, cancel_before_start_minutes=5)
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "Corr Lab",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 10,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]
    oc.post(f"/api/v1/organizer/sessions/{sess_id}/volunteers", json={"volunteer_id": vol_id}, headers={"X-CSRF-Token": ocsrf})

    reg = pc.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": pcsrf}).get_json()
    reg_id = reg["id"]
    tok = reg["checkin_token"]["token"]

    # Volunteer submits mark_present request
    c1 = vc.post(
        "/api/v1/volunteer/corrections",
        json={"registration_id": reg_id, "correction_type": "mark_present", "reason": "Scanner glitch"},
        headers={"X-CSRF-Token": vcsrf},
    )
    assert c1.status_code == 201
    corr_id = c1.get_json()["id"]

    # Second pending correction rejected
    c_dup = vc.post(
        "/api/v1/volunteer/corrections",
        json={"registration_id": reg_id, "correction_type": "mark_present", "reason": "Dup"},
        headers={"X-CSRF-Token": vcsrf},
    )
    assert c_dup.status_code == 409
    assert c_dup.get_json()["error"]["code"] == "PENDING_CORRECTION_EXISTS"

    # Cancellation blocked while pending correction exists
    can = pc.post(f"/api/v1/me/registrations/{reg_id}/cancel", headers={"X-CSRF-Token": pcsrf})
    assert can.status_code == 409
    assert can.get_json()["error"]["code"] == "CANCELLATION_BLOCKED_PENDING_CORRECTION"

    # Normal check-in succeeds -> makes pending mark_present obsolete!
    scan = vc.post("/api/v1/volunteer/checkins", json={"token": tok}, headers={"X-CSRF-Token": vcsrf})
    assert scan.status_code == 201
    checkin_id = scan.get_json()["checkin_id"]

    # Approving obsolete mark_present fails with 409 CORRECTION_NO_LONGER_APPLICABLE
    stale = oc.post(f"/api/v1/organizer/corrections/{corr_id}/approve", json={}, headers={"X-CSRF-Token": ocsrf})
    assert stale.status_code == 409
    assert stale.get_json()["error"]["code"] == "CORRECTION_NO_LONGER_APPLICABLE"

    # Organizer rejects stale pending correction so queue stays clean
    rej = oc.post(
        f"/api/v1/organizer/corrections/{corr_id}/reject",
        json={"review_note": "Already scanned normally"},
        headers={"X-CSRF-Token": ocsrf},
    )
    assert rej.status_code == 200
    assert rej.get_json()["status"] == "rejected"

    # Organizer direct mark_absent reverses attendance while preserving original check-in row
    direct = oc.post(
        "/api/v1/organizer/corrections/direct",
        json={
            "registration_id": reg_id,
            "correction_type": "mark_absent",
            "target_checkin_id": checkin_id,
            "reason": "Checked wrong attendee",
        },
        headers={"X-CSRF-Token": ocsrf},
    )
    assert direct.status_code == 201
    with app.app_context():
        ci = db.session.get(Checkin, checkin_id)
        assert ci is not None
        assert ci.is_active is False
        assert ci.reversed_by_correction_id == direct.get_json()["id"]

        # ORM audit immutability check
        audit_row = db.session.query(AuditLog).first()
        assert audit_row is not None
        audit_row.action = "TAMPERED"
        with pytest.raises(ValueError):
            db.session.commit()
        db.session.rollback()

    # Audit logs include both accepted and rejected actions
    audits = oc.get("/api/v1/organizer/audit-logs?result=rejected").get_json()["audit_logs"]
    reason_codes = {a["reason_code"] for a in audits}
    assert "CANCELLATION_BLOCKED_PENDING_CORRECTION" in reason_codes
    assert "CORRECTION_NO_LONGER_APPLICABLE" in reason_codes
