from __future__ import annotations

import html
import logging
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import requests
from flask import current_app

from eventsync.auth.security import hash_token

logger = logging.getLogger(__name__)

BREVO_EMAIL_ENDPOINT = "https://api.brevo.com/v3/smtp/email"


@dataclass(frozen=True)
class EmailDeliveryResult:
    """Explicit outcome separating provider acceptance from actual inbox delivery."""

    provider: str
    accepted: bool
    status: str  # accepted_by_provider | rejected_by_provider | timeout | network_error | misconfigured | recorded_for_test
    attempts: int
    provider_message_id: str | None = None
    http_status: int | None = None
    error_code: str | None = None


def _mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    if not domain:
        return "***"
    prefix = local[:1] or "*"
    return f"{prefix}***@{domain}"


def _build_link(path: str, token: str) -> str:
    base = (current_app.config.get("FRONTEND_BASE_URL") or "http://localhost:5173").rstrip("/")
    query = urllib.parse.urlencode({"token": token})
    return f"{base}{path}?{query}"


def _build_idempotency_key(*, kind: str, recipient: str, raw_token: str) -> str:
    # Hash-derived deterministic key guarantees zero raw tokens or secrets in headers or logs.
    token_digest = hash_token(raw_token)
    return hash_token(f"{kind}:{recipient.strip().lower()}:{token_digest}")


