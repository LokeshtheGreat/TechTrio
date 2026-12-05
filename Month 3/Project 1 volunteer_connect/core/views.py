"""Core routing, role landing dashboards, Admin system management, and 403 handler views."""
from core.session_policy import background_poll, json_endpoint
import secrets
import time

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_http_methods

from accounts.models import AccountDeletionRequest, User
from audit.models import AuditLog
from audit.services import SYSTEM_RESET_ENTITY_TYPE, record_failed_audit_log
from core.forms import SystemResetConfirmForm
from core.permissions import get_dashboard_url_name, role_required
from core.services import (
    COMPLETE_RESET_PHRASE,
    OPERATIONAL_RESET_PHRASE,
    execute_complete_system_reset,
    execute_operational_data_reset,
    get_system_reset_preview_counts,
)
from events.models import Announcement, Event
from shifts import selectors
from shifts.models import Notification, Signup
from shifts.performance_selectors import get_volunteer_performance_profile


def home_view(request):
    """Redirect authenticated users to their role dashboard, others to login."""
    if request.user.is_authenticated:
        return redirect('core:dashboard')
    return redirect('accounts:login')


def healthz_view(request):
    """Liveness probe for the hosting platform.

    Deliberately database-independent and template-free: it performs no ORM query,
    renders no template (so no context processor runs) and requires no session, so
    it stays 200 even while the database is unreachable or a migration is pending.
    """
    return JsonResponse({'status': 'ok'}, status=200)


@login_required
def dashboard_router_view(request):
    """Route authenticated users to their role-specific landing page."""
    return redirect(get_dashboard_url_name(request.user))


@role_required(User.Role.ADMIN)
def admin_dashboard_view(request):
    """Admin governance landing dashboard showing pending signup overview and management links."""
    pending_qs = Signup.objects.filter(status=Signup.Status.PENDING)
    pending_requests_count = pending_qs.count()
    unassigned_pending_count = pending_qs.filter(shift__zone__zone_lead__isnull=True).count()
    return render(
        request,
        'dashboards/admin_dashboard.html',
        {
            'page_title': 'Admin Dashboard',
            'pending_requests_count': pending_requests_count,
            'unassigned_pending_count': unassigned_pending_count,
            'total_events_count': Event.objects.count(),
            'active_users_count': User.objects.filter(is_active=True).count(),
            'pending_deletion_requests_count': (
                AccountDeletionRequest.objects.filter(
                    status=AccountDeletionRequest.Status.PENDING
                ).count()
            ),
        },
    )


@role_required(User.Role.ORGANIZER)
def organizer_dashboard_view(request):
    """Organizer event console showing live DB-backed metrics scoped to owned events."""
    metrics = selectors.get_organizer_dashboard_metrics(request.user)
    return render(
        request,
        'dashboards/organizer_dashboard.html',
        {
            'page_title': 'Organizer Dashboard',
            **metrics,
        },
    )


@role_required(User.Role.ZONE_LEAD)
def zone_lead_dashboard_view(request):
    """Zone Lead operational workspace dashboard scoped strictly to their assigned Zone."""
    context = selectors.get_zone_lead_dashboard_context(request.user)
    context['page_title'] = 'Zone Lead Dashboard'
    return render(
        request,
        'dashboards/zone_lead_dashboard.html',
        context,
    )


