"""Backend session-tracking and revocation services using HMAC-hashed session keys."""
from datetime import timedelta
import hashlib
import hmac
import ipaddress

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.utils import timezone

from accounts.models import User, UserSession
from audit.services import record_audit_log
from core.locks import maintenance_write_transaction


def _get_session_hmac_key() -> bytes:
    """Return domain-separated HMAC key derived from SECRET_KEY for session-key hashing."""
    secret_key = (getattr(settings, 'SECRET_KEY', '') or '').strip()
    if not secret_key:
        raise ImproperlyConfigured('SECRET_KEY must be configured for session tracking.')
    return hashlib.sha256(f'vc-user-session-v1:{secret_key}'.encode('utf-8')).digest()


def hash_session_key(raw_session_key: str) -> str:
    """Return deterministic domain-separated HMAC-SHA256 hex digest of a Django session key."""
    cleaned = (raw_session_key or '').strip()
    if not cleaned:
        raise ValidationError('A non-empty session key is required.')
    return hmac.new(_get_session_hmac_key(), cleaned.encode('utf-8'), hashlib.sha256).hexdigest()


def parse_device_label(user_agent: str | None) -> str:
    """Parse HTTP User-Agent into a concise, sanitized 'Browser on OS' label."""
    raw = (user_agent or '')[:512]
    cleaned = ''.join(ch for ch in raw if ch >= ' ' and ch != '\x7f').strip()
    if not cleaned:
        return 'Unknown device'

    lower = cleaned.lower()
    if 'edg/' in lower or 'edge/' in lower:
        browser = 'Microsoft Edge'
    elif 'opr/' in lower or 'opera' in lower:
        browser = 'Opera'
    elif 'firefox/' in lower or 'fxios/' in lower:
        browser = 'Firefox'
    elif 'chrome/' in lower or 'crios/' in lower:
        browser = 'Chrome'
    elif 'safari/' in lower:
        browser = 'Safari'
    elif 'curl/' in lower or 'python-requests' in lower:
        browser = 'Automated Client'
    else:
        browser = 'Web Browser'

    if 'iphone' in lower or 'ipad' in lower or 'ipod' in lower:
        os_name = 'iOS'
    elif 'android' in lower:
        os_name = 'Android'
    elif 'windows' in lower:
        os_name = 'Windows'
    elif 'mac os x' in lower or 'macintosh' in lower:
        os_name = 'macOS'
    elif 'linux' in lower:
        os_name = 'Linux'
    else:
        os_name = ''

    label = f'{browser} on {os_name}' if os_name else browser
    return label[:120]


def extract_client_ip(request) -> str | None:
    """Safely extract validated REMOTE_ADDR IP string from request metadata."""
    if request is None:
        return None
    meta = getattr(request, 'META', {}) or {}
    raw_ip = (meta.get('REMOTE_ADDR') or '').strip()
    if not raw_ip:
        return None
    try:
        ipaddress.ip_address(raw_ip)
    except ValueError:
        return None
    return raw_ip


def create_or_update_user_session(
    *,
    user: User,
    raw_session_key: str,
    login_method: str = UserSession.LoginMethod.PASSWORD,
    request=None,
    device_label: str | None = None,
    ip_address: str | None = None,
    expires_at=None,
    record_audit: bool = True,
    now=None,
) -> UserSession:
    """Create or refresh a UserSession record storing only the HMAC hash of the session key."""
    current_ts = now or timezone.now()
    session_hash = hash_session_key(raw_session_key)
    ttl_seconds = max(60, int(getattr(settings, 'SESSION_COOKIE_AGE', 86400)))
    resolved_expiry = expires_at or (current_ts + timedelta(seconds=ttl_seconds))

    if device_label is not None:
        resolved_device = device_label[:120]
    elif request is not None:
        resolved_device = parse_device_label((getattr(request, 'META', {}) or {}).get('HTTP_USER_AGENT'))
    else:
        resolved_device = 'Unknown device'

    resolved_ip = ip_address if ip_address is not None else extract_client_ip(request)

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        existing = (
            UserSession.objects.select_for_update()
            .filter(session_key_hash=session_hash)
            .first()
        )
        if existing is not None:
            if existing.user_id != locked_user.id:
                raise PermissionDenied('Session identifier belongs to another account.')
            if existing.revoked_at is not None:
                raise ValidationError('This session has been revoked and cannot be resumed.')
            existing.last_seen_at = current_ts
            existing.expires_at = resolved_expiry
            existing.device_label = resolved_device or existing.device_label
            existing.ip_address = resolved_ip if resolved_ip is not None else existing.ip_address
            existing.save(update_fields=['last_seen_at', 'expires_at', 'device_label', 'ip_address'])
            return existing

        session_obj = UserSession.objects.create(
            user=locked_user,
            session_key_hash=session_hash,
            login_method=login_method,
            device_label=resolved_device,
            ip_address=resolved_ip,
            last_seen_at=current_ts,
            expires_at=resolved_expiry,
        )
        if record_audit:
            record_audit_log(
                actor=locked_user,
                action='USER_SESSION_CREATED',
                entity_type='UserSession',
                entity_id=session_obj.id,
                new_state={
                    'login_method': login_method,
                    'device_label': resolved_device,
                },
            )
        return session_obj


def touch_user_session_activity(session_obj: UserSession, *, now=None) -> None:
    """Update last_seen_at for an active UserSession without holding advisory locks."""
    current_ts = now or timezone.now()
    UserSession.objects.filter(pk=session_obj.pk, revoked_at__isnull=True).update(
        last_seen_at=current_ts
    )


