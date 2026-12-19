from __future__ import annotations

import json
import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import event, select

from eventsync.config import BaseConfig, assert_safe_database_url, validate_production_config
from eventsync.extensions import db
from eventsync.models import AuditLog, Checkin, Event, OutboxEvent, Registration, User
from eventsync.models.types import utcnow
from eventsync.services import outbox_service
from tests.conftest import create_user_with_roles, future_window, get_csrf, login_as
from tests.synthetic_fixtures import (
    SYNTHETIC_DEFAULT_PASSWORD,
    SYNTHETIC_DOMAIN,
    cleanup_synthetic_dataset,
)


def _assert_no_secret_leak(payload: object, secrets_to_forbid: list[str]) -> None:
    serialized = json.dumps(payload, default=str)
    for forbidden_key in ("password_hash", "token_hash", "invitation_token", "raw_token"):
        assert forbidden_key not in serialized, f"Unexpected secret field '{forbidden_key}' in payload"
    for secret in secrets_to_forbid:
        assert secret not in serialized, "Sensitive token value leaked in serialized payload"


def test_synthetic_dataset_fixtures_and_isolation_cleanup(app, synthetic_dataset):
    assert not app.extensions.get("email_outbox")

    with app.app_context():
        assert db.session.query(User).count() == 6
        assert db.session.query(Event).count() == 3
        assert db.session.query(Registration).count() == 4
        assert db.session.query(Checkin).count() == 2
        assert db.session.query(AuditLog).count() >= 2
        assert db.session.query(OutboxEvent).count() == 3

        pending_outbox = db.session.get(OutboxEvent, synthetic_dataset.outbox_pending_id)
        published_outbox = db.session.get(OutboxEvent, synthetic_dataset.outbox_published_id)
        retry_outbox = db.session.get(OutboxEvent, synthetic_dataset.outbox_retry_pending_id)
        assert pending_outbox is not None and pending_outbox.published_at is None
        assert published_outbox is not None and published_outbox.published_at is not None
        assert retry_outbox is not None and retry_outbox.payload.get("retry_simulation") is True

        cleanup_synthetic_dataset()
        assert db.session.query(User).count() == 0
        assert db.session.query(Event).count() == 0
        assert db.session.query(Registration).count() == 0
        assert db.session.query(OutboxEvent).count() == 0


def test_auth_logout_invalid_credentials_session_and_cors_security(app, synthetic_dataset):
    roles_and_emails = [
        ("admin", f"syn.admin@{SYNTHETIC_DOMAIN}"),
        ("organizer", f"syn.org.alpha@{SYNTHETIC_DOMAIN}"),
        ("participant", f"syn.part.one@{SYNTHETIC_DOMAIN}"),
    ]
    for expected_role, email in roles_and_emails:
        c = app.test_client()
        data, csrf = login_as(c, email, password=SYNTHETIC_DEFAULT_PASSWORD)
        assert data["active_role"] == expected_role
        me_ok = c.get("/api/v1/auth/me")
        assert me_ok.status_code == 200
        assert me_ok.get_json()["email"] == email

        out = c.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
        assert out.status_code == 200
        assert out.get_json()["status"] == "logged_out"
        assert c.get("/api/v1/auth/me").status_code == 401

    # Invalid password rejected cleanly with rejected AUTH_LOGIN audit
    bad_client = app.test_client()
    bad_csrf = get_csrf(bad_client)
    bad = bad_client.post(
        "/api/v1/auth/login",
        json={"email": f"syn.part.one@{SYNTHETIC_DOMAIN}", "password": "WrongPassword!123"},
        headers={"X-CSRF-Token": bad_csrf},
    )
    assert bad.status_code == 401
    assert bad.get_json()["error"]["code"] == "INVALID_CREDENTIALS"
    with app.app_context():
        rej_login = db.session.scalar(
            select(AuditLog).where(
                AuditLog.action == "AUTH_LOGIN",
                AuditLog.result == "rejected",
                AuditLog.reason_code == "INVALID_CREDENTIALS",
            )
        )
        assert rej_login is not None

    # CORS allowlist reflects configured origin with credentials and rejects untrusted origins
    allowed_origin = app.config["CORS_ALLOWED_ORIGINS"][0]
    ok_cors = bad_client.get("/api/v1/events", headers={"Origin": allowed_origin})
    assert ok_cors.status_code == 200
    assert ok_cors.headers.get("Access-Control-Allow-Origin") == allowed_origin
    assert ok_cors.headers.get("Access-Control-Allow-Credentials") == "true"

    evil_cors = bad_client.get("/api/v1/events", headers={"Origin": "https://untrusted.example"})
    assert evil_cors.status_code == 200
    assert evil_cors.headers.get("Access-Control-Allow-Origin") is None

    # Production config validator rejects insecure defaults & requires explicit cookie/secret hardening
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        validate_production_config(
            {
                "FLASK_ENV": "production",
                "SECRET_KEY": "dev-insecure-change-in-production",
                "SESSION_COOKIE_HTTPONLY": True,
                "SESSION_COOKIE_SECURE": True,
                "SESSION_COOKIE_SAMESITE": "None",
                "CORS_ALLOWED_ORIGINS": ["https://eventsync.example"],
                "FRONTEND_BASE_URL": "https://eventsync.example",
            }
        )


