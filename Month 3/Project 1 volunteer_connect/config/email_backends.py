"""Brevo transactional email backend (HTTPS API) for Django.

Drop-in transport for ``django.core.mail``: every ``EmailMessage`` is posted to
Brevo's v3/smtp/email endpoint. Django's ``send_messages()`` return-count and
``fail_silently`` semantics are preserved, and no SMTP fallback is ever used.

Only plain-text messages are supported. Attachments, alternative parts and
custom headers are rejected explicitly instead of being silently dropped.
"""
import logging
from email.utils import parseaddr

import requests
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)

DEFAULT_BREVO_API_URL = 'https://api.brevo.com/v3/smtp/email'
DEFAULT_BREVO_TIMEOUT_SECONDS = 10
SUCCESS_STATUS_CODES = frozenset({200, 201, 202})


class BrevoEmailError(Exception):
    """Raised when Brevo does not accept a message for delivery."""


def _setting_text(name: str, default: str = '') -> str:
    """Return a stripped string setting, tolerating None."""
    return str(getattr(settings, name, default) or '').strip()


def _address_object(raw_address: str, *, role: str) -> dict:
    """Convert a Django address string into Brevo's {email, name} object."""
    display_name, email_address = parseaddr(str(raw_address or '').strip())
    if not email_address:
        raise BrevoEmailError(f'Invalid {role} address supplied for Brevo delivery.')
    payload = {'email': email_address}
    if display_name:
        payload['name'] = display_name
    return payload


def _address_objects(addresses, *, role: str) -> list:
    """Convert an iterable of Django address strings, skipping blank entries."""
    objects = []
    for address in addresses or ():
        if not str(address or '').strip():
            continue
        objects.append(_address_object(address, role=role))
    return objects


class BrevoEmailBackend(BaseEmailBackend):
    """Send Django email messages through Brevo's transactional HTTPS API."""

    def __init__(self, fail_silently: bool = False, **kwargs):
        super().__init__(fail_silently=fail_silently)
        self.api_key = _setting_text('BREVO_API_KEY')
        self.api_url = _setting_text('BREVO_API_URL') or DEFAULT_BREVO_API_URL
        self.timeout = self._resolve_timeout()

    @staticmethod
    def _resolve_timeout() -> int:
        raw_timeout = getattr(settings, 'BREVO_TIMEOUT_SECONDS', None)
        if raw_timeout in (None, ''):
            raw_timeout = getattr(settings, 'EMAIL_TIMEOUT', DEFAULT_BREVO_TIMEOUT_SECONDS)
        try:
            timeout = int(raw_timeout)
        except (TypeError, ValueError):
            return DEFAULT_BREVO_TIMEOUT_SECONDS
        return max(1, timeout)

    # -- Django backend interface -------------------------------------------

    def send_messages(self, email_messages) -> int:
        """Return the number of messages Brevo accepted for delivery."""
        if not email_messages:
            return 0

        sent_count = 0
        for message in email_messages:
            if self._send_message(message):
                sent_count += 1
        return sent_count

    # -- delivery ------------------------------------------------------------

    def _send_message(self, message) -> bool:
        """Deliver one message; return True only when Brevo accepted it."""
        try:
            payload = self._build_payload(message)
            response = self._post(payload)
            self._validate_response(response)
        except BrevoEmailError as exc:
            return self._handle_failure(exc)
        except requests.Timeout:
            return self._handle_failure(
                BrevoEmailError('Brevo transactional email request timed out.')
            )
        except requests.RequestException as exc:
            # Never surface the URL query, headers or body; the class name is enough.
            return self._handle_failure(
                BrevoEmailError(
                    f'Brevo transactional email request failed ({type(exc).__name__}).'
                )
            )
        except Exception as exc:  # defensive: malformed message objects
            return self._handle_failure(
                BrevoEmailError(
                    f'Brevo transactional email could not be prepared ({type(exc).__name__}).'
                )
            )
        return True

    def _post(self, payload: dict):
        if not self.api_key:
            raise BrevoEmailError('Brevo API key is not configured.')
        return requests.post(
            self.api_url,
            json=payload,
            headers={
                'api-key': self.api_key,
                'accept': 'application/json',
                'content-type': 'application/json',
            },
            timeout=self.timeout,
        )

    def _validate_response(self, response) -> None:
        status_code = getattr(response, 'status_code', None)
        if status_code not in SUCCESS_STATUS_CODES:
            raise BrevoEmailError(
                f'Brevo transactional email was rejected (HTTP {status_code}).'
            )

        try:
            body = response.json()
        except ValueError:
            raise BrevoEmailError(
                'Brevo transactional email returned an unreadable response.'
            )

        if not isinstance(body, dict):
            raise BrevoEmailError(
                'Brevo transactional email returned an unexpected response shape.'
            )

        message_id = body.get('messageId')
        message_ids = body.get('messageIds')
        accepted = (
            isinstance(message_id, str) and bool(message_id.strip())
        ) or (
            isinstance(message_ids, list)
            and bool(message_ids)
            and all(isinstance(item, str) and item.strip() for item in message_ids)
        )
        if not accepted:
            raise BrevoEmailError(
                'Brevo transactional email response did not confirm a message identifier.'
            )

    def _handle_failure(self, exc: BrevoEmailError) -> bool:
        """Log sanitized diagnostics and honour fail_silently."""
        # Deliberately excludes API key, body, subject, OTP/token values, recipients.
        logger.warning('Brevo transactional email delivery failed (%s).', exc)
        if not self.fail_silently:
            raise exc
        return False

    # -- payload -------------------------------------------------------------

    def _build_payload(self, message) -> dict:
        if getattr(message, 'attachments', None):
            raise BrevoEmailError(
                'BrevoEmailBackend does not support attachments; none were sent.'
            )
        if getattr(message, 'alternatives', None):
            raise BrevoEmailError(
                'BrevoEmailBackend does not support alternative content parts; message was not sent.'
            )
        if getattr(message, 'extra_headers', None):
            raise BrevoEmailError(
                'BrevoEmailBackend does not support extra headers; message was not sent.'
            )

        subject = str(getattr(message, 'subject', '') or '').strip()
        if not subject:
            raise BrevoEmailError('Brevo requires a non-empty email subject.')

        body = getattr(message, 'body', '')
        if not isinstance(body, str) or not body.strip():
            raise BrevoEmailError('Brevo requires a non-empty plain-text email body.')

        sender = _address_object(
            getattr(message, 'from_email', '') or _setting_text('DEFAULT_FROM_EMAIL'),
            role='sender',
        )

        to_recipients = _address_objects(getattr(message, 'to', None), role='recipient')
        cc_recipients = _address_objects(getattr(message, 'cc', None), role='cc')
        bcc_recipients = _address_objects(getattr(message, 'bcc', None), role='bcc')
        if not (to_recipients or cc_recipients or bcc_recipients):
            raise BrevoEmailError('At least one email recipient is required.')

        payload = {
            'sender': sender,
            'subject': subject,
            'textContent': body,
        }
        if to_recipients:
            payload['to'] = to_recipients
        if cc_recipients:
            payload['cc'] = cc_recipients
        if bcc_recipients:
            payload['bcc'] = bcc_recipients

        reply_to = _address_objects(getattr(message, 'reply_to', None), role='reply-to')
        if len(reply_to) > 1:
            raise BrevoEmailError(
                'Brevo accepts at most one reply-to address; message was not sent.'
            )
        if reply_to:
            payload['replyTo'] = reply_to[0]

        return payload
