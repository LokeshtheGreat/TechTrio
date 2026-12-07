"""Backend services for Email OTP challenges and single-use 2FA recovery codes."""
from datetime import timedelta
import hashlib
import hmac
import logging
import secrets

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils import timezone

from accounts.models import TwoFactorChallenge, TwoFactorRecoveryCode, User
from accounts.session_services import extract_client_ip
from audit.models import AuditLog
from audit.services import record_audit_log, record_failed_audit_log
from core.locks import maintenance_write_transaction

logger = logging.getLogger(__name__)

OTP_DIGIT_LENGTH = 6
RECOVERY_CODE_COUNT = 8
RECOVERY_CODE_LENGTH = 8
# Unambiguous uppercase alphanumeric set excluding 0/O and 1/I.
RECOVERY_CODE_ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'

PURPOSE_LABELS = {
    TwoFactorChallenge.Purpose.LOGIN: 'Sign In Verification',
    TwoFactorChallenge.Purpose.ENROLL: 'Enable Two-Factor Authentication',
    TwoFactorChallenge.Purpose.DISABLE: 'Disable Two-Factor Authentication',
    TwoFactorChallenge.Purpose.REGENERATE: 'Regenerate Recovery Codes',
    TwoFactorChallenge.Purpose.DELETE_ACCOUNT: 'Delete Account Verification',
}


def _get_otp_hmac_key() -> tuple[bytes, bool]:
    """Return a domain-separated HMAC key for Email OTP digests.

    Prefers dedicated EMAIL_OTP_PEPPER. Falls back to domain-separated SECRET_KEY
    only when EMAIL_OTP_PEPPER is blank (for dev/QA convenience) so HMAC is never
    keyed with an empty byte string.
    """
    pepper = (getattr(settings, 'EMAIL_OTP_PEPPER', '') or '').strip()
    if pepper:
        return hashlib.sha256(f'vc-email-otp-pepper-v1:{pepper}'.encode('utf-8')).digest(), False

    secret_key = (getattr(settings, 'SECRET_KEY', '') or '').strip()
    if not secret_key:
        raise ImproperlyConfigured('Either EMAIL_OTP_PEPPER or SECRET_KEY must be configured.')
    return hashlib.sha256(f'vc-email-otp-fallback-v1:{secret_key}'.encode('utf-8')).digest(), True


def generate_email_otp() -> str:
    """Return a cryptographically random zero-padded 6-digit numeric OTP."""
    return f'{secrets.randbelow(1_000_000):0{OTP_DIGIT_LENGTH}d}'


def compute_otp_digest(
    *,
    challenge_id,
    salt: str,
    user_id: int,
    purpose: str,
    raw_code: str,
) -> str:
    """Compute a domain-separated HMAC-SHA256 digest bound to challenge/user/purpose."""
    key, _ = _get_otp_hmac_key()
    message = f'{challenge_id}:{salt}:{user_id}:{purpose}:{(raw_code or "").strip()}'.encode('utf-8')
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def verify_otp_digest(
    *,
    challenge: TwoFactorChallenge,
    raw_code: str,
) -> bool:
    """Constant-time verification of a raw OTP against a TwoFactorChallenge."""
    expected = compute_otp_digest(
        challenge_id=challenge.id,
        salt=challenge.salt,
        user_id=challenge.user_id,
        purpose=challenge.purpose,
        raw_code=raw_code,
    )
    return hmac.compare_digest(expected, challenge.code_hash)


def _otp_settings_values() -> tuple[int, int, int, int]:
    ttl = max(60, int(getattr(settings, 'EMAIL_OTP_TTL_SECONDS', 600)))
    cooldown = max(0, int(getattr(settings, 'EMAIL_OTP_RESEND_COOLDOWN_SECONDS', 60)))
    max_per_hour = max(1, int(getattr(settings, 'EMAIL_OTP_MAX_ISSUES_PER_HOUR', 6)))
    max_attempts = max(1, int(getattr(settings, 'EMAIL_OTP_MAX_ATTEMPTS', 5)))
    return ttl, cooldown, max_per_hour, max_attempts