def revoke_session_by_key(
    *,
    user: User,
    raw_session_key: str | None,
    reason: str = 'user_logout',
    record_audit: bool = True,
    now=None,
) -> bool:
    """Revoke a specific session matching raw_session_key for the owning user (e.g., on logout)."""
    cleaned = (raw_session_key or '').strip()
    if not cleaned or not user or not getattr(user, 'is_authenticated', False):
        return False
    current_ts = now or timezone.now()
    session_hash = hash_session_key(cleaned)
    cleaned_reason = (reason or 'user_logout')[:64]

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        session_obj = (
            UserSession.objects.select_for_update()
            .filter(user=locked_user, session_key_hash=session_hash, revoked_at__isnull=True)
            .first()
        )
        if session_obj is None:
            return False
        session_obj.revoked_at = current_ts
        session_obj.revoked_reason = cleaned_reason
        session_obj.save(update_fields=['revoked_at', 'revoked_reason'])
        if record_audit:
            record_audit_log(
                actor=locked_user,
                action='USER_SESSION_REVOKED',
                entity_type='UserSession',
                entity_id=session_obj.id,
                new_state={'reason': cleaned_reason},
            )
        return True


def lookup_user_session(
    *,
    raw_session_key: str,
    user: User | None = None,
) -> UserSession | None:
    """Find a tracked UserSession by raw session key (hashed before querying)."""
    cleaned = (raw_session_key or '').strip()
    if not cleaned:
        return None
    session_hash = hash_session_key(cleaned)
    qs = UserSession.objects.filter(session_key_hash=session_hash)
    if user is not None:
        qs = qs.filter(user=user)
    return qs.first()


def get_active_user_sessions(
    *,
    user: User,
    current_session_key: str | None = None,
    now=None,
) -> list[UserSession]:
    """Return active (non-revoked, unexpired) sessions for the user with is_current annotated."""
    current_ts = now or timezone.now()
    current_hash = ''
    if current_session_key and current_session_key.strip():
        current_hash = hash_session_key(current_session_key)

    sessions = list(
        UserSession.objects.filter(
            user=user,
            revoked_at__isnull=True,
            expires_at__gt=current_ts,
        ).order_by('-last_seen_at', '-created_at')
    )
    for item in sessions:
        item.is_current = bool(current_hash and item.session_key_hash == current_hash)
        label = item.device_label or 'Unknown device'
        if ' on ' in label:
            browser, os_name = label.split(' on ', 1)
            item.browser_label = browser
            item.os_label = os_name
        else:
            item.browser_label = label
            item.os_label = 'Unavailable'
    return sessions


def revoke_user_session(
    *,
    actor: User,
    session_id,
    reason: str = 'user_revoked',
    now=None,
) -> UserSession:
    """Revoke one specific session belonging strictly to actor."""
    current_ts = now or timezone.now()
    cleaned_reason = (reason or 'user_revoked')[:64]

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=actor.pk)
        session_obj = (
            UserSession.objects.select_for_update()
            .filter(pk=session_id)
            .first()
        )
        if session_obj is None:
            raise ValidationError('Session record could not be found.')
        if session_obj.user_id != locked_user.id:
            raise PermissionDenied('You do not have permission to revoke another user session.')

        if session_obj.revoked_at is None:
            session_obj.revoked_at = current_ts
            session_obj.revoked_reason = cleaned_reason
            session_obj.save(update_fields=['revoked_at', 'revoked_reason'])
            record_audit_log(
                actor=locked_user,
                action='USER_SESSION_REVOKED',
                entity_type='UserSession',
                entity_id=session_obj.id,
                new_state={'reason': cleaned_reason},
            )
        return session_obj


def revoke_sessions_in_locked_transaction(
    *,
    locked_user: User,
    exclude_hash: str = '',
    actor: User | None = None,
    reason: str = 'security_event',
    now=None,
) -> int:
    """Revoke active UserSession rows inside an existing maintenance_write_transaction."""
    current_ts = now or timezone.now()
    cleaned_reason = (reason or 'security_event')[:64]
    target_qs = UserSession.objects.select_for_update().filter(
        user=locked_user,
        revoked_at__isnull=True,
    )
    if exclude_hash:
        target_qs = target_qs.exclude(session_key_hash=exclude_hash)
    target_ids = list(target_qs.values_list('pk', flat=True))
    if not target_ids:
        return 0

    revoked_count = UserSession.objects.filter(pk__in=target_ids).update(
        revoked_at=current_ts,
        revoked_reason=cleaned_reason,
    )
    if revoked_count:
        record_audit_log(
            actor=actor or locked_user,
            action='USER_SESSIONS_BULK_REVOKED',
            entity_type='User',
            entity_id=locked_user.id,
            new_state={
                'revoked_count': revoked_count,
                'reason': cleaned_reason,
                'kept_current': bool(exclude_hash),
            },
        )
    return revoked_count


def revoke_other_user_sessions(
    *,
    user: User,
    current_session_key: str | None = None,
    actor: User | None = None,
    reason: str = 'revoke_others',
    now=None,
) -> int:
    """Revoke all active sessions for user except current_session_key (if provided)."""
    current_ts = now or timezone.now()
    exclude_hash = hash_session_key(current_session_key) if (current_session_key and current_session_key.strip()) else ''

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        return revoke_sessions_in_locked_transaction(
            locked_user=locked_user,
            exclude_hash=exclude_hash,
            actor=actor,
            reason=reason,
            now=current_ts,
        )


def revoke_all_user_sessions(
    *,
    user: User,
    actor: User | None = None,
    reason: str = 'security_event',
    now=None,
) -> int:
    """Revoke every active session for user (used on password reset, deactivation, role change)."""
    return revoke_other_user_sessions(
        user=user,
        current_session_key=None,
        actor=actor,
        reason=reason,
        now=now,
    )
