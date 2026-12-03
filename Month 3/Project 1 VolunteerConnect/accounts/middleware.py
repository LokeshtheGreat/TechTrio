"""Middleware enforcing tracked UserSession validity and throttled activity timestamps."""
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect
from django.utils import timezone

from accounts.session_services import (
    create_or_update_user_session,
    lookup_user_session,
    touch_user_session_activity,
)

logger = logging.getLogger(__name__)

DEFAULT_LAST_SEEN_INTERVAL_SECONDS = 300


class ActiveSessionMiddleware:
    """Enforce UserSession revocation/expiry after AuthenticationMiddleware without redirect loops."""

    EXEMPT_AUTH_PREFIXES = (
        '/login/',
        '/logout/',
        '/register/',
        '/password-reset/',
        '/reset/',
        '/verify-email/',
        '/oauth/google/',
    )

    def __init__(self, get_response):
        self.get_response = get_response
        self.static_prefix = self._normalize_prefix(getattr(settings, 'STATIC_URL', '/static/'))
        self.media_prefix = self._normalize_prefix(getattr(settings, 'MEDIA_URL', ''))

    @staticmethod
    def _normalize_prefix(raw_url: str | None) -> str:
        value = (raw_url or '').strip()
        if not value or value == '/':
            return ''
        if not value.startswith('/'):
            value = '/' + value
        return value

    def _is_static_or_media(self, path: str) -> bool:
        if self.static_prefix and path.startswith(self.static_prefix):
            return True
        if self.media_prefix and path.startswith(self.media_prefix):
            return True
        return False

    def _is_exempt_auth_path(self, path: str) -> bool:
        return any(path.startswith(prefix) for prefix in self.EXEMPT_AUTH_PREFIXES)

    def _reject_session(self, request, *, message: str):
        logout(request)
        if self._is_exempt_auth_path(request.path):
            return self.get_response(request)
        if hasattr(request, '_messages'):
            messages.warning(request, message)
        return redirect(settings.LOGIN_URL)

    def __call__(self, request):
        if self._is_static_or_media(request.path):
            return self.get_response(request)

        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return self.get_response(request)

        if not user.is_active or getattr(user, 'is_deleted', False):
            return self._reject_session(
                request,
                message='Your account is no longer active. Please contact an Administrator.',
            )

        raw_session_key = getattr(request.session, 'session_key', None)
        if not raw_session_key:
            return self._reject_session(
                request,
                message='Your session could not be verified. Please sign in again.',
            )

        current_ts = timezone.now()
        session_obj = lookup_user_session(raw_session_key=raw_session_key)

        if session_obj is None:
            if request.session.get('_vc_session_tracked'):
                return self._reject_session(
                    request,
                    message='Your session is no longer valid. Please sign in again.',
                )
            # Safely backfill untracked active sessions (e.g. test force_login or pre-Phase-5 cookies)
            # without creating synthetic AuditLog noise.
            try:
                create_or_update_user_session(
                    user=user,
                    raw_session_key=raw_session_key,
                    request=request,
                    record_audit=False,
                    now=current_ts,
                )
                request.session['_vc_session_tracked'] = True
            except Exception as exc:
                logger.warning(
                    'ActiveSessionMiddleware could not register missing session for user_id=%s (%s).',
                    user.id,
                    type(exc).__name__,
                )
                return self._reject_session(
                    request,
                    message='Your session could not be verified. Please sign in again.',
                )
            return self.get_response(request)

        if (
            session_obj.user_id != user.id
            or session_obj.revoked_at is not None
            or session_obj.expires_at <= current_ts
        ):
            return self._reject_session(
                request,
                message='Your session has expired or been signed out. Please sign in again.',
            )

        if not request.session.get('_vc_session_tracked'):
            request.session['_vc_session_tracked'] = True

        interval_seconds = max(
            30,
            int(getattr(settings, 'SESSION_LAST_SEEN_UPDATE_INTERVAL_SECONDS', DEFAULT_LAST_SEEN_INTERVAL_SECONDS)),
        )
        elapsed = (current_ts - session_obj.last_seen_at).total_seconds()
        if elapsed >= interval_seconds:
            touch_user_session_activity(session_obj, now=current_ts)

        return self.get_response(request)
