from __future__ import annotations

from datetime import datetime, timedelta, timezone

from eventsync.extensions import db
from eventsync.models import Registration
from tests.conftest import create_user_with_roles, login_as


def _setup_published_event_and_sessions(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
        create_user_with_roles("p2@example.com", "P2", "Password123!", ["participant"])

    oc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    e1 = oc.post("/api/v1/organizer/events", json={"title": "Event A"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    e2 = oc.post("/api/v1/organizer/events", json={"title": "Event B"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{e1}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    oc.patch(f"/api/v1/organizer/events/{e2}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})

    base = datetime.now(timezone.utc) + timedelta(hours=2)
    # S1: [base, base+60m), cap=1
    s1 = oc.post(
        f"/api/v1/organizer/events/{e1}/sessions",
        json={
            "title": "S1",
            "starts_at": base.isoformat(),
            "ends_at": (base + timedelta(minutes=60)).isoformat(),
            "capacity": 1,
            "cancellation_deadline": (base - timedelta(minutes=30)).isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]
    # S2: [base+30m, base+90m) -> overlaps S1 across Event B
    s2 = oc.post(
        f"/api/v1/organizer/events/{e2}/sessions",
        json={
            "title": "S2 Overlap",
            "starts_at": (base + timedelta(minutes=30)).isoformat(),
            "ends_at": (base + timedelta(minutes=90)).isoformat(),
            "capacity": 5,
            "cancellation_deadline": (base - timedelta(minutes=30)).isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]
    # S3: [base+60m, base+120m) -> back-to-back with S1
    s3 = oc.post(
        f"/api/v1/organizer/events/{e2}/sessions",
        json={
            "title": "S3 BackToBack",
            "starts_at": (base + timedelta(minutes=60)).isoformat(),
            "ends_at": (base + timedelta(minutes=120)).isoformat(),
            "capacity": 5,
            "cancellation_deadline": (base - timedelta(minutes=30)).isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]
    return oc, ocsrf, s1, s2, s3


def test_overlap_back_to_back_capacity_and_reregistration(app):
    oc, ocsrf, s1, s2, s3 = _setup_published_event_and_sessions(app)
    p1c = app.test_client()
    p2c = app.test_client()
    _, p1_csrf = login_as(p1c, "p1@example.com")
    _, p2_csrf = login_as(p2c, "p2@example.com")

    # P1 registers S1
    r1 = p1c.post(f"/api/v1/sessions/{s1}/registrations", headers={"X-CSRF-Token": p1_csrf})
    assert r1.status_code == 201
    reg1_id = r1.get_json()["id"]
    code1 = r1.get_json()["registration_code"]

    # Duplicate registration rejected
    dup = p1c.post(f"/api/v1/sessions/{s1}/registrations", headers={"X-CSRF-Token": p1_csrf})
    assert dup.status_code == 409
    assert dup.get_json()["error"]["code"] == "DUPLICATE_REGISTRATION"

    # Overlapping S2 across different event rejected
    ov = p1c.post(f"/api/v1/sessions/{s2}/registrations", headers={"X-CSRF-Token": p1_csrf})
    assert ov.status_code == 409
    assert ov.get_json()["error"]["code"] == "TIME_CONFLICT"

    # Back-to-back S3 allowed
    b2b = p1c.post(f"/api/v1/sessions/{s3}/registrations", headers={"X-CSRF-Token": p1_csrf})
    assert b2b.status_code == 201

    # Capacity=1 enforced when P2 tries S1
    full = p2c.post(f"/api/v1/sessions/{s1}/registrations", headers={"X-CSRF-Token": p2_csrf})
    assert full.status_code == 409
    assert full.get_json()["error"]["code"] == "SESSION_FULL"

    # Organizer cannot reduce S3 capacity below confirmed (1) if confirmed=1, wait: S3 has 1 confirmed
    bad_cap = oc.patch(
        f"/api/v1/organizer/sessions/{s3}/capacity",
        json={"capacity": 0},
        headers={"X-CSRF-Token": ocsrf},
    )
    assert bad_cap.status_code == 422

    # Increase S1 capacity to 2, P2 registers, then organizer cannot reduce S1 below 2
    assert oc.patch(
        f"/api/v1/organizer/sessions/{s1}/capacity",
        json={"capacity": 2},
        headers={"X-CSRF-Token": ocsrf},
    ).status_code == 200
    assert p2c.post(f"/api/v1/sessions/{s1}/registrations", headers={"X-CSRF-Token": p2_csrf}).status_code == 201
    red = oc.patch(
        f"/api/v1/organizer/sessions/{s1}/capacity",
        json={"capacity": 1},
        headers={"X-CSRF-Token": ocsrf},
    )
    assert red.status_code == 409
    assert red.get_json()["error"]["code"] == "CAPACITY_REDUCTION_REJECTED"

    # P1 cancels S1 before cutoff -> frees seat & preserves cancelled row
    can = p1c.post(f"/api/v1/me/registrations/{reg1_id}/cancel", headers={"X-CSRF-Token": p1_csrf})
    assert can.status_code == 200
    assert can.get_json()["status"] == "cancelled"

    # P1 re-registers S1 -> creates NEW registration row & NEW registration_code
    r1_new = p1c.post(f"/api/v1/sessions/{s1}/registrations", headers={"X-CSRF-Token": p1_csrf})
    assert r1_new.status_code == 201
    assert r1_new.get_json()["id"] != reg1_id
    assert r1_new.get_json()["registration_code"] != code1

    with app.app_context():
        all_rows = db.session.query(Registration).filter_by(session_id=s1).all()
        assert len(all_rows) == 3  # P1 cancelled, P2 confirmed, P1 new confirmed


def test_cancellation_cutoff_enforced(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
    oc = app.test_client()
    pc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    _, pcsrf = login_as(pc, "p1@example.com")

    ev_id = oc.post("/api/v1/organizer/events", json={"title": "Cutoff Event"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})

    now = datetime.now(timezone.utc)
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "Past Cutoff",
            "starts_at": (now + timedelta(minutes=30)).isoformat(),
            "ends_at": (now + timedelta(minutes=90)).isoformat(),
            "capacity": 5,
            "cancellation_deadline": (now - timedelta(minutes=1)).isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]

    reg_id = pc.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": pcsrf}).get_json()["id"]
    can = pc.post(f"/api/v1/me/registrations/{reg_id}/cancel", headers={"X-CSRF-Token": pcsrf})
    assert can.status_code == 409
    assert can.get_json()["error"]["code"] == "CANCELLATION_CUTOFF_PASSED"
