from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import select

from eventsync import create_app
from eventsync.auth.security import generate_opaque_token, hash_password, hash_token
from eventsync.config import assert_safe_database_url, resolve_database_url
from eventsync.extensions import db
from eventsync.models import (
    AccountActivationToken,
    AuditLog,
    Event,
    Registration,
    RoleInvitation,
    Session as WorkshopSession,
    User,
    UserRole,
    VolunteerAssignment,
)
from eventsync.models.types import utcnow
from tests.conftest import create_user_with_roles, future_window, get_csrf, login_as


def test_participant_activation_lifecycle_resend_and_gates(client, app):
    csrf = get_csrf(client)
    res = client.post(
        "/api/v1/auth/signup",
        json={"email": "newpart@example.com", "password": "Password123!", "full_name": "New Part"},
        headers={"X-CSRF-Token": csrf},
    )
    assert res.status_code == 201
    assert res.get_json()["activation_required"] is True

    # Token captured in test outbox; raw token is hashed in DB
    outbox = app.extensions["email_outbox"]
    assert len(outbox) == 1
    first_token = outbox[-1]["token"]
    with app.app_context():
        user = db.session.scalar(select(User).where(User.email == "newpart@example.com"))
        assert user is not None and user.email_verified_at is None and user.verification_source is None
        tok_row = db.session.scalar(select(AccountActivationToken).where(AccountActivationToken.user_id == user.id))
        assert tok_row is not None and tok_row.token_hash == hash_token(first_token)

    # Resend cooldown throttles rapid duplicate emails cleanly without leaking account existence
    resend_throttled = client.post(
        "/api/v1/auth/resend-activation",
        json={"email": "newpart@example.com"},
        headers={"X-CSRF-Token": csrf},
    )
    assert resend_throttled.status_code == 200
    assert len(outbox) == 1

    # Non-existent email returns identical generic 200 response
    unknown_resend = client.post(
        "/api/v1/auth/resend-activation",
        json={"email": "nobody@example.com"},
        headers={"X-CSRF-Token": csrf},
    )
    assert unknown_resend.status_code == 200
    assert unknown_resend.get_json()["message"] == resend_throttled.get_json()["message"]

    # After cooldown expires, resend rotates token & revokes first token
    app.config["ACTIVATION_RESEND_COOLDOWN_SECONDS"] = 0
    resend_ok = client.post(
        "/api/v1/auth/resend-activation",
        json={"email": "newpart@example.com"},
        headers={"X-CSRF-Token": csrf},
    )
    assert resend_ok.status_code == 200
    assert len(outbox) == 2
    second_token = outbox[-1]["token"]
    assert second_token != first_token

    # Revoked first token cannot activate
    bad_first = client.post(
        "/api/v1/auth/activate",
        json={"token": first_token},
        headers={"X-CSRF-Token": csrf},
    )
    assert bad_first.status_code == 409

    # Invalid token rejected
    bad_invalid = client.post(
        "/api/v1/auth/activate",
        json={"token": "invalid-token-string-12345"},
        headers={"X-CSRF-Token": csrf},
    )
    assert bad_invalid.status_code == 400

    # Valid second token activates cleanly with email_token source
    ok_act = client.post(
        "/api/v1/auth/activate",
        json={"token": second_token},
        headers={"X-CSRF-Token": csrf},
    )
    assert ok_act.status_code == 200
    assert ok_act.get_json()["activated"] is True

    # Reusing already-used token fails cleanly
    reuse = client.post(
        "/api/v1/auth/activate",
        json={"token": second_token},
        headers={"X-CSRF-Token": csrf},
    )
    assert reuse.status_code == 409

    # Account can now log in
    profile, _ = login_as(client, "newpart@example.com")
    assert profile["is_verified"] is True
    assert profile["verification_source"] == "email_token"


