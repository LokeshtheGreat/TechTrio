"""Middleware enforcing tracked UserSession validity and throttled activity timestamps."""
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone

from accounts.session_services import (
    create_or_update_user_session,
    lookup_user_session,
    revoke_session_by_key,
    touch_user_session_activity,
)
from core.session_policy import (
    evaluate,
    is_background_view,
    is_json_view,
    rejection_message,
    resolve_view,
    renewal_interval_seconds,
)

logger = logging.getLogger(__name__)

DEFAULT_LAST_SEEN_INTERVAL_SECONDS = 300


class MandatoryPasswordSetupMiddleware:
    """Force Google-authenticated accounts without a usable password to create one.

    This is the server-side enforcement for the onboarding requirement: any
    authenticated account whose password is unusable is redirected to the Create
    Password page before any protected view runs, so manually typing dashboard,
    profile, schedule, event, shift or chat URLs cannot bypass setup. The gate clears
    automatically once Django's ``set_password()`` makes ``has_usable_password()``
    true, so Google sign-in remains available afterwards.
    """

    EXEMPT_PATH_PREFIXES = (
        '/login/',
        '/logout/',
        '/register/',
        '/password-reset/',
        '/reset/',
        '/verify-email/',
        '/oauth/google/',
        '/create-password/',
        '/profile/set-password/',
        # Account closure stays reachable without first creating a password.
        '/profile/delete/',
        '/profile/deletion-request/',
        '/account-deleted/',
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

    def _is_exempt_path(self, path: str) -> bool:
        return any(path.startswith(prefix) for prefix in self.EXEMPT_PATH_PREFIXES)

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if (
            user is None
            or not user.is_authenticated
            or not user.is_active
            or getattr(user, 'is_deleted', False)
            or self._is_static_or_media(request.path)
            or self._is_exempt_path(request.path)
        ):
            # Inactive/deleted accounts are rejected by ActiveSessionMiddleware;
            # anonymous requests are handled by login_required/role_required.
            return self.get_response(request)

        if not user.has_usable_password():
            return redirect('accounts:create_password')

        return self.get_response(request)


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

    def _reject_session(self, request, *, message: str, reason: str | None = None, as_json: bool = False):
        raw_session_key = getattr(request.session, 'session_key', None)
        if reason in ('idle_timeout', 'absolute_timeout') and raw_session_key:
            try:
                revoke_session_by_key(
                    user=getattr(request, 'user', None),
                    raw_session_key=raw_session_key,
                    reason=reason,
                    record_audit=True,
                    now=timezone.now(),
                )
            except Exception as exc:
                logger.warning('Could not revoke expired session (%s): %s', reason, type(exc).__name__)

        logout(request)
        if self._is_exempt_auth_path(request.path):
            if as_json:
                return JsonResponse({'error': message}, status=401)
            return self.get_response(request)
        if as_json:
            return JsonResponse({'error': message}, status=401)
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

        # Reject mismatched / revoked sessions before the view runs.
        if session_obj.user_id != user.id or session_obj.revoked_at is not None:
            return self._reject_session(
                request,
                message='Your session has expired or been signed out. Please sign in again.',
                reason='revoked' if session_obj.revoked_at is not None else None,
                as_json=is_json_view(resolve_view(request)),
            )

        allowed, reason = evaluate(session_obj, current_ts)
        if not allowed:
            resolved = resolve_view(request)
            as_json = is_json_view(resolved)
            message = rejection_message(reason)
            return self._reject_session(
                request,
                message=message,
                reason=reason if reason in ('idle_timeout', 'absolute_timeout') else None,
                as_json=as_json,
            )

        if not request.session.get('_vc_session_tracked'):
            request.session['_vc_session_tracked'] = True

        # Capture identity for the post-response guard.
        original_session_key = raw_session_key
        interval_seconds = max(
            30,
            int(getattr(settings, 'SESSION_LAST_SEEN_UPDATE_INTERVAL_SECONDS', DEFAULT_LAST_SEEN_INTERVAL_SECONDS)),
        )
        elapsed = (current_ts - session_obj.last_seen_at).total_seconds()

        response = self.get_response(request)

        # Post-response renewal: human activity only, throttled to ~5 minutes.
        # Background polls and requests that rotated/revoked the session never renew.
        try:
            still_authenticated = getattr(request, 'user', None) is not None and getattr(request.user, 'is_authenticated', False)
            current_key_after = getattr(request.session, 'session_key', None)
            session_still_intact = (
                still_authenticated
                and current_key_after == original_session_key
                and request.session.get('_vc_session_tracked')
            )
        except Exception:
            session_still_intact = False

        if not session_still_intact:
            return response

        resolved = resolve_view(request)
        if is_background_view(resolved):
            interaction = (request.headers.get('X-VC-Interaction') or '').strip() == '1'
            if not interaction:
                return response

        # Re-check the row was not revoked during the request.
        try:
            fresh = lookup_user_session(raw_session_key=original_session_key, user=user)
        except Exception:
            fresh = None
        if fresh is None or fresh.revoked_at is not None:
            return response

        if elapsed >= interval_seconds:
            try:
                from core.session_policy import idle_timeout_seconds, absolute_timeout_seconds
                from datetime import timedelta
                effective = min(
                    current_ts + timedelta(seconds=idle_timeout_seconds()),
                    session_obj.created_at + timedelta(seconds=absolute_timeout_seconds()),
                )
            except Exception:
                effective = session_obj.expires_at
            touch_user_session_activity(session_obj, now=current_ts, expires_at=effective)
            request.session.set_expiry(effective)
            request.session.modified = True

        return response