def get_email_otp_status(
    user: User,
    *,
    purpose: str = TwoFactorChallenge.Purpose.LOGIN,
    now=None,
) -> dict:
    """Inspect Email OTP resend cooldown and hourly flood caps without mutating state."""
    current_ts = now or timezone.now()
    _, cooldown, max_per_hour, _ = _otp_settings_values()

    latest = (
        TwoFactorChallenge.objects.filter(user=user, purpose=purpose)
        .exclude(revoked_at__isnull=False, consumed_at__isnull=True, failed_attempts=0)
        .order_by('-created_at', '-id')
        .first()
    )
    cooldown_remaining = 0
    if latest is not None and cooldown > 0:
        elapsed = (current_ts - latest.created_at).total_seconds()
        if elapsed < cooldown:
            cooldown_remaining = max(1, int(cooldown - elapsed + 0.999))

    hour_ago = current_ts - timedelta(hours=1)
    recent_count = TwoFactorChallenge.objects.filter(
        user=user,
        purpose=purpose,
        created_at__gte=hour_ago,
    ).count()
    hourly_limit_reached = recent_count >= max_per_hour

    return {
        'can_resend': cooldown_remaining == 0 and not hourly_limit_reached,
        'cooldown_remaining_seconds': cooldown_remaining,
        'hourly_limit_reached': hourly_limit_reached,
        'recent_count': recent_count,
    }


def _validate_otp_issue_preconditions(user: User, purpose: str) -> str:
    if not user.is_active or getattr(user, 'is_deleted', False):
        raise ValidationError('Inactive or deleted accounts cannot receive verification codes.')
    cleaned_email = (user.email or '').strip().lower()
    if not cleaned_email:
        raise ValidationError('A valid account email address is required for two-factor verification.')
    if purpose == TwoFactorChallenge.Purpose.ENROLL:
        if not user.is_email_verified:
            raise ValidationError('Verify your email address before enabling email two-factor authentication.')
        if user.is_two_factor_enabled:
            raise ValidationError('Two-factor authentication is already enabled on this account.')
    elif purpose == TwoFactorChallenge.Purpose.DELETE_ACCOUNT:
        if not user.is_email_verified:
            raise ValidationError('A verified email address is required to verify account deletion.')
    elif purpose in (
        TwoFactorChallenge.Purpose.LOGIN,
        TwoFactorChallenge.Purpose.DISABLE,
        TwoFactorChallenge.Purpose.REGENERATE,
    ):
        if not user.is_two_factor_enabled:
            raise ValidationError('Two-factor authentication is not enabled on this account.')
        if purpose == TwoFactorChallenge.Purpose.REGENERATE and not user.is_email_verified:
            raise ValidationError('A verified email address is required to manage recovery codes.')
    else:
        raise ValidationError('Unsupported two-factor verification purpose.')
    return cleaned_email