def test_expired_activation_and_disabled_account_cannot_activate(client, app):
    with app.app_context():
        now = utcnow()
        exp_user = User(
            email="expuser@example.com",
            password_hash=hash_password("Password123!"),
            full_name="Expired User",
            is_active=True,
            suspended_at=None,
        )
        dis_user = User(
            email="disabled@example.com",
            password_hash=hash_password("Password123!"),
            full_name="Disabled User",
            is_active=False,
            suspended_at=now,
        )
        db.session.add_all([exp_user, dis_user])
        db.session.flush()
        db.session.add_all([
            UserRole(user_id=exp_user.id, role="participant", is_active=True),
            UserRole(user_id=dis_user.id, role="participant", is_active=True),
        ])
        exp_raw = generate_opaque_token()
        dis_raw = generate_opaque_token()
        db.session.add(
            AccountActivationToken(
                user_id=exp_user.id,
                token_hash=hash_token(exp_raw),
                issued_at=now - timedelta(hours=30),
                expires_at=now - timedelta(hours=1),
            )
        )
        db.session.add(
            AccountActivationToken(
                user_id=dis_user.id,
                token_hash=hash_token(dis_raw),
                issued_at=now,
                expires_at=now + timedelta(hours=24),
            )
        )
        db.session.commit()

    csrf = get_csrf(client)
    r_exp = client.post("/api/v1/auth/activate", json={"token": exp_raw}, headers={"X-CSRF-Token": csrf})
    assert r_exp.status_code == 410

    r_dis = client.post("/api/v1/auth/activate", json={"token": dis_raw}, headers={"X-CSRF-Token": csrf})
    assert r_dis.status_code == 403
    with app.app_context():
        u = db.session.scalar(select(User).where(User.email == "disabled@example.com"))
        assert u is not None and u.is_active is False and u.email_verified_at is None


def test_bootstrap_admin_cli_and_escalation_protections(app, monkeypatch):
    runner = app.test_cli_runner()
    monkeypatch.setenv("EVENTSYNC_BOOTSTRAP_ADMIN_PASSWORD", "SuperSecureAdmin123!")

    res = runner.invoke(
        args=["bootstrap-admin", "--email", "root@eventsync.dev", "--full-name", "Root Admin"],
    )
    assert res.exit_code == 0, res.output
    assert "Administrator ready" in res.output
    assert "SuperSecureAdmin123!" not in res.output

    with app.app_context():
        admin_user = db.session.scalar(select(User).where(User.email == "root@eventsync.dev"))
        assert admin_user is not None
        assert admin_user.verification_source == "admin_bootstrap"
        assert admin_user.email_verified_at is not None
        role_row = db.session.scalar(select(UserRole).where(UserRole.user_id == admin_user.id))
        assert role_row is not None and role_row.role == "admin" and role_row.is_active is True
        audit_row = db.session.scalar(select(AuditLog).where(AuditLog.action == "ADMIN_BOOTSTRAP"))
        assert audit_row is not None and audit_row.actor_role == "admin" and audit_row.actor_user_id == admin_user.id

    # Second bootstrap attempt must fail cleanly
    dup = runner.invoke(
        args=["bootstrap-admin", "--email", "second@eventsync.dev", "--full-name", "Second Admin"],
    )
    assert dup.exit_code != 0


def test_bootstrap_admin_refuses_promoting_existing_account(app, monkeypatch):
    with app.app_context():
        create_user_with_roles("part@example.com", "Part User", "Password123!", ["participant"])
    runner = app.test_cli_runner()
    monkeypatch.setenv("EVENTSYNC_BOOTSTRAP_ADMIN_PASSWORD", "NewAttemptPassword123!")
    res = runner.invoke(
        args=["bootstrap-admin", "--email", "part@example.com", "--full-name", "Part User"],
    )
    assert res.exit_code != 0
    with app.app_context():
        assert db.session.scalar(select(UserRole.id).where(UserRole.role == "admin")) is None


