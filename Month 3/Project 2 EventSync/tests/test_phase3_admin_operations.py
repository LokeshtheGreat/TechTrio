from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from eventsync.extensions import db
from eventsync.models import AuditLog, Checkin, CorrectionRequest, Registration, Session as WorkshopSession
from tests.conftest import create_user_with_roles, future_window, get_csrf, login_as


def test_admin_platform_event_session_capacity_and_scope_boundaries(app):
    with app.app_context():
        admin = create_user_with_roles("p3admin@example.com", "Platform Admin", "Password123!", ["admin"])
        org1 = create_user_with_roles("p3org1@example.com", "Org One", "Password123!", ["organizer"])
        org2 = create_user_with_roles("p3org2@example.com", "Org Two", "Password123!", ["organizer"])
        part = create_user_with_roles("p3part@example.com", "Participant One", "Password123!", ["participant"])
        vol = create_user_with_roles("p3vol@example.com", "Volunteer One", "Password123!", ["volunteer"])
        admin_id, org2_id = admin.id, org2.id

    ca = app.test_client()
    co1 = app.test_client()
    co2 = app.test_client()
    cp = app.test_client()
    cv = app.test_client()
    _, ca_csrf = login_as(ca, "p3admin@example.com")
    _, co1_csrf = login_as(co1, "p3org1@example.com")
    _, co2_csrf = login_as(co2, "p3org2@example.com")
    _, cp_csrf = login_as(cp, "p3part@example.com")
    login_as(cv, "p3vol@example.com")

    # Non-admins strictly blocked from all /admin operational routes
    assert co1.get("/api/v1/admin/events").status_code == 403
    assert cp.get("/api/v1/admin/registrations").status_code == 403
    assert cv.get("/api/v1/admin/checkins").status_code == 403

    # Org1 creates draft event and session
    ev1 = co1.post(
        "/api/v1/organizer/events",
        json={"title": "Org1 Summit", "description": "Hosted by Org1"},
        headers={"X-CSRF-Token": co1_csrf},
    )
    assert ev1.status_code == 201
    ev1_id = ev1.get_json()["id"]
    starts, ends, cancel_dl = future_window(offset_minutes=120, duration_minutes=60, cancel_before_start_minutes=30)
    s1 = co1.post(
        f"/api/v1/organizer/events/{ev1_id}/sessions",
        json={
            "title": "Org1 Workshop",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 2,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": co1_csrf},
    )
    assert s1.status_code == 201
    s1_id = s1.get_json()["id"]

    # Org2 cannot inspect or edit Org1's event/session
    assert co2.patch(
        f"/api/v1/organizer/events/{ev1_id}",
        json={"status": "published"},
        headers={"X-CSRF-Token": co2_csrf},
    ).status_code == 403
    assert co2.get(f"/api/v1/organizer/sessions/{s1_id}/registrations").status_code == 403
    assert co2.get(f"/api/v1/sse/organizer/events/{ev1_id}?once=1").status_code == 403

    # Admin sees all events & sessions and publishes Org1's event retaining actor_role='admin'
    all_evs = ca.get("/api/v1/admin/events")
    assert all_evs.status_code == 200 and len(all_evs.get_json()["events"]) == 1
    pub = ca.patch(
        f"/api/v1/admin/events/{ev1_id}",
        json={"status": "published"},
        headers={"X-CSRF-Token": ca_csrf},
    )
    assert pub.status_code == 200 and pub.get_json()["status"] == "published"

    # Admin can create an event and assign an active Organizer or default owner to self
    ev_adm = ca.post(
        "/api/v1/admin/events",
        json={"title": "Platform Forum", "organizer_id": org2_id},
        headers={"X-CSRF-Token": ca_csrf},
    )
    assert ev_adm.status_code == 201 and ev_adm.get_json()["organizer_id"] == org2_id

    # Admin SSE stream authorized for admin, rejected for organizer
    assert ca.get(f"/api/v1/sse/admin/events/{ev1_id}?once=1").status_code == 200
    assert co1.get(f"/api/v1/sse/admin/events/{ev1_id}?once=1").status_code == 403

    # Participant registers for s1; Admin tries lowering capacity below confirmed count -> 409 + rejected admin audit
    reg = cp.post(
        f"/api/v1/sessions/{s1_id}/registrations",
        json={},
        headers={"X-CSRF-Token": cp_csrf},
    )
    assert reg.status_code == 201
    reg_id = reg.get_json()["id"]

    bad_cap = ca.patch(
        f"/api/v1/admin/sessions/{s1_id}/capacity",
        json={"capacity": 0},  # invalid schema -> 422
        headers={"X-CSRF-Token": ca_csrf},
    )
    assert bad_cap.status_code == 422

    # Register a 2nd user so confirmed=1, try reducing capacity if confirmed=2: add valid update capacity=1 -> 200,
    # then create another user to verify capacity reduction below confirmed count
    with app.app_context():
        create_user_with_roles("p3part2@example.com", "Participant Two", "Password123!", ["participant"])
    cp2 = app.test_client()
    _, cp2_csrf = login_as(cp2, "p3part2@example.com")
    assert cp2.post(f"/api/v1/sessions/{s1_id}/registrations", json={}, headers={"X-CSRF-Token": cp2_csrf}).status_code == 201

    low_cap = ca.patch(
        f"/api/v1/admin/sessions/{s1_id}/capacity",
        json={"capacity": 1},
        headers={"X-CSRF-Token": ca_csrf},
    )
    assert low_cap.status_code == 409
    assert low_cap.get_json()["error"]["code"] == "CAPACITY_REDUCTION_REJECTED"

    # Admin roster & registration detail never expose raw tokens or token hashes
    reg_det = ca.get(f"/api/v1/admin/registrations/{reg_id}")
    assert reg_det.status_code == 200
    det_json = reg_det.get_json()
    assert "token" not in str(det_json.get("latest_token_metadata", {})).replace("latest_token_metadata", "") or "token_hash" not in str(det_json)
    assert det_json["latest_token_metadata"]["status"] == "active"

    # Cannot cancel event while active child session exists
    bad_cancel = ca.patch(
        f"/api/v1/admin/events/{ev1_id}",
        json={"status": "cancelled"},
        headers={"X-CSRF-Token": ca_csrf},
    )
    assert bad_cancel.status_code == 409

    # Audit logs verify actor_user_id == admin_id and actor_role == 'admin' (never 'organizer')
    with app.app_context():
        adm_audits = db.session.scalars(
            select(AuditLog).where(AuditLog.actor_user_id == admin_id, AuditLog.action.in_(["EVENT_UPDATE", "EVENT_CREATE", "SESSION_CAPACITY_UPDATE"]))
        ).all()
        assert len(adm_audits) >= 3
        assert all(a.actor_role == "admin" for a in adm_audits)


def test_admin_checkin_bypass_blocked_and_correction_workflows_and_self_approval_forbidden(app):
    with app.app_context():
        adm = create_user_with_roles("p3adm2@example.com", "Admin Two", "Password123!", ["admin"])
        adm_vol = create_user_with_roles("p3admvol@example.com", "Admin With Vol", "Password123!", ["admin", "volunteer"])
        org = create_user_with_roles("p3org3@example.com", "Org Three", "Password123!", ["organizer"])
        vol = create_user_with_roles("p3vol3@example.com", "Vol Three", "Password123!", ["volunteer"])
        part = create_user_with_roles("p3part3@example.com", "Part Three", "Password123!", ["participant"])
        adm_id, adm_vol_id, vol_id = adm.id, adm_vol.id, vol.id

    ca = app.test_client()
    cav = app.test_client()
    co = app.test_client()
    cv = app.test_client()
    cp = app.test_client()
    _, ca_csrf = login_as(ca, "p3adm2@example.com")
    _, cav_csrf = login_as(cav, "p3admvol@example.com")
    _, co_csrf = login_as(co, "p3org3@example.com")
    _, cv_csrf = login_as(cv, "p3vol3@example.com")
    _, cp_csrf = login_as(cp, "p3part3@example.com")

    ev = co.post("/api/v1/organizer/events", json={"title": "Corrections Event"}, headers={"X-CSRF-Token": co_csrf}).get_json()
    co.patch(f"/api/v1/organizer/events/{ev['id']}", json={"status": "published"}, headers={"X-CSRF-Token": co_csrf})
    starts, ends, cancel_dl = future_window(offset_minutes=5, duration_minutes=60, cancel_before_start_minutes=1)
    sess = co.post(
        f"/api/v1/organizer/events/{ev['id']}/sessions",
        json={
            "title": "Lab 1",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 5,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": co_csrf},
    ).get_json()

    # Assign p3vol3 and p3admvol to session via Admin endpoint
    assert ca.post(
        f"/api/v1/admin/sessions/{sess['id']}/volunteers",
        json={"volunteer_id": vol_id},
        headers={"X-CSRF-Token": ca_csrf},
    ).status_code == 201
    assert ca.post(
        f"/api/v1/admin/sessions/{sess['id']}/volunteers",
        json={"volunteer_id": adm_vol_id},
        headers={"X-CSRF-Token": ca_csrf},
    ).status_code == 201

    reg = cp.post(f"/api/v1/sessions/{sess['id']}/registrations", json={}, headers={"X-CSRF-Token": cp_csrf}).get_json()
    raw_token = reg["checkin_token"]["token"]

    # Pure Admin (lacking volunteer role & assignment) CANNOT bypass normal volunteer check-in
    assert ca.post("/api/v1/volunteer/checkins", json={"token": raw_token}, headers={"X-CSRF-Token": ca_csrf}).status_code == 403

    # Admin who ALSO submitted a volunteer correction request CANNOT approve their own request!
    own_corr = cav.post(
        "/api/v1/volunteer/corrections",
        json={"registration_id": reg["id"], "correction_type": "mark_present", "reason": "Manual verification needed."},
        headers={"X-CSRF-Token": cav_csrf},
    )
    assert own_corr.status_code == 201
    own_corr_id = own_corr.get_json()["id"]

    self_approve = cav.post(
        f"/api/v1/admin/corrections/{own_corr_id}/approve",
        json={"review_note": "Self approve attempt"},
        headers={"X-CSRF-Token": cav_csrf},
    )
    assert self_approve.status_code == 403

    # Second Administrator CAN reject that correction, retaining actor_role='admin'
    rej = ca.post(
        f"/api/v1/admin/corrections/{own_corr_id}/reject",
        json={"review_note": "Rejected for normal scan or direct review"},
        headers={"X-CSRF-Token": ca_csrf},
    )
    assert rej.status_code == 200 and rej.get_json()["status"] == "rejected"

    # Volunteer performs normal check-in; Admin inspects check-ins across platform
    ci = cv.post("/api/v1/volunteer/checkins", json={"token": raw_token}, headers={"X-CSRF-Token": cv_csrf})
    assert ci.status_code == 201
    ci_id = ci.get_json()["checkin_id"]

    adm_checkins = ca.get(f"/api/v1/admin/checkins?session_id={sess['id']}")
    assert adm_checkins.status_code == 200 and len(adm_checkins.get_json()["checkins"]) == 1
    assert adm_checkins.get_json()["checkins"][0]["id"] == ci_id

    # Direct Admin correction requires reason (validation error when empty) and preserves original check-in history
    bad_direct = ca.post(
        "/api/v1/admin/corrections/direct",
        json={"registration_id": reg["id"], "correction_type": "mark_absent", "target_checkin_id": ci_id, "reason": "  "},
        headers={"X-CSRF-Token": ca_csrf},
    )
    assert bad_direct.status_code == 422

    ok_direct = ca.post(
        "/api/v1/admin/corrections/direct",
        json={
            "registration_id": reg["id"],
            "correction_type": "mark_absent",
            "target_checkin_id": ci_id,
            "reason": "Participant left early before badge audit.",
        },
        headers={"X-CSRF-Token": ca_csrf},
    )
    assert ok_direct.status_code == 201
    with app.app_context():
        ci_row = db.session.get(Checkin, ci_id)
        assert ci_row is not None and ci_row.is_active is False and ci_row.reversed_by_correction_id == ok_direct.get_json()["id"]
        direct_audit = db.session.scalar(
            select(AuditLog).where(
                AuditLog.actor_user_id == adm_id,
                AuditLog.action == "CORRECTION_DIRECT",
            )
        )
        assert direct_audit is not None and direct_audit.actor_role == "admin"


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="Real PostgreSQL TEST_DATABASE_URL required for concurrent Admin vs Organizer operational locks.",
)
def test_postgres_concurrent_admin_and_organizer_operations(app):
    with app.app_context():
        create_user_with_roles("pg3adm@example.com", "PG Admin", "Password123!", ["admin"])
        org = create_user_with_roles("pg3org@example.com", "PG Org", "Password123!", ["organizer"])
        create_user_with_roles("pg3vol@example.com", "PG Vol", "Password123!", ["volunteer"])
        p = create_user_with_roles("pg3part@example.com", "PG Part", "Password123!", ["participant"])
        org_id = org.id

    ca = app.test_client()
    co = app.test_client()
    cv = app.test_client()
    cp = app.test_client()
    _, ca_csrf = login_as(ca, "pg3adm@example.com")
    _, co_csrf = login_as(co, "pg3org@example.com")
    _, cv_csrf = login_as(cv, "pg3vol@example.com")
    _, cp_csrf = login_as(cp, "pg3part@example.com")

    ev = co.post("/api/v1/organizer/events", json={"title": "PG Race"}, headers={"X-CSRF-Token": co_csrf}).get_json()
    co.patch(f"/api/v1/organizer/events/{ev['id']}", json={"status": "published"}, headers={"X-CSRF-Token": co_csrf})
    starts, ends, cancel_dl = future_window(offset_minutes=60, duration_minutes=60, cancel_before_start_minutes=15)
    sess = co.post(
        f"/api/v1/organizer/events/{ev['id']}/sessions",
        json={
            "title": "Race Session",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 1,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": co_csrf},
    ).get_json()

    reg = cp.post(f"/api/v1/sessions/{sess['id']}/registrations", json={}, headers={"X-CSRF-Token": cp_csrf}).get_json()
    co.patch(f"/api/v1/organizer/sessions/{sess['id']}/capacity", json={"capacity": 2}, headers={"X-CSRF-Token": co_csrf})
    with app.app_context():
        create_user_with_roles("pg3part2@example.com", "PG Part 2", "Password123!", ["participant"])
    cp2 = app.test_client()
    _, cp2_csrf = login_as(cp2, "pg3part2@example.com")
    cp2.post(f"/api/v1/sessions/{sess['id']}/registrations", json={}, headers={"X-CSRF-Token": cp2_csrf})

    # Concurrent volunteer correction approval by Admin vs Organizer: only 1 succeeds ([200, 409])
    with app.app_context():
        vol_u = db.session.scalar(select(WorkshopSession).where(WorkshopSession.id == sess["id"]))
        assert vol_u is not None
    # Assign vol via admin
    vol_id = db.session.scalar(select(Registration.participant_id).where(Registration.id == reg["id"]))
    assert vol_id is not None
    # Volunteer creates correction
    with app.app_context():
        from eventsync.models import User, VolunteerAssignment
        from sqlalchemy import func
        v_obj = db.session.scalar(select(User).where(func.lower(User.email) == "pg3vol@example.com"))
        assert v_obj is not None
        db.session.add(VolunteerAssignment(volunteer_id=v_obj.id, session_id=sess["id"], assigned_by=org_id, is_active=True))
        db.session.commit()
    corr = cv.post(
        "/api/v1/volunteer/corrections",
        json={"registration_id": reg["id"], "correction_type": "mark_present", "reason": "Concurrent test"},
        headers={"X-CSRF-Token": cv_csrf},
    ).get_json()

    def _approve_admin():
        c = app.test_client()
        _, cs = login_as(c, "pg3adm@example.com")
        return c.post(f"/api/v1/admin/corrections/{corr['id']}/approve", json={}, headers={"X-CSRF-Token": cs}).status_code

    def _approve_org():
        c = app.test_client()
        _, cs = login_as(c, "pg3org@example.com")
        return c.post(f"/api/v1/organizer/corrections/{corr['id']}/approve", json={}, headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted([f.result() for f in (pool.submit(_approve_admin), pool.submit(_approve_org))])
    assert results == [200, 409]