def issue_and_send_email_otp(
    *,
    user: User,
    purpose: str,
    auth_method: str = TwoFactorChallenge.AuthMethod.SESSION,
    request=None,
    ip_address: str | None = None,
    enforce_cooldown: bool = True,
    now=None,
) -> TwoFactorChallenge:
    """Issue a hashed Email OTP challenge and deliver it outside any DB lock.

    Database rows/locks are committed and released before SMTP/email I/O. If delivery
    fails, the newly created challenge is atomically revoked so no misleading active
    challenge remains usable.
    """
    current_ts = now or timezone.now()
    ttl_seconds, cooldown_seconds, max_per_hour, max_attempts = _otp_settings_values()
    resolved_ip = ip_address if ip_address is not None else extract_client_ip(request)
    raw_code = generate_email_otp()
    salt = secrets.token_hex(16)

    # Transaction 1: Validate limits, revoke stale challenges, and persist new HMAC digest.
    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        recipient_email = _validate_otp_issue_preconditions(locked_user, purpose)

        if enforce_cooldown:
            latest = (
                TwoFactorChallenge.objects.select_for_update()
                .filter(user=locked_user, purpose=purpose)
                .exclude(revoked_at__isnull=False, consumed_at__isnull=True, failed_attempts=0)
                .order_by('-created_at', '-id')
                .first()
            )
            if latest is not None and cooldown_seconds > 0:
                elapsed = (current_ts - latest.created_at).total_seconds()
                if elapsed < cooldown_seconds:
                    wait_seconds = max(1, int(cooldown_seconds - elapsed + 0.999))
                    raise ValidationError(
                        f'Please wait {wait_seconds} seconds before requesting another verification code.'
                    )

        hour_ago = current_ts - timedelta(hours=1)
        recent_count = TwoFactorChallenge.objects.filter(
            user=locked_user,
            purpose=purpose,
            created_at__gte=hour_ago,
        ).count()
        if recent_count >= max_per_hour:
            raise ValidationError(
                'Too many verification code requests in a short period. Please try again later.'
            )

        TwoFactorChallenge.objects.filter(
            user=locked_user,
            purpose=purpose,
            consumed_at__isnull=True,
            revoked_at__isnull=True,
        ).update(revoked_at=current_ts)

        challenge = TwoFactorChallenge(
            user=locked_user,
            purpose=purpose,
            auth_method=auth_method or '',
            salt=salt,
            code_hash='pending',
            failed_attempts=0,
            max_attempts=max_attempts,
            expires_at=current_ts + timedelta(seconds=ttl_seconds),
            ip_address=resolved_ip,
        )
        challenge.code_hash = compute_otp_digest(
            challenge_id=challenge.id,
            salt=salt,
            user_id=locked_user.id,
            purpose=purpose,
            raw_code=raw_code,
        )
        challenge.save()
        if now is not None:
            TwoFactorChallenge.objects.filter(pk=challenge.pk).update(created_at=current_ts)
            challenge.refresh_from_db()

    # Network / Email delivery happens OUTSIDE any DB transaction or advisory lock.
    purpose_label = PURPOSE_LABELS.get(purpose, 'Account Security Verification')
    ttl_minutes = max(1, ttl_seconds // 60)
    subject = render_to_string(
        'emails/two_factor_otp_subject.txt',
        {
            'user': user,
            'otp_code': raw_code,
            'purpose_label': purpose_label,
        },
    ).strip()
    body = render_to_string(
        'emails/two_factor_otp_email.txt',
        {
            'user': user,
            'otp_code': raw_code,
            'purpose_label': purpose_label,
            'ttl_minutes': ttl_minutes,
        },
    )

    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient_email],
            fail_silently=False,
        )
    except Exception as exc:
        logger.warning(
            'Two-factor OTP email delivery failed for user_id=%s purpose=%s (%s).',
            user.id,
            purpose,
            type(exc).__name__,
        )
        fail_ts = now or timezone.now()
        with maintenance_write_transaction():
            locked_challenge = TwoFactorChallenge.objects.select_for_update().filter(
                pk=challenge.pk,
            ).first()
            if locked_challenge and locked_challenge.consumed_at is None and locked_challenge.revoked_at is None:
                locked_challenge.revoked_at = fail_ts
                locked_challenge.save(update_fields=['revoked_at'])
        record_failed_audit_log(
            actor=user,
            action='TWO_FACTOR_OTP_DELIVERY_FAILED',
            entity_type='TwoFactorChallenge',
            entity_id=challenge.id,
            new_state={'purpose': purpose, 'auth_method': auth_method or ''},
            reason=type(exc).__name__,
        )
        raise ValidationError(
            'We could not deliver your verification code right now. Please try again shortly.'
        )

    with maintenance_write_transaction():
        record_audit_log(
            actor=user,
            action='TWO_FACTOR_OTP_SENT',
            entity_type='TwoFactorChallenge',
            entity_id=challenge.id,
            new_state={
                'purpose': purpose,
                'auth_method': auth_method or '',
                'expires_at': challenge.expires_at.isoformat(),
            },
        )

    return challenge