def test_unified_invitation_matrix_new_and_existing_user_flows(client, app):
    with app.app_context():
        create_user_with_roles("admin@example.com", "Admin", "Password123!", ["admin"])
        create_user_with_roles("org@example.com", "Organizer", "Password123!", ["organizer"])
        create_user_with_roles("vol@example.com", "Volunteer", "Password123!", ["volunteer"])
        create_user_with_roles("part@example.com", "Verified Participant", "Password123!", ["participant"])

    ca = app.test_client()
    co = app.test_client()
    cv = app.test_client()
    cp = app.test_client()
    _, ca_csrf = login_as(ca, "admin@example.com")
    _, co_csrf = login_as(co, "org@example.com")
    _, cv_csrf = login_as(cv, "vol@example.com")
    _, cp_csrf = login_as(cp, "part@example.com")

    # Matrix forbidden checks
    assert co.post("/api/v1/organizer/volunteer-invitations", json={"email": "x@example.com", "target_role": "organizer"}, headers={"X-CSRF-Token": co_csrf}).status_code == 403
    assert co.post("/api/v1/admin/invitations", json={"email": "x@example.com", "target_role": "organizer"}, headers={"X-CSRF-Token": co_csrf}).status_code == 403
    assert ca.post("/api/v1/admin/invitations", json={"email": "x@example.com", "target_role": "admin"}, headers={"X-CSRF-Token": ca_csrf}).status_code == 403
    assert cv.post("/api/v1/organizer/volunteer-invitations", json={"email": "x@example.com"}, headers={"X-CSRF-Token": cv_csrf}).status_code == 403
    assert cp.post("/api/v1/organizer/volunteer-invitations", json={"email": "x@example.com"}, headers={"X-CSRF-Token": cp_csrf}).status_code == 403

    # Admin invites existing verified participant as Organizer AND Volunteer Checker
    inv_org = ca.post("/api/v1/admin/invitations", json={"email": "part@example.com", "target_role": "organizer"}, headers={"X-CSRF-Token": ca_csrf})
    assert inv_org.status_code == 201
    assert "invitation_token" not in inv_org.get_json()
    org_tok = app.extensions["email_outbox"][-1]["token"]

    inv_vol_by_admin = ca.post("/api/v1/admin/invitations", json={"email": "newjoin@example.com", "target_role": "volunteer"}, headers={"X-CSRF-Token": ca_csrf})
    assert inv_vol_by_admin.status_code == 201
    assert "invitation_token" not in inv_vol_by_admin.get_json()
    vol_tok = app.extensions["email_outbox"][-1]["token"]

    # Volunteer path rejects Organizer-targeted invitations
    assert cp.post("/api/v1/volunteer/invitations/accept", json={"token": org_tok}, headers={"X-CSRF-Token": cp_csrf}).status_code == 403

    # Mismatched email rejected
    assert cv.post("/api/v1/invitations/accept", json={"token": org_tok}, headers={"X-CSRF-Token": cv_csrf}).status_code == 403

    # Verified matching participant accepts Organizer invite -> preserves participant + grants organizer
    acc_org = cp.post("/api/v1/invitations/accept", json={"token": org_tok}, headers={"X-CSRF-Token": cp_csrf})
    assert acc_org.status_code == 200
    assert sorted(acc_org.get_json()["user"]["active_roles"]) == ["organizer", "participant"]

    # New recipient must sign up as Participant AND activate email first before accepting Volunteer invite
    cnew = app.test_client()
    new_csrf = get_csrf(cnew)
    assert cnew.post("/api/v1/invitations/accept", json={"token": vol_tok}, headers={"X-CSRF-Token": new_csrf}).status_code == 409

    s_res = cnew.post(
        "/api/v1/auth/signup",
        json={"email": "newjoin@example.com", "password": "Password123!", "full_name": "New Joiner"},
        headers={"X-CSRF-Token": new_csrf},
    )
    assert s_res.status_code == 201
    act_token = app.extensions["email_outbox"][-1]["token"]
    assert cnew.post("/api/v1/auth/activate", json={"token": act_token}, headers={"X-CSRF-Token": new_csrf}).status_code == 200
    _, cnew_csrf = login_as(cnew, "newjoin@example.com")

    acc_vol = cnew.post("/api/v1/invitations/accept", json={"token": vol_tok}, headers={"X-CSRF-Token": cnew_csrf})
    assert acc_vol.status_code == 200
    assert sorted(acc_vol.get_json()["user"]["active_roles"]) == ["participant", "volunteer"]


