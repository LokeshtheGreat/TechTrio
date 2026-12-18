from __future__ import annotations

import logging
from types import SimpleNamespace

import requests
from sqlalchemy import select

from eventsync.extensions import db
from eventsync.models import AccountActivationToken, RoleInvitation, User
from eventsync.services.email_service import (
    BREVO_EMAIL_ENDPOINT,
    send_activation_email,
    send_role_invitation_email,
)
from tests.conftest import create_user_with_roles, get_csrf, login_as


def _enable_mocked_brevo(app, *, api_key: str = "xkeysib-test-secret-key", max_retries: int = 2) -> None:
    app.config["BREVO_TEST_FORCE_HTTP"] = True
    app.config["BREVO_API_KEY"] = api_key
    app.config["BREVO_SENDER_EMAIL"] = "noreply@eventsync.test"
    app.config["BREVO_SENDER_NAME"] = "EventSync Verified"
    app.config["BREVO_TIMEOUT_SECONDS"] = 5.0
    app.config["BREVO_MAX_RETRIES"] = max_retries
    app.config["BREVO_RETRY_BACKOFF_SECONDS"] = 0.0


def test_brevo_activation_email_success_content_and_redaction(app, monkeypatch, caplog):
    _enable_mocked_brevo(app, api_key="xkeysib-super-secret-do-not-log")
    captured: list[dict] = []

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        return SimpleNamespace(status_code=201, json=lambda: {"messageId": "<msg-act-1@brevo.test>"})

    monkeypatch.setattr(requests, "post", _fake_post)
    caplog.set_level(logging.INFO)

    raw_token = "act_raw_token_secret_1234567890"
    with app.app_context():
        result = send_activation_email(
            recipient="alice@example.com",
            full_name="Alice Participant",
            raw_token=raw_token,
            expires_at_iso="2026-12-20T18:30:00+00:00",
        )

    assert result.accepted is True
    assert result.provider == "brevo"
    assert result.status == "accepted_by_provider"
    assert result.provider_message_id == "<msg-act-1@brevo.test>"
    assert result.http_status == 201
    assert result.attempts == 1
    assert len(captured) == 1

    req = captured[0]
    assert req["url"] == BREVO_EMAIL_ENDPOINT
    assert req["headers"]["api-key"] == "xkeysib-super-secret-do-not-log"
    assert req["headers"]["X-Idempotency-Key"]
    assert raw_token not in req["headers"]["X-Idempotency-Key"]
    assert req["timeout"] == 5.0
    body = req["json"]
    assert body["sender"] == {"name": "EventSync Verified", "email": "noreply@eventsync.test"}
    assert body["to"] == [{"email": "alice@example.com", "name": "Alice Participant"}]
    assert "Verify" in body["subject"]
    assert "Alice Participant" in body["htmlContent"]
    assert "Alice Participant" in body["textContent"]
    assert f"/activate?token={raw_token}" in body["htmlContent"]
    assert f"/activate?token={raw_token}" in body["textContent"]
    assert "December 20, 2026 at 18:30 UTC" in body["htmlContent"]
    assert "December 20, 2026 at 18:30 UTC" in body["textContent"]

    assert "xkeysib-super-secret-do-not-log" not in caplog.text
    assert raw_token not in caplog.text
    assert "/activate?token=" not in caplog.text


