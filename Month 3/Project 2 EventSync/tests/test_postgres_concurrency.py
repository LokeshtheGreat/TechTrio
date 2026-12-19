from __future__ import annotations

import json
import os
import select as std_select
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from eventsync.extensions import db
from eventsync.models import AuditLog, Checkin, OutboxEvent, Registration
from eventsync.repositories.locks import run_with_deadlock_retry
from eventsync.services.outbox_service import (
    OutboxBroker,
    SSESubscriber,
    build_authoritative_snapshot,
    dispatch_unpublished_outbox,
    relay_catchup_to_broker,
)
from tests.conftest import create_user_with_roles, future_window, login_as

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="Real PostgreSQL TEST_DATABASE_URL is required for PostgreSQL concurrency & trigger tests.",
)


def test_postgres_audit_trigger_blocks_update_and_delete(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
    oc = app.test_client()
    login_as(oc, "org@example.com")

    with app.app_context():
        row = db.session.query(AuditLog).first()
        assert row is not None
        with pytest.raises(Exception):
            db.session.execute(text("UPDATE audit_logs SET action = 'HACK' WHERE id = :id"), {"id": row.id})
        db.session.rollback()
        with pytest.raises(Exception):
            db.session.execute(text("DELETE FROM audit_logs WHERE id = :id"), {"id": row.id})
        db.session.rollback()


def test_postgres_concurrent_checkins_only_one_succeeds(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        vol = create_user_with_roles("vol@example.com", "Vol", "Password123!", ["volunteer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
        vol_id = vol.id

    oc = app.test_client()
    pc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    _, pcsrf = login_as(pc, "p1@example.com")
    ev_id = oc.post("/api/v1/organizer/events", json={"title": "PG Ev"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    starts, ends, cancel_dl = future_window()
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "PG Lab",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 5,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]
    oc.post(f"/api/v1/organizer/sessions/{sess_id}/volunteers", json={"volunteer_id": vol_id}, headers={"X-CSRF-Token": ocsrf})
    reg = pc.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": pcsrf}).get_json()
    raw_token = reg["checkin_token"]["token"]

    def _attempt():
        c = app.test_client()
        _, vcs = login_as(c, "vol@example.com")
        r = c.post("/api/v1/volunteer/checkins", json={"token": raw_token}, headers={"X-CSRF-Token": vcs})
        return r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: _attempt(), range(2)))

    assert sorted(statuses) == [201, 409]
    with app.app_context():
        assert db.session.query(Checkin).filter_by(registration_id=reg["id"], is_active=True).count() == 1


def test_postgres_concurrent_registrations_respect_capacity(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
        create_user_with_roles("p2@example.com", "P2", "Password123!", ["participant"])

    oc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    ev_id = oc.post("/api/v1/organizer/events", json={"title": "Cap Ev"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    starts, ends, cancel_dl = future_window()
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "Single Seat",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 1,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]

    def _reg(email: str):
        c = app.test_client()
        _, cs = login_as(c, email)
        return c.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(_reg, ["p1@example.com", "p2@example.com"]))

    assert sorted(statuses) == [201, 409]
    with app.app_context():
        assert db.session.query(Registration).filter_by(session_id=sess_id, status="confirmed").count() == 1


def test_postgres_assignment_revocation_race_with_checkin(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        vol = create_user_with_roles("vol@example.com", "Vol", "Password123!", ["volunteer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
        vol_id = vol.id

    oc = app.test_client()
    pc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    _, pcsrf = login_as(pc, "p1@example.com")
    ev_id = oc.post("/api/v1/organizer/events", json={"title": "Race Ev"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    starts, ends, cancel_dl = future_window()
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "Race Lab",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 5,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]
    oc.post(f"/api/v1/organizer/sessions/{sess_id}/volunteers", json={"volunteer_id": vol_id}, headers={"X-CSRF-Token": ocsrf})
    reg = pc.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": pcsrf}).get_json()
    raw_token = reg["checkin_token"]["token"]

    def _revoke():
        c = app.test_client()
        _, cs = login_as(c, "org@example.com")
        return c.post(
            f"/api/v1/organizer/sessions/{sess_id}/volunteers/{vol_id}/revoke",
            headers={"X-CSRF-Token": cs},
        ).status_code

    def _checkin():
        c = app.test_client()
        _, cs = login_as(c, "vol@example.com")
        return c.post("/api/v1/volunteer/checkins", json={"token": raw_token}, headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_rev = pool.submit(_revoke)
        f_chk = pool.submit(_checkin)
        rev_status = f_rev.result()
        chk_status = f_chk.result()

    assert rev_status == 200
    assert chk_status in (201, 403)


def test_postgres_role_revocation_race_with_checkin(app):
    with app.app_context():
        create_user_with_roles("admin@example.com", "Admin", "Password123!", ["admin"])
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        vol = create_user_with_roles("vol@example.com", "Vol", "Password123!", ["volunteer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
        vol_id = vol.id

    oc = app.test_client()
    pc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    _, pcsrf = login_as(pc, "p1@example.com")
    ev_id = oc.post("/api/v1/organizer/events", json={"title": "Role Race Ev"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    starts, ends, cancel_dl = future_window()
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "Role Race Lab",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 5,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]
    oc.post(f"/api/v1/organizer/sessions/{sess_id}/volunteers", json={"volunteer_id": vol_id}, headers={"X-CSRF-Token": ocsrf})
    reg = pc.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": pcsrf}).get_json()
    raw_token = reg["checkin_token"]["token"]

    def _revoke_role():
        c = app.test_client()
        _, cs = login_as(c, "admin@example.com")
        return c.post(
            f"/api/v1/admin/users/{vol_id}/roles/volunteer/revoke",
            headers={"X-CSRF-Token": cs},
        ).status_code

    def _checkin():
        c = app.test_client()
        _, cs = login_as(c, "vol@example.com")
        return c.post("/api/v1/volunteer/checkins", json={"token": raw_token}, headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_rev = pool.submit(_revoke_role)
        f_chk = pool.submit(_checkin)
        rev_status = f_rev.result()
        chk_status = f_chk.result()

    assert rev_status == 200
    assert chk_status in (201, 403)


def test_postgres_concurrent_registration_and_capacity_reduction(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
        create_user_with_roles("p2@example.com", "P2", "Password123!", ["participant"])

    oc = app.test_client()
    p1c = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    _, p1_csrf = login_as(p1c, "p1@example.com")
    ev_id = oc.post("/api/v1/organizer/events", json={"title": "Cap Race Ev"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    starts, ends, cancel_dl = future_window()
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "Cap Race Lab",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 2,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]
    assert p1c.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": p1_csrf}).status_code == 201

    def _reduce_to_1():
        c = app.test_client()
        _, cs = login_as(c, "org@example.com")
        return c.patch(
            f"/api/v1/organizer/sessions/{sess_id}/capacity",
            json={"capacity": 1},
            headers={"X-CSRF-Token": cs},
        ).status_code

    def _register_p2():
        c = app.test_client()
        _, cs = login_as(c, "p2@example.com")
        return c.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_cap = pool.submit(_reduce_to_1)
        f_reg = pool.submit(_register_p2)
        cap_status = f_cap.result()
        reg_status = f_reg.result()

    # Either capacity reduced to 1 first (p2 rejected 409) OR p2 registered first (201, reduction rejected 409)
    assert (cap_status, reg_status) in ((200, 409), (409, 201))
    with app.app_context():
        confirmed = db.session.query(Registration).filter_by(session_id=sess_id, status="confirmed").count()
        assert confirmed in (1, 2)


def _setup_pg_session_with_vol_and_reg(app, *, extra_organizer: bool = False):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        if extra_organizer:
            create_user_with_roles("org2@example.com", "Org2", "Password123!", ["organizer"])
        vol = create_user_with_roles("vol@example.com", "Vol", "Password123!", ["volunteer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])
        vol_id = vol.id

    oc = app.test_client()
    pc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    _, pcsrf = login_as(pc, "p1@example.com")
    ev_id = oc.post("/api/v1/organizer/events", json={"title": "Race Lab Ev"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    starts, ends, cancel_dl = future_window(offset_minutes=20, duration_minutes=60, cancel_before_start_minutes=10)
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "Race Lab Session",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 5,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]
    oc.post(f"/api/v1/organizer/sessions/{sess_id}/volunteers", json={"volunteer_id": vol_id}, headers={"X-CSRF-Token": ocsrf})
    reg = pc.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": pcsrf}).get_json()
    return ev_id, sess_id, vol_id, reg


def test_postgres_user_deactivation_race_with_checkin(app):
    with app.app_context():
        create_user_with_roles("admin@example.com", "Admin", "Password123!", ["admin"])
    _, _, vol_id, reg = _setup_pg_session_with_vol_and_reg(app)
    raw_token = reg["checkin_token"]["token"]

    def _deactivate():
        c = app.test_client()
        _, cs = login_as(c, "admin@example.com")
        return c.post(f"/api/v1/admin/users/{vol_id}/suspend", headers={"X-CSRF-Token": cs}).status_code

    def _checkin():
        c = app.test_client()
        _, cs = login_as(c, "vol@example.com")
        return c.post("/api/v1/volunteer/checkins", json={"token": raw_token}, headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_deact = pool.submit(_deactivate)
        f_chk = pool.submit(_checkin)
        deact_status = f_deact.result()
        chk_status = f_chk.result()

    assert deact_status == 200
    assert chk_status in (201, 401, 403)


def test_postgres_token_refresh_race_with_checkin(app):
    _, _, _, reg = _setup_pg_session_with_vol_and_reg(app)
    reg_id = reg["id"]
    tok1 = reg["checkin_token"]["token"]

    def _refresh():
        c = app.test_client()
        _, cs = login_as(c, "p1@example.com")
        return c.post(f"/api/v1/me/registrations/{reg_id}/token", headers={"X-CSRF-Token": cs}).status_code

    def _checkin():
        c = app.test_client()
        _, cs = login_as(c, "vol@example.com")
        return c.post("/api/v1/volunteer/checkins", json={"token": tok1}, headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_ref = pool.submit(_refresh)
        f_chk = pool.submit(_checkin)
        ref_status = f_ref.result()
        chk_status = f_chk.result()

    # Either tok1 was consumed first (refresh sees active check-in -> 409) OR refresh superseded tok1 (checkin -> 409)
    assert sorted([ref_status, chk_status]) in ([200, 409], [201, 409])


def test_postgres_cancellation_race_with_checkin(app):
    _, _, _, reg = _setup_pg_session_with_vol_and_reg(app)
    reg_id = reg["id"]
    tok1 = reg["checkin_token"]["token"]

    def _cancel():
        c = app.test_client()
        _, cs = login_as(c, "p1@example.com")
        return c.post(f"/api/v1/me/registrations/{reg_id}/cancel", headers={"X-CSRF-Token": cs}).status_code

    def _checkin():
        c = app.test_client()
        _, cs = login_as(c, "vol@example.com")
        return c.post("/api/v1/volunteer/checkins", json={"token": tok1}, headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_can = pool.submit(_cancel)
        f_chk = pool.submit(_checkin)
        can_status = f_can.result()
        chk_status = f_chk.result()

    assert sorted([can_status, chk_status]) in ([200, 409], [201, 409])


def test_postgres_correction_approval_race_with_checkin(app):
    _, _, _, reg = _setup_pg_session_with_vol_and_reg(app)
    reg_id = reg["id"]
    tok1 = reg["checkin_token"]["token"]

    vc = app.test_client()
    _, vcsrf = login_as(vc, "vol@example.com")
    corr = vc.post(
        "/api/v1/volunteer/corrections",
        json={"registration_id": reg_id, "correction_type": "mark_present", "reason": "Offline fallback"},
        headers={"X-CSRF-Token": vcsrf},
    )
    assert corr.status_code == 201
    corr_id = corr.get_json()["id"]

    def _approve():
        c = app.test_client()
        _, cs = login_as(c, "org@example.com")
        return c.post(f"/api/v1/organizer/corrections/{corr_id}/approve", json={}, headers={"X-CSRF-Token": cs}).status_code

    def _checkin():
        c = app.test_client()
        _, cs = login_as(c, "vol@example.com")
        return c.post("/api/v1/volunteer/checkins", json={"token": tok1}, headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_app = pool.submit(_approve)
        f_chk = pool.submit(_checkin)
        app_status = f_app.result()
        chk_status = f_chk.result()

    assert sorted([app_status, chk_status]) in ([200, 409], [201, 409])
    with app.app_context():
        assert db.session.query(Checkin).filter_by(registration_id=reg_id, is_active=True).count() == 1


def test_postgres_two_organizers_reviewing_same_correction(app):
    # Verify concurrent approve + reject on the same pending correction results in exactly one winner
    _, _, _, reg = _setup_pg_session_with_vol_and_reg(app, extra_organizer=True)
    reg_id = reg["id"]

    vc = app.test_client()
    _, vcsrf = login_as(vc, "vol@example.com")
    corr = vc.post(
        "/api/v1/volunteer/corrections",
        json={"registration_id": reg_id, "correction_type": "mark_present", "reason": "Manual check"},
        headers={"X-CSRF-Token": vcsrf},
    )
    assert corr.status_code == 201
    corr_id = corr.get_json()["id"]

    def _review(action: str):
        c = app.test_client()
        _, cs = login_as(c, "org@example.com")
        return c.post(f"/api/v1/organizer/corrections/{corr_id}/{action}", json={}, headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(_review, ["approve", "reject"]))

    assert sorted(statuses) == [200, 409]


def test_postgres_concurrent_duplicate_registrations(app):
    with app.app_context():
        create_user_with_roles("org@example.com", "Org", "Password123!", ["organizer"])
        create_user_with_roles("p1@example.com", "P1", "Password123!", ["participant"])

    oc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    ev_id = oc.post("/api/v1/organizer/events", json={"title": "Dup Reg Ev"}, headers={"X-CSRF-Token": ocsrf}).get_json()["id"]
    oc.patch(f"/api/v1/organizer/events/{ev_id}", json={"status": "published"}, headers={"X-CSRF-Token": ocsrf})
    starts, ends, cancel_dl = future_window()
    sess_id = oc.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "Dup Reg Lab",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 10,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": ocsrf},
    ).get_json()["id"]

    def _attempt():
        c = app.test_client()
        _, cs = login_as(c, "p1@example.com")
        return c.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: _attempt(), range(2)))

    assert sorted(statuses) == [201, 409]
    with app.app_context():
        assert db.session.query(Registration).filter_by(session_id=sess_id, status="confirmed").count() == 1


def test_postgres_deadlock_retry_recovers_cleanly(app):
    class _FakePgDeadlockOrig(Exception):
        pgcode = "40P01"

    attempts = {"count": 0}

    def _flaky_tx():
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise OperationalError("SELECT 1", {}, _FakePgDeadlockOrig("deadlock detected"))
        val = db.session.execute(text("SELECT 42")).scalar_one()
        db.session.commit()
        return val

    with app.app_context():
        res = run_with_deadlock_retry(_flaky_tx)
        assert res == 42
        assert attempts["count"] == 2


def test_postgres_outbox_transactional_atomicity(app):
    _, sess_id, _, _ = _setup_pg_session_with_vol_and_reg(app)
    with app.app_context():
        # Confirmed registration wrote its outbox event atomically
        assert db.session.query(OutboxEvent).filter_by(event_type="registration.confirmed", scope_session_id=sess_id).count() == 1

        # Trigger a rejected operation (capacity reduction below confirmed=1) -> zero outbox event written
        before_count = db.session.query(OutboxEvent).count()

    oc = app.test_client()
    _, ocsrf = login_as(oc, "org@example.com")
    # Attempt second participant registration for full capacity or reduce capacity to invalid 0/below confirmed
    create_resp = oc.patch(
        f"/api/v1/organizer/sessions/{sess_id}/capacity",
        json={"capacity": 1},
        headers={"X-CSRF-Token": ocsrf},
    )
    assert create_resp.status_code == 200
    p2_setup_needed = oc.patch(
        f"/api/v1/organizer/sessions/{sess_id}/capacity",
        json={"capacity": 1},
        headers={"X-CSRF-Token": ocsrf},
    )
    assert p2_setup_needed.status_code == 200
    with app.app_context():
        create_user_with_roles("p2@example.com", "P2", "Password123!", ["participant"])
    p2c = app.test_client()
    _, p2_csrf = login_as(p2c, "p2@example.com")
    with app.app_context():
        before_reject = db.session.query(OutboxEvent).count()
    full_resp = p2c.post(f"/api/v1/sessions/{sess_id}/registrations", headers={"X-CSRF-Token": p2_csrf})
    assert full_resp.status_code == 409
    with app.app_context():
        after_reject = db.session.query(OutboxEvent).count()
        assert after_reject == before_reject


def test_postgres_multi_worker_outbox_listen_notify_restart_and_scope(app):
    ev_id, sess_id, _, reg = _setup_pg_session_with_vol_and_reg(app)
    reg_id = reg["id"]
    tok = reg["checkin_token"]["token"]

    with app.app_context():
        p1 = db.session.scalar(db.select(db.Model.metadata.tables["users"].c.id).where(db.Model.metadata.tables["users"].c.email == "p1@example.com"))
        # Create a second participant P2 and second organizer O2 for strict SSE isolation verification
        p2 = create_user_with_roles("p2@example.com", "P2", "Password123!", ["participant"])
        o2 = create_user_with_roles("org2@example.com", "Org2", "Password123!", ["organizer"])
        p2_id, o2_id = p2.id, o2.id

        # Simulate Worker B having a dedicated PostgreSQL LISTEN connection BEFORE Worker A commits check-in
        listen_conn = db.engine.raw_connection()
        listen_conn.set_isolation_level(0)
        lcur = listen_conn.cursor()
        lcur.execute("LISTEN eventsync_outbox;")

        # Clear unpublished backlog on Worker A before test action
        dispatch_unpublished_outbox()

    # Worker A performs check-in (commits OutboxEvent + pg_notify)
    vc = app.test_client()
    _, vcsrf = login_as(vc, "vol@example.com")
    res = vc.post("/api/v1/volunteer/checkins", json={"token": tok}, headers={"X-CSRF-Token": vcsrf})
    assert res.status_code == 201

    with app.app_context():
        # Verify Worker B received PostgreSQL NOTIFY payload after Worker A's commit
        ready, _, _ = std_select.select([listen_conn], [], [], 5.0)
        assert ready, "Expected pg_notify wakeup on Worker B LISTEN connection"
        listen_conn.poll()
        assert len(listen_conn.notifies) >= 1
        notified_ids = [json.loads(n.payload)["outbox_id"] for n in listen_conn.notifies]
        listen_conn.close()

        # Simulate Worker B recovering events via relay_catchup_to_broker even though Worker A already set published_at
        worker_b_broker = OutboxBroker()
        sub_p1 = SSESubscriber(scope_type="participant", user_id=p1)
        sub_p2 = SSESubscriber(scope_type="participant", user_id=p2_id)
        sub_o2 = SSESubscriber(scope_type="organizer", user_id=o2_id, event_id=ev_id)
        worker_b_broker.register(sub_p1)
        worker_b_broker.register(sub_p2)

        relay_catchup_to_broker(worker_b_broker, lookback_seconds=120)
        # Re-run catchup to simulate duplicate delivery -> client deduplication keeps queue clean
        relay_catchup_to_broker(worker_b_broker, lookback_seconds=120)

        p1_events = []
        while not sub_p1.queue.empty():
            p1_events.append(sub_p1.queue.get_nowait())
        assert any(e["event"] == "checkin.recorded" and int(e["id"]) in notified_ids for e in p1_events)
        # Deduplicated: checkin.recorded delivered only once despite second catchup pass
        assert sum(1 for e in p1_events if e["event"] == "checkin.recorded") == 1
        # Scope isolation: P2 sees ZERO of P1's events; O2 cannot pass stream auth
        assert sub_p2.queue.empty()
        assert sub_o2.queue.empty()

        # Simulate relay restart with an unpublished event still sitting in outbox_events
        missed_evt = OutboxEvent(
            event_type="session.updated",
            aggregate_type="session",
            aggregate_id=sess_id,
            scope_event_id=ev_id,
            scope_session_id=sess_id,
            payload={"session_id": sess_id, "status": "ongoing"},
            published_at=None,
        )
        db.session.add(missed_evt)
        db.session.commit()

        restarted_broker = OutboxBroker()
        sub_org = SSESubscriber(scope_type="organizer", user_id=1, event_id=ev_id)
        restarted_broker.register(sub_org)
        dispatch_unpublished_outbox(target_broker=restarted_broker)
        restarted_msgs = []
        while not sub_org.queue.empty():
            restarted_msgs.append(sub_org.queue.get_nowait())
        assert any(m["event"] == "session.updated" and m["id"] == str(missed_evt.id) for m in restarted_msgs)

        # Authoritative DB snapshot on reconnect reflects active_checkins=1
        snap = build_authoritative_snapshot(scope_type="organizer", user_id=1, event_id=ev_id)
        assert snap["sessions"][0]["active_checkins"] == 1

    # P2 and O2 HTTP SSE authorization checks
    p2c = app.test_client()
    o2c = app.test_client()
    login_as(p2c, "p2@example.com")
    login_as(o2c, "org2@example.com")
    assert o2c.get(f"/api/v1/sse/organizer/events/{ev_id}?once=1").status_code == 403
    p2_sse = p2c.get("/api/v1/sse/participant?once=1")
    assert p2_sse.status_code == 200
    sse_body = p2_sse.get_data(as_text=True)
    assert reg["registration_code"] not in sse_body
    assert '"registrations": []' in sse_body