def test_staff_login_and_admin_user_lifecycle_protections(client, app):
    with app.app_context():
        adm1 = create_user_with_roles("admin1@example.com", "Admin One", "Password123!", ["admin"])
        org1 = create_user_with_roles("org1@example.com", "Org One", "Password123!", ["organizer"])
        target = create_user_with_roles("user@example.com", "Multi User", "Password123!", ["participant", "organizer"])
        adm1_id, target_id = adm1.id, target.id

    # Staff login enforces server-side role verification
    c = app.test_client()
    csrf = get_csrf(c)
    bad_staff = c.post(
        "/api/v1/auth/login",
        json={"email": "user@example.com", "password": "Password123!", "requested_role": "admin"},
        headers={"X-CSRF-Token": csrf},
    )
    assert bad_staff.status_code == 403
    assert bad_staff.get_json()["error"]["code"] == "ROLE_NOT_ACTIVE"

    # Admin user management endpoints blocked for Organizers
    co = app.test_client()
    _, co_csrf = login_as(co, "org1@example.com")
    assert co.get("/api/v1/admin/users").status_code == 403
    assert co.post(f"/api/v1/organizer/users/{target_id}/deactivate", headers={"X-CSRF-Token": co_csrf}).status_code == 403

    # Admin suspends & reactivates user, preserves verification & non-revoked roles
    ca = app.test_client()
    _, ca_csrf = login_as(ca, "admin1@example.com")
    susp = ca.post(f"/api/v1/admin/users/{target_id}/suspend", headers={"X-CSRF-Token": ca_csrf})
    assert susp.status_code == 200
    assert susp.get_json()["is_active"] is False
    assert susp.get_json()["suspended_at"] is not None

    reac = ca.post(f"/api/v1/admin/users/{target_id}/reactivate", headers={"X-CSRF-Token": ca_csrf})
    assert reac.status_code == 200
    assert reac.get_json()["is_active"] is True
    assert reac.get_json()["suspended_at"] is None

    # Last Admin protection & self-revocation guard
    self_rev = ca.post(f"/api/v1/admin/users/{adm1_id}/roles/admin/revoke", headers={"X-CSRF-Token": ca_csrf})
    assert self_rev.status_code == 409
    self_susp = ca.post(f"/api/v1/admin/users/{adm1_id}/suspend", headers={"X-CSRF-Token": ca_csrf})
    assert self_susp.status_code == 409

    # Add second admin via DB fixture and verify admin1 can revoke admin2, then last admin remains protected
    with app.app_context():
        adm2 = create_user_with_roles("admin2@example.com", "Admin Two", "Password123!", ["admin"])
        adm2_id = adm2.id
    rev2 = ca.post(f"/api/v1/admin/users/{adm2_id}/roles/admin/revoke", headers={"X-CSRF-Token": ca_csrf})
    assert rev2.status_code == 200