def _verify_email_otp_in_tx(
    *,
    locked_user: User,
    challenge_id,
    raw_code: str,
    expected_purpose: str,
    current_ts,
) -> tuple[TwoFactorChallenge | None, str]:
    """Verify and consume an Email OTP inside an active maintenance_write_transaction.

    Returns ``(challenge, '')`` on success or ``(None, error_message)`` after updating
    attempt/lockout counters so callers can commit failure state cleanly before raising.
    """
    cleaned_code = (raw_code or '').strip()
    challenge = (
        TwoFactorChallenge.objects.select_for_update()
        .filter(pk=challenge_id, user=locked_user)
        .first()
    )
    if (
        challenge is None
        or challenge.purpose != expected_purpose
        or not locked_user.is_active
        or getattr(locked_user, 'is_deleted', False)
    ):
        return None, 'This verification challenge is invalid. Please restart verification.'
    if challenge.consumed_at is not None:
        return None, 'This verification code has already been used. Please request a new code.'
    if challenge.revoked_at is not None:
        return None, 'This verification code is no longer valid. Please request a new code.'
    if challenge.is_expired(now=current_ts):
        challenge.revoked_at = current_ts
        challenge.save(update_fields=['revoked_at'])
        return None, 'This verification code has expired. Please request a new code.'
    if challenge.failed_attempts >= challenge.max_attempts:
        challenge.revoked_at = current_ts
        challenge.save(update_fields=['revoked_at'])
        return None, 'Maximum verification attempts exceeded. Please request a new code.'

    is_valid_format = len(cleaned_code) == OTP_DIGIT_LENGTH and cleaned_code.isdigit()
    if is_valid_format and verify_otp_digest(challenge=challenge, raw_code=cleaned_code):
        challenge.consumed_at = current_ts
        challenge.save(update_fields=['consumed_at'])
        record_audit_log(
            actor=locked_user,
            action='TWO_FACTOR_OTP_VERIFIED',
            entity_type='TwoFactorChallenge',
            entity_id=challenge.id,
            new_state={
                'purpose': challenge.purpose,
                'auth_method': challenge.auth_method,
            },
        )
        return challenge, ''

    challenge.failed_attempts += 1
    update_fields = ['failed_attempts']
    locked_out = challenge.failed_attempts >= challenge.max_attempts
    if locked_out:
        challenge.revoked_at = current_ts
        update_fields.append('revoked_at')
    challenge.save(update_fields=update_fields)
    record_audit_log(
        actor=locked_user,
        action='TWO_FACTOR_OTP_LOCKED' if locked_out else 'TWO_FACTOR_OTP_FAILED',
        entity_type='TwoFactorChallenge',
        entity_id=challenge.id,
        new_state={
            'purpose': challenge.purpose,
            'failed_attempts': challenge.failed_attempts,
            'max_attempts': challenge.max_attempts,
        },
        result=AuditLog.Result.FAILURE,
    )
    if locked_out:
        return None, 'Too many incorrect verification attempts. Please request a new code.'
    remaining = challenge.max_attempts - challenge.failed_attempts
    return None, (
        f'Invalid verification code. {remaining} '
        f'attempt{"s" if remaining != 1 else ""} remaining.'
    )


