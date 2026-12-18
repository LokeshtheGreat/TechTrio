from __future__ import annotations

from tests.conftest import create_user_with_roles, future_window, get_csrf, login_as


def test_signup_login_multi_role_switch_and_csrf(client, app):
    csrf = get_csrf(client)
    # Missing CSRF rejected
    no_csrf = client.post(
        "/api/v1/auth/signup",
        json={"email": "alice@example.com", "password": "Password123!", "full_name": "Alice"},
    )
    assert no_csrf.status_code == 403
    assert no_csrf.get_json()["error"]["code"] == "CSRF_INVALID"

    # Signup participant (unverified until email activation)
    res = client.post(
        "/api/v1/auth/signup",
        json={"email": "alice@example.com", "password": "Password123!", "full_name": "Alice"},
        headers={"X-CSRF-Token": csrf},
    )
    assert res.status_code == 201
    body = res.get_json()
    assert body["activation_required"] is True
    assert body["user"]["active_roles"] == ["participant"]

    # Cannot log in prior to email activation
    unverified_login = client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": "Password123!"},
        headers={"X-CSRF-Token": csrf},
    )
    assert unverified_login.status_code == 403
    assert unverified_login.get_json()["error"]["code"] == "ACCOUNT_NOT_ACTIVATED"

    # Activate using dispatched email token
    sent = app.extensions["email_outbox"][-1]
    act = client.post(
        "/api/v1/auth/activate",
        json={"token": sent["token"]},
        headers={"X-CSRF-Token": csrf},
    )
    assert act.status_code == 200
    assert act.get_json()["activated"] is True

    # Organizer invites Alice as volunteer -> authenticated verified existing account gets volunteer role
    with app.app_context():
        create_user_with_roles("org@example.com", "Org One", "Password123!", ["organizer"])

    org_client = app.test_client()
    _, org_csrf = login_as(org_client, "org@example.com")
    inv_res = org_client.post(
        "/api/v1/organizer/volunteer-invitations",
        json={"email": "alice@example.com"},
        headers={"X-CSRF-Token": org_csrf},
    )
    assert inv_res.status_code == 201
    assert "invitation_token" not in inv_res.get_json()
    invite_token = app.extensions["email_outbox"][-1]["token"]

    alice_client = app.test_client()
    _, a_csrf = login_as(alice_client, "alice@example.com")
    acc = alice_client.post(
        "/api/v1/volunteer/invitations/accept",
        json={"token": invite_token},
        headers={"X-CSRF-Token": a_csrf},
    )
    assert acc.status_code == 200
    acc_data = acc.get_json()
    assert sorted(acc_data["user"]["active_roles"]) == ["participant", "volunteer"]

    # Switch role back and forth
    sw = alice_client.post(
        "/api/v1/auth/switch-role",
        json={"role": "participant"},
        headers={"X-CSRF-Token": acc_data["csrf_token"]},
    )
    assert sw.status_code == 200
    assert sw.get_json()["active_role"] == "participant"

    # Cannot switch to organizer role not held
    bad_sw = alice_client.post(
        "/api/v1/auth/switch-role",
        json={"role": "organizer"},
        headers={"X-CSRF-Token": acc_data["csrf_token"]},
    )
    assert bad_sw.status_code == 403


def test_ownership_and_role_revocation(client, app):
    with app.app_context():
        create_user_with_roles("admin@example.com", "Admin One", "Password123!", ["admin"])
        create_user_with_roles("org1@example.com", "Org 1", "Password123!", ["organizer"])
        create_user_with_roles("org2@example.com", "Org 2", "Password123!", ["organizer"])
        vol = create_user_with_roles("vol@example.com", "Vol", "Password123!", ["volunteer"])
        vol_id = vol.id

    ca = app.test_client()
    c1 = app.test_client()
    c2 = app.test_client()
    cv = app.test_client()
    _, csrf_admin = login_as(ca, "admin@example.com")
    _, csrf1 = login_as(c1, "org1@example.com")
    _, csrf2 = login_as(c2, "org2@example.com")
    login_as(cv, "vol@example.com")

    ev = c1.post("/api/v1/organizer/events", json={"title": "Org1 Event"}, headers={"X-CSRF-Token": csrf1})
    assert ev.status_code == 201
    event_id = ev.get_json()["id"]

    starts, ends, cancel_dl = future_window()
    sess = c1.post(
        f"/api/v1/organizer/events/{event_id}/sessions",
        json={
            "title": "S1",
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "capacity": 10,
            "cancellation_deadline": cancel_dl.isoformat(),
        },
        headers={"X-CSRF-Token": csrf1},
    )
    assert sess.status_code == 201
    session_id = sess.get_json()["id"]

    # Org2 cannot mutate Org1's event or assign volunteers to Org1's session
    forb = c2.patch(
        f"/api/v1/organizer/events/{event_id}",
        json={"status": "published"},
        headers={"X-CSRF-Token": csrf2},
    )
    assert forb.status_code == 403

    # Assign volunteer to session
    assign = c1.post(
        f"/api/v1/organizer/sessions/{session_id}/volunteers",
        json={"volunteer_id": vol_id},
        headers={"X-CSRF-Token": csrf1},
    )
    assert assign.status_code == 201
    assert cv.get("/api/v1/volunteer/sessions").status_code == 200

    # Ordinary organizer cannot perform global role revocation
    org_rev = c1.post(
        f"/api/v1/organizer/users/{vol_id}/roles/volunteer/revoke",
        headers={"X-CSRF-Token": csrf1},
    )
    assert org_rev.status_code == 403

    # Administrator performs global role revocation -> volunteer immediately loses access
    rev = ca.post(
        f"/api/v1/admin/users/{vol_id}/roles/volunteer/revoke",
        headers={"X-CSRF-Token": csrf_admin},
    )
    assert rev.status_code == 200
    assert cv.get("/api/v1/volunteer/sessions").status_code == 403