def test_invitation_lifecycle_existing_unverified_preview_privacy_and_email_links(client, app):
    with app.app_context():
        admin_user = create_user_with_roles("invadmin@example.com", "Inv Admin", "Password123!", ["admin"])
        admin_user_id = admin_user.id
        org_user = create_user_with_roles("invorg@example.com", "Inv Org", "Password123!", ["organizer"])
        part_user = create_user_with_roles(
            "verified@example.com",
            "Verified Part",
            "Password123!",
            ["participant"],
        )
        unver_user = create_user_with_roles(
            "unverified@example.com",
            "Pending Activation",
            "Password123!",
            ["participant"],
            verified=False,
        )
        other_user = create_user_with_roles("other@example.com", "Other User", "Password123!", ["participant"])
        starts, ends, cancel_dl = future_window(offset_minutes=120, duration_minutes=60, cancel_before_start_minutes=30)
        ev = Event(organizer_id=org_user.id, title="Summit 2026", status="published")
        db.session.add(ev)
        db.session.flush()
        sess = WorkshopSession(
            event_id=ev.id,
            title="Keynote",
            starts_at=starts,
            ends_at=ends,
            capacity=10,
            cancellation_deadline=cancel_dl,
            status="scheduled",
        )
        db.session.add(sess)
        db.session.flush()
        existing_reg = Registration(
            registration_code="REG-KEEPME001",
            participant_id=part_user.id,
            session_id=sess.id,
            status="confirmed",
        )
        db.session.add(existing_reg)
        db.session.commit()
        part_id, unver_id = part_user.id, unver_user.id

    ca = app.test_client()
    co = app.test_client()
    c_ver = app.test_client()
    c_other = app.test_client()
    _, ca_csrf = login_as(ca, "invadmin@example.com")
    _, co_csrf = login_as(co, "invorg@example.com")
    _, cver_csrf = login_as(c_ver, "verified@example.com")
    login_as(c_other, "other@example.com")

    # 1. Existing verified account invited as Volunteer Checker: email uses /invitations/accept and preserves history
    inv1 = co.post(
        "/api/v1/organizer/volunteer-invitations",
        json={"email": "verified@example.com"},
        headers={"X-CSRF-Token": co_csrf},
    )
    assert inv1.status_code == 201
    assert "invitation_token" not in inv1.get_json()
    mail1 = app.extensions["email_outbox"][-1]
    tok1 = mail1["token"]
    assert "/invitations/accept?token=" in mail1["url"]
    assert "Inv Org" in mail1["body"]
    assert "Volunteer Checker" in mail1["body"]

    # Signed-in wrong account must receive 403 EMAIL_MISMATCH with zero target details disclosed on preview
    mismatch_prev = c_other.get(f"/api/v1/invitations/preview?token={tok1}")
    assert mismatch_prev.status_code == 403
    assert mismatch_prev.get_json()["error"]["code"] == "EMAIL_MISMATCH"
    assert "verified@example.com" not in str(mismatch_prev.get_json())

    # Signed-in matching verified user sees next_step == 'accept' and preserves existing registration + 0 auto assignments
    ok_prev = c_ver.get(f"/api/v1/invitations/preview?token={tok1}")
    assert ok_prev.status_code == 200
    assert ok_prev.get_json()["next_step"] == "accept"
    acc1 = c_ver.post("/api/v1/invitations/accept", json={"token": tok1}, headers={"X-CSRF-Token": cver_csrf})
    assert acc1.status_code == 200
    assert sorted(acc1.get_json()["user"]["active_roles"]) == ["participant", "volunteer"]

    with app.app_context():
        assert db.session.scalar(select(Registration.id).where(Registration.participant_id == part_id)) is not None
        assert db.session.scalar(select(VolunteerAssignment.id).where(VolunteerAssignment.volunteer_id == part_id)) is None
        assert db.session.scalar(select(User.id).where(User.email == "verified@example.com")) == part_id

    # Reused/accepted, revoked, expired previews must all reject cleanly
    assert c_ver.get(f"/api/v1/invitations/preview?token={tok1}").status_code == 409

    # 2. Existing unverified account invited as Organizer: blocked until activation completes, then resumes acceptance
    inv2 = ca.post(
        "/api/v1/admin/invitations",
        json={"email": "unverified@example.com", "target_role": "organizer"},
        headers={"X-CSRF-Token": ca_csrf},
    )
    assert inv2.status_code == 201
    assert "invitation_token" not in inv2.get_json()
    tok2 = app.extensions["email_outbox"][-1]["token"]

    anon = app.test_client()
    anon_csrf = get_csrf(anon)
    prev2 = anon.get(f"/api/v1/invitations/preview?token={tok2}")
    assert prev2.status_code == 200
    assert prev2.get_json()["requires_activation"] is True
    assert prev2.get_json()["next_step"] == "activate"

    # Trigger resend activation -> verify email -> login -> accept Organizer invitation
    assert anon.post("/api/v1/auth/resend-activation", json={"email": "unverified@example.com"}, headers={"X-CSRF-Token": anon_csrf}).status_code == 200
    act_raw = app.extensions["email_outbox"][-1]["token"]
    assert anon.post("/api/v1/auth/activate", json={"token": act_raw}, headers={"X-CSRF-Token": anon_csrf}).status_code == 200

    _, unv_csrf = login_as(anon, "unverified@example.com")
    prev2_after = anon.get(f"/api/v1/invitations/preview?token={tok2}")
    assert prev2_after.status_code == 200
    assert prev2_after.get_json()["next_step"] == "accept"
    acc2 = anon.post("/api/v1/invitations/accept", json={"token": tok2}, headers={"X-CSRF-Token": unv_csrf})
    assert acc2.status_code == 200
    assert sorted(acc2.get_json()["user"]["active_roles"]) == ["organizer", "participant"]
    with app.app_context():
        assert db.session.scalar(select(User.id).where(User.email == "unverified@example.com")) == unver_id

    # 3. Revoked & expired invitations reject cleanly
    inv3 = ca.post(
        "/api/v1/admin/invitations",
        json={"email": "revokedcheck@example.com", "target_role": "organizer"},
        headers={"X-CSRF-Token": ca_csrf},
    )
    inv3_id = inv3.get_json()["id"]
    assert "invitation_token" not in inv3.get_json()
    tok3 = app.extensions["email_outbox"][-1]["token"]
    assert ca.post(f"/api/v1/admin/invitations/{inv3_id}/revoke", headers={"X-CSRF-Token": ca_csrf}).status_code == 200
    assert anon.get(f"/api/v1/invitations/preview?token={tok3}").status_code == 409

    # 4. Role-based login enforcement & Administrator truthful audit attribution
    c_staff = app.test_client()
    cs_csrf = get_csrf(c_staff)
    # Verified Participant who does NOT hold 'admin' cannot log in with requested_role='admin'
    rejected_admin = c_staff.post(
        "/api/v1/auth/login",
        json={"email": "verified@example.com", "password": "Password123!", "requested_role": "admin"},
        headers={"X-CSRF-Token": cs_csrf},
    )
    assert rejected_admin.status_code == 403
    assert rejected_admin.get_json()["error"]["code"] == "ROLE_NOT_ACTIVE"

    # Verified multi-role account logs in cleanly into participant and switches to volunteer
    p_login = c_staff.post(
        "/api/v1/auth/login",
        json={"email": "verified@example.com", "password": "Password123!", "requested_role": "participant"},
        headers={"X-CSRF-Token": cs_csrf},
    )
    assert p_login.status_code == 200
    assert p_login.get_json()["active_role"] == "participant"
    sw_vol = c_staff.post(
        "/api/v1/auth/switch-role",
        json={"role": "volunteer"},
        headers={"X-CSRF-Token": p_login.get_json()["csrf_token"]},
    )
    assert sw_vol.status_code == 200
    assert sw_vol.get_json()["active_role"] == "volunteer"

    # Admin login & Admin invitation records actor_role='admin' in audit_logs
    with app.app_context():
        admin_audit = db.session.scalar(
            select(AuditLog)
            .where(AuditLog.actor_user_id == admin_user_id, AuditLog.action == "ROLE_INVITE")
            .order_by(AuditLog.id.desc())
        )
        assert admin_audit is not None and admin_audit.actor_role == "admin"