def verify_email_otp_challenge(
    *,
    challenge_id,
    user: User,
    raw_code: str,
    expected_purpose: str,
    now=None,
) -> TwoFactorChallenge:
    """Verify and consume a single-use Email OTP atomically under select_for_update.

    Failed-attempt increments and lockout revocations are committed cleanly before
    raising ValidationError to the caller.
    """
    current_ts = now or timezone.now()
    error_message = ''
    verified_challenge = None

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        verified_challenge, error_message = _verify_email_otp_in_tx(
            locked_user=locked_user,
            challenge_id=challenge_id,
            raw_code=raw_code,
            expected_purpose=expected_purpose,
            current_ts=current_ts,
        )

    if error_message:
        raise ValidationError(error_message)
    return verified_challenge


def normalize_recovery_code(raw_code: str) -> str:
    """Normalize human-entered recovery codes by removing spaces/hyphens and uppercasing."""
    cleaned = ''.join(ch for ch in (raw_code or '').upper() if ch.isalnum())
    return cleaned


def _format_recovery_code() -> str:
    raw = ''.join(secrets.choice(RECOVERY_CODE_ALPHABET) for _ in range(RECOVERY_CODE_LENGTH))
    return f'{raw[:4]}-{raw[4:]}'


def _generate_recovery_codes_with_audit(
    *,
    locked_user: User,
    actor: User | None,
    plaintext_codes: list[str],
    reason: str,
    current_ts,
):
    """Invalidate unused recovery codes, store hashed replacements, and return (codes, audit_entry)."""
    if not locked_user.is_active:
        raise ValidationError('Inactive accounts cannot manage recovery codes.')

    revoked_prior = TwoFactorRecoveryCode.objects.filter(
        user=locked_user,
        used_at__isnull=True,
    ).update(used_at=current_ts)

    objs = [
        TwoFactorRecoveryCode(
            user=locked_user,
            code_hash=make_password(normalize_recovery_code(code)),
        )
        for code in plaintext_codes
    ]
    TwoFactorRecoveryCode.objects.bulk_create(objs)

    audit_entry = record_audit_log(
        actor=actor or locked_user,
        action='TWO_FACTOR_RECOVERY_CODES_GENERATED',
        entity_type='User',
        entity_id=locked_user.id,
        new_state={
            'count': len(plaintext_codes),
            'revoked_prior_count': revoked_prior,
            'reason': reason,
        },
    )
    return plaintext_codes, audit_entry


def _generate_recovery_codes_in_tx(
    *,
    locked_user: User,
    actor: User | None,
    plaintext_codes: list[str],
    reason: str,
    current_ts,
) -> list[str]:
    """Invalidate unused recovery codes and store hashed replacements inside an active lock."""
    codes, _ = _generate_recovery_codes_with_audit(
        locked_user=locked_user,
        actor=actor,
        plaintext_codes=plaintext_codes,
        reason=reason,
        current_ts=current_ts,
    )
    return codes


def generate_recovery_codes_for_user(
    *,
    user: User,
    actor: User | None = None,
    count: int = RECOVERY_CODE_COUNT,
    reason: str = 'generated',
    now=None,
) -> list[str]:
    """Generate a fresh set of hashed backup recovery codes, invalidating prior unused codes."""
    current_ts = now or timezone.now()
    plaintext_codes = [_format_recovery_code() for _ in range(max(1, count))]

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        return _generate_recovery_codes_in_tx(
            locked_user=locked_user,
            actor=actor,
            plaintext_codes=plaintext_codes,
            reason=reason,
            current_ts=current_ts,
        )