def test_brevo_both_invitation_types_include_content_and_fallback(app, monkeypatch):
    _enable_mocked_brevo(app)
    captured: list[dict] = []

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured.append({"url": url, "json": json, "headers": headers})
        return SimpleNamespace(status_code=201, json=lambda: {"messageId": f"<inv-{len(captured)}>"})

    monkeypatch.setattr(requests, "post", _fake_post)

    with app.app_context():
        org_res = send_role_invitation_email(
            recipient="neworg@example.com",
            target_role="organizer",
            inviter_name="Root Admin",
            inviter_role_label="Administrator",
            raw_token="org_secret_token_987654321",
            expires_at_iso="2026-12-22T12:00:00+00:00",
        )
        vol_res = send_role_invitation_email(
            recipient="existingvol@example.com",
            recipient_name="Sam Volunteer",
            target_role="volunteer",
            inviter_name="Lead Organizer",
            inviter_role_label="Organizer",
            raw_token="vol_secret_token_987654321",
            expires_at_iso="2026-12-23T12:00:00+00:00",
        )

    assert org_res.accepted is True and vol_res.accepted is True
    assert len(captured) == 2

    org_payload = captured[0]["json"]
    assert "Organizer" in org_payload["subject"]
    assert org_payload["to"] == [{"email": "neworg@example.com"}]
    assert "org_secret_token_987654321" in org_payload["htmlContent"]
    assert "org_secret_token_987654321" in org_payload["textContent"]
    assert "December 22, 2026 at 12:00 UTC" in org_payload["textContent"]

    vol_payload = captured[1]["json"]
    assert "Volunteer Checker" in vol_payload["subject"]
    assert vol_payload["to"] == [{"email": "existingvol@example.com", "name": "Sam Volunteer"}]
    assert "Hello Sam Volunteer," in vol_payload["htmlContent"]
    assert "Hello Sam Volunteer," in vol_payload["textContent"]
    assert "vol_secret_token_987654321" in vol_payload["htmlContent"]
    assert "vol_secret_token_987654321" in vol_payload["textContent"]


def test_brevo_invalid_credentials_and_provider_rejection_no_retry_and_redacted(app, monkeypatch, caplog):
    _enable_mocked_brevo(app, api_key="xkeysib-invalid-key-secret", max_retries=2)
    calls = 0

    def _fake_unauth(url, json=None, headers=None, timeout=None):
        nonlocal calls
        calls += 1
        return SimpleNamespace(status_code=401, json=lambda: {"code": "unauthorized", "message": "xkeysib-invalid-key-secret"})

    monkeypatch.setattr(requests, "post", _fake_unauth)
    caplog.set_level(logging.WARNING)

    with app.app_context():
        unauth = send_activation_email(
            recipient="bob@example.com",
            full_name="Bob",
            raw_token="bob_raw_token_secret",
            expires_at_iso="2026-12-21T00:00:00+00:00",
        )

    assert unauth.accepted is False
    assert unauth.status == "rejected_by_provider"
    assert unauth.http_status == 401
    assert unauth.error_code == "BREVO_UNAUTHORIZED"
    assert unauth.attempts == 1
    assert calls == 1  # Never retries 401
    assert "xkeysib-invalid-key-secret" not in caplog.text
    assert "bob_raw_token_secret" not in caplog.text

    # 400 validation/rejection from Brevo also fails immediately without retry
    bad_calls = 0

    def _fake_bad_request(url, json=None, headers=None, timeout=None):
        nonlocal bad_calls
        bad_calls += 1
        return SimpleNamespace(status_code=400, json=lambda: {"message": "Sender not verified"})

    monkeypatch.setattr(requests, "post", _fake_bad_request)
    with app.app_context():
        rej = send_role_invitation_email(
            recipient="bad@example.com",
            target_role="volunteer",
            inviter_name="Org",
            inviter_role_label="Organizer",
            raw_token="bad_req_token_secret",
            expires_at_iso="2026-12-21T00:00:00+00:00",
        )
    assert rej.accepted is False
    assert rej.status == "rejected_by_provider"
    assert rej.http_status == 400
    assert rej.attempts == 1
    assert bad_calls == 1