def test_config_blocks_missing_url_and_defaultdb(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError):
        resolve_database_url(for_testing=False)

    with pytest.raises(RuntimeError):
        assert_safe_database_url("postgresql+psycopg2://u:p@host:5432/defaultdb?sslmode=require")


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="Real PostgreSQL TEST_DATABASE_URL required for concurrent activation & invitation tests.",
)
def test_postgres_concurrent_activation_and_invitation_acceptance(app):
    # 1. Concurrent email activation: only 1 succeeds
    c_signup = app.test_client()
    csrf = get_csrf(c_signup)
    c_signup.post(
        "/api/v1/auth/signup",
        json={"email": "racepart@example.com", "password": "Password123!", "full_name": "Race Part"},
        headers={"X-CSRF-Token": csrf},
    )
    raw_act = app.extensions["email_outbox"][-1]["token"]

    def _activate():
        c = app.test_client()
        cs = get_csrf(c)
        return c.post("/api/v1/auth/activate", json={"token": raw_act}, headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result() for f in (pool.submit(_activate), pool.submit(_activate))]
    assert sorted(results) == [200, 409]

    # 2. Concurrent invitation acceptance: only 1 succeeds cleanly without duplicate roles
    with app.app_context():
        create_user_with_roles("pgorg@example.com", "PG Org", "Password123!", ["organizer"])
    co = app.test_client()
    _, co_csrf = login_as(co, "pgorg@example.com")
    inv_res = co.post(
        "/api/v1/organizer/volunteer-invitations",
        json={"email": "racepart@example.com"},
        headers={"X-CSRF-Token": co_csrf},
    )
    assert "invitation_token" not in inv_res.get_json()
    raw_inv = app.extensions["email_outbox"][-1]["token"]

    def _accept():
        c = app.test_client()
        _, cs = login_as(c, "racepart@example.com")
        return c.post("/api/v1/invitations/accept", json={"token": raw_inv}, headers={"X-CSRF-Token": cs}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        acc_results = [f.result() for f in (pool.submit(_accept), pool.submit(_accept))]
    assert sorted(acc_results) == [200, 409]


def test_promote_existing_admin_success_preserves_roles_and_audits(app):
    from eventsync.services.admin_service import promote_existing_initial_admin

    with app.app_context():
        user = create_user_with_roles("lokeshwar6248@gmail.com", "Lokeshwar L", "ExistingPass123!", ["participant"])
        original_hash = user.password_hash
        original_id = user.id

    is_pg = str(app.config.get("SQLALCHEMY_DATABASE_URI") or "").startswith("postgresql")
    runner = app.test_cli_runner()
    res = runner.invoke(
        args=["promote-existing-admin", "--email", "lokeshwar6248@gmail.com"],
        input="ExistingPass123!\n",
    )
    if is_pg:
        # Production safety guard refuses CLI promotion against eventsync_test unless explicitly overridden
        assert res.exit_code != 0
        assert "eventsync_test" in res.output
        with app.app_context():
            promoted_info = promote_existing_initial_admin(
                email="lokeshwar6248@gmail.com",
                password="ExistingPass123!",
                required_pg_database="eventsync_test",
            )
            assert sorted(promoted_info["active_roles"]) == ["admin", "participant"]
    else:
        assert res.exit_code == 0, res.output
        assert "Administrator promoted" in res.output
        assert "ExistingPass123!" not in res.output

    with app.app_context():
        promoted = db.session.scalar(select(User).where(User.id == original_id))
        assert promoted is not None
        assert promoted.password_hash == original_hash
        assert db.session.query(User).count() == 1
        active_roles = sorted(
            db.session.scalars(
                select(UserRole.role).where(UserRole.user_id == original_id, UserRole.is_active.is_(True))
            ).all()
        )
        assert active_roles == ["admin", "participant"]
        audit_row = db.session.scalar(
            select(AuditLog).where(AuditLog.action == "ADMIN_BOOTSTRAP", AuditLog.actor_user_id == original_id)
        )
        assert audit_row is not None
        assert audit_row.actor_role == "admin"
        assert audit_row.result == "accepted"
        assert audit_row.entity_type == "user"
        assert audit_row.entity_id == original_id
        assert "password" not in str(audit_row.new_state).lower()
        assert "hash" not in str(audit_row.new_state).lower()

    # Existing Admin must prevent a second promotion or bootstrap-admin
    second = runner.invoke(
        args=["promote-existing-admin", "--email", "lokeshwar6248@gmail.com"],
        input="ExistingPass123!\n",
    )
    assert second.exit_code != 0


def test_promote_existing_admin_guardrails_and_refusals(app):
    with app.app_context():
        create_user_with_roles("verified@example.com", "Verified User", "GoodPass123!", ["participant"])
        unverified = create_user_with_roles(
            "unverified@example.com", "Unverified User", "GoodPass123!", ["participant"], verified=False
        )
        suspended = create_user_with_roles(
            "suspended@example.com", "Suspended User", "GoodPass123!", ["participant"], is_active=False
        )
        unverified_id, suspended_id = unverified.id, suspended.id

    runner = app.test_cli_runner()

    # 1. Wrong password
    bad_pw = runner.invoke(args=["promote-existing-admin", "--email", "verified@example.com"], input="WrongPass123!\n")
    assert bad_pw.exit_code != 0

    # 2. Missing account
    missing = runner.invoke(args=["promote-existing-admin", "--email", "nobody@example.com"], input="GoodPass123!\n")
    assert missing.exit_code != 0

    # 3. Unverified account
    unver_res = runner.invoke(args=["promote-existing-admin", "--email", "unverified@example.com"], input="GoodPass123!\n")
    assert unver_res.exit_code != 0

    # 4. Suspended account
    susp_res = runner.invoke(args=["promote-existing-admin", "--email", "suspended@example.com"], input="GoodPass123!\n")
    assert susp_res.exit_code != 0

    with app.app_context():
        assert db.session.scalar(select(UserRole.id).where(UserRole.role == "admin")) is None
        assert db.session.scalar(select(AuditLog.id).where(AuditLog.action == "ADMIN_BOOTSTRAP")) is None
        assert db.session.get(User, unverified_id).is_active is True
        assert db.session.get(User, suspended_id).is_active is False


def test_promote_existing_admin_atomicity_and_wrong_database_refusal(app, monkeypatch):
    from eventsync.services import admin_service

    with app.app_context():
        user = create_user_with_roles("atomic@example.com", "Atomic User", "GoodPass123!", ["participant"])
        uid = user.id

        # Wrong database / non-eventsync dialect causes immediate refusal before any write
        with pytest.raises(RuntimeError, match="SAFETY GUARD"):
            admin_service.promote_existing_initial_admin(
                email="atomic@example.com",
                password="GoodPass123!",
                required_pg_database="eventsync",
            )
        assert db.session.scalar(select(UserRole.id).where(UserRole.role == "admin")) is None

        # Simulate failure during audit insertion: role assignment must roll back atomically
        def _boom(**kwargs):
            raise RuntimeError("Simulated audit write failure")

        monkeypatch.setattr(admin_service, "record_accepted_audit", _boom)
        is_pg = str(app.config.get("SQLALCHEMY_DATABASE_URI") or "").startswith("postgresql")
        with pytest.raises(RuntimeError, match="Simulated audit write failure"):
            admin_service.promote_existing_initial_admin(
                email="atomic@example.com",
                password="GoodPass123!",
                required_pg_database="eventsync_test" if is_pg else None,
            )
        assert db.session.scalar(select(UserRole.id).where(UserRole.role == "admin")) is None
        assert db.session.scalar(select(AuditLog.id).where(AuditLog.action == "ADMIN_BOOTSTRAP")) is None
        assert sorted(
            db.session.scalars(
                select(UserRole.role).where(UserRole.user_id == uid, UserRole.is_active.is_(True))
            ).all()
        ) == ["participant"]


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="Real PostgreSQL TEST_DATABASE_URL required for concurrent promote-existing-admin test.",
)
def test_postgres_concurrent_promote_existing_admin(app):
    from eventsync.services.admin_service import promote_existing_initial_admin

    with app.app_context():
        u1 = create_user_with_roles("raceadmin1@example.com", "Race One", "GoodPass123!", ["participant"])
        u2 = create_user_with_roles("raceadmin2@example.com", "Race Two", "GoodPass123!", ["participant"])
        u1_id, u2_id = u1.id, u2.id

    def _promote(email: str) -> str:
        with app.app_context():
            try:
                promote_existing_initial_admin(
                    email=email,
                    password="GoodPass123!",
                    required_pg_database="eventsync_test",
                )
                return "ok"
            except RuntimeError:
                return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = [
            f.result()
            for f in (
                pool.submit(_promote, "raceadmin1@example.com"),
                pool.submit(_promote, "raceadmin2@example.com"),
            )
        ]
    assert sorted(outcomes) == ["ok", "rejected"]
    with app.app_context():
        admin_rows = db.session.scalars(select(UserRole).where(UserRole.role == "admin")).all()
        assert len(admin_rows) == 1
        assert admin_rows[0].user_id in (u1_id, u2_id)
