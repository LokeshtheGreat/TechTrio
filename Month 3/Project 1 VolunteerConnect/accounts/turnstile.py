"""Centralized Cloudflare Turnstile server-side validation service."""
import logging

from django.conf import settings
from django.core.exceptions import ValidationError
import requests

logger = logging.getLogger(__name__)

DEFAULT_TURNSTILE_VERIFY_URL = 'https://challenges.cloudflare.com/turnstile/v0/siteverify'


def is_turnstile_enabled() -> bool:
    """Return True when Cloudflare Turnstile enforcement is turned on in settings."""
    return bool(getattr(settings, 'TURNSTILE_ENABLED', False))


def is_turnstile_configured() -> bool:
    """Return True when Turnstile is enabled AND both site key and secret key are set."""
    if not is_turnstile_enabled():
        return False
    site_key = (getattr(settings, 'TURNSTILE_SITE_KEY', '') or '').strip()
    secret_key = (getattr(settings, 'TURNSTILE_SECRET_KEY', '') or '').strip()
    return bool(site_key and secret_key)


def _allowed_expected_hostnames(explicit_hostname: str | None) -> list[str]:
    raw = (
        explicit_hostname
        if explicit_hostname is not None
        else (getattr(settings, 'TURNSTILE_EXPECTED_HOSTNAME', '') or '')
    )
    return [part.strip().lower() for part in raw.split(',') if part.strip()]


def _extract_remote_ip(request) -> str | None:
    if request is None:
        return None
    meta = getattr(request, 'META', {}) or {}
    remote_addr = (meta.get('REMOTE_ADDR') or '').strip()
    return remote_addr or None


def verify_turnstile_token(
    *,
    request=None,
    token: str | None = None,
    expected_action: str = '',
    expected_hostname: str | None = None,
) -> dict:
    """Validate a Turnstile response token via Cloudflare Siteverify API.

    Fails closed whenever Turnstile is enabled and validation cannot be completed.
    Never logs secret keys, raw tokens, or sensitive provider payloads.
    """
    if not is_turnstile_enabled():
        return {'verified': True, 'disabled': True}

    site_key = (getattr(settings, 'TURNSTILE_SITE_KEY', '') or '').strip()
    secret_key = (getattr(settings, 'TURNSTILE_SECRET_KEY', '') or '').strip()
    if not site_key or not secret_key:
        logger.warning('Turnstile is enabled but site key or secret key is missing.')
        raise ValidationError(
            'Security verification is temporarily unavailable. Please try again later.'
        )

    raw_token = token if token is not None else (
        request.POST.get('cf-turnstile-response', '') if request is not None else ''
    )
    cleaned_token = (raw_token or '').strip()
    if not cleaned_token or len(cleaned_token) > 2048:
        raise ValidationError('Please complete the security verification challenge and try again.')

    verify_url = (
        getattr(settings, 'TURNSTILE_VERIFY_URL', DEFAULT_TURNSTILE_VERIFY_URL)
        or DEFAULT_TURNSTILE_VERIFY_URL
    ).strip()
    timeout_seconds = max(1, int(getattr(settings, 'TURNSTILE_TIMEOUT_SECONDS', 5)))

    form_data = {
        'secret': secret_key,
        'response': cleaned_token,
    }
    remote_ip = _extract_remote_ip(request)
    if remote_ip:
        form_data['remoteip'] = remote_ip

    try:
        response = requests.post(verify_url, data=form_data, timeout=timeout_seconds)
    except requests.Timeout:
        logger.warning('Turnstile verification timed out.')
        raise ValidationError(
            'Security verification timed out. Please refresh the challenge and try again.'
        )
    except requests.RequestException as exc:
        logger.warning('Turnstile verification request failed (%s).', type(exc).__name__)
        raise ValidationError(
            'Security verification could not be completed. Please try again.'
        )

    if response.status_code != 200:
        logger.warning('Turnstile Siteverify returned unexpected HTTP status %s.', response.status_code)
        raise ValidationError(
            'Security verification service returned an invalid response. Please try again.'
        )

    try:
        payload = response.json()
    except ValueError:
        logger.warning('Turnstile Siteverify returned non-JSON payload.')
        raise ValidationError(
            'Security verification returned an unreadable response. Please try again.'
        )

    if not isinstance(payload, dict) or not isinstance(payload.get('success'), bool):
        logger.warning('Turnstile Siteverify returned a malformed response structure.')
        raise ValidationError(
            'Security verification response could not be validated. Please try again.'
        )

    if payload.get('success') is not True:
        raw_codes = payload.get('error-codes')
        safe_codes = (
            [str(c) for c in raw_codes if isinstance(c, str)][:5]
            if isinstance(raw_codes, list)
            else []
        )
        logger.warning('Turnstile verification rejected by provider (codes=%s).', safe_codes)
        if 'timeout-or-duplicate' in safe_codes:
            raise ValidationError(
                'Your security verification expired or was already used. Please complete the check again.'
            )
        raise ValidationError(
            'Security verification failed. Please complete the challenge again.'
        )

    # Validate returned sitekey if provider/metadata includes it
    returned_sitekey = payload.get('sitekey')
    if not returned_sitekey and isinstance(payload.get('metadata'), dict):
        returned_sitekey = payload['metadata'].get('sitekey')
    if returned_sitekey and str(returned_sitekey).strip() != site_key:
        logger.warning('Turnstile Siteverify returned mismatched sitekey.')
        raise ValidationError('Security verification could not be matched to this site.')

    # Validate expected hostname when configured
    allowed_hosts = _allowed_expected_hostnames(expected_hostname)
    returned_hostname = (payload.get('hostname') or '').strip().lower()
    if allowed_hosts and returned_hostname not in allowed_hosts:
        logger.warning('Turnstile Siteverify hostname mismatch.')
        raise ValidationError('Security verification hostname mismatch. Please try again.')

    # Validate expected action when specified
    if expected_action:
        returned_action = (payload.get('action') or '').strip()
        if returned_action != expected_action:
            logger.warning('Turnstile Siteverify action mismatch.')
            raise ValidationError('Security verification action mismatch. Please try again.')

    return {
        'verified': True,
        'hostname': returned_hostname,
        'action': (payload.get('action') or '').strip(),
    }