def _verify_recovery_code_in_tx(
    *,
    locked_user: User,
    raw_code: str,
    current_ts,
) -> tuple[TwoFactorRecoveryCode | None, str]:
    """Verify and consume one unused recovery code inside an active maintenance_write_transaction."""
    window_seconds = max(60, int(getattr(settings, 'RECOVERY_CODE_WINDOW_SECONDS', 900)))
    max_failed_in_window = max(1, int(getattr(settings, 'RECOVERY_CODE_MAX_ATTEMPTS_PER_WINDOW', 5)))
    window_start = current_ts - timedelta(seconds=window_seconds)
    normalized = normalize_recovery_code(raw_code)

    if (
        not locked_user.is_active
        or getattr(locked_user, 'is_deleted', False)
        or not locked_user.is_two_factor_enabled
    ):
        return None, 'Invalid or already used recovery code.'

    recent_failures = AuditLog.objects.filter(
        actor=locked_user,
        action='TWO_FACTOR_RECOVERY_CODE_FAILED',
        result=AuditLog.Result.FAILURE,
        timestamp__gte=window_start,
    ).count()
    if recent_failures >= max_failed_in_window:
        record_audit_log(
            actor=locked_user,
            action='TWO_FACTOR_RECOVERY_CODE_RATE_LIMITED',
            entity_type='User',
            entity_id=locked_user.id,
            new_state={'window_seconds': window_seconds, 'recent_failures': recent_failures},
            result=AuditLog.Result.FAILURE,
        )
        return None, 'Too many failed recovery code attempts. Please wait 15 minutes before trying again.'

    if not normalized:
        record_audit_log(
            actor=locked_user,
            action='TWO_FACTOR_RECOVERY_CODE_FAILED',
            entity_type='User',
            entity_id=locked_user.id,
            result=AuditLog.Result.FAILURE,
        )
        return None, 'Please enter a valid recovery code.'

    candidates = list(
        TwoFactorRecoveryCode.objects.select_for_update()
        .filter(user=locked_user, used_at__isnull=True)
        .order_by('created_at', 'id')
    )
    for candidate in candidates:
        if check_password(normalized, candidate.code_hash):
            candidate.used_at = current_ts
            candidate.save(update_fields=['used_at'])
            remaining_count = max(0, len(candidates) - 1)
            record_audit_log(
                actor=locked_user,
                action='TWO_FACTOR_RECOVERY_CODE_USED',
                entity_type='TwoFactorRecoveryCode',
                entity_id=candidate.id,
                new_state={'remaining_codes_count': remaining_count},
            )
            return candidate, ''

    record_audit_log(
        actor=locked_user,
        action='TWO_FACTOR_RECOVERY_CODE_FAILED',
        entity_type='User',
        entity_id=locked_user.id,
        result=AuditLog.Result.FAILURE,
    )
    return None, 'Invalid or already used recovery code.'


def verify_and_consume_recovery_code(
    *,
    user: User,
    raw_code: str,
    now=None,
) -> TwoFactorRecoveryCode:
    """Atomically verify and consume one unused recovery code for the given User.

    Enforces a cross-challenge sliding-window failure limit using append-only AuditLog
    rows so recovery codes cannot be brute-forced across repeated login attempts.
    """
    current_ts = now or timezone.now()
    matched_code = None
    error_message = ''

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        matched_code, error_message = _verify_recovery_code_in_tx(
            locked_user=locked_user,
            raw_code=raw_code,
            current_ts=current_ts,
        )

    if error_message or matched_code is None:
        raise ValidationError(error_message or 'Invalid or already used recovery code.')
    return matched_code


def revoke_two_factor_challenge(*, challenge_id, user: User, now=None) -> bool:
    """Revoke an outstanding unconsumed TwoFactorChallenge safely."""
    current_ts = now or timezone.now()
    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        challenge = (
            TwoFactorChallenge.objects.select_for_update()
            .filter(pk=challenge_id, user=locked_user, consumed_at__isnull=True, revoked_at__isnull=True)
            .first()
        )
        if challenge is None:
            return False
        challenge.revoked_at = current_ts
        challenge.save(update_fields=['revoked_at'])
        return True