def test_organizer_api_gaps_isolation_stats_and_pagination(app, synthetic_dataset):
    c_alpha = app.test_client()
    c_beta = app.test_client()
    c_part1 = app.test_client()
    c_part2 = app.test_client()
    c_vol = app.test_client()
    c_anon = app.test_client()

    _, a_csrf = login_as(c_alpha, f"syn.org.alpha@{SYNTHETIC_DOMAIN}", password=SYNTHETIC_DEFAULT_PASSWORD)
    _, b_csrf = login_as(c_beta, f"syn.org.beta@{SYNTHETIC_DOMAIN}", password=SYNTHETIC_DEFAULT_PASSWORD)
    _, p1_csrf = login_as(c_part1, f"syn.part.one@{SYNTHETIC_DOMAIN}", password=SYNTHETIC_DEFAULT_PASSWORD)
    _, p2_csrf = login_as(c_part2, f"syn.part.two@{SYNTHETIC_DOMAIN}", password=SYNTHETIC_DEFAULT_PASSWORD)
    login_as(c_vol, f"syn.vol.one@{SYNTHETIC_DOMAIN}", password=SYNTHETIC_DEFAULT_PASSWORD)

    # GAP-08 & D: Public discovery returns only published events (hides draft/cancelled) + pagination metadata
    pub_res = c_anon.get("/api/v1/events?page=1&page_size=10")
    assert pub_res.status_code == 200
    pub_json = pub_res.get_json()
    assert "events" in pub_json and "pagination" in pub_json
    pub_ids = {ev["id"] for ev in pub_json["events"]}
    assert synthetic_dataset.event_published_id in pub_ids
    assert synthetic_dataset.event_draft_id not in pub_ids
    assert synthetic_dataset.event_cancelled_id not in pub_ids

    # Participant cross-user isolation on registration details & cancellation
    p2_other = c_part2.get(f"/api/v1/me/registrations/{synthetic_dataset.reg_checked_in_id}")
    assert p2_other.status_code in (403, 404)
    p2_cancel = c_part2.post(
        f"/api/v1/me/registrations/{synthetic_dataset.reg_checked_in_id}/cancel",
        headers={"X-CSRF-Token": p2_csrf},
    )
    assert p2_cancel.status_code in (403, 404)
    p1_att = c_part1.get("/api/v1/me/attendance")
    assert p1_att.status_code == 200 and len(p1_att.get_json()["attendance"]) >= 1

    # GAP-07: Organizer event stats endpoint includes volunteer count + venue + schedule + remaining capacity
    stats = c_alpha.get(f"/api/v1/organizer/events/{synthetic_dataset.event_published_id}/stats")
    assert stats.status_code == 200
    stats_json = stats.get_json()
    assert stats_json["active_volunteer_assignments_count"] == 1
    assert any(s["venue"] == "Synthetic Hall A" and s["remaining_capacity"] >= 0 for s in stats_json["sessions"])

    # GAP-01: Organizer audit logs enforce ownership across events
    a_logs = c_alpha.get(
        f"/api/v1/organizer/audit-logs?event_id={synthetic_dataset.event_published_id}&page=1&page_size=5"
    )
    assert a_logs.status_code == 200
    assert "audit_logs" in a_logs.get_json() and "pagination" in a_logs.get_json()
    assert (
        c_beta.get(
            f"/api/v1/organizer/audit-logs?event_id={synthetic_dataset.event_published_id}"
        ).status_code
        == 403
    )

    # GAP-02 & GAP-03: Organizer volunteers list excludes non-volunteers; session assignments enforces ownership
    vols = c_alpha.get("/api/v1/organizer/volunteers")
    assert vols.status_code == 200
    vol_emails = {v["email"] for v in vols.get_json()["volunteers"]}
    assert f"syn.vol.one@{SYNTHETIC_DOMAIN}" in vol_emails
    assert f"syn.part.one@{SYNTHETIC_DOMAIN}" not in vol_emails

    sess_vols = c_alpha.get(f"/api/v1/organizer/sessions/{synthetic_dataset.session_open_id}/volunteers")
    assert sess_vols.status_code == 200 and len(sess_vols.get_json()["assignments"]) == 1
    assert (
        c_beta.get(f"/api/v1/organizer/sessions/{synthetic_dataset.session_open_id}/volunteers").status_code
        == 403
    )

    # GAP-04: Organizer registration detail exposes metadata without raw tokens or hashes
    reg_det = c_alpha.get(f"/api/v1/organizer/registrations/{synthetic_dataset.reg_checked_in_id}")
    assert reg_det.status_code == 200
    reg_json = reg_det.get_json()
    assert reg_json["latest_token_metadata"]["status"] in ("used", "active", "expired", "revoked")
    _assert_no_secret_leak(reg_json, [synthetic_dataset.active_checkin_raw_token])

    # GAP-05 & GAP-06: Invitation preview states (410 expired, 409 revoked, 400 malformed) + organizer expired status + volunteer sessions
    assert (
        c_anon.get(
            f"/api/v1/volunteer/invitations/preview?token={synthetic_dataset.invite_expired_raw_token}"
        ).status_code
        == 410
    )
    assert (
        c_anon.get(
            f"/api/v1/volunteer/invitations/preview?token={synthetic_dataset.invite_revoked_raw_token}"
        ).status_code
        == 409
    )
    assert c_anon.get("/api/v1/volunteer/invitations/preview?token=short").status_code == 400

    org_invs = c_alpha.get("/api/v1/organizer/volunteer-invitations?status=expired")
    assert org_invs.status_code == 200
    assert any(i["id"] == synthetic_dataset.invite_expired_id for i in org_invs.get_json()["invitations"])
    _assert_no_secret_leak(
        org_invs.get_json(),
        [synthetic_dataset.invite_expired_raw_token, synthetic_dataset.invite_revoked_raw_token],
    )

    vol_sessions = c_vol.get("/api/v1/volunteer/sessions")
    assert vol_sessions.status_code == 200
    assert any(s["session_id"] == synthetic_dataset.session_open_id for s in vol_sessions.get_json()["sessions"])

    # Draft -> published -> cancelled lifecycle (blocked when active session exists; succeeds once session cancelled)
    ev_new = c_alpha.post(
        "/api/v1/organizer/events",
        json={"title": "[SYNTHETIC] Lifecycle Event", "description": "Lifecycle test"},
        headers={"X-CSRF-Token": a_csrf},
    )
    assert ev_new.status_code == 201
    ev_id = ev_new.get_json()["id"]
    assert (
        c_alpha.patch(
            f"/api/v1/organizer/events/{ev_id}",
            json={"status": "published"},
            headers={"X-CSRF-Token": a_csrf},
        ).status_code
        == 200
    )
    starts, ends, cancel_dl = future_window(offset_minutes=240, duration_minutes=60, cancel_before_start_minutes=30)
    s_new = c_alpha.post(
        f"/api/v1/organizer/events/{ev_id}/sessions",
        json={
            "title": "[SYNTHETIC] Child Session",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 5,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": a_csrf},
    ).get_json()["id"]
    blocked_cancel = c_alpha.patch(
        f"/api/v1/organizer/events/{ev_id}",
        json={"status": "cancelled"},
        headers={"X-CSRF-Token": a_csrf},
    )
    assert blocked_cancel.status_code == 409
    assert (
        c_alpha.patch(
            f"/api/v1/organizer/sessions/{s_new}",
            json={"status": "cancelled"},
            headers={"X-CSRF-Token": a_csrf},
        ).status_code
        == 200
    )
    assert (
        c_alpha.patch(
            f"/api/v1/organizer/events/{ev_id}",
            json={"status": "cancelled"},
            headers={"X-CSRF-Token": a_csrf},
        ).status_code
        == 200
    )


def test_checkin_correction_and_rejected_audit_gaps(app, synthetic_dataset):
    c_vol = app.test_client()
    c_org_beta = app.test_client()
    c_admin = app.test_client()
    _, v_csrf = login_as(c_vol, f"syn.vol.one@{SYNTHETIC_DOMAIN}", password=SYNTHETIC_DEFAULT_PASSWORD)

    csrf_b = get_csrf(c_org_beta)
    res_b = c_org_beta.post(
        "/api/v1/auth/login",
        json={
            "email": f"syn.org.beta@{SYNTHETIC_DOMAIN}",
            "password": SYNTHETIC_DEFAULT_PASSWORD,
            "requested_role": "organizer",
        },
        headers={"X-CSRF-Token": csrf_b},
    )
    assert res_b.status_code == 200
    b_csrf = res_b.get_json()["csrf_token"]
    login_as(c_admin, f"syn.admin@{SYNTHETIC_DOMAIN}", password=SYNTHETIC_DEFAULT_PASSWORD)

    # Invalid malformed token rejected with 400 INVALID_TOKEN and rejected audit row
    bad_scan = c_vol.post(
        "/api/v1/volunteer/checkins",
        json={"token": "syn_invalid_nonexistent_token_123456"},
        headers={"X-CSRF-Token": v_csrf},
    )
    assert bad_scan.status_code == 400
    assert bad_scan.get_json()["error"]["code"] == "INVALID_TOKEN"

    # Volunteer NOT assigned to session_past_deadline cannot file correction for it
    unassigned_corr = c_vol.post(
        "/api/v1/volunteer/corrections",
        json={
            "registration_id": synthetic_dataset.reg_pending_corr_id,
            "correction_type": "mark_present",
            "reason": "Unassigned attempt",
        },
        headers={"X-CSRF-Token": v_csrf},
    )
    assert unassigned_corr.status_code == 403

    # Cross-organizer (Org Beta) cannot approve Org Alpha's correction request
    cross_org = c_org_beta.post(
        f"/api/v1/organizer/corrections/{synthetic_dataset.correction_pending_id}/approve",
        json={},
        headers={"X-CSRF-Token": b_csrf},
    )
    assert cross_org.status_code == 403

    # Admin platform audit logs contain rejected audit records without leaking password/token secrets
    adm_audits = c_admin.get("/api/v1/admin/audit-logs?result=rejected")
    assert adm_audits.status_code == 200
    audits_json = adm_audits.get_json()
    assert any(a["action"] == "CHECKIN_EXECUTE" and a["reason_code"] == "INVALID_TOKEN" for a in audits_json["audit_logs"])
    _assert_no_secret_leak(audits_json, [SYNTHETIC_DEFAULT_PASSWORD, synthetic_dataset.active_checkin_raw_token])


def test_outbox_snapshot_zero_post_commit_queries_and_sse_disconnect(app, synthetic_dataset):
    # Register subscriber before dispatch and trace SQL statements around commit
    broker = outbox_service.broker
    sub = outbox_service.SSESubscriber(
        scope_type="organizer",
        user_id=synthetic_dataset.organizer_alpha_id,
        event_id=synthetic_dataset.event_published_id,
    )
    broker.register(sub)
    sql_log: list[str] = []

    def _capture_sql(conn, cursor, statement, parameters, context, executemany):
        sql_log.append(statement)

    try:
        with app.app_context():
            event.listen(db.engine, "before_cursor_execute", _capture_sql)
            try:
                snapshots = outbox_service.dispatch_unpublished_outbox(limit=50)
            finally:
                event.remove(db.engine, "before_cursor_execute", _capture_sql)

            # Empty second call executes clean rollback and returns []
            assert outbox_service.dispatch_unpublished_outbox(limit=50) == []

        assert len(snapshots) == 2  # outbox_pending + outbox_retry_pending
        assert all(isinstance(s, outbox_service.OutboxEventSnapshot) for s in snapshots)
        assert not any(
            stmt.lstrip().upper().startswith("SELECT")
            for stmt in sql_log[sql_log.index(next(s for s in sql_log if s.lstrip().upper().startswith("UPDATE"))) :]
        ), f"Unexpected post-update SELECT triggered by expired ORM attributes: {sql_log}"
        assert sub.queue.qsize() == 2

        # SSE disconnect (resp.close()) unregisters subscriber cleanly via generator finally block
        c_org = app.test_client()
        login_as(c_org, f"syn.org.alpha@{SYNTHETIC_DOMAIN}", password=SYNTHETIC_DEFAULT_PASSWORD)
        before_count = broker.subscriber_count()
        sse_resp = c_org.get(
            f"/api/v1/sse/organizer/events/{synthetic_dataset.event_published_id}",
            buffered=False,
        )
        assert sse_resp.status_code == 200
        first_chunk = next(sse_resp.response)
        assert b"connection_status" in first_chunk
        assert broker.subscriber_count() >= before_count + 1
        sse_resp.close()
        assert broker.subscriber_count() == before_count
    finally:
        broker.unregister(sub)


def test_listener_generation_non_overlap_and_narrow_notify_errors(app, monkeypatch):
    # Test generation-isolated listener handoff and narrowed NOTIFY error handling without real Postgres socket
    orig_testing = app.config.get("TESTING")
    orig_uri = app.config.get("SQLALCHEMY_DATABASE_URI")
    app.config["TESTING"] = False
    app.config["SQLALCHEMY_DATABASE_URI"] = "postgresql+psycopg2://testuser:pass@localhost:5432/eventsync_test"

    opened_conns: list[object] = []
    active_count = 0
    max_concurrent = 0
    conn_lock = threading.Lock()
    second_select_entered = threading.Event()
    release_second_select = threading.Event()
    catchup_calls = 0

    class _FakeNotify:
        def __init__(self, payload: str) -> None:
            self.payload = payload

    class _FakeCursor:
        def execute(self, sql: str) -> None:
            return None

        def close(self) -> None:
            return None

    class _FakeConn:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.select_calls = 0
            self.notifies: list[_FakeNotify] = []
            self.closed = False
            if idx == 1:
                self.notifies.append(_FakeNotify("{invalid-json"))
                self.notifies.append(_FakeNotify('{"outbox_id": "not-an-int"}'))

        def set_isolation_level(self, lvl: int) -> None:
            return None

        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

        def poll(self) -> None:
            return None

        def close(self) -> None:
            nonlocal active_count
            if not self.closed:
                self.closed = True
                with conn_lock:
                    active_count -= 1

    def _fake_open_conn(_app):
        nonlocal active_count, max_concurrent
        with conn_lock:
            idx = len(opened_conns) + 1
            conn = _FakeConn(idx)
            opened_conns.append(conn)
            active_count += 1
            if active_count > max_concurrent:
                max_concurrent = active_count
            return conn

    def _fake_select(rlist, wlist, xlist, timeout=None):
        conn = rlist[0]
        conn.select_calls += 1
        if conn.idx == 1:
            if conn.select_calls == 1:
                # Wake immediately once to exercise notify parsing before any stop signal
                return ([conn], [], [])
            second_select_entered.set()
            release_second_select.wait(timeout=2.0)
            return ([conn], [], [])
        time.sleep(0.05)
        return ([], [], [])

    def _fake_catchup(*_a, **_kw):
        nonlocal catchup_calls
        catchup_calls += 1
        return []

    monkeypatch.setattr(outbox_service, "_open_dedicated_pg_listen_connection", _fake_open_conn)
    monkeypatch.setattr(outbox_service.std_select, "select", _fake_select)
    monkeypatch.setattr(outbox_service, "relay_catchup_to_broker", _fake_catchup)

    try:
        outbox_service.stop_pg_outbox_listener()
        outbox_service.start_pg_outbox_listener(app)
        assert second_select_entered.wait(timeout=2.0)
        # First notify batch drained malformed payloads safely & triggered catch-up
        assert opened_conns[0].notifies == []
        assert catchup_calls >= 2

        # Stop + immediate start while generation 1 is still inside select() -> must defer, NEVER overlap
        outbox_service.stop_pg_outbox_listener()
        outbox_service.start_pg_outbox_listener(app)
        assert len(opened_conns) == 1, "Generation 2 started prematurely while generation 1 was still exiting"

        release_second_select.set()
        deadline = time.time() + 3.0
        while len(opened_conns) < 2 and time.time() < deadline:
            time.sleep(0.05)

        assert len(opened_conns) == 2
        assert opened_conns[0].closed is True
        assert max_concurrent == 1
    finally:
        release_second_select.set()
        outbox_service.stop_pg_outbox_listener()
        deadline = time.time() + 3.0
        while any(not c.closed for c in opened_conns) and time.time() < deadline:
            time.sleep(0.05)
        app.config["TESTING"] = orig_testing
        app.config["SQLALCHEMY_DATABASE_URI"] = orig_uri


def test_database_guards_reject_prod_dev_and_defaultdb(monkeypatch):
    # Test DB prohibited outside test mode
    with pytest.raises(RuntimeError, match="eventsync_test"):
        assert_safe_database_url(
            "postgresql+psycopg2://user:pw@localhost:5432/eventsync_test",
            allow_test_db=False,
        )

    # Prod/dev/defaultdb prohibited in test mode
    for bad_db in ("eventsync_prod", "eventsync", "defaultdb"):
        with pytest.raises(RuntimeError):
            assert_safe_database_url(
                f"postgresql+psycopg2://user:pw@localhost:5432/{bad_db}",
                allow_test_db=True,
            )

    # Empty DB name & defaultdb always blocked; postgres:// normalized cleanly
    with pytest.raises(RuntimeError, match="empty"):
        assert_safe_database_url("postgresql://user:pw@localhost:5432/", allow_test_db=False)
    with pytest.raises(RuntimeError, match="defaultdb"):
        assert_safe_database_url("postgresql://user:pw@localhost:5432/defaultdb", allow_test_db=False)

    monkeypatch.setenv("FLASK_ENV", "production")
    monkeypatch.delenv("EXPECTED_DATABASE_NAME", raising=False)
    with pytest.raises(RuntimeError, match="EXPECTED_DATABASE_NAME"):
        assert_safe_database_url(
            "postgresql://user:pw@localhost:5432/eventsync_prod",
            require_expected_in_production=True,
        )

    normalized = assert_safe_database_url(
        "postgres://eventsync_prod_app:pw@localhost:5432/eventsync_prod?sslmode=require",
        expected_database_name="eventsync_prod",
        require_expected_in_production=True,
    )
    assert normalized.startswith("postgresql+psycopg2://")


def test_seamless_invitation_signup_activation_grants_role_and_session(app, synthetic_dataset, monkeypatch):
    from eventsync.models import AccountActivationToken, RoleInvitation, UserRole

    monkeypatch.setitem(app.config, "ACTIVATION_RESEND_COOLDOWN_SECONDS", 0)

    admin_client = app.test_client()
    _, admin_csrf = login_as(admin_client, f"syn.admin@{SYNTHETIC_DOMAIN}", password=SYNTHETIC_DEFAULT_PASSWORD)

    invited_email = f"syn.seamless.org@{SYNTHETIC_DOMAIN}"
    inv_res = admin_client.post(
        "/api/v1/admin/invitations",
        json={"email": invited_email, "target_role": "organizer"},
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert inv_res.status_code == 201, inv_res.get_json()
    _assert_no_secret_leak(inv_res.get_json(), [])

    inv_mail = [m for m in app.extensions["email_outbox"] if m["kind"] == "role_invitation" and m["recipient"] == invited_email][-1]
    raw_inv_token = inv_mail["token"]

    invitee_client = app.test_client()
    init_csrf = get_csrf(invitee_client)

    preview_res = invitee_client.post(
        "/api/v1/invitations/preview",
        json={"token": raw_inv_token},
        headers={"X-CSRF-Token": init_csrf},
    )
    assert preview_res.status_code == 200, preview_res.get_json()
    assert preview_res.get_json()["email"] == invited_email
    assert preview_res.get_json()["target_role"] == "organizer"
    _assert_no_secret_leak(preview_res.get_json(), [raw_inv_token])

    wrong_signup = invitee_client.post(
        "/api/v1/auth/signup",
        json={
            "email": f"syn.wrong.email@{SYNTHETIC_DOMAIN}",
            "password": SYNTHETIC_DEFAULT_PASSWORD,
            "full_name": "Wrong Email User",
            "invitation_token": raw_inv_token,
        },
        headers={"X-CSRF-Token": init_csrf},
    )
    assert wrong_signup.status_code == 403

    signup_res = invitee_client.post(
        "/api/v1/auth/signup",
        json={
            "email": invited_email,
            "password": SYNTHETIC_DEFAULT_PASSWORD,
            "full_name": "Seamless Organiser",
            "invitation_token": raw_inv_token,
        },
        headers={"X-CSRF-Token": init_csrf},
    )
    assert signup_res.status_code == 201, signup_res.get_json()

    resend_res = invitee_client.post(
        "/api/v1/auth/resend-activation",
        json={"email": invited_email},
        headers={"X-CSRF-Token": init_csrf},
    )
    assert resend_res.status_code == 200, resend_res.get_json()

    act_mails = [m for m in app.extensions["email_outbox"] if m["kind"] == "account_activation" and m["recipient"] == invited_email]
    assert len(act_mails) >= 2
    latest_act_token = act_mails[-1]["token"]

    act_res = invitee_client.post(
        "/api/v1/auth/activate",
        json={"token": latest_act_token},
        headers={"X-CSRF-Token": init_csrf},
    )
    assert act_res.status_code == 200, act_res.get_json()
    act_body = act_res.get_json()
    assert act_body["activated"] is True
    assert set(act_body["user"]["active_roles"]) == {"participant", "organizer"}
    assert act_body["invitation"]["status"] == "accepted"
    assert act_body["invitation"]["target_role"] == "organizer"
    new_csrf = act_body["csrf_token"]
    _assert_no_secret_leak(act_body, [raw_inv_token, latest_act_token])

    # Authenticated immediately after activation — no extra login needed
    me_res = invitee_client.get("/api/v1/auth/me")
    assert me_res.status_code == 200
    assert set(me_res.get_json()["active_roles"]) == {"participant", "organizer"}

    ev_res = invitee_client.get("/api/v1/organizer/events")
    assert ev_res.status_code == 200
    part_res = invitee_client.get("/api/v1/events")
    assert part_res.status_code == 200

    # Can also explicitly log in as organizer or participant
    for req_role in ("organizer", "participant"):
        c_check = app.test_client()
        login_res, _ = login_as(c_check, invited_email, password=SYNTHETIC_DEFAULT_PASSWORD)
        assert req_role in login_res["active_roles"]
        role_csrf = get_csrf(c_check)
        r_login = c_check.post(
            "/api/v1/auth/login",
            json={"email": invited_email, "password": SYNTHETIC_DEFAULT_PASSWORD, "requested_role": req_role},
            headers={"X-CSRF-Token": role_csrf},
        )
        assert r_login.status_code == 200

    # Replay protection on activation token & consumed invitation
    replay_act = invitee_client.post(
        "/api/v1/auth/activate",
        json={"token": latest_act_token},
        headers={"X-CSRF-Token": new_csrf},
    )
    assert replay_act.status_code == 409

    replay_inv = invitee_client.post(
        "/api/v1/invitations/accept",
        json={"token": raw_inv_token},
        headers={"X-CSRF-Token": new_csrf},
    )
    assert replay_inv.status_code == 409

    # Bound invitation revoked before activation: account activates as Participant only, invitation surfaces clean error
    revoked_email = f"syn.revoked.bound@{SYNTHETIC_DOMAIN}"
    inv2 = admin_client.post(
        "/api/v1/admin/invitations",
        json={"email": revoked_email, "target_role": "organizer"},
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert inv2.status_code == 201
    inv2_id = inv2.get_json()["id"]
    raw_inv2 = [m for m in app.extensions["email_outbox"] if m["kind"] == "role_invitation" and m["recipient"] == revoked_email][-1]["token"]

    c2 = app.test_client()
    c2_csrf = get_csrf(c2)
    s2 = c2.post(
        "/api/v1/auth/signup",
        json={"email": revoked_email, "password": SYNTHETIC_DEFAULT_PASSWORD, "full_name": "Revoked Invitee", "invitation_token": raw_inv2},
        headers={"X-CSRF-Token": c2_csrf},
    )
    assert s2.status_code == 201

    rev_res = admin_client.post(f"/api/v1/admin/invitations/{inv2_id}/revoke", headers={"X-CSRF-Token": admin_csrf})
    assert rev_res.status_code == 200

    act2_tok = [m for m in app.extensions["email_outbox"] if m["kind"] == "account_activation" and m["recipient"] == revoked_email][-1]["token"]
    act2_res = c2.post("/api/v1/auth/activate", json={"token": act2_tok}, headers={"X-CSRF-Token": c2_csrf})
    assert act2_res.status_code == 200
    act2_body = act2_res.get_json()
    assert act2_body["activated"] is True
    assert act2_body["user"]["active_roles"] == ["participant"]
    assert act2_body["invitation"]["status"] == "error"

    with app.app_context():
        u = db.session.scalar(select(User).where(User.email == invited_email))
        assert u is not None and u.is_active and u.email_verified_at is not None
        inv_row = db.session.scalar(select(RoleInvitation).where(RoleInvitation.email == invited_email))
        assert inv_row is not None and inv_row.status == "accepted"
        org_role_count = db.session.query(UserRole).where(
            UserRole.user_id == u.id,
            UserRole.role == "organizer",
            UserRole.is_active.is_(True),
        ).count()
        assert org_role_count == 1
        assert db.session.query(AccountActivationToken).where(
            AccountActivationToken.user_id == u.id,
            AccountActivationToken.used_at.isnot(None),
        ).count() >= 1


def test_postgres_concurrent_activation_with_bound_invitation(app, synthetic_dataset):
    if db.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL concurrency test requires PostgreSQL")

    from eventsync.models import UserRole
    from eventsync.services.auth_service import activate_account

    admin_client = app.test_client()
    _, admin_csrf = login_as(admin_client, f"syn.admin@{SYNTHETIC_DOMAIN}", password=SYNTHETIC_DEFAULT_PASSWORD)
    invited_email = f"syn.conc.act@{SYNTHETIC_DOMAIN}"
    inv_res = admin_client.post(
        "/api/v1/admin/invitations",
        json={"email": invited_email, "target_role": "organizer"},
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert inv_res.status_code == 201
    raw_inv = [m for m in app.extensions["email_outbox"] if m["kind"] == "role_invitation" and m["recipient"] == invited_email][-1]["token"]

    c = app.test_client()
    csrf = get_csrf(c)
    s_res = c.post(
        "/api/v1/auth/signup",
        json={"email": invited_email, "password": SYNTHETIC_DEFAULT_PASSWORD, "full_name": "Concurrent Onboarding", "invitation_token": raw_inv},
        headers={"X-CSRF-Token": csrf},
    )
    assert s_res.status_code == 201
    act_tok = [m for m in app.extensions["email_outbox"] if m["kind"] == "account_activation" and m["recipient"] == invited_email][-1]["token"]

    barrier = threading.Barrier(2)
    statuses: list[int] = []
    lock = threading.Lock()

    def worker():
        with app.test_request_context("/api/v1/auth/activate", method="POST"):
            barrier.wait(timeout=5)
            try:
                activate_account(raw_token=act_tok)
                code = 200
            except Exception as exc:  # noqa: BLE001
                code = getattr(exc, "status_code", 500)
            with lock:
                statuses.append(code)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert sorted(statuses) == [200, 409]
    with app.app_context():
        u = db.session.scalar(select(User).where(User.email == invited_email))
        assert u is not None
        org_roles = db.session.query(UserRole).where(UserRole.user_id == u.id, UserRole.role == "organizer").all()
        assert len(org_roles) == 1


def test_password_reset_lifecycle_and_session_invalidation(app, synthetic_dataset, monkeypatch):
    from eventsync.models import PasswordResetToken

    monkeypatch.setitem(app.config, "PASSWORD_RESET_COOLDOWN_SECONDS", 60)

    target_email = f"syn.part.one@{SYNTHETIC_DOMAIN}"
    session_a = app.test_client()
    session_b = app.test_client()
    login_as(session_a, target_email, password=SYNTHETIC_DEFAULT_PASSWORD)
    login_as(session_b, target_email, password=SYNTHETIC_DEFAULT_PASSWORD)
    assert session_a.get("/api/v1/auth/me").status_code == 200
    assert session_b.get("/api/v1/auth/me").status_code == 200

    anon = app.test_client()
    anon_csrf = get_csrf(anon)

    # Anti-enumeration: unknown email still returns 200 with generic message
    unknown_res = anon.post(
        "/api/v1/auth/forgot-password",
        json={"email": f"does.not.exist@{SYNTHETIC_DOMAIN}"},
        headers={"X-CSRF-Token": anon_csrf},
    )
    assert unknown_res.status_code == 200

    req1 = anon.post(
        "/api/v1/auth/forgot-password",
        json={"email": target_email},
        headers={"X-CSRF-Token": anon_csrf},
    )
    assert req1.status_code == 200
    assert req1.get_json()["message"] == unknown_res.get_json()["message"]

    # Cooldown skips creating a second token within window
    before_count = len([m for m in app.extensions["email_outbox"] if m["kind"] == "password_reset"])
    req_cooled = anon.post(
        "/api/v1/auth/forgot-password",
        json={"email": target_email},
        headers={"X-CSRF-Token": anon_csrf},
    )
    assert req_cooled.status_code == 200
    after_count = len([m for m in app.extensions["email_outbox"] if m["kind"] == "password_reset"])
    assert after_count == before_count

    # Bypass cooldown to test prior-token revocation
    monkeypatch.setitem(app.config, "PASSWORD_RESET_COOLDOWN_SECONDS", 0)
    req2 = anon.post(
        "/api/v1/auth/forgot-password",
        json={"email": target_email},
        headers={"X-CSRF-Token": anon_csrf},
    )
    assert req2.status_code == 200

    reset_mails = [m for m in app.extensions["email_outbox"] if m["kind"] == "password_reset" and m["recipient"] == target_email]
    assert len(reset_mails) == 2
    old_reset_token = reset_mails[0]["token"]
    latest_reset_token = reset_mails[1]["token"]

    # 72-byte bcrypt validation on reset
    too_long_res = anon.post(
        "/api/v1/auth/reset-password",
        json={"token": latest_reset_token, "password": "A" * 73},
        headers={"X-CSRF-Token": anon_csrf},
    )
    assert too_long_res.status_code == 422

    # Old superseded token rejected as revoked
    revoked_res = anon.post(
        "/api/v1/auth/reset-password",
        json={"token": old_reset_token, "password": "NewStrongPassword!1"},
        headers={"X-CSRF-Token": anon_csrf},
    )
    assert revoked_res.status_code == 409

    # Valid reset succeeds, rotates session_version, and invalidates existing sessions
    new_password = "NewStrongPassword!1"
    ok_res = anon.post(
        "/api/v1/auth/reset-password",
        json={"token": latest_reset_token, "password": new_password},
        headers={"X-CSRF-Token": anon_csrf},
    )
    assert ok_res.status_code == 200, ok_res.get_json()
    _assert_no_secret_leak(ok_res.get_json(), [old_reset_token, latest_reset_token, new_password])

    # Replay rejected
    replay_res = anon.post(
        "/api/v1/auth/reset-password",
        json={"token": latest_reset_token, "password": "AnotherPassword!2"},
        headers={"X-CSRF-Token": ok_res.get_json()["csrf_token"]},
    )
    assert replay_res.status_code == 409

    # Both pre-existing sessions invalidated via session_version check
    assert session_a.get("/api/v1/auth/me").status_code == 401
    assert session_b.get("/api/v1/auth/me").status_code == 401

    # Old password rejected, new password works
    old_login_c = app.test_client()
    old_csrf = get_csrf(old_login_c)
    bad_login = old_login_c.post(
        "/api/v1/auth/login",
        json={"email": target_email, "password": SYNTHETIC_DEFAULT_PASSWORD},
        headers={"X-CSRF-Token": old_csrf},
    )
    assert bad_login.status_code == 401

    new_login_c = app.test_client()
    me_after, _ = login_as(new_login_c, target_email, password=new_password)
    assert me_after["email"] == target_email

    with app.app_context():
        u = db.session.scalar(select(User).where(User.email == target_email))
        assert u is not None and u.session_version == 2
        tokens = db.session.query(PasswordResetToken).where(PasswordResetToken.user_id == u.id).all()
        assert len(tokens) == 2
        assert all(len(t.token_hash) == 64 for t in tokens)


def test_signup_and_login_bcrypt_72_byte_boundary(app, synthetic_dataset):
    c = app.test_client()
    csrf = get_csrf(c)

    # 73 UTF-8 bytes rejected cleanly
    over_limit = c.post(
        "/api/v1/auth/signup",
        json={"email": f"syn.over72@{SYNTHETIC_DOMAIN}", "password": "p" * 73, "full_name": "Too Long"},
        headers={"X-CSRF-Token": csrf},
    )
    assert over_limit.status_code == 422

    # Exactly 72 UTF-8 bytes succeeds at signup, activates, and logs in cleanly
    exact_72 = "é" * 18 + "a" * 36  # 18*2 + 36 = 72 bytes
    assert len(exact_72.encode("utf-8")) == 72
    email_72 = f"syn.exact72@{SYNTHETIC_DOMAIN}"
    ok_signup = c.post(
        "/api/v1/auth/signup",
        json={"email": email_72, "password": exact_72, "full_name": "Exact 72"},
        headers={"X-CSRF-Token": csrf},
    )
    assert ok_signup.status_code == 201

    act_tok = [m for m in app.extensions["email_outbox"] if m["kind"] == "account_activation" and m["recipient"] == email_72][-1]["token"]
    act_res = c.post("/api/v1/auth/activate", json={"token": act_tok}, headers={"X-CSRF-Token": csrf})
    assert act_res.status_code == 200

    c_login = app.test_client()
    logged_in, _ = login_as(c_login, email_72, password=exact_72)
    assert logged_in["email"] == email_72