def test_brevo_timeout_and_transient_retry_avoids_duplicate_sends(app, monkeypatch):
    _enable_mocked_brevo(app, max_retries=2)

    # 1. Persistent timeouts exhaust max_retries and fail gracefully
    timeout_calls = 0

    def _always_timeout(url, json=None, headers=None, timeout=None):
        nonlocal timeout_calls
        timeout_calls += 1
        raise requests.Timeout("Connect timed out")

    monkeypatch.setattr(requests, "post", _always_timeout)
    with app.app_context():
        t_res = send_activation_email(
            recipient="slow@example.com",
            full_name="Slow User",
            raw_token="slow_tok_secret",
            expires_at_iso="2026-12-21T00:00:00+00:00",
        )
    assert t_res.accepted is False
    assert t_res.status == "timeout"
    assert t_res.error_code == "BREVO_TIMEOUT"
    assert t_res.attempts == 3
    assert timeout_calls == 3

    # 2. One 503 followed by 201 succeeds on attempt 2 with stable X-Idempotency-Key and stops immediately
    flaky_keys: list[str] = []

    def _flaky_then_ok(url, json=None, headers=None, timeout=None):
        flaky_keys.append(headers["X-Idempotency-Key"])
        if len(flaky_keys) == 1:
            return SimpleNamespace(status_code=503, json=lambda: {"message": "Temporarily unavailable"})
        return SimpleNamespace(status_code=201, json=lambda: {"messageId": "<ok-after-retry>"})

    monkeypatch.setattr(requests, "post", _flaky_then_ok)
    with app.app_context():
        ok_res = send_activation_email(
            recipient="retry@example.com",
            full_name="Retry User",
            raw_token="retry_tok_secret",
            expires_at_iso="2026-12-21T00:00:00+00:00",
        )
    assert ok_res.accepted is True
    assert ok_res.status == "accepted_by_provider"
    assert ok_res.attempts == 2
    assert len(flaky_keys) == 2  # Never sends a 3rd duplicate request once accepted
    assert flaky_keys[0] == flaky_keys[1]


def test_brevo_missing_config_never_sends_or_claims_success(app, monkeypatch):
    app.config["BREVO_TEST_FORCE_HTTP"] = True
    app.config["BREVO_API_KEY"] = None
    app.config["BREVO_SENDER_EMAIL"] = "noreply@eventsync.test"
    called = False

    def _unexpected_post(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("HTTP call must not happen when Brevo config is missing")

    monkeypatch.setattr(requests, "post", _unexpected_post)
    with app.app_context():
        res = send_activation_email(
            recipient="noconf@example.com",
            full_name="No Conf",
            raw_token="noconf_tok_secret",
            expires_at_iso="2026-12-21T00:00:00+00:00",
        )
    assert called is False
    assert res.accepted is False
    assert res.status == "misconfigured"
    assert res.error_code == "EMAIL_PROVIDER_NOT_CONFIGURED"
    assert res.attempts == 0


def test_brevo_outage_does_not_corrupt_committed_signup_or_invitations(client, app, monkeypatch):
    _enable_mocked_brevo(app, max_retries=0)
    monkeypatch.setattr(requests, "post", lambda *a, **kw: SimpleNamespace(status_code=503, json=lambda: {}))

    # 1. Signup commits User & AccountActivationToken cleanly while truthfully flagging email_accepted=False
    csrf = get_csrf(client)
    s_res = client.post(
        "/api/v1/auth/signup",
        json={"email": "outagepart@example.com", "password": "Password123!", "full_name": "Outage Part"},
        headers={"X-CSRF-Token": csrf},
    )
    assert s_res.status_code == 201
    s_body = s_res.get_json()
    assert s_body["activation_required"] is True
    assert s_body["email_accepted"] is False
    assert s_body["email_delivery_status"] == "rejected_by_provider"
    assert "could not send" in s_body["message"].lower()

    with app.app_context():
        u = db.session.scalar(select(User).where(User.email == "outagepart@example.com"))
        assert u is not None and u.email_verified_at is None
        assert db.session.scalar(select(AccountActivationToken).where(AccountActivationToken.user_id == u.id)) is not None

        create_user_with_roles("outageadmin@example.com", "Admin Outage", "Password123!", ["admin"])

    # 2. Organizer invitation commits RoleInvitation cleanly despite Brevo 503 outage
    ca = app.test_client()
    _, ca_csrf = login_as(ca, "outageadmin@example.com")
    inv_res = ca.post(
        "/api/v1/admin/invitations",
        json={"email": "outageorg@example.com", "target_role": "organizer"},
        headers={"X-CSRF-Token": ca_csrf},
    )
    assert inv_res.status_code == 201
    inv_body = inv_res.get_json()
    assert inv_body["email_accepted"] is False
    assert inv_body["email_delivery_status"] == "rejected_by_provider"
    with app.app_context():
        assert db.session.scalar(select(RoleInvitation).where(RoleInvitation.email == "outageorg@example.com")) is not None