@role_required(User.Role.VOLUNTEER, require_verified_volunteer=False)
def volunteer_dashboard_view(request):
    """Volunteer landing dashboard showing verification guidance or verified/legacy schedule summary."""
    if not request.user.has_volunteer_verification_clearance:
        return render(
            request,
            'dashboards/volunteer_dashboard.html',
            {
                'page_title': 'Volunteer Dashboard',
                'confirmed_count': 0,
                'pending_count': 0,
                'available_shifts': [],
                'recent_announcements': [],
                'volunteer_notifications': [],
                'unread_notifications_count': 0,
            },
        )

    confirmed_count = Signup.objects.filter(
        volunteer=request.user,
        status=Signup.Status.CONFIRMED,
    ).count()
    pending_count = Signup.objects.filter(
        volunteer=request.user,
        status=Signup.Status.PENDING,
    ).count()
    recent_announcements = (
        Announcement.objects.filter(is_active=True)
        .filter(Q(event__isnull=True) | Q(event__status=Event.Status.PUBLISHED))
        .select_related('event')
        .order_by('-created_at', '-id')[:5]
    )
    notif_ctx = selectors.get_volunteer_notifications_context(request.user, limit=10)
    performance_profile = get_volunteer_performance_profile(request.user)
    # Same discoverable queryset as the Find Shifts page, so the dashboard and the
    # dedicated discovery surface can never disagree about what is available.
    available_shifts = selectors.get_discoverable_shifts_context(request.user, {})['shifts']
    return render(
        request,
        'dashboards/volunteer_dashboard.html',
        {
            'page_title': 'Volunteer Dashboard',
            'confirmed_count': confirmed_count,
            'pending_count': pending_count,
            'available_shifts': available_shifts,
            'recent_announcements': recent_announcements,
            'volunteer_notifications': notif_ctx['volunteer_notifications'],
            'unread_notifications_count': notif_ctx['unread_notifications_count'],
            'performance_profile': performance_profile,
        },
    )


def access_denied_view(request, exception=None):
    """Render HTTP 403 Access Denied page."""
    return render(
        request,
        'core/403.html',
        {'page_title': 'Access Denied'},
        status=403,
    )


RESET_TOKEN_SESSION_KEY = '_system_reset_tokens'
RESET_TOKEN_TTL_SECONDS = 900
MAX_SESSION_RESET_TOKENS = 10


def _prune_reset_token_store(raw_store, *, now: float) -> dict[str, dict]:
    if not isinstance(raw_store, dict):
        return {}
    pruned = {}
    for tok, meta in raw_store.items():
        if (
            isinstance(tok, str)
            and isinstance(meta, dict)
            and float(meta.get('expires_at') or 0) >= now
        ):
            pruned[tok] = meta
    if len(pruned) > MAX_SESSION_RESET_TOKENS:
        for stale_key in list(pruned.keys())[:-MAX_SESSION_RESET_TOKENS]:
            pruned.pop(stale_key, None)
    return pruned


def _issue_reset_submission_token(request, *, mode: str) -> str:
    now = time.time()
    store = _prune_reset_token_store(request.session.get(RESET_TOKEN_SESSION_KEY), now=now)
    token = secrets.token_urlsafe(32)
    store[token] = {
        'user_id': request.user.pk,
        'mode': mode,
        'expires_at': now + RESET_TOKEN_TTL_SECONDS,
    }
    if len(store) > MAX_SESSION_RESET_TOKENS:
        for stale_key in list(store.keys())[:-MAX_SESSION_RESET_TOKENS]:
            store.pop(stale_key, None)
    request.session[RESET_TOKEN_SESSION_KEY] = store
    request.session.modified = True
    return token


def _consume_reset_submission_token(request, *, mode: str) -> tuple[bool, int, str]:
    """Validate, bind-check, and consume a mandatory single-use submission token."""
    raw_token = request.POST.get('submission_token')
    if not isinstance(raw_token, str):
        return False, 400, 'Missing reset submission token. Please load the confirmation page again.'

    token = raw_token.strip()
    if not (16 <= len(token) <= 128) or not all(ch.isalnum() or ch in '-_' for ch in token):
        return False, 400, 'Malformed reset submission token.'

    raw_store = request.session.get(RESET_TOKEN_SESSION_KEY)
    if not isinstance(raw_store, dict) or token not in raw_store:
        return False, 400, 'Invalid or already-consumed reset submission token. Please review current counts and try again.'

    store = dict(raw_store)
    entry = store.pop(token, None)
    request.session[RESET_TOKEN_SESSION_KEY] = store
    request.session.modified = True

    if not isinstance(entry, dict):
        return False, 400, 'Invalid reset submission token.'
    if entry.get('user_id') != request.user.pk:
        return False, 403, 'Submission token is not valid for your Administrator account.'
    if entry.get('mode') != mode:
        return False, 400, 'Submission token does not match the selected reset operation.'
    if float(entry.get('expires_at') or 0) < time.time():
        return False, 400, 'Reset submission token has expired. Please review the confirmation page again.'
    return True, 200, ''