def _format_utc_expiry(expires_at_iso: str) -> str:
    try:
        dt = datetime.fromisoformat(expires_at_iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%B %d, %Y at %H:%M UTC")
    except ValueError:
        return expires_at_iso


def _render_branded_html(
    *,
    heading: str,
    greeting: str,
    intro_html: str,
    reason_text: str,
    cta_label: str,
    action_url: str,
    expiry_text: str,
    footer_note: str,
) -> str:
    escaped_heading = html.escape(heading)
    escaped_greeting = html.escape(greeting)
    escaped_reason = html.escape(reason_text)
    escaped_cta = html.escape(cta_label)
    escaped_url = html.escape(action_url, quote=True)
    escaped_expiry = html.escape(expiry_text)
    escaped_footer = html.escape(footer_note)
    return (
        "<!DOCTYPE html>"
        "<html lang=\"en\">"
        f"<head><meta charset=\"utf-8\"><title>{escaped_heading}</title></head>"
        "<body style=\"margin:0;padding:24px;background-color:#f7f9fb;color:#191c1e;font-family:Arial,Helvetica,sans-serif;\">"
        "<div style=\"max-width:580px;margin:0 auto;background:#ffffff;border:1px solid #d9dfe8;border-radius:8px;overflow:hidden;\">"
        "<div style=\"background:#0037b0;color:#ffffff;padding:18px 24px;\">"
        "<div style=\"font-size:18px;font-weight:700;letter-spacing:0.2px;\">EventSync</div>"
        "<div style=\"font-size:12px;opacity:0.9;margin-top:2px;\">Live Workshop Registration &amp; Attendance</div>"
        "</div>"
        "<div style=\"padding:24px;line-height:1.55;font-size:15px;\">"
        f"<h1 style=\"margin:0 0 12px;font-size:20px;color:#191c1e;\">{escaped_heading}</h1>"
        f"<p style=\"margin:0 0 12px;\">{escaped_greeting}</p>"
        f"<p style=\"margin:0 0 14px;\">{intro_html}</p>"
        f"<p style=\"margin:0 0 18px;color:#44474e;font-size:14px;\">{escaped_reason}</p>"
        "<p style=\"margin:20px 0;\">"
        f"<a href=\"{escaped_url}\" style=\"display:inline-block;background:#0037b0;color:#ffffff;text-decoration:none;font-weight:600;padding:12px 20px;border-radius:6px;\">{escaped_cta}</a>"
        "</p>"
        "<p style=\"margin:16px 0 6px;font-size:13px;color:#44474e;\">"
        "If the button above does not work, copy and paste this link into your browser:"
        "</p>"
        f"<p style=\"margin:0 0 16px;font-size:12px;word-break:break-all;color:#0037b0;\">{escaped_url}</p>"
        f"<p style=\"margin:0 0 12px;font-size:13px;color:#191c1e;\"><strong>Expiration:</strong> {escaped_expiry}</p>"
        f"<p style=\"margin:16px 0 0;font-size:12px;color:#5f6368;border-top:1px solid #eceff4;padding-top:14px;\">{escaped_footer}</p>"
        "</div>"
        "</div>"
        "</body>"
        "</html>"
    )


def _deliver_via_brevo(
    *,
    recipient: str,
    recipient_name: str | None,
    subject: str,
    text_body: str,
    html_body: str,
    idempotency_key: str,
    kind: str,
) -> EmailDeliveryResult:
    """Send transactional email via Brevo HTTP v3 API without logging credentials or tokens."""
    api_key = (current_app.config.get("BREVO_API_KEY") or "").strip()
    sender_email = (current_app.config.get("BREVO_SENDER_EMAIL") or "").strip()
    sender_name = (current_app.config.get("BREVO_SENDER_NAME") or "EventSync").strip() or "EventSync"
    api_url = (current_app.config.get("BREVO_API_URL") or BREVO_EMAIL_ENDPOINT).strip()
    timeout_sec = float(current_app.config.get("BREVO_TIMEOUT_SECONDS") or 10.0)
    max_retries = max(0, int(current_app.config.get("BREVO_MAX_RETRIES") or 0))
    backoff_sec = max(0.0, float(current_app.config.get("BREVO_RETRY_BACKOFF_SECONDS") or 0.0))

    if not api_key or not sender_email:
        logger.warning(
            "Transactional email skipped provider=brevo status=misconfigured kind=%s recipient=%s",
            kind,
            _mask_email(recipient),
        )
        return EmailDeliveryResult(
            provider="brevo",
            accepted=False,
            status="misconfigured",
            attempts=0,
            error_code="EMAIL_PROVIDER_NOT_CONFIGURED",
        )

    recipient_entry: dict[str, str] = {"email": recipient}
    if recipient_name and recipient_name.strip():
        recipient_entry["name"] = recipient_name.strip()

    payload = {
        "sender": {"name": sender_name, "email": sender_email},
        "to": [recipient_entry],
        "subject": subject,
        "htmlContent": html_body,
        "textContent": text_body,
        "tags": [kind],
    }
    headers = {
        "api-key": api_key,
        "accept": "application/json",
        "content-type": "application/json",
        "X-Idempotency-Key": idempotency_key,
    }

    last_result = EmailDeliveryResult(
        provider="brevo",
        accepted=False,
        status="network_error",
        attempts=0,
        error_code="EMAIL_DELIVERY_FAILED",
    )

    for attempt in range(1, max_retries + 2):
        try:
            response = requests.post(
                api_url,
                json=payload,
                headers=headers,
                timeout=timeout_sec,
            )
            status_code = int(response.status_code)
            if 200 <= status_code < 300:
                message_id: str | None = None
                try:
                    body_json = response.json()
                    if isinstance(body_json, dict) and body_json.get("messageId"):
                        message_id = str(body_json["messageId"])
                except ValueError:
                    message_id = None
                logger.info(
                    "Transactional email provider=brevo status=accepted_by_provider kind=%s recipient=%s http_status=%s attempts=%s message_id=%s",
                    kind,
                    _mask_email(recipient),
                    status_code,
                    attempt,
                    message_id or "none",
                )
                return EmailDeliveryResult(
                    provider="brevo",
                    accepted=True,
                    status="accepted_by_provider",
                    attempts=attempt,
                    provider_message_id=message_id,
                    http_status=status_code,
                )

            # Retry ONLY rate limits (429) or transient 5xx responses; fail fast on 4xx rejections (400/401/403).
            is_retryable = status_code == 429 or status_code >= 500
            last_result = EmailDeliveryResult(
                provider="brevo",
                accepted=False,
                status="rejected_by_provider",
                attempts=attempt,
                http_status=status_code,
                error_code="BREVO_UNAUTHORIZED" if status_code in (401, 403) else "BREVO_REJECTED",
            )
            logger.warning(
                "Transactional email failed provider=brevo status=rejected_by_provider kind=%s recipient=%s http_status=%s attempt=%s retryable=%s",
                kind,
                _mask_email(recipient),
                status_code,
                attempt,
                is_retryable,
            )
            if not is_retryable:
                return last_result

        except requests.Timeout:
            last_result = EmailDeliveryResult(
                provider="brevo",
                accepted=False,
                status="timeout",
                attempts=attempt,
                error_code="BREVO_TIMEOUT",
            )
            logger.warning(
                "Transactional email timed out provider=brevo kind=%s recipient=%s attempt=%s",
                kind,
                _mask_email(recipient),
                attempt,
            )
        except requests.RequestException:
            last_result = EmailDeliveryResult(
                provider="brevo",
                accepted=False,
                status="network_error",
                attempts=attempt,
                error_code="BREVO_NETWORK_ERROR",
            )
            logger.warning(
                "Transactional email network error provider=brevo kind=%s recipient=%s attempt=%s",
                kind,
                _mask_email(recipient),
                attempt,
            )

        if attempt <= max_retries and backoff_sec > 0:
            time.sleep(backoff_sec * attempt)

    return last_result


def _deliver_email(
    *,
    recipient: str,
    recipient_name: str | None,
    subject: str,
    text_body: str,
    html_body: str,
    idempotency_key: str,
    metadata: dict[str, Any],
) -> EmailDeliveryResult:
    """Deliver email via Brevo HTTP API or record sanitized test outbox when in offline test mode."""
    kind = str(metadata.get("kind") or "transactional")
    use_http_in_test = bool(current_app.config.get("BREVO_TEST_FORCE_HTTP", False))

    if current_app.config.get("TESTING") and not use_http_in_test:
        outbox = current_app.extensions.setdefault("email_outbox", [])
        outbox.append(
            {
                "provider": "testing_outbox",
                "recipient": recipient,
                "recipient_name": recipient_name,
                "subject": subject,
                "body": text_body,
                "text_body": text_body,
                "html_body": html_body,
                "idempotency_key": idempotency_key,
                **metadata,
            }
        )
        logger.info(
            "Transactional email provider=testing_outbox status=recorded_for_test kind=%s recipient=%s",
            kind,
            _mask_email(recipient),
        )
        return EmailDeliveryResult(
            provider="testing_outbox",
            accepted=True,
            status="recorded_for_test",
            attempts=1,
        )

    return _deliver_via_brevo(
        recipient=recipient,
        recipient_name=recipient_name,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        idempotency_key=idempotency_key,
        kind=kind,
    )


def send_activation_email(
    *,
    recipient: str,
    full_name: str,
    raw_token: str,
    expires_at_iso: str,
) -> EmailDeliveryResult:
    """Send account activation email via Brevo without logging raw tokens or credentials."""
    activation_url = _build_link("/activate", raw_token)
    formatted_expiry = _format_utc_expiry(expires_at_iso)
    clean_name = full_name.strip() or "Participant"
    subject = "Verify your EventSync email address"

    text_body = (
        f"Hello {clean_name},\n\n"
        "You are receiving this email because an EventSync Participant account was registered with this email address.\n"
        "Verify your email address by opening the single-use link below:\n\n"
        f"{activation_url}\n\n"
        f"This link expires on {formatted_expiry}.\n"
        "If you did not create this account, you can safely ignore this message.\n"
    )
    html_body = _render_branded_html(
        heading="Verify Your Email Address",
        greeting=f"Hello {clean_name},",
        intro_html="Thank you for registering with <strong>EventSync</strong>. Please verify your email address to activate your Participant account.",
        reason_text="You received this email because someone registered or requested an email verification link for this address on EventSync.",
        cta_label="Verify Email Address",
        action_url=activation_url,
        expiry_text=f"This single-use verification link expires on {formatted_expiry}.",
        footer_note="If you did not create an EventSync account, no action is needed and you can safely ignore this message.",
    )
    idempotency_key = _build_idempotency_key(
        kind="account_activation",
        recipient=recipient,
        raw_token=raw_token,
    )
    return _deliver_email(
        recipient=recipient,
        recipient_name=clean_name,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        idempotency_key=idempotency_key,
        metadata={
            "kind": "account_activation",
            "token": raw_token,
            "url": activation_url,
            "expires_at": expires_at_iso,
        },
    )


def send_role_invitation_email(
    *,
    recipient: str,
    target_role: str,
    inviter_name: str,
    inviter_role_label: str,
    raw_token: str,
    expires_at_iso: str,
    recipient_name: str | None = None,
) -> EmailDeliveryResult:
    """Send unified Organizer or Volunteer Checker invitation email via Brevo."""
    role_label = "Organizer" if target_role == "organizer" else "Volunteer Checker"
    article_role = "an Organizer" if target_role == "organizer" else "a Volunteer Checker"
    invite_url = _build_link("/invitations/accept", raw_token)
    formatted_expiry = _format_utc_expiry(expires_at_iso)
    greeting = f"Hello {recipient_name.strip()}," if recipient_name and recipient_name.strip() else "Hello,"
    subject = f"Invitation to join EventSync as {article_role}"
    role_context = (
        "create and manage workshop events, sessions, attendance corrections, and volunteers on EventSync"
        if target_role == "organizer"
        else "check in participants and monitor live attendance for assigned EventSync workshop sessions"
    )

    text_body = (
        f"{greeting}\n\n"
        f"{inviter_name} ({inviter_role_label}) invited you to join EventSync as {article_role}.\n"
        f"Reason: Your email address was invited to accept {article_role} responsibilities on EventSync, allowing you to {role_context}.\n\n"
        "Open your personal single-use invitation link to continue:\n\n"
        f"{invite_url}\n\n"
        "How acceptance works:\n"
        "- Already have an EventSync account? Sign in with this email address to add the role to your existing account.\n"
        "- New to EventSync? Create and verify a Participant account using this email address to complete acceptance.\n\n"
        f"This invitation expires on {formatted_expiry}.\n"
    )
    html_body = _render_branded_html(
        heading=f"You're Invited: {role_label}",
        greeting=greeting,
        intro_html=(
            f"<strong>{html.escape(inviter_name)}</strong> ({html.escape(inviter_role_label)}) invited you to join "
            f"<strong>EventSync</strong> as <strong>{html.escape(article_role)}</strong>, allowing you to {html.escape(role_context)}."
        ),
        reason_text=(
            "If you already hold an EventSync account under this email, sign in to add this role. "
            "If you are new to EventSync, create and verify a Participant account first using the same email address."
        ),
        cta_label=f"Accept {role_label} Invitation",
        action_url=invite_url,
        expiry_text=f"This single-use invitation expires on {formatted_expiry}.",
        footer_note="If you were not expecting this EventSync staff invitation, you can safely ignore this email.",
    )
    idempotency_key = _build_idempotency_key(
        kind="role_invitation",
        recipient=recipient,
        raw_token=raw_token,
    )
    return _deliver_email(
        recipient=recipient,
        recipient_name=recipient_name,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        idempotency_key=idempotency_key,
        metadata={
            "kind": "role_invitation",
            "target_role": target_role,
            "token": raw_token,
            "url": invite_url,
            "expires_at": expires_at_iso,
        },
    )


def send_password_reset_email(
    *,
    recipient: str,
    full_name: str,
    raw_token: str,
    expires_at_iso: str,
) -> EmailDeliveryResult:
    """Send single-use password reset link via Brevo without logging raw tokens or credentials."""
    reset_url = _build_link("/reset-password", raw_token)
    formatted_expiry = _format_utc_expiry(expires_at_iso)
    clean_name = full_name.strip() or "EventSync user"
    subject = "Reset your EventSync password"

    text_body = (
        f"Hello {clean_name},\n\n"
        "We received a request to reset the password for your EventSync account.\n"
        "Open the single-use link below to choose a new password:\n\n"
        f"{reset_url}\n\n"
        f"This link expires on {formatted_expiry}.\n"
        "If you did not request a password reset, you can safely ignore this email.\n"
    )
    html_body = _render_branded_html(
        heading="Reset Your Password",
        greeting=f"Hello {clean_name},",
        intro_html="We received a request to reset your <strong>EventSync</strong> account password.",
        reason_text="Use the button below to choose a new password. Existing signed-in sessions will be signed out automatically after the change.",
        cta_label="Reset Password",
        action_url=reset_url,
        expiry_text=f"This single-use reset link expires on {formatted_expiry}.",
        footer_note="If you did not request a password reset, your password has not been changed and you can ignore this email.",
    )
    idempotency_key = _build_idempotency_key(
        kind="password_reset",
        recipient=recipient,
        raw_token=raw_token,
    )
    return _deliver_email(
        recipient=recipient,
        recipient_name=clean_name,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        idempotency_key=idempotency_key,
        metadata={
            "kind": "password_reset",
            "token": raw_token,
            "url": reset_url,
            "expires_at": expires_at_iso,
        },
    )