def send_recovery_login_notification_email(
    *,
    user: User,
    remaining_codes_count: int,
    device_label: str = '',
    now=None,
) -> bool:
    """Notify user via email whenever a single-use backup recovery code completes sign-in."""
    recipient = (user.email or '').strip().lower()
    if not recipient:
        return False

    occurred_at = now or timezone.now()
    subject = render_to_string(
        'emails/two_factor_recovery_alert_subject.txt',
        {'user': user},
    ).strip()
    body = render_to_string(
        'emails/two_factor_recovery_alert_email.txt',
        {
            'user': user,
            'remaining_codes_count': remaining_codes_count,
            'device_label': device_label or 'Unknown device',
            'occurred_at': occurred_at,
        },
    )
    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient],
            fail_silently=False,
        )
        return True
    except Exception as exc:
        logger.warning(
            'Recovery code login alert email failed for user_id=%s (%s).',
            user.id,
            type(exc).__name__,
        )
        return False


def get_remaining_recovery_code_count(user: User) -> int:
    """Return count of unused backup recovery codes for the user."""
    return TwoFactorRecoveryCode.objects.filter(user=user, used_at__isnull=True).count()


def enable_two_factor_after_otp(
    *,
    user: User,
    challenge_id,
    raw_code: str,
    actor: User | None = None,
    now=None,
) -> list[str]:
    """Atomically verify ENROLL OTP, enable 2FA, and create initial recovery codes under one lock."""
    current_ts = now or timezone.now()
    plaintext_codes = [_format_recovery_code() for _ in range(RECOVERY_CODE_COUNT)]
    error_message = ''

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        _, error_message = _verify_email_otp_in_tx(
            locked_user=locked_user,
            challenge_id=challenge_id,
            raw_code=raw_code,
            expected_purpose=TwoFactorChallenge.Purpose.ENROLL,
            current_ts=current_ts,
        )
        if not error_message:
            if not locked_user.is_active:
                raise ValidationError('Inactive accounts cannot enable two-factor authentication.')
            if not locked_user.is_email_verified:
                raise ValidationError('Verify your email address before enabling two-factor authentication.')
            if locked_user.is_two_factor_enabled:
                raise ValidationError('Two-factor authentication is already enabled on this account.')

            locked_user.is_two_factor_enabled = True
            locked_user.two_factor_enabled_at = current_ts
            locked_user.two_factor_method = User.TwoFactorMethod.EMAIL_OTP
            locked_user.save(
                update_fields=[
                    'is_two_factor_enabled',
                    'two_factor_enabled_at',
                    'two_factor_method',
                    'updated_at',
                ]
            )
            audit_entry = record_audit_log(
                actor=actor or locked_user,
                action='TWO_FACTOR_ENABLED',
                entity_type='User',
                entity_id=locked_user.id,
                previous_state={'is_two_factor_enabled': False},
                new_state={
                    'is_two_factor_enabled': True,
                    'two_factor_method': locked_user.two_factor_method,
                },
            )
            _generate_recovery_codes_in_tx(
                locked_user=locked_user,
                actor=actor or locked_user,
                plaintext_codes=plaintext_codes,
                reason='initial_enrollment',
                current_ts=current_ts,
            )
            from shifts.notification_services import notify_security_event

            notify_security_event(
                user=locked_user,
                title='Two-factor authentication enabled',
                message='Email-based two-factor authentication was enabled on your account.',
                audit_log=audit_entry,
                now=current_ts,
            )

    if error_message:
        raise ValidationError(error_message)
    return plaintext_codes