def _apply_validation_error_to_form(form: SystemResetConfirmForm, exc: ValidationError) -> None:
    if hasattr(exc, 'error_dict'):
        for field, errs in exc.message_dict.items():
            target_field = field if field in form.fields else None
            for err in errs:
                form.add_error(target_field, err)
    else:
        form.add_error(None, exc)


@role_required(User.Role.ADMIN)
@require_GET
def admin_data_reset_overview_view(request):
    """Admin-only System Management -> Data Reset overview page."""
    counts = get_system_reset_preview_counts(actor=request.user)
    recent_resets = (
        AuditLog.objects.filter(entity_type=SYSTEM_RESET_ENTITY_TYPE)
        .order_by('-timestamp', '-id')[:10]
    )
    return render(
        request,
        'core/admin_data_reset.html',
        {
            'page_title': 'System Management · Data Reset',
            'counts': counts,
            'operational_phrase': OPERATIONAL_RESET_PHRASE,
            'complete_phrase': COMPLETE_RESET_PHRASE,
            'recent_resets': recent_resets,
        },
    )


def _handle_reset_confirmation(
    request,
    *,
    mode: str,
    title: str,
    subtitle: str,
    expected_phrase: str,
    action_label: str,
    executor,
):
    counts = get_system_reset_preview_counts(actor=request.user)
    response_status = 200

    if request.method == 'POST':
        form = SystemResetConfirmForm(request.POST, expected_phrase=expected_phrase)
        action_name = (
            'SYSTEM_OPERATIONAL_RESET' if mode == 'operational' else 'SYSTEM_COMPLETE_RESET'
        )
        token_ok, error_status, token_error = _consume_reset_submission_token(request, mode=mode)
        if not token_ok:
            record_failed_audit_log(
                actor=request.user,
                action=action_name,
                entity_type=SYSTEM_RESET_ENTITY_TYPE,
                entity_id=request.user.pk,
                reason=token_error,
            )
            form.add_error(None, token_error)
            messages.error(request, token_error)
            response_status = error_status
        elif form.is_valid():
            try:
                kwargs = {
                    'actor': request.user,
                    'confirmation_phrase': form.cleaned_data['confirmation_phrase'],
                    'password': form.cleaned_data['password'],
                    'confirmed': form.cleaned_data['confirm_irreversible'],
                }
                if mode == 'complete':
                    kwargs['session_key'] = request.session.session_key
                result = executor(**kwargs)
            except ValidationError as exc:
                _apply_validation_error_to_form(form, exc)
                messages.error(request, 'Reset confirmation failed validation. Please verify your phrase and password.')
            else:
                total_deleted = sum(result['deleted_counts'].values())
                if mode == 'operational':
                    messages.success(
                        request,
                        f'Operational Data Reset completed ({total_deleted} records deleted; '
                        f'{result["preserved_user_count"]} user accounts preserved).',
                    )
                else:
                    messages.success(
                        request,
                        f'Complete System Reset completed ({total_deleted} records deleted; '
                        f'only your Administrator account remains active).',
                    )
                return redirect('core:admin_data_reset')
        else:
            messages.error(request, 'Please complete all required confirmation fields below.')
    else:
        form = SystemResetConfirmForm(expected_phrase=expected_phrase)

    return render(
        request,
        'core/admin_data_reset_confirm.html',
        {
            'page_title': title,
            'mode': mode,
            'confirm_title': title,
            'confirm_subtitle': subtitle,
            'expected_phrase': expected_phrase,
            'action_label': action_label,
            'counts': counts,
            'form': form,
            'submission_token': _issue_reset_submission_token(request, mode=mode),
        },
        status=response_status,
    )


