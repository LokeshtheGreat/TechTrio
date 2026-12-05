"""Authentication, email verification, password reset, Google OAuth, and profile views."""
import logging
import time

from authlib.integrations.base_client.errors import OAuthError
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import (
    LoginView,
    LogoutView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from audit.services import record_audit_log, record_failed_audit_log
from core.locks import maintenance_write_transaction
from core.permissions import role_required
from events.models import Zone
from shifts.performance_selectors import get_volunteer_performance_profile

from .deletion_services import (
    AccountDeletionBlockedError,
    DELETE_ACCOUNT_CONFIRMATION_PHRASE,
    approve_account_deletion_request,
    evaluate_account_deletion_eligibility,
    reject_account_deletion_request,
    submit_account_deletion_request,
    summarize_blockers_for_display,
    verify_delete_account_password,
)
from .forms import (
    AccountDeleteConfirmForm,
    AccountDeletionDecisionForm,
    AdminRoleChangeForm,
    GoogleDisconnectReauthForm,
    GoogleLinkReauthForm,
    GoogleUsernameForm,
    LoginForm,
    ProfileUpdateForm,
    ResendVerificationEmailForm,
    SecurityPasswordReauthForm,
    StyledPasswordResetForm,
    StyledSetPasswordForm,
    TwoFactorOtpForm,
    TwoFactorRecoveryForm,
    VolunteerRegistrationForm,
)
from .models import (
    AccountDeletionRequest,
    EmailVerificationToken,
    SocialAccount,
    TwoFactorChallenge,
    User,
    UserSession,
)
from .selectors import (
    get_admin_deletion_request_queryset,
    get_pending_deletion_request_for_user,
    get_user_deletion_request_history,
)
from .oauth import (
    exchange_google_callback_claims,
    get_google_oauth_client,
    get_google_redirect_uri,
    is_google_oauth_enabled,
)
from .services import (
    VERIFICATION_RESULT_EXPIRED,
    VERIFICATION_RESULT_REUSED,
    VERIFICATION_RESULT_VERIFIED,
    authenticate_google_user,
    change_user_role,
    get_verification_resend_status,
    issue_and_send_verification_email,
    link_google_account,
    register_google_volunteer,
    resend_verification_for_email,
    unlink_google_account,
    verify_email_token,
)
from .session_services import (
    create_or_update_user_session,
    rotate_user_session_key,
    get_active_user_sessions,
    hash_session_key,
    parse_device_label,
    revoke_all_user_sessions,
    revoke_other_user_sessions,
    revoke_session_by_key,
    revoke_user_session,
)
from .turnstile import verify_turnstile_token
from .two_factor_services import (
    disable_two_factor_for_user,
    enable_two_factor_after_otp,
    get_email_otp_status,
    get_remaining_recovery_code_count,
    issue_and_send_email_otp,
    regenerate_recovery_codes_after_otp,
    revoke_two_factor_challenge,
    send_recovery_login_notification_email,
    verify_and_consume_recovery_code,
    verify_email_otp_challenge,
)

logger = logging.getLogger(__name__)

GOOGLE_OAUTH_INTENT_SESSION_KEY = '_google_oauth_intent'
GOOGLE_PENDING_SIGNUP_SESSION_KEY = '_google_pending_signup'
GOOGLE_LINK_REAUTH_SESSION_KEY = '_google_link_reauth'
PENDING_2FA_LOGIN_SESSION_KEY = '_pending_2fa_login'
PENDING_2FA_ENROLL_SESSION_KEY = '_pending_2fa_enroll'
PENDING_2FA_DISABLE_SESSION_KEY = '_pending_2fa_disable'
PENDING_2FA_REGEN_SESSION_KEY = '_pending_2fa_regenerate'
PENDING_DELETE_OTP_SESSION_KEY = '_pending_delete_account_otp'
ONE_TIME_RECOVERY_CODES_SESSION_KEY = '_one_time_recovery_codes'
GOOGLE_PENDING_TTL_SECONDS = 600
GOOGLE_LINK_REAUTH_TTL_SECONDS = 300
ONE_TIME_RECOVERY_CODES_TTL_SECONDS = 120


def _store_one_time_recovery_codes(request, *, codes: list[str], context_label: str) -> None:
    """Persist one-time recovery codes with a short TTL in the DB session before PRG redirect."""
    request.session[ONE_TIME_RECOVERY_CODES_SESSION_KEY] = {
        'user_id': request.user.id,
        'codes': list(codes),
        'context': context_label,
        'expires_at': time.time() + ONE_TIME_RECOVERY_CODES_TTL_SECONDS,
    }
    request.session.save()


def _clear_one_time_recovery_codes(request) -> None:
    """Clear any undisplayed one-time recovery codes from both DB session and in-memory state."""
    session_key = getattr(request.session, 'session_key', None)
    if session_key:
        with maintenance_write_transaction():
            session_row = Session.objects.select_for_update().filter(session_key=session_key).first()
            if session_row is not None:
                decoded = session_row.get_decoded()
                if ONE_TIME_RECOVERY_CODES_SESSION_KEY in decoded:
                    decoded.pop(ONE_TIME_RECOVERY_CODES_SESSION_KEY, None)
                    session_row.session_data = request.session.encode(decoded)
                    session_row.save(update_fields=['session_data'])
    if ONE_TIME_RECOVERY_CODES_SESSION_KEY in request.session:
        was_modified = request.session.modified
        del request.session[ONE_TIME_RECOVERY_CODES_SESSION_KEY]
        if not was_modified:
            request.session.modified = False


def _pop_one_time_recovery_codes_atomically(request) -> dict | None:
    """Atomically pop undisplayed recovery codes from django_session under row lock."""
    session_key = getattr(request.session, 'session_key', None)
    payload = None

    if session_key:
        with maintenance_write_transaction():
            session_row = Session.objects.select_for_update().filter(session_key=session_key).first()
            if session_row is not None:
                decoded = session_row.get_decoded()
                payload = decoded.pop(ONE_TIME_RECOVERY_CODES_SESSION_KEY, None)
                if payload is not None:
                    session_row.session_data = request.session.encode(decoded)
                    session_row.save(update_fields=['session_data'])
            else:
                payload = request.session.pop(ONE_TIME_RECOVERY_CODES_SESSION_KEY, None)
    else:
        payload = request.session.pop(ONE_TIME_RECOVERY_CODES_SESSION_KEY, None)

    if ONE_TIME_RECOVERY_CODES_SESSION_KEY in request.session:
        was_modified = request.session.modified
        del request.session[ONE_TIME_RECOVERY_CODES_SESSION_KEY]
        if payload is None and not was_modified:
            request.session.modified = False

    if not isinstance(payload, dict) or payload.get('user_id') != request.user.id:
        return None
    try:
        expires_at = float(payload.get('expires_at') or 0)
    except (TypeError, ValueError):
        return None
    if expires_at <= time.time():
        return None
    if not isinstance(payload.get('codes'), list):
        return None
    return payload


def _pending_2fa_ttl_seconds() -> int:
    otp_ttl = max(60, int(getattr(settings, 'EMAIL_OTP_TTL_SECONDS', 600)))
    return min(otp_ttl, 900)


def _safe_next_url(request, raw_next: str | None) -> str:
    candidate = (raw_next or '').strip()
    if not candidate:
        return ''
    if url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return ''


def _mask_email_hint(email: str) -> str:
    raw = (email or '').strip()
    if '@' not in raw:
        return 'your registered email'
    local, domain = raw.split('@', 1)
    prefix = local[:1] if local else ''
    return f'{prefix}***@{domain}'


def _complete_authenticated_login(
    request,
    *,
    user: User,
    login_method: str,
    backend: str = 'django.contrib.auth.backends.ModelBackend',
) -> bool:
    """Complete Django session authentication and persist a hashed UserSession record."""
    login(request, user, backend=backend)
    if not request.session.session_key:
        request.session.save()
    try:
        session_obj = create_or_update_user_session(
            user=user,
            raw_session_key=request.session.session_key,
            login_method=login_method,
            request=request,
        )
        request.session['_vc_session_tracked'] = True
        request.session.set_expiry(session_obj.expires_at)
        request.session.modified = True
    except Exception as exc:
        logger.warning(
            'UserSession registration failed for user_id=%s method=%s (%s).',
            user.id,
            login_method,
            type(exc).__name__,
        )
        logout(request)
        messages.error(request, 'We could not register your session securely. Please sign in again.')
        return False
    return True


def _start_pending_2fa_login(
    request,
    *,
    user: User,
    auth_method: str,
    backend: str,
    next_url: str = '',
) -> TwoFactorChallenge:
    """Create a server-side pending 2FA session challenge without logging the user in."""
    request.session.pop(PENDING_2FA_LOGIN_SESSION_KEY, None)
    challenge = issue_and_send_email_otp(
        user=user,
        purpose=TwoFactorChallenge.Purpose.LOGIN,
        auth_method=auth_method,
        request=request,
        enforce_cooldown=True,
    )
    request.session[PENDING_2FA_LOGIN_SESSION_KEY] = {
        'user_id': user.id,
        'challenge_id': str(challenge.id),
        'auth_method': auth_method,
        'backend': backend,
        'next': _safe_next_url(request, next_url),
        'expires_at': time.time() + _pending_2fa_ttl_seconds(),
    }
    return challenge


class CustomLoginView(LoginView):
    """Render login page and authenticate users via Django's built-in session auth."""

    template_name = 'accounts/login.html'
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['google_oauth_enabled'] = is_google_oauth_enabled()
        return ctx

    def post(self, request, *args, **kwargs):
        form = self.get_form()
        try:
            verify_turnstile_token(request=request, expected_action='login')
        except ValidationError as exc:
            form.add_error(None, exc)
            messages.error(request, '; '.join(exc.messages))
            return self.render_to_response(self.get_context_data(form=form))

        if form.is_valid():
            return self.form_valid(form)
        return self.form_invalid(form)

    def form_valid(self, form):
        user = form.get_user()
        backend = getattr(user, 'backend', 'django.contrib.auth.backends.ModelBackend')
        safe_next = _safe_next_url(self.request, self.get_redirect_url())

        if user.is_two_factor_enabled:
            try:
                _start_pending_2fa_login(
                    self.request,
                    user=user,
                    auth_method=TwoFactorChallenge.AuthMethod.PASSWORD,
                    backend=backend,
                    next_url=safe_next,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
                messages.error(self.request, '; '.join(exc.messages))
                return self.render_to_response(self.get_context_data(form=form))
            return redirect('accounts:two_factor_verify')

        if not _complete_authenticated_login(
            self.request,
            user=user,
            login_method=UserSession.LoginMethod.PASSWORD,
            backend=backend,
        ):
            return redirect('accounts:login')
        messages.success(self.request, f'Welcome back, {user.username}.')
        return redirect(safe_next or self.get_success_url())

    def form_invalid(self, form):
        messages.error(self.request, 'Invalid username or password. Please try again.')
        return super().form_invalid(form)


class CustomLogoutView(LogoutView):
    """POST-only CSRF-protected logout view."""

    http_method_names = ['post', 'options']

    def post(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            revoke_session_by_key(
                user=request.user,
                raw_session_key=getattr(request.session, 'session_key', None),
                reason='user_logout',
            )
            messages.info(request, 'You have been signed out safely.')
        return super().post(request, *args, **kwargs)


def _load_valid_pending_2fa_context(request):
    """Validate server-side _pending_2fa_login session state and return (pending, user, challenge)."""
    pending = request.session.get(PENDING_2FA_LOGIN_SESSION_KEY)
    if not isinstance(pending, dict):
        return None, None, None

    user_id = pending.get('user_id')
    challenge_id = pending.get('challenge_id')
    auth_method = pending.get('auth_method')
    try:
        expires_at = float(pending.get('expires_at') or 0)
    except (TypeError, ValueError):
        expires_at = 0

    if (
        not user_id
        or not challenge_id
        or auth_method not in (
            TwoFactorChallenge.AuthMethod.PASSWORD,
            TwoFactorChallenge.AuthMethod.GOOGLE,
        )
        or expires_at <= time.time()
    ):
        request.session.pop(PENDING_2FA_LOGIN_SESSION_KEY, None)
        return None, None, None

    user = User.objects.filter(pk=user_id).first()
    challenge = TwoFactorChallenge.objects.filter(
        pk=challenge_id,
        user_id=user_id,
        purpose=TwoFactorChallenge.Purpose.LOGIN,
    ).first()
    if (
        user is None
        or not user.is_active
        or not user.is_two_factor_enabled
        or challenge is None
        or challenge.consumed_at is not None
        or challenge.revoked_at is not None
        or challenge.is_expired()
    ):
        request.session.pop(PENDING_2FA_LOGIN_SESSION_KEY, None)
        return None, None, None

    return pending, user, challenge


def two_factor_verify_view(request):
    """Verify Email OTP or single-use backup recovery code to complete pending 2FA sign-in."""
    if request.user.is_authenticated:
        return redirect('core:dashboard')

    pending, user, challenge = _load_valid_pending_2fa_context(request)
    if pending is None:
        messages.error(
            request,
            'Your two-factor verification session has expired or is no longer valid. Please sign in again.',
        )
        return redirect('accounts:login')

    otp_form = TwoFactorOtpForm()
    recovery_form = TwoFactorRecoveryForm()
    active_mode = 'otp'

    if request.method == 'POST':
        verification_mode = (request.POST.get('verification_mode') or 'otp').strip()
        backend = pending.get('backend') or 'django.contrib.auth.backends.ModelBackend'
        safe_next = _safe_next_url(request, pending.get('next'))

        if verification_mode == 'recovery':
            active_mode = 'recovery'
            recovery_form = TwoFactorRecoveryForm(request.POST)
            if recovery_form.is_valid():
                try:
                    verify_and_consume_recovery_code(
                        user=user,
                        raw_code=recovery_form.cleaned_data['recovery_code'],
                    )
                except ValidationError as exc:
                    err_text = '; '.join(exc.messages)
                    if 'Too many failed recovery code attempts' in err_text:
                        revoke_two_factor_challenge(challenge_id=challenge.id, user=user)
                        request.session.pop(PENDING_2FA_LOGIN_SESSION_KEY, None)
                        messages.error(request, err_text)
                        return redirect('accounts:login')
                    recovery_form.add_error('recovery_code', exc)
                else:
                    revoke_two_factor_challenge(challenge_id=challenge.id, user=user)
                    request.session.pop(PENDING_2FA_LOGIN_SESSION_KEY, None)
                    if not _complete_authenticated_login(
                        request,
                        user=user,
                        login_method=UserSession.LoginMethod.TWO_FACTOR_RECOVERY,
                        backend=backend,
                    ):
                        return redirect('accounts:login')
                    remaining = get_remaining_recovery_code_count(user)
                    device_label = parse_device_label(
                        (getattr(request, 'META', {}) or {}).get('HTTP_USER_AGENT')
                    )
                    send_recovery_login_notification_email(
                        user=user,
                        remaining_codes_count=remaining,
                        device_label=device_label,
                    )
                    messages.warning(
                        request,
                        f'Signed in using a backup recovery code. You have {remaining} recovery '
                        f'code{"s" if remaining != 1 else ""} remaining.',
                    )
                    if not user.has_usable_password():
                        return redirect('accounts:create_password')
                    return redirect(safe_next or 'core:dashboard')
        else:
            otp_form = TwoFactorOtpForm(request.POST)
            if otp_form.is_valid():
                try:
                    verify_email_otp_challenge(
                        challenge_id=challenge.id,
                        user=user,
                        raw_code=otp_form.cleaned_data['otp_code'],
                        expected_purpose=TwoFactorChallenge.Purpose.LOGIN,
                    )
                except ValidationError as exc:
                    challenge.refresh_from_db()
                    if (
                        challenge.revoked_at is not None
                        or challenge.is_expired()
                        or challenge.failed_attempts >= challenge.max_attempts
                    ):
                        request.session.pop(PENDING_2FA_LOGIN_SESSION_KEY, None)
                        messages.error(request, '; '.join(exc.messages))
                        return redirect('accounts:login')
                    otp_form.add_error('otp_code', exc)
                else:
                    request.session.pop(PENDING_2FA_LOGIN_SESSION_KEY, None)
                    if not _complete_authenticated_login(
                        request,
                        user=user,
                        login_method=UserSession.LoginMethod.TWO_FACTOR_OTP,
                        backend=backend,
                    ):
                        return redirect('accounts:login')
                    if not user.has_usable_password():
                        return redirect('accounts:create_password')
                    messages.success(request, f'Welcome back, {user.username}.')
                    return redirect(safe_next or 'core:dashboard')

    resend_status = get_email_otp_status(user, purpose=TwoFactorChallenge.Purpose.LOGIN)
    return render(
        request,
        'accounts/two_factor_verify.html',
        {
            'otp_form': otp_form,
            'recovery_form': recovery_form,
            'active_mode': active_mode,
            'masked_email': _mask_email_hint(user.email),
            'auth_method_label': (
                'Google'
                if pending.get('auth_method') == TwoFactorChallenge.AuthMethod.GOOGLE
                else 'Email & Password'
            ),
            'resend_status': resend_status,
            'attempts_remaining': max(0, challenge.max_attempts - challenge.failed_attempts),
        },
    )


@require_POST
def two_factor_resend_view(request):
    """Re-issue a fresh Login Email OTP respecting cooldown and hourly flood caps."""
    if request.user.is_authenticated:
        return redirect('core:dashboard')

    pending, user, _challenge = _load_valid_pending_2fa_context(request)
    if pending is None:
        messages.error(
            request,
            'Your two-factor verification session has expired. Please sign in again.',
        )
        return redirect('accounts:login')

    try:
        new_challenge = issue_and_send_email_otp(
            user=user,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
            auth_method=pending.get('auth_method') or TwoFactorChallenge.AuthMethod.PASSWORD,
            request=request,
            enforce_cooldown=True,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect('accounts:two_factor_verify')

    pending['challenge_id'] = str(new_challenge.id)
    pending['expires_at'] = time.time() + _pending_2fa_ttl_seconds()
    request.session[PENDING_2FA_LOGIN_SESSION_KEY] = pending
    request.session.modified = True
    messages.success(request, 'A fresh 6-digit verification code has been sent to your email address.')
    return redirect('accounts:two_factor_verify')


@require_POST
def two_factor_cancel_view(request):
    """Cancel pending 2FA sign-in, revoke the active challenge, and clear pre-auth session."""
    pending = request.session.pop(PENDING_2FA_LOGIN_SESSION_KEY, None)
    if isinstance(pending, dict) and pending.get('user_id') and pending.get('challenge_id'):
        user = User.objects.filter(pk=pending['user_id']).first()
        if user is not None:
            revoke_two_factor_challenge(challenge_id=pending['challenge_id'], user=user)
    messages.info(request, 'Two-factor verification was cancelled. Please sign in again when ready.')
    return redirect('accounts:login')


def register_view(request):
    """Public self-registration strictly creating unverified VOLUNTEER accounts."""
    if request.user.is_authenticated:
        return redirect('core:dashboard')

    if request.method == 'POST':
        form = VolunteerRegistrationForm(request.POST)
        turnstile_ok = True
        try:
            verify_turnstile_token(request=request, expected_action='register')
        except ValidationError as exc:
            turnstile_ok = False
            form.add_error(None, exc)
            messages.error(request, '; '.join(exc.messages))

        if turnstile_ok and form.is_valid():
            with maintenance_write_transaction():
                user = form.save()
                record_audit_log(
                    actor=user,
                    action='USER_REGISTERED',
                    entity_type='User',
                    entity_id=user.id,
                    previous_state=None,
                    new_state={'user_id': user.id, 'role': user.role, 'is_email_verified': False},
                )
            try:
                issue_and_send_verification_email(
                    user=user,
                    request=request,
                    is_initial=True,
                    enforce_cooldown=False,
                )
            except ValidationError as exc:
                messages.warning(request, '; '.join(exc.messages))
            else:
                messages.info(
                    request,
                    'A verification link has been sent to your email address. Please verify it to unlock shifts and tasks.',
                )
            if not _complete_authenticated_login(
                request,
                user=user,
                login_method=UserSession.LoginMethod.REGISTRATION,
            ):
                return redirect('accounts:login')
            messages.success(
                request,
                'Your Volunteer account has been created and you are now signed in.',
            )
            return redirect('core:dashboard')
        messages.error(request, 'Please correct the errors highlighted below.')
    else:
        form = VolunteerRegistrationForm()

    return render(
        request,
        'accounts/register.html',
        {'form': form, 'google_oauth_enabled': is_google_oauth_enabled()},
    )


def google_oauth_login_view(request):
    """Initiate Google OIDC sign-in or Volunteer registration."""
    if request.user.is_authenticated:
        return redirect('core:dashboard')
    if not is_google_oauth_enabled():
        messages.error(request, 'Google sign-in is not currently configured.')
        return redirect('accounts:login')

    request.session.pop(GOOGLE_PENDING_SIGNUP_SESSION_KEY, None)
    request.session.pop(GOOGLE_LINK_REAUTH_SESSION_KEY, None)
    request.session.pop(PENDING_2FA_LOGIN_SESSION_KEY, None)
    request.session[GOOGLE_OAUTH_INTENT_SESSION_KEY] = 'auth'

    client = get_google_oauth_client()
    return client.authorize_redirect(
        request,
        get_google_redirect_uri(request),
        prompt='select_account',
    )


def google_oauth_callback_view(request):
    """Handle Google OIDC callback, validate state/nonce/claims, and route auth vs explicit linking."""
    intent = request.session.pop(GOOGLE_OAUTH_INTENT_SESSION_KEY, '')

    if not is_google_oauth_enabled():
        messages.error(request, 'Google authentication is not enabled.')
        return redirect('accounts:profile' if request.user.is_authenticated else 'accounts:login')

    try:
        claims = exchange_google_callback_claims(request)
    except (OAuthError, ValidationError) as exc:
        request.session.pop(GOOGLE_LINK_REAUTH_SESSION_KEY, None)
        request.session.pop(GOOGLE_PENDING_SIGNUP_SESSION_KEY, None)
        detail = '; '.join(exc.messages) if isinstance(exc, ValidationError) else (
            'Google authentication could not be verified. Please try again.'
        )
        logger.warning('Google OAuth callback validation failed (%s).', type(exc).__name__)
        messages.error(request, detail)
        if intent == 'link' and request.user.is_authenticated:
            return redirect('accounts:profile')
        return redirect('accounts:login')
    except Exception as exc:
        request.session.pop(GOOGLE_LINK_REAUTH_SESSION_KEY, None)
        request.session.pop(GOOGLE_PENDING_SIGNUP_SESSION_KEY, None)
        logger.warning('Unexpected Google OAuth callback error (%s).', type(exc).__name__)
        messages.error(request, 'Unable to complete Google authentication cleanly. Please try again.')
        if intent == 'link' and request.user.is_authenticated:
            return redirect('accounts:profile')
        return redirect('accounts:login')

    if intent == 'link':
        reauth = request.session.pop(GOOGLE_LINK_REAUTH_SESSION_KEY, None)
        if not request.user.is_authenticated:
            messages.error(request, 'Please sign in first to link your Google account.')
            return redirect('accounts:login')
        if (
            not isinstance(reauth, dict)
            or reauth.get('user_id') != request.user.id
            or float(reauth.get('expires_at') or 0) < time.time()
        ):
            messages.error(
                request,
                'Your account linking confirmation has expired. Please reauthenticate and try again.',
            )
            return redirect('accounts:profile')
        try:
            link_google_account(actor=request.user, claims=claims)
        except (ValidationError, PermissionDenied) as exc:
            err_msg = '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
            messages.error(request, err_msg)
        else:
            messages.success(
                request,
                f'Google account ({claims["email"]}) has been linked to your profile.',
            )
        return redirect('accounts:profile')

    if intent != 'auth':
        messages.error(request, 'Invalid or expired Google sign-in session. Please try again.')
        return redirect('accounts:login')

    if request.user.is_authenticated:
        return redirect('core:dashboard')

    user, outcome = authenticate_google_user(claims=claims)
    if outcome == 'authenticated' and user is not None:
        if user.is_two_factor_enabled:
            try:
                _start_pending_2fa_login(
                    request,
                    user=user,
                    auth_method=TwoFactorChallenge.AuthMethod.GOOGLE,
                    backend='django.contrib.auth.backends.ModelBackend',
                    next_url='',
                )
            except ValidationError as exc:
                messages.error(request, '; '.join(exc.messages))
                return redirect('accounts:login')
            return redirect('accounts:two_factor_verify')

        if not _complete_authenticated_login(
            request,
            user=user,
            login_method=UserSession.LoginMethod.GOOGLE,
            backend='django.contrib.auth.backends.ModelBackend',
        ):
            return redirect('accounts:login')
        if not user.has_usable_password():
            messages.info(
                request,
                'One more step: create a password so you can also sign in without Google.',
            )
            return redirect('accounts:create_password')
        messages.success(request, f'Welcome back, {user.username}.')
        return redirect('core:dashboard')

    if outcome == 'disabled':
        messages.error(request, 'This account is disabled. Please contact an Administrator.')
        return redirect('accounts:login')

    if outcome == 'email_collision':
        request.session.pop(GOOGLE_PENDING_SIGNUP_SESSION_KEY, None)
        messages.warning(
            request,
            'An account with this email address already exists on VolunteerConnect. '
            'Please sign in with your existing method and link Google explicitly from Account Settings.',
        )
        return redirect('accounts:login')

    # New verified Google identity -> require user to choose their VolunteerConnect username
    request.session[GOOGLE_PENDING_SIGNUP_SESSION_KEY] = {
        **claims,
        'expires_at': time.time() + GOOGLE_PENDING_TTL_SECONDS,
    }
    return redirect('accounts:google_complete_registration')


def google_complete_registration_view(request):
    """Complete Google registration by letting the user choose a unique username."""
    if request.user.is_authenticated:
        return redirect('core:dashboard')

    pending = request.session.get(GOOGLE_PENDING_SIGNUP_SESSION_KEY)
    if (
        not isinstance(pending, dict)
        or pending.get('email_verified') is not True
        or not pending.get('sub')
        or not pending.get('email')
        or float(pending.get('expires_at') or 0) < time.time()
    ):
        request.session.pop(GOOGLE_PENDING_SIGNUP_SESSION_KEY, None)
        messages.error(request, 'Your Google registration session expired. Please continue with Google again.')
        return redirect('accounts:register')

    if request.method == 'POST':
        form = GoogleUsernameForm(request.POST)
        if form.is_valid():
            try:
                user = register_google_volunteer(
                    username=form.cleaned_data['username'],
                    claims=pending,
                    first_name=form.cleaned_data.get('first_name', ''),
                    last_name=form.cleaned_data.get('last_name', ''),
                )
            except ValidationError as exc:
                if hasattr(exc, 'message_dict') and 'username' in exc.message_dict:
                    form.add_error('username', exc.message_dict['username'])
                else:
                    request.session.pop(GOOGLE_PENDING_SIGNUP_SESSION_KEY, None)
                    messages.error(request, '; '.join(exc.messages))
                    return redirect('accounts:login')
            else:
                request.session.pop(GOOGLE_PENDING_SIGNUP_SESSION_KEY, None)
                if not _complete_authenticated_login(
                    request,
                    user=user,
                    login_method=UserSession.LoginMethod.REGISTRATION,
                    backend='django.contrib.auth.backends.ModelBackend',
                ):
                    return redirect('accounts:login')
                if not user.has_usable_password():
                    messages.info(
                        request,
                        'One more step: create a password so you can also sign in without Google.',
                    )
                    return redirect('accounts:create_password')
                messages.success(
                    request,
                    f'Welcome to VolunteerConnect, {user.username}! Your Volunteer account is active and your email is verified.',
                )
                return redirect('core:dashboard')
    else:
        form = GoogleUsernameForm(
            initial={
                'first_name': pending.get('first_name', ''),
                'last_name': pending.get('last_name', ''),
            }
        )

    return render(
        request,
        'accounts/google_complete_registration.html',
        {
            'form': form,
            'google_email': pending['email'],
        },
    )


@login_required
def verification_pending_view(request):
    """Show email verification state and resend control for the signed-in user."""
    resend_status = get_verification_resend_status(request.user)
    return render(
        request,
        'accounts/verification_pending.html',
        {
            'page_title': 'Email Verification',
            'resend_status': resend_status,
        },
    )


def resend_verification_view(request):
    """Resend verification email for an authenticated user or via anti-enumeration form."""
    if request.user.is_authenticated:
        if request.method != 'POST':
            return redirect('accounts:verification_pending')
        if request.user.is_email_verified:
            messages.info(request, 'Your email address is already verified.')
            return redirect('accounts:verification_pending')
        try:
            issue_and_send_verification_email(
                user=request.user,
                request=request,
                is_initial=False,
                enforce_cooldown=True,
            )
        except ValidationError as exc:
            messages.error(request, '; '.join(exc.messages))
        else:
            messages.success(
                request,
                'A new verification email has been sent. Please check your inbox.',
            )
        return redirect('accounts:verification_pending')

    sent = False
    if request.method == 'POST':
        form = ResendVerificationEmailForm(request.POST)
        turnstile_ok = True
        try:
            verify_turnstile_token(request=request, expected_action='resend_verification')
        except ValidationError as exc:
            turnstile_ok = False
            form.add_error(None, exc)
            messages.error(request, '; '.join(exc.messages))

        if turnstile_ok and form.is_valid():
            resend_verification_for_email(
                email=form.cleaned_data['email'],
                request=request,
            )
            messages.success(
                request,
                'If an unverified Volunteer account exists for that email address, a verification email has been sent.',
            )
            sent = True
    else:
        form = ResendVerificationEmailForm()

    return render(
        request,
        'accounts/verification_resend.html',
        {
            'form': form,
            'sent': sent,
        },
    )


def verify_email_view(request, token: str):
    """Validate single-use email verification token and render clear outcome state."""
    outcome = verify_email_token(raw_token=token)
    if outcome == VERIFICATION_RESULT_VERIFIED:
        messages.success(request, 'Your email address has been verified.')
        return render(
            request,
            'accounts/verification_success.html',
            {'page_title': 'Email Verified'},
        )

    is_expired = outcome == VERIFICATION_RESULT_EXPIRED
    is_reused = outcome == VERIFICATION_RESULT_REUSED
    return render(
        request,
        'accounts/verification_invalid.html',
        {
            'page_title': 'Verification Link Unavailable',
            'is_expired': is_expired,
            'is_reused': is_reused,
        },
    )


class CustomPasswordResetView(PasswordResetView):
    """Request a time-limited, single-use password reset link without email enumeration."""

    template_name = 'accounts/password_reset_form.html'
    form_class = StyledPasswordResetForm
    email_template_name = 'emails/password_reset_email.txt'
    subject_template_name = 'emails/password_reset_subject.txt'
    success_url = reverse_lazy('accounts:password_reset_done')

    def post(self, request, *args, **kwargs):
        form = self.get_form()
        try:
            verify_turnstile_token(request=request, expected_action='password_reset')
        except ValidationError as exc:
            form.add_error(None, exc)
            messages.error(request, '; '.join(exc.messages))
            return self.render_to_response(self.get_context_data(form=form))

        if form.is_valid():
            return self.form_valid(form)
        return self.form_invalid(form)


class CustomPasswordResetDoneView(PasswordResetDoneView):
    """Generic confirmation page never disclosing whether an email address is registered."""

    template_name = 'accounts/password_reset_done.html'


class CustomPasswordResetConfirmView(PasswordResetConfirmView):
    """Verify reset token, enforce Django password validators, and invalidate prior sessions."""

    template_name = 'accounts/password_reset_confirm.html'
    form_class = StyledSetPasswordForm
    success_url = reverse_lazy('accounts:password_reset_complete')

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        if user is None or not user.is_active or getattr(user, 'is_deleted', False):
            return None
        return user

    def form_valid(self, form):
        response = super().form_valid(form)
        revoke_all_user_sessions(
            user=form.user,
            actor=form.user,
            reason='password_reset',
        )
        from shifts.notification_services import notify_security_event

        with maintenance_write_transaction():
            audit_entry = record_audit_log(
                actor=form.user,
                action='USER_PASSWORD_RESET',
                entity_type='User',
                entity_id=form.user.id,
                new_state={'password_reset': True},
            )
            notify_security_event(
                user=form.user,
                title='Password reset completed',
                message='Your account password was reset and previous active sessions were revoked.',
                audit_log=audit_entry,
            )
        return response


class CustomPasswordResetCompleteView(PasswordResetCompleteView):
    """Password reset completion page redirecting users back to Sign In."""

    template_name = 'accounts/password_reset_complete.html'


@login_required
def profile_view(request):
    """Allow authenticated users to update profile details; require re-verification if Volunteer email changes."""
    if request.method == 'POST':
        _clear_one_time_recovery_codes(request)
        form = ProfileUpdateForm(request.POST, instance=request.user)
        if form.is_valid():
            blocked_by_2fa = False
            email_changed = False
            updated_user = None
            new_email = form.cleaned_data['email'].strip().lower()

            with maintenance_write_transaction():
                locked_user = User.objects.select_for_update().get(pk=request.user.pk)
                previous_email = locked_user.email.strip().lower()
                if locked_user.is_two_factor_enabled and new_email != previous_email:
                    blocked_by_2fa = True
                else:
                    locked_user.first_name = form.cleaned_data['first_name']
                    locked_user.last_name = form.cleaned_data['last_name']
                    locked_user.email = new_email
                    locked_user.phone = form.cleaned_data['phone']
                    locked_user.skills_bio = form.cleaned_data['skills_bio']
                    update_fields = [
                        'first_name',
                        'last_name',
                        'email',
                        'phone',
                        'skills_bio',
                        'updated_at',
                    ]
                    if new_email != previous_email:
                        email_changed = locked_user.role == User.Role.VOLUNTEER
                        locked_user.is_email_verified = False
                        locked_user.email_verified_at = None
                        locked_user.is_legacy_email_exempt = False
                        update_fields.extend([
                            'is_email_verified',
                            'email_verified_at',
                            'is_legacy_email_exempt',
                        ])
                        EmailVerificationToken.objects.filter(
                            user=locked_user,
                            used_at__isnull=True,
                            revoked_at__isnull=True,
                        ).update(revoked_at=timezone.now())
                    locked_user.save(update_fields=update_fields)
                    updated_user = locked_user

            if blocked_by_2fa:
                form.add_error(
                    'email',
                    'Disable two-factor authentication before changing your verified email address.',
                )
            else:
                request.user = updated_user
                if email_changed:
                    try:
                        issue_and_send_verification_email(
                            user=updated_user,
                            request=request,
                            is_initial=True,
                            enforce_cooldown=False,
                        )
                    except ValidationError as exc:
                        messages.warning(request, '; '.join(exc.messages))
                    else:
                        messages.info(
                            request,
                            'Your email address was updated. Please verify your new address using the link sent to your inbox.',
                        )
                messages.success(request, 'Your profile has been updated.')
                return redirect('accounts:profile')
        messages.error(request, 'Unable to save profile changes. Please check the fields below.')
    else:
        _clear_one_time_recovery_codes(request)
        form = ProfileUpdateForm(instance=request.user)

    google_social_account = SocialAccount.objects.filter(
        user=request.user,
        provider=SocialAccount.Provider.GOOGLE,
    ).first()
    remaining_recovery_codes = (
        get_remaining_recovery_code_count(request.user)
        if request.user.is_two_factor_enabled
        else 0
    )
    return render(
        request,
        'accounts/profile.html',
        {
            'form': form,
            'page_title': 'My Profile',
            'google_social_account': google_social_account,
            'google_oauth_enabled': is_google_oauth_enabled(),
            'has_usable_password': request.user.has_usable_password(),
            'google_link_form': GoogleLinkReauthForm(user=request.user),
            'google_disconnect_form': GoogleDisconnectReauthForm(user=request.user),
            'two_factor_reauth_form': SecurityPasswordReauthForm(user=request.user),
            'remaining_recovery_codes': remaining_recovery_codes,
            'active_sessions': get_active_user_sessions(
                user=request.user,
                current_session_key=getattr(request.session, 'session_key', None),
            ),
            'performance_profile': (
                get_volunteer_performance_profile(request.user)
                if request.user.role == User.Role.VOLUNTEER
                else None
            ),
        },
    )


_2FA_ACTION_SPECS = {
    'enroll': {
        'session_key': PENDING_2FA_ENROLL_SESSION_KEY,
        'purpose': TwoFactorChallenge.Purpose.ENROLL,
        'require_enabled': False,
        'verify_url_name': 'accounts:two_factor_enroll_verify',
        'resend_url_name': 'accounts:two_factor_enroll_resend',
        'cancel_url_name': 'accounts:two_factor_enroll_cancel',
        'page_title': 'Enable Two-Factor Authentication',
        'heading': 'Verify your email to enable 2FA',
        'lead_action': 'enabling Email OTP two-factor authentication',
        'submit_label': 'Verify & Enable 2FA',
        'allow_recovery': False,
    },
    'disable': {
        'session_key': PENDING_2FA_DISABLE_SESSION_KEY,
        'purpose': TwoFactorChallenge.Purpose.DISABLE,
        'require_enabled': True,
        'verify_url_name': 'accounts:two_factor_disable_confirm',
        'resend_url_name': 'accounts:two_factor_disable_resend',
        'cancel_url_name': 'accounts:two_factor_disable_cancel',
        'page_title': 'Disable Two-Factor Authentication',
        'heading': 'Confirm disabling two-factor authentication',
        'lead_action': 'disabling two-factor authentication on your account',
        'submit_label': 'Verify & Disable 2FA',
        'allow_recovery': True,
    },
    'regenerate': {
        'session_key': PENDING_2FA_REGEN_SESSION_KEY,
        'purpose': TwoFactorChallenge.Purpose.REGENERATE,
        'require_enabled': True,
        'verify_url_name': 'accounts:two_factor_recovery_verify',
        'resend_url_name': 'accounts:two_factor_recovery_resend',
        'cancel_url_name': 'accounts:two_factor_recovery_cancel',
        'page_title': 'Regenerate Recovery Codes',
        'heading': 'Verify your identity to regenerate backup codes',
        'lead_action': 'replacing all existing unused backup recovery codes',
        'submit_label': 'Verify & Generate New Codes',
        'allow_recovery': False,
    },
}


def _load_authenticated_2fa_action(request, action_key: str):
    spec = _2FA_ACTION_SPECS[action_key]
    pending = request.session.get(spec['session_key'])
    if not isinstance(pending, dict):
        return None, None

    try:
        expires_at = float(pending.get('expires_at') or 0)
    except (TypeError, ValueError):
        expires_at = 0

    if (
        pending.get('user_id') != request.user.id
        or not pending.get('challenge_id')
        or expires_at <= time.time()
    ):
        request.session.pop(spec['session_key'], None)
        return None, None

    if bool(request.user.is_two_factor_enabled) != bool(spec['require_enabled']):
        request.session.pop(spec['session_key'], None)
        return None, None

    challenge = TwoFactorChallenge.objects.filter(
        pk=pending['challenge_id'],
        user=request.user,
        purpose=spec['purpose'],
    ).first()
    if (
        challenge is None
        or challenge.consumed_at is not None
        or challenge.revoked_at is not None
        or challenge.is_expired()
    ):
        request.session.pop(spec['session_key'], None)
        return None, None

    return pending, challenge


def _start_authenticated_2fa_action(request, action_key: str):
    spec = _2FA_ACTION_SPECS[action_key]
    _clear_one_time_recovery_codes(request)
    form = SecurityPasswordReauthForm(request.POST, user=request.user)
    if not form.is_valid():
        err = '; '.join([str(e) for errs in form.errors.values() for e in errs]) or (
            'Current password confirmation is required.'
        )
        messages.error(request, err)
        return redirect('accounts:profile')

    try:
        challenge = issue_and_send_email_otp(
            user=request.user,
            purpose=spec['purpose'],
            auth_method=TwoFactorChallenge.AuthMethod.SESSION,
            request=request,
            enforce_cooldown=True,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect('accounts:profile')

    request.session[spec['session_key']] = {
        'user_id': request.user.id,
        'challenge_id': str(challenge.id),
        'expires_at': time.time() + _pending_2fa_ttl_seconds(),
    }
    request.session.modified = True
    return redirect(spec['verify_url_name'])


@require_POST
@login_required
def two_factor_enroll_start_view(request):
    """Require reauthentication and verified email before issuing an ENROLL Email OTP."""
    return _start_authenticated_2fa_action(request, 'enroll')


@require_POST
@login_required
def two_factor_disable_start_view(request):
    """Require reauthentication before issuing a DISABLE Email OTP challenge."""
    return _start_authenticated_2fa_action(request, 'disable')


@require_POST
@login_required
def two_factor_recovery_start_view(request):
    """Require reauthentication before issuing a REGENERATE recovery-codes Email OTP."""
    return _start_authenticated_2fa_action(request, 'regenerate')


@login_required
def two_factor_enroll_verify_view(request):
    """Verify ENROLL Email OTP, activate 2FA, and show recovery codes once."""
    return _handle_authenticated_2fa_verify(request, 'enroll')


@login_required
def two_factor_disable_confirm_view(request):
    """Confirm disabling 2FA using a DISABLE Email OTP or single-use recovery code."""
    return _handle_authenticated_2fa_verify(request, 'disable')


@login_required
def two_factor_recovery_verify_view(request):
    """Verify REGENERATE Email OTP, invalidate old recovery codes, and display new set once."""
    return _handle_authenticated_2fa_verify(request, 'regenerate')


def _handle_authenticated_2fa_verify(request, action_key: str):
    spec = _2FA_ACTION_SPECS[action_key]
    pending, challenge = _load_authenticated_2fa_action(request, action_key)
    if pending is None:
        messages.error(
            request,
            'Your security verification session has expired or is no longer active. Please try again from Profile.',
        )
        return redirect('accounts:profile')

    otp_form = TwoFactorOtpForm()
    recovery_form = TwoFactorRecoveryForm()

    if request.method == 'POST':
        verification_mode = (request.POST.get('verification_mode') or 'otp').strip()
        if action_key == 'disable' and verification_mode == 'recovery':
            recovery_form = TwoFactorRecoveryForm(request.POST)
            if recovery_form.is_valid():
                try:
                    disable_two_factor_for_user(
                        user=request.user,
                        verification_mode='recovery',
                        recovery_code=recovery_form.cleaned_data['recovery_code'],
                    )
                except ValidationError as exc:
                    err_text = '; '.join(exc.messages)
                    if 'Too many failed recovery code attempts' in err_text:
                        revoke_two_factor_challenge(challenge_id=challenge.id, user=request.user)
                        request.session.pop(spec['session_key'], None)
                        messages.error(request, err_text)
                        return redirect('accounts:profile')
                    recovery_form.add_error('recovery_code', exc)
                else:
                    request.session.pop(spec['session_key'], None)
                    _clear_one_time_recovery_codes(request)
                    revoke_other_user_sessions(
                        user=request.user,
                        current_session_key=getattr(request.session, 'session_key', None),
                        reason='two_factor_disabled',
                    )
                    messages.success(request, 'Two-factor authentication has been disabled on your account.')
                    return redirect('accounts:profile')
        else:
            otp_form = TwoFactorOtpForm(request.POST)
            if otp_form.is_valid():
                raw_code = otp_form.cleaned_data['otp_code']
                try:
                    if action_key == 'enroll':
                        codes = enable_two_factor_after_otp(
                            user=request.user,
                            challenge_id=challenge.id,
                            raw_code=raw_code,
                        )
                        request.session.pop(spec['session_key'], None)
                        revoke_other_user_sessions(
                            user=request.user,
                            current_session_key=getattr(request.session, 'session_key', None),
                            reason='two_factor_enabled',
                        )
                        _store_one_time_recovery_codes(request, codes=codes, context_label='enrolled')
                        messages.success(
                            request,
                            'Two-factor authentication is now enabled. Save your backup recovery codes below.',
                        )
                        return redirect('accounts:two_factor_recovery_codes')
                    elif action_key == 'disable':
                        disable_two_factor_for_user(
                            user=request.user,
                            verification_mode='otp',
                            challenge_id=challenge.id,
                            otp_code=raw_code,
                        )
                        request.session.pop(spec['session_key'], None)
                        _clear_one_time_recovery_codes(request)
                        revoke_other_user_sessions(
                            user=request.user,
                            current_session_key=getattr(request.session, 'session_key', None),
                            reason='two_factor_disabled',
                        )
                        messages.success(request, 'Two-factor authentication has been disabled on your account.')
                        return redirect('accounts:profile')
                    else:
                        codes = regenerate_recovery_codes_after_otp(
                            user=request.user,
                            challenge_id=challenge.id,
                            raw_code=raw_code,
                        )
                        request.session.pop(spec['session_key'], None)
                        revoke_other_user_sessions(
                            user=request.user,
                            current_session_key=getattr(request.session, 'session_key', None),
                            reason='recovery_codes_regenerated',
                        )
                        _store_one_time_recovery_codes(request, codes=codes, context_label='regenerated')
                        messages.success(
                            request,
                            'New backup recovery codes have been generated. Previous unused codes are now invalid.',
                        )
                        return redirect('accounts:two_factor_recovery_codes')
                except ValidationError as exc:
                    challenge.refresh_from_db()
                    if (
                        challenge.revoked_at is not None
                        or challenge.is_expired()
                        or challenge.failed_attempts >= challenge.max_attempts
                    ):
                        request.session.pop(spec['session_key'], None)
                        messages.error(request, '; '.join(exc.messages))
                        return redirect('accounts:profile')
                    otp_form.add_error('otp_code', exc)

    resend_status = get_email_otp_status(request.user, purpose=spec['purpose'])
    return render(
        request,
        'accounts/two_factor_action_verify.html',
        {
            'page_title': spec['page_title'],
            'action_key': action_key,
            'heading': spec['heading'],
            'lead_action': spec['lead_action'],
            'submit_label': spec['submit_label'],
            'allow_recovery': spec['allow_recovery'],
            'resend_url_name': spec['resend_url_name'],
            'cancel_url_name': spec['cancel_url_name'],
            'masked_email': _mask_email_hint(request.user.email),
            'otp_form': otp_form,
            'recovery_form': recovery_form,
            'resend_status': resend_status,
            'attempts_remaining': max(0, challenge.max_attempts - challenge.failed_attempts),
        },
    )


@require_POST
@login_required
def two_factor_action_resend_view(request, action_key: str):
    """Resend an authenticated 2FA management OTP (ENROLL / DISABLE / REGENERATE)."""
    if action_key not in _2FA_ACTION_SPECS:
        return redirect('accounts:profile')
    spec = _2FA_ACTION_SPECS[action_key]
    pending, _challenge = _load_authenticated_2fa_action(request, action_key)
    if pending is None:
        messages.error(request, 'Your security verification session has expired. Please start again.')
        return redirect('accounts:profile')

    try:
        new_challenge = issue_and_send_email_otp(
            user=request.user,
            purpose=spec['purpose'],
            auth_method=TwoFactorChallenge.AuthMethod.SESSION,
            request=request,
            enforce_cooldown=True,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect(spec['verify_url_name'])

    pending['challenge_id'] = str(new_challenge.id)
    pending['expires_at'] = time.time() + _pending_2fa_ttl_seconds()
    request.session[spec['session_key']] = pending
    request.session.modified = True
    messages.success(request, 'A fresh 6-digit verification code has been sent to your email address.')
    return redirect(spec['verify_url_name'])


@require_POST
@login_required
def two_factor_action_cancel_view(request, action_key: str):
    """Cancel an authenticated 2FA management challenge safely."""
    _clear_one_time_recovery_codes(request)
    spec = _2FA_ACTION_SPECS.get(action_key)
    if spec is not None:
        pending = request.session.pop(spec['session_key'], None)
        if isinstance(pending, dict) and pending.get('user_id') == request.user.id and pending.get('challenge_id'):
            revoke_two_factor_challenge(challenge_id=pending['challenge_id'], user=request.user)
    messages.info(request, 'Security verification cancelled.')
    return redirect('accounts:profile')


@require_POST
@login_required
def revoke_session_view(request, session_id):
    """Revoke one active session belonging strictly to the signed-in user."""
    _clear_one_time_recovery_codes(request)
    try:
        revoked = revoke_user_session(
            actor=request.user,
            session_id=session_id,
            reason='user_revoked',
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect('accounts:profile')

    current_key = getattr(request.session, 'session_key', None)
    if current_key and revoked.session_key_hash == hash_session_key(current_key):
        logout(request)
        messages.info(request, 'Your current session has been signed out.')
        return redirect('accounts:login')

    messages.success(request, f'Session "{revoked.device_label}" has been signed out.')
    return redirect('accounts:profile')


@require_POST
@login_required
def revoke_other_sessions_view(request):
    """Sign out every other active session for request.user while preserving the current session."""
    _clear_one_time_recovery_codes(request)
    current_key = getattr(request.session, 'session_key', None)
    if not current_key:
        request.session.save()
        current_key = request.session.session_key
    revoked_count = revoke_other_user_sessions(
        user=request.user,
        current_session_key=current_key,
        reason='user_revoke_others',
    )
    if revoked_count:
        messages.success(
            request,
            f'Signed out {revoked_count} other active session{"s" if revoked_count != 1 else ""}.',
        )
    else:
        messages.info(request, 'There are no other active sessions to sign out.')
    return redirect('accounts:profile')


@login_required
def two_factor_recovery_codes_view(request):
    """Display newly generated recovery codes at most once using atomic DB-session pop."""
    payload = _pop_one_time_recovery_codes_atomically(request)
    codes = None
    context_reason = ''
    if payload is not None:
        codes = payload['codes']
        context_reason = payload.get('context') or 'enrolled'

    return render(
        request,
        'accounts/two_factor_recovery_codes.html',
        {
            'page_title': 'Backup Recovery Codes',
            'codes': codes,
            'context_reason': context_reason,
            'remaining_recovery_codes': get_remaining_recovery_code_count(request.user),
        },
    )


@login_required
def google_link_start_view(request):
    """Require explicit confirmation / reauthentication before linking Google to the current user."""
    _clear_one_time_recovery_codes(request)
    if not is_google_oauth_enabled():
        messages.error(request, 'Google linking is not currently configured.')
        return redirect('accounts:profile')

    if SocialAccount.objects.filter(
        user=request.user,
        provider=SocialAccount.Provider.GOOGLE,
    ).exists():
        messages.info(request, 'A Google account is already connected to your profile.')
        return redirect('accounts:profile')

    if request.method == 'POST':
        form = GoogleLinkReauthForm(request.POST, user=request.user)
        if form.is_valid():
            request.session[GOOGLE_LINK_REAUTH_SESSION_KEY] = {
                'user_id': request.user.id,
                'expires_at': time.time() + GOOGLE_LINK_REAUTH_TTL_SECONDS,
            }
            request.session[GOOGLE_OAUTH_INTENT_SESSION_KEY] = 'link'
            client = get_google_oauth_client()
            return client.authorize_redirect(
                request,
                get_google_redirect_uri(request),
                prompt='select_account',
            )
    else:
        form = GoogleLinkReauthForm(user=request.user)

    return render(
        request,
        'accounts/google_link_confirm.html',
        {
            'form': form,
            'page_title': 'Connect Google Account',
        },
    )


@require_POST
@login_required
def google_disconnect_view(request, social_id: int | None = None):
    """Explicitly disconnect Google after verifying password reauthentication and usable fallback."""
    form = GoogleDisconnectReauthForm(request.POST, user=request.user)
    if not form.is_valid():
        err = '; '.join(
            [str(e) for errs in form.errors.values() for e in errs]
        ) or 'Password confirmation is required to disconnect Google.'
        messages.error(request, err)
        return redirect('accounts:profile')

    target = None
    if social_id is not None:
        target = get_object_or_404(SocialAccount, pk=social_id)
    try:
        unlink_google_account(actor=request.user, social_account=target)
    except (ValidationError, PermissionDenied) as exc:
        if isinstance(exc, PermissionDenied):
            raise
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(request, 'Your Google account has been disconnected.')
    return redirect('accounts:profile')


@login_required
def set_password_view(request):
    """Mandatory onboarding for Google-only accounts: create a local sign-in password.

    Server-side enforcement lives in ``MandatoryPasswordSetupMiddleware``; this view
    only ever writes the password for ``request.user`` (no target user id is read),
    uses Django's ``SetPasswordForm``/``set_password()`` hashing and validators, and
    redirects to the role dashboard once onboarding completes.

    Idle-timeout decision: password setup is an explicit human action, so it may
    renew the inactivity window, but it must never reset ``created_at`` or
    extend the seven-day absolute deadline.
    """
    _clear_one_time_recovery_codes(request)
    if not request.user.is_active or getattr(request.user, 'is_deleted', False):
        logout(request)
        messages.error(
            request,
            'This account is no longer active and cannot create a password. Please contact an Administrator.',
        )
        return redirect('accounts:login')
    if request.user.has_usable_password():
        messages.info(
            request,
            'Your account already has a password configured. Use Forgot Password if you need to reset it.',
        )
        return redirect('accounts:profile')

    if request.method == 'POST':
        form = StyledSetPasswordForm(request.user, request.POST)
        if form.is_valid():
            with maintenance_write_transaction():
                user = form.save()
                audit_entry = record_audit_log(
                    actor=user,
                    action='USER_PASSWORD_SET',
                    entity_type='User',
                    entity_id=user.id,
                    previous_state={'has_usable_password': False},
                    new_state={'has_usable_password': True},
                )
                from shifts.notification_services import notify_security_event

                notify_security_event(
                    user=user,
                    title='Account password set',
                    message='A local sign-in password was added to your account.',
                    audit_log=audit_entry,
                )
            old_session_key = request.session.session_key
            update_session_auth_hash(request, user)
            if not request.session.session_key:
                request.session.save()
            rotated_session = rotate_user_session_key(
                user=user,
                old_raw_session_key=old_session_key or '',
                new_raw_session_key=request.session.session_key,
                now=timezone.now(),
            )
            request.session['_vc_session_tracked'] = True
            request.session.set_expiry(rotated_session.expires_at)
            request.session.modified = True
            revoke_other_user_sessions(
                user=user,
                current_session_key=request.session.session_key,
                reason='password_set',
            )
            messages.success(
                request,
                'Your VolunteerConnect password has been created. '
                'You can now sign in with email/username & password or Google.',
            )
            return redirect('core:dashboard')
        messages.error(request, 'Please correct the password validation errors below.')
    else:
        form = StyledSetPasswordForm(request.user)

    return render(
        request,
        'accounts/set_password.html',
        {
            'form': form,
            'page_title': 'Create Your Password',
        },
    )


def _load_pending_delete_otp_challenge(request):
    pending = request.session.get(PENDING_DELETE_OTP_SESSION_KEY)
    if not isinstance(pending, dict):
        return None, None
    try:
        expires_at = float(pending.get('expires_at') or 0)
    except (TypeError, ValueError):
        expires_at = 0

    if (
        pending.get('user_id') != request.user.id
        or not pending.get('challenge_id')
        or expires_at <= time.time()
    ):
        request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
        return None, None

    challenge = TwoFactorChallenge.objects.filter(
        pk=pending['challenge_id'],
        user=request.user,
        purpose=TwoFactorChallenge.Purpose.DELETE_ACCOUNT,
    ).first()
    if (
        challenge is None
        or challenge.consumed_at is not None
        or challenge.revoked_at is not None
        or challenge.is_expired()
    ):
        request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
        return None, None

    return pending, challenge


def _reject_inactive_or_deleted_user(request):
    if not request.user.is_active or getattr(request.user, 'is_deleted', False):
        request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
        logout(request)
        messages.error(request, 'This account is no longer active.')
        return redirect('accounts:login')
    return None


@login_required
def account_delete_view(request):
    """Preflight, reauthentication and confirmation that submit an Admin-reviewed deletion request.

    This is the canonical self-service deletion entry point. It never anonymizes the
    account itself: a successful submission creates a PENDING
    ``AccountDeletionRequest`` that only an Administrator can approve, and approval
    runs the locked ``delete_and_anonymize_user_account`` service.
    """
    _clear_one_time_recovery_codes(request)
    rejected = _reject_inactive_or_deleted_user(request)
    if rejected is not None:
        return rejected

    if request.user.role == User.Role.ADMIN:
        messages.error(
            request,
            'Administrator accounts cannot be deleted through the account deletion request workflow.',
        )
        return redirect('accounts:profile')

    uses_password = request.user.has_usable_password()
    has_verified_email = bool(request.user.is_email_verified and (request.user.email or '').strip())
    eligibility = evaluate_account_deletion_eligibility(request.user)
    pending_otp, otp_challenge = (None, None) if uses_password else _load_pending_delete_otp_challenge(request)

    form = AccountDeleteConfirmForm(user=request.user)

    if request.method == 'POST':
        form = AccountDeleteConfirmForm(request.POST, user=request.user)
        if not eligibility.eligible:
            request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
            audit_entry = record_failed_audit_log(
                actor=request.user,
                action='USER_ACCOUNT_DELETE_BLOCKED',
                entity_type='User',
                entity_id=request.user.id,
                reason='active_responsibilities_remain',
                details='Account deletion blocked due to active responsibilities.',
            )
            from shifts.notification_services import notify_security_event

            notify_security_event(
                user=request.user,
                title='Account deletion attempt blocked',
                message=(
                    'An account deletion request was blocked because active responsibilities '
                    'or commitments remain on your account.'
                ),
                target_kind='security_delete_blocked',
                audit_log=audit_entry,
            )
            messages.error(
                request,
                'Your account cannot be deleted until all listed responsibilities and commitments are resolved.',
            )
        elif not uses_password and not has_verified_email:
            request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
            form.add_error(
                None,
                'A verified email address is required to verify account deletion.',
            )
        elif form.is_valid():
            reauth_ok = False
            if uses_password:
                try:
                    verify_delete_account_password(
                        user=request.user,
                        raw_password=form.cleaned_data['current_password'],
                    )
                    reauth_ok = True
                except ValidationError as exc:
                    form.add_error(None, exc)
            else:
                if otp_challenge is None:
                    msg = 'Please request a 6-digit verification code sent to your email address first.'
                    form.add_error(None, msg)
                    messages.error(request, msg)
                else:
                    try:
                        verify_email_otp_challenge(
                            challenge_id=otp_challenge.id,
                            user=request.user,
                            raw_code=form.cleaned_data['otp_code'],
                            expected_purpose=TwoFactorChallenge.Purpose.DELETE_ACCOUNT,
                        )
                        reauth_ok = True
                    except ValidationError as exc:
                        form.add_error('otp_code', '; '.join(exc.messages))
                        refreshed = TwoFactorChallenge.objects.filter(pk=otp_challenge.pk).first()
                        if (
                            refreshed is None
                            or refreshed.consumed_at is not None
                            or refreshed.revoked_at is not None
                            or refreshed.is_expired()
                        ):
                            request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
                            otp_challenge = None
                            messages.error(request, '; '.join(exc.messages))
                    else:
                        request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
                        otp_challenge = None

            if reauth_ok:
                request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
                try:
                    submit_account_deletion_request(
                        actor=request.user,
                        reason=form.cleaned_data.get('reason', ''),
                    )
                except AccountDeletionBlockedError as exc:
                    eligibility = exc.eligibility
                    audit_entry = record_failed_audit_log(
                        actor=request.user,
                        action='USER_ACCOUNT_DELETE_BLOCKED',
                        entity_type='User',
                        entity_id=request.user.id,
                        reason='active_responsibilities_changed',
                        details='Account deletion request blocked due to concurrent active responsibilities.',
                    )
                    from shifts.notification_services import notify_security_event

                    notify_security_event(
                        user=request.user,
                        title='Account deletion attempt blocked',
                        message=(
                            'An account deletion request was blocked because active responsibilities '
                            'or commitments changed.'
                        ),
                        target_kind='security_delete_blocked',
                        audit_log=audit_entry,
                    )
                    messages.error(
                        request,
                        'Account deletion was blocked because active responsibilities changed. Please resolve them before retrying.',
                    )
                except ValidationError as exc:
                    form.add_error(None, exc)
                else:
                    messages.success(
                        request,
                        'Your deletion request was submitted. An Administrator will review it, and '
                        'your account stays active until it is approved.',
                    )
                    return redirect('accounts:account_deletion_request')

    resend_status = (
        get_email_otp_status(request.user, purpose=TwoFactorChallenge.Purpose.DELETE_ACCOUNT)
        if (not uses_password and has_verified_email)
        else {'can_resend': False, 'cooldown_remaining_seconds': 0, 'hourly_limit_reached': False}
    )

    return render(
        request,
        'accounts/account_delete_confirm.html',
        {
            'page_title': 'Delete Account',
            'eligibility': eligibility,
            'blocker_summaries': summarize_blockers_for_display(eligibility),
            'uses_password': uses_password,
            'has_verified_email': has_verified_email,
            'otp_challenge': otp_challenge,
            'attempts_remaining': (
                max(0, otp_challenge.max_attempts - otp_challenge.failed_attempts)
                if otp_challenge is not None
                else 0
            ),
            'masked_email': _mask_email_hint(request.user.email),
            'resend_status': resend_status,
            'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
            'form': form,
        },
    )


@require_POST
@login_required
def account_delete_otp_start_view(request):
    """Issue a single-use DELETE_ACCOUNT Email OTP for Google-only (passwordless) users."""
    _clear_one_time_recovery_codes(request)
    rejected = _reject_inactive_or_deleted_user(request)
    if rejected is not None:
        return rejected

    if request.user.has_usable_password():
        messages.info(request, 'Confirm your current password below to delete your account.')
        return redirect('accounts:account_delete')

    eligibility = evaluate_account_deletion_eligibility(request.user)
    if not eligibility.eligible:
        request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
        messages.error(
            request,
            'Resolve all listed active responsibilities before requesting a deletion verification code.',
        )
        return redirect('accounts:account_delete')

    if not request.user.is_email_verified:
        request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
        messages.error(
            request,
            'A verified email address is required before requesting a deletion verification code.',
        )
        return redirect('accounts:account_delete')

    try:
        challenge = issue_and_send_email_otp(
            user=request.user,
            purpose=TwoFactorChallenge.Purpose.DELETE_ACCOUNT,
            auth_method=TwoFactorChallenge.AuthMethod.SESSION,
            request=request,
            enforce_cooldown=True,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect('accounts:account_delete')

    request.session[PENDING_DELETE_OTP_SESSION_KEY] = {
        'user_id': request.user.id,
        'challenge_id': str(challenge.id),
        'expires_at': time.time() + _pending_2fa_ttl_seconds(),
    }
    request.session.modified = True
    messages.info(
        request,
        f'A 6-digit verification code was sent to {_mask_email_hint(request.user.email)}.',
    )
    return redirect('accounts:account_delete')


@require_POST
@login_required
def account_delete_otp_cancel_view(request):
    """Revoke any pending DELETE_ACCOUNT OTP challenge and clear deletion session state."""
    pending = request.session.pop(PENDING_DELETE_OTP_SESSION_KEY, None)
    if isinstance(pending, dict) and pending.get('challenge_id') and request.user.is_authenticated:
        revoke_two_factor_challenge(
            challenge_id=pending['challenge_id'],
            user=request.user,
        )
    messages.info(request, 'Account deletion verification was cancelled.')
    return redirect('accounts:profile')


def account_deleted_view(request):
    """Render neutral post-deletion confirmation without exposing former PII."""
    return render(
        request,
        'accounts/account_deleted.html',
        {'page_title': 'Account Deleted'},
    )


@role_required(User.Role.ADMIN)
def admin_user_list_view(request):
    """Admin-only user directory with search and role/active filters."""
    users = User.objects.select_related('assigned_zone__event').order_by('-date_joined', 'username')

    search_query = request.GET.get('q', '').strip()
    role_filter = request.GET.get('role', '').strip()
    active_filter = request.GET.get('is_active', '').strip()

    if search_query:
        users = users.filter(
            is_deleted=False,
        ).filter(
            Q(username__icontains=search_query) | Q(email__icontains=search_query)
        )
    if role_filter and role_filter in User.Role.values:
        users = users.filter(role=role_filter)
    if active_filter == 'true':
        users = users.filter(is_active=True, is_deleted=False)
    elif active_filter == 'false':
        users = users.filter(is_active=False)

    return render(
        request,
        'accounts/admin_user_list.html',
        {
            'page_title': 'User & Role Management',
            'users_list': users,
            'role_choices': User.Role.choices,
            'search_query': search_query,
            'role_filter': role_filter,
            'active_filter': active_filter,
        },
    )


@role_required(User.Role.ADMIN)
def admin_user_detail_view(request, user_id: int):
    """Admin-only user detail page (never exposes sensitive credentials)."""
    target_user = get_object_or_404(User, pk=user_id)
    assigned_zone = Zone.objects.filter(zone_lead=target_user).select_related('event').first()
    can_change_role = (
        target_user.pk != request.user.pk
        and target_user.is_active
        and not target_user.is_deleted
        and target_user.role != User.Role.ADMIN
    )

    performance_profile = (
        get_volunteer_performance_profile(target_user)
        if target_user.role == User.Role.VOLUNTEER
        else None
    )

    return render(
        request,
        'accounts/admin_user_detail.html',
        {
            'page_title': f'User: {target_user.display_username}',
            'target_user': target_user,
            'assigned_zone': assigned_zone,
            'can_change_role': can_change_role,
            'performance_profile': performance_profile,
        },
    )


@role_required(User.Role.ADMIN)
def admin_user_change_role_view(request, user_id: int):
    """Admin-only role change confirmation (GET) and execution (POST)."""
    target_user = get_object_or_404(User, pk=user_id)
    if target_user.is_deleted:
        messages.error(request, "Deleted accounts can't have their role changed.")
        return redirect('accounts:admin_user_detail', user_id=target_user.id)
    assigned_zone = Zone.objects.filter(zone_lead=target_user).select_related('event').first()

    if request.method == 'POST':
        form = AdminRoleChangeForm(request.POST, target_user=target_user)
        if form.is_valid():
            try:
                updated = change_user_role(
                    actor=request.user,
                    target_user=target_user,
                    new_role=form.cleaned_data['role'],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request,
                    f'{updated.username} role updated to {updated.get_role_display()}.',
                )
                return redirect('accounts:admin_user_detail', user_id=updated.id)
    else:
        form = AdminRoleChangeForm(target_user=target_user)

    return render(
        request,
        'accounts/admin_user_change_role.html',
        {
            'page_title': f'Change Role: {target_user.username}',
            'target_user': target_user,
            'assigned_zone': assigned_zone,
            'form': form,
        },
    )


@login_required
@require_GET
def account_deletion_request_view(request):
    """Read-only status and history of the signed-in user's own deletion requests.

    This page never creates, modifies, approves, rejects or cancels a request. The sole
    submission route is the identity-verified confirmation page at
    ``accounts:account_delete`` (``/profile/delete/``), which files a PENDING request
    and redirects back here.
    """
    if request.user.role == User.Role.ADMIN:
        messages.error(
            request,
            'Administrator accounts cannot be deleted through the account deletion request workflow.',
        )
        return redirect('accounts:profile')

    eligibility = evaluate_account_deletion_eligibility(request.user)
    pending_request = get_pending_deletion_request_for_user(request.user)

    return render(
        request,
        'accounts/account_deletion_request.html',
        {
            'page_title': 'Account Deletion Request Status',
            'eligibility': eligibility,
            'blocker_summaries': summarize_blockers_for_display(eligibility),
            'pending_request': pending_request,
            'request_history': get_user_deletion_request_history(request.user),
        },
    )


@role_required(User.Role.ADMIN)
def admin_deletion_request_list_view(request):
    """Admin-only queue of account deletion requests awaiting a decision."""
    _page_obj, context = get_admin_deletion_request_queryset(request.GET)
    context['page_title'] = 'Account Deletion Requests'
    return render(request, 'accounts/admin_deletion_request_list.html', context)


@role_required(User.Role.ADMIN)
def admin_deletion_request_detail_view(request, request_id: int):
    """Admin-only review page for a single account deletion request."""
    deletion_request = get_object_or_404(
        AccountDeletionRequest.objects.select_related('requester', 'reviewed_by'),
        pk=request_id,
    )
    requester = deletion_request.requester
    eligibility = (
        None
        if requester.is_deleted
        else evaluate_account_deletion_eligibility(requester)
    )

    return render(
        request,
        'accounts/admin_deletion_request_detail.html',
        {
            'page_title': f'Deletion Request #{deletion_request.id}',
            'deletion_request': deletion_request,
            'requester': requester,
            'eligibility': eligibility,
            'blocker_summaries': summarize_blockers_for_display(eligibility) if eligibility else [],
            'is_own_request': deletion_request.requester_id == request.user.id,
            'is_pending': deletion_request.status == AccountDeletionRequest.Status.PENDING,
            'decision_form': AccountDeletionDecisionForm(),
        },
    )


@require_POST
@role_required(User.Role.ADMIN)
def admin_deletion_request_approve_view(request, request_id: int):
    """Approve one pending request and anonymize the account through the existing service."""
    form = AccountDeletionDecisionForm(request.POST)
    if form.is_valid():
        try:
            approve_account_deletion_request(
                actor=request.user,
                request_id=request_id,
                decision_reason=form.cleaned_data['decision_reason'],
            )
        except AccountDeletionBlockedError:
            messages.error(
                request,
                'This account is no longer eligible for deletion. Review the current blockers '
                'and ask the account holder to resolve them before approving.',
            )
        except PermissionDenied:
            messages.error(request, 'You cannot approve your own account deletion request.')
        except ValidationError as exc:
            for error in exc.messages:
                messages.error(request, error)
        else:
            messages.success(
                request,
                'Deletion request approved. The account was anonymized and the decision was '
                'recorded in the audit trail.',
            )
    else:
        messages.error(request, 'The decision note was not valid. Please try again.')
    return redirect('accounts:admin_deletion_request_detail', request_id=request_id)


@require_POST
@role_required(User.Role.ADMIN)
def admin_deletion_request_reject_view(request, request_id: int):
    """Reject one pending request, keeping the account active and notifying the requester."""
    form = AccountDeletionDecisionForm(request.POST)
    reason = form.cleaned_data['decision_reason'] if form.is_valid() else ''
    if not reason:
        messages.error(request, 'A rejection reason is required.')
        return redirect('accounts:admin_deletion_request_detail', request_id=request_id)
    try:
        reject_account_deletion_request(
            actor=request.user,
            request_id=request_id,
            decision_reason=reason,
        )
    except PermissionDenied:
        messages.error(request, 'You cannot review your own account deletion request.')
    except ValidationError as exc:
        for error in exc.messages:
            messages.error(request, error)
    else:
        messages.success(
            request,
            'Deletion request rejected. The account remains active and the requester was notified.',
        )
    return redirect('accounts:admin_deletion_request_detail', request_id=request_id)