def disable_two_factor_for_user(
    *,
    user: User,
    verification_mode: str = 'otp',
    challenge_id=None,
    otp_code: str = '',
    recovery_code: str = '',
    actor: User | None = None,
    reason: str = 'user_disabled',
    now=None,
) -> None:
    """Atomically verify second-factor proof and disable 2FA, revoking challenges and codes."""
    current_ts = now or timezone.now()
    mode = (verification_mode or 'otp').strip().lower()
    if mode not in ('otp', 'recovery'):
        raise ValidationError('Unsupported verification mode.')
    if mode == 'otp' and not challenge_id:
        raise ValidationError('A verification challenge is required to disable two-factor authentication.')

    error_message = ''
    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        if mode == 'recovery':
            _, error_message = _verify_recovery_code_in_tx(
                locked_user=locked_user,
                raw_code=recovery_code,
                current_ts=current_ts,
            )
        else:
            _, error_message = _verify_email_otp_in_tx(
                locked_user=locked_user,
                challenge_id=challenge_id,
                raw_code=otp_code,
                expected_purpose=TwoFactorChallenge.Purpose.DISABLE,
                current_ts=current_ts,
            )

        if not error_message:
            if not locked_user.is_two_factor_enabled:
                raise ValidationError('Two-factor authentication is not enabled on this account.')

            locked_user.is_two_factor_enabled = False
            locked_user.two_factor_enabled_at = None
            locked_user.save(
                update_fields=[
                    'is_two_factor_enabled',
                    'two_factor_enabled_at',
                    'updated_at',
                ]
            )
            revoked_challenges = TwoFactorChallenge.objects.filter(
                user=locked_user,
                consumed_at__isnull=True,
                revoked_at__isnull=True,
            ).update(revoked_at=current_ts)
            revoked_codes = TwoFactorRecoveryCode.objects.filter(
                user=locked_user,
                used_at__isnull=True,
            ).update(used_at=current_ts)

            audit_entry = record_audit_log(
                actor=actor or locked_user,
                action='TWO_FACTOR_DISABLED',
                entity_type='User',
                entity_id=locked_user.id,
                previous_state={'is_two_factor_enabled': True},
                new_state={
                    'is_two_factor_enabled': False,
                    'verification_mode': mode,
                    'revoked_challenges_count': revoked_challenges,
                    'revoked_recovery_codes_count': revoked_codes,
                },
                reason=(reason or '')[:200],
            )
            from shifts.notification_services import notify_security_event

            notify_security_event(
                user=locked_user,
                title='Two-factor authentication disabled',
                message='Two-factor authentication was disabled on your account.',
                audit_log=audit_entry,
                now=current_ts,
            )

    if error_message:
        raise ValidationError(error_message)


def regenerate_recovery_codes_after_otp(
    *,
    user: User,
    challenge_id,
    raw_code: str,
    actor: User | None = None,
    now=None,
) -> list[str]:
    """Atomically verify REGENERATE OTP, revoke old codes, and generate 8 new codes."""
    current_ts = now or timezone.now()
    plaintext_codes = [_format_recovery_code() for _ in range(RECOVERY_CODE_COUNT)]
    error_message = ''

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        _, error_message = _verify_email_otp_in_tx(
            locked_user=locked_user,
            challenge_id=challenge_id,
            raw_code=raw_code,
            expected_purpose=TwoFactorChallenge.Purpose.REGENERATE,
            current_ts=current_ts,
        )
        if not error_message:
            if not locked_user.is_active:
                raise ValidationError('Inactive accounts cannot regenerate recovery codes.')
            if not locked_user.is_email_verified:
                raise ValidationError('A verified email address is required to manage recovery codes.')
            if not locked_user.is_two_factor_enabled:
                raise ValidationError('Two-factor authentication must be enabled to regenerate recovery codes.')

            _, audit_entry = _generate_recovery_codes_with_audit(
                locked_user=locked_user,
                actor=actor or locked_user,
                plaintext_codes=plaintext_codes,
                reason='user_regenerated',
                current_ts=current_ts,
            )
            from shifts.notification_services import notify_security_event

            notify_security_event(
                user=locked_user,
                title='2FA recovery codes regenerated',
                message=(
                    'A new set of two-factor recovery codes was generated and previous codes were invalidated.'
                ),
                audit_log=audit_entry,
                now=current_ts,
            )

    if error_message:
        raise ValidationError(error_message)
    return plaintext_codes