@role_required(User.Role.ADMIN)
@require_http_methods(['GET', 'POST'])
def admin_operational_reset_confirm_view(request):
    """Independent confirmation and execution workflow for Operational Data Reset."""
    return _handle_reset_confirmation(
        request,
        mode='operational',
        title='Confirm Operational Data Reset',
        subtitle='Deletes all Events, Zones, Shifts, operational workflows, and operational audit logs while keeping every user account and role.',
        expected_phrase=OPERATIONAL_RESET_PHRASE,
        action_label='Execute Operational Data Reset',
        executor=execute_operational_data_reset,
    )


@role_required(User.Role.ADMIN)
@require_http_methods(['GET', 'POST'])
def admin_complete_reset_confirm_view(request):
    """Independent confirmation and execution workflow for Complete System Reset."""
    return _handle_reset_confirmation(
        request,
        mode='complete',
        title='Confirm Complete System Reset',
        subtitle='Permanently deletes all operational data and every user account except your currently authenticated Administrator account.',
        expected_phrase=COMPLETE_RESET_PHRASE,
        action_label='Execute Complete System Reset',
        executor=execute_complete_system_reset,
    )




# --- Unified Notification Centre (recipient-scoped, role-authorized click-through) ---


def _notification_centre_context(request):
    """Build the recipient-scoped Notification Centre context via the shared selector."""
    from shifts.selectors import get_notification_centre_context

    context = get_notification_centre_context(request.user, request.GET)
    context['page_title'] = 'My Notifications'
    context['live_poll_url'] = reverse('core:live_notifications_summary')
    return context


def _notification_redirect_target(request) -> str:
    """Return a safe post-action redirect target, falling back to the centre."""
    candidate = (request.POST.get('next') or request.GET.get('next') or '').strip()
    if candidate and url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return reverse('core:notification_centre')


@login_required
def notification_centre_view(request):
    return render(request, 'core/notification_centre.html', _notification_centre_context(request))


@login_required
def notification_open_view(request, notification_id):
    """Validate the recipient and live target, mark read, then redirect to the target."""
    from shifts.notification_services import (
        mark_centre_notification_read,
        resolve_notification_target_url,
    )

    notification = get_object_or_404(Notification, pk=notification_id)
    if notification.recipient_id != request.user.id:
        raise PermissionDenied('You may only access your own notifications.')

    target_url, info_message = resolve_notification_target_url(
        actor=request.user,
        notification=notification,
    )
    if not notification.is_read:
        mark_centre_notification_read(actor=request.user, notification_id=notification.id)
    if info_message:
        messages.info(request, info_message)
    return redirect(target_url)


@login_required
@require_http_methods(['POST'])
def notification_mark_read_view(request, notification_id):
    from shifts.notification_services import mark_centre_notification_read

    mark_centre_notification_read(actor=request.user, notification_id=notification_id)
    return redirect(_notification_redirect_target(request))


@login_required
@require_http_methods(['POST'])
def notification_mark_all_read_view(request):
    from shifts.notification_services import mark_all_centre_notifications_read

    count = mark_all_centre_notifications_read(actor=request.user)
    if count:
        messages.success(request, f'Marked {count} notification(s) as read.')
    else:
        messages.info(request, 'You have no unread notifications.')
    return redirect(_notification_redirect_target(request))


@background_poll
def live_notifications_summary_api(request):
    """Return recipient-scoped unread count and, for the centre view, refreshed results HTML."""
    user = getattr(request, 'user', None)
    if user is None or not getattr(user, 'is_authenticated', False):
        response = JsonResponse({'error': 'Authentication required.'}, status=401)
        response['Cache-Control'] = 'no-store'
        return response

    payload = {
        'unread_count': Notification.objects.filter(recipient=user, is_read=False).count(),
    }
    if (request.GET.get('view') or '').strip() == 'centre':
        from shifts.selectors import get_notification_centre_context

        payload['html'] = render_to_string(
            'core/partials/_notification_centre_results.html',
            get_notification_centre_context(user, request.GET),
            request=request,
        )
    response = JsonResponse(payload)
    response['Cache-Control'] = 'no-store'
    return response
