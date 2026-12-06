"""Views for Organizer/Admin Shift management (M3) and Volunteer Shift Discovery & Signup (M4)."""
from core.session_policy import background_poll, json_endpoint
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from core.formatting import format_user_attribution
from core.idempotency import issue_submission_token
from core.permissions import is_admin, is_event_organizer, is_zone_lead, role_required

from accounts.models import User
from audit import selectors as audit_selectors
from chat.selectors import get_unread_counts_for_rooms
from chat.services import can_access_event_chat, can_access_shift_chat
from core.permissions import is_admin, is_event_organizer, role_required
from events.models import Event, Zone
from shifts import selectors, services
from shifts.forms import (
    AdminOverrideApproveForm,
    AdminOverrideAttendanceForm,
    AdminOverrideCancelSignupForm,
    AdminOverrideRejectForm,
    AttendanceRecordForm,
    ShiftCancelForm,
    ShiftCompletionReportForm,
    ShiftForm,
    ShiftReportReviewForm,
    ShiftTaskForm,
    SignupCreateForm,
    TaskCompletionSubmitForm,
    TaskDirectVerifyForm,
    TaskRejectSubmissionForm,
    VolunteerSignupCancelForm,
    ZoneLeadCancelSignupForm,
    ZoneLeadRejectForm,
)
from shifts.models import (
    Attendance,
    Notification,
    Shift,
    ShiftApplicationRestriction,
    ShiftCompletionReport,
    ShiftTask,
    ShiftTaskCollaborator,
    Signup,
    TaskSubmission,
)


def _authorized_event_or_403(user: User, event_id: int) -> Event:
    event = get_object_or_404(Event, pk=event_id)
    if not is_event_organizer(user, event):
        raise PermissionDenied('You do not have permission to manage shifts for this event.')
    return event


def _authorized_shift_or_403(user: User, shift_id: int) -> Shift:
    shift = get_object_or_404(
        Shift.objects.select_related('event', 'zone', 'cancelled_by', 'created_by'),
        pk=shift_id,
    )
    if not is_event_organizer(user, shift.event):
        raise PermissionDenied('You do not have permission to manage this shift.')
    return shift


def _discoverable_shift_or_403(shift_id: int) -> Shift:
    shift = get_object_or_404(
        Shift.objects.select_related('event', 'zone', 'zone__zone_lead'),
        pk=shift_id,
    )
    if shift.status != Shift.Status.PUBLISHED or shift.event.status != Event.Status.PUBLISHED:
        raise PermissionDenied('This shift is not open for volunteer viewing or registration.')
    return shift


def _signup_for_review_or_404(signup_id: int) -> Signup:
    return get_object_or_404(
        Signup.objects.select_related(
            'volunteer',
            'shift',
            'shift__event',
            'shift__zone',
            'shift__zone__zone_lead',
            'reviewed_by',
            'cancelled_by',
            'attendance',
            'attendance__recorded_by',
        ),
        pk=signup_id,
    )


def _authorized_zone_lead_signup_or_403(user: User, signup_id: int) -> Signup:
    signup = _signup_for_review_or_404(signup_id)
    if signup.shift.zone.zone_lead_id != user.id:
        raise PermissionDenied('You do not have permission to access signups outside your assigned zone.')
    return signup


def _authorized_zone_lead_shift_or_403(user: User, shift_id: int) -> Shift:
    shift = get_object_or_404(
        Shift.objects.select_related('event', 'zone', 'zone__zone_lead', 'cancelled_by'),
        pk=shift_id,
    )
    if shift.zone.zone_lead_id != user.id:
        raise PermissionDenied('You do not have permission to view shifts outside your assigned zone.')
    return shift


def _authorized_zone_lead_task_or_403(user: User, task_id: int) -> ShiftTask:
    task = get_object_or_404(
        ShiftTask.objects.select_related(
            'shift',
            'shift__event',
            'shift__zone',
            'shift__zone__zone_lead',
            'primary_assignee',
            'verified_by',
            'created_by',
        ),
        pk=task_id,
    )
    if task.shift.zone.zone_lead_id != user.id:
        raise PermissionDenied('You do not have permission to access tasks outside your assigned zone.')
    return task


def _authorized_volunteer_task_or_403(user: User, task_id: int) -> ShiftTask:
    task = get_object_or_404(
        ShiftTask.objects.select_related(
            'shift',
            'shift__event',
            'shift__zone',
            'primary_assignee',
            'verified_by',
        ),
        pk=task_id,
    )
    is_confirmed = Signup.objects.filter(
        shift=task.shift,
        volunteer=user,
        status=Signup.Status.CONFIRMED,
    ).exists()
    is_assigned = (
        task.primary_assignee_id == user.id
        or ShiftTaskCollaborator.objects.filter(task=task, volunteer=user).exists()
    )
    if not is_confirmed or not is_assigned:
        raise PermissionDenied('You do not have permission to access this shift task.')
    return task


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def shift_list_view(request):
    """List Shifts filterable by keyword, Event, Zone, and status for Organizer/Admin."""
    context = selectors.get_organizer_shift_list_context(request.user, request.GET)
    return render(
        request,
        'shifts/shift_list.html',
        {
            'page_title': 'Shift Management',
            **context,
        },
    )


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def shift_create_view(request, event_id: int):
    """Create a Shift under the specified Event and one of its Zones."""
    event = _authorized_event_or_403(request.user, event_id)
    initial = {}
    zone_param = request.GET.get('zone', '').strip()
    if zone_param.isdigit() and Zone.objects.filter(pk=int(zone_param), event=event).exists():
        initial['zone'] = int(zone_param)

    if request.method == 'POST':
        form = ShiftForm(request.POST, event=event, is_edit=False)
        if form.is_valid():
            try:
                shift, created = services.create_shift_from_submission(
                    actor=request.user,
                    event=event,
                    data=form.cleaned_data,
                    token=request.POST.get('submission_token', ''),
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                if created:
                    messages.success(request, f'Shift "{shift.title}" created.')
                else:
                    messages.info(
                        request,
                        f'This form was already submitted. Showing the shift it created: "{shift.title}".',
                    )
                return redirect('shifts:shift_detail', shift_id=shift.id)
    else:
        form = ShiftForm(event=event, is_edit=False, initial=initial)

    return render(
        request,
        'shifts/shift_form.html',
        {
            'page_title': f'Create Shift in {event.title}',
            'form': form,
            'event': event,
            'is_edit': False,
            # A fresh token per render: every opened form can create its own shift.
            'submission_token': issue_submission_token(),
        },
    )


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def shift_detail_view(request, shift_id: int):
    """View Shift details, publish/cancel actions, read-only tasks, and Shift Completion Report review."""
    shift = _authorized_shift_or_403(request.user, shift_id)
    completion_ctx = selectors.get_organizer_shift_completion_context(
        shift=shift,
        actor=request.user,
    )
    can_view_shift_audit = is_event_organizer(request.user, shift.event)
    shift_audit_history = (
        audit_selectors.get_shift_bounded_audit_entries(shift=shift, limit=15)
        if can_view_shift_audit
        else None
    )
    return render(
        request,
        'shifts/shift_detail.html',
        {
            'page_title': shift.title,
            'shift': shift,
            'report_review_form': ShiftReportReviewForm(),
            'can_view_shift_audit': can_view_shift_audit,
            'shift_audit_history': shift_audit_history,
            **completion_ctx,
        },
    )


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def shift_edit_view(request, shift_id: int):
    """Edit an existing non-cancelled Shift."""
    shift = _authorized_shift_or_403(request.user, shift_id)
    if shift.status == Shift.Status.CANCELLED:
        messages.error(request, 'Cancelled shifts cannot be edited.')
        return redirect('shifts:shift_detail', shift_id=shift.id)

    if request.method == 'POST':
        form = ShiftForm(request.POST, instance=shift, event=shift.event, is_edit=True)
        if form.is_valid():
            try:
                updated = services.update_shift(
                    actor=request.user,
                    shift=shift,
                    data=form.cleaned_data,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f'Shift "{updated.title}" updated.')
                return redirect('shifts:shift_detail', shift_id=updated.id)
    else:
        form = ShiftForm(instance=shift, event=shift.event, is_edit=True)

    has_attendance = Attendance.objects.filter(signup__shift=shift).exists()
    has_ended = shift.end_time is not None and timezone.now() >= shift.end_time
    historical_fields_locked = has_attendance or has_ended
    historical_lock_reason = (
        'once attendance has been recorded for this shift'
        if has_attendance
        else 'after the shift has ended'
    )

    return render(
        request,
        'shifts/shift_form.html',
        {
            'page_title': f'Edit Shift: {shift.title}',
            'form': form,
            'event': shift.event,
            'shift': shift,
            'is_edit': True,
            'historical_fields_locked': historical_fields_locked,
            'historical_lock_reason': historical_lock_reason,
        },
    )


@require_POST
@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def shift_publish_view(request, shift_id: int):
    """Publish a DRAFT Shift."""
    shift = _authorized_shift_or_403(request.user, shift_id)
    try:
        updated = services.publish_shift(actor=request.user, shift=shift)
        messages.success(request, f'Shift "{updated.title}" is now Published.')
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    return redirect('shifts:shift_detail', shift_id=shift.id)


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def shift_cancel_view(request, shift_id: int):
    """Confirm and execute Shift cancellation with mandatory reason and signup cascade."""
    shift = _authorized_shift_or_403(request.user, shift_id)
    if shift.status == Shift.Status.CANCELLED:
        messages.info(request, 'This shift is already cancelled.')
        return redirect('shifts:shift_detail', shift_id=shift.id)

    if request.method == 'POST':
        form = ShiftCancelForm(request.POST)
        if form.is_valid():
            try:
                updated = services.cancel_shift(
                    actor=request.user,
                    shift=shift,
                    reason=form.cleaned_data['cancellation_reason'],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.warning(
                    request,
                    f'Shift "{updated.title}" has been cancelled and affected volunteers notified.',
                )
                return redirect('shifts:shift_detail', shift_id=updated.id)
    else:
        form = ShiftCancelForm()

    has_attendance = Attendance.objects.filter(signup__shift=shift).exists()

    return render(
        request,
        'shifts/shift_cancel.html',
        {
            'page_title': f'Cancel Shift: {shift.title}',
            'shift': shift,
            'form': form,
            'has_attendance': has_attendance,
        },
    )


# --- Volunteer Shift Discovery, Signup & Schedule (M4) ---

@role_required(User.Role.VOLUNTEER)
def volunteer_shift_list_view(request):
    """Volunteer Find Shifts page with server-side search, filters, and live updates."""
    context = selectors.get_discoverable_shifts_context(request.user, request.GET)
    context['page_title'] = 'Find Shifts'
    return render(request, 'shifts/volunteer_shift_list.html', context)


@require_GET
@role_required(User.Role.VOLUNTEER)
@background_poll
def live_volunteer_shift_list_api(request):
    """JSON polling / auto-filter endpoint returning discoverable shifts for Volunteers."""
    context = selectors.get_discoverable_shifts_context(request.user, request.GET)
    html = render_to_string(
        'shifts/partials/_volunteer_shift_list_results.html',
        context,
        request=request,
    )
    return JsonResponse({
        'server_time': timezone.now().isoformat(),
        'shifts': [
            {
                'id': s.id,
                'title': s.title,
                'event_id': s.event_id,
                'zone_id': s.zone_id,
                'confirmed_count': s.confirmed_count,
                'remaining_seats': s.remaining_seats,
                'signup_status': s.user_signup.status if s.user_signup else None,
            }
            for s in context['shifts']
        ],
        'html': html,
    })


@role_required(User.Role.VOLUNTEER)
def volunteer_shift_detail_view(request, shift_id: int):
    """Display Shift details, application history, and apply/reapply/withdrawal/cancel controls."""
    shift = get_object_or_404(
        Shift.objects.select_related('event', 'zone', 'zone__zone_lead'),
        pk=shift_id,
    )
    attempts = list(
        Signup.objects.filter(volunteer=request.user, shift=shift)
        .select_related('cancelled_by', 'reviewed_by', 'attendance')
        .order_by('-created_at', '-id')
    )
    is_published_open = (
        shift.status == Shift.Status.PUBLISHED
        and shift.event.status == Event.Status.PUBLISHED
    )
    is_cancelled_with_history = (
        shift.status == Shift.Status.CANCELLED
        and shift.event.status == Event.Status.PUBLISHED
        and bool(attempts)
    )
    if not is_published_open and not is_cancelled_with_history:
        raise PermissionDenied('This shift is not open for volunteer viewing or registration.')

    confirmed_count = Signup.objects.filter(
        shift=shift,
        status=Signup.Status.CONFIRMED,
    ).count()
    remaining_seats = max(shift.capacity - confirmed_count, 0)
    overlap_conflict = (
        Signup.objects.filter(
            volunteer=request.user,
            status=Signup.Status.CONFIRMED,
        )
        .exclude(shift=shift)
        .filter(
            shift__start_time__lt=shift.end_time,
            shift__end_time__gt=shift.start_time,
        )
        .select_related('shift')
        .first()
    )

    eval_state = selectors.evaluate_volunteer_shift_attempts(
        shift=shift,
        attempts=attempts,
        remaining_seats=remaining_seats,
        has_overlap=overlap_conflict is not None,
    )
    for attempt in attempts:
        attempt.cancellation_summary = selectors._format_cancellation_summary(attempt)

    can_shift_chat = can_access_shift_chat(request.user, shift)
    can_event_chat = can_access_event_chat(request.user, shift.event)
    ev_unread, sh_unread = get_unread_counts_for_rooms(
        user=request.user,
        event_ids=[shift.event_id] if can_event_chat else [],
        shift_ids=[shift.id] if can_shift_chat else [],
    )

    return render(
        request,
        'shifts/volunteer_shift_detail.html',
        {
            'page_title': shift.title,
            'shift': shift,
            'confirmed_count': confirmed_count,
            'remaining_seats': remaining_seats,
            'existing_signup': eval_state['latest_signup'],
            'active_signup': eval_state['active_signup'],
            'previous_attempts': eval_state['previous_attempts'],
            'attempts': attempts,
            'overlap_conflict': overlap_conflict,
            'can_apply': eval_state['can_apply'],
            'can_reapply': eval_state['can_reapply'],
            'can_request': eval_state['can_apply'] or eval_state['can_reapply'],
            'can_withdraw': eval_state['can_withdraw'],
            'can_cancel': eval_state['can_cancel'],
            'has_started': eval_state['has_started'],
            'shift_was_cancelled': eval_state['shift_was_cancelled'],
            'reapply_notice': eval_state['reapply_notice'],
            'reapply_notice_kind': eval_state['reapply_notice_kind'],
            'signup_form': SignupCreateForm(),
            'cancel_form': VolunteerSignupCancelForm(),
            'can_access_shift_chat': can_shift_chat,
            'can_access_event_chat': can_event_chat,
            'shift_unread_chat_count': sh_unread.get(shift.id, 0),
            'event_unread_chat_count': ev_unread.get(shift.event_id, 0),
        },
    )


@require_POST
@role_required(User.Role.VOLUNTEER)
def volunteer_signup_create_view(request, shift_id: int):
    """Submit a PENDING signup request for a published Shift."""
    shift = _discoverable_shift_or_403(shift_id)
    form = SignupCreateForm(request.POST)
    notes = form.cleaned_data['notes'] if form.is_valid() else ''

    try:
        services.create_signup(actor=request.user, shift=shift, notes=notes)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect('shifts:volunteer_shift_detail', shift_id=shift.id)

    messages.success(
        request,
        f'Your signup request for "{shift.title}" has been submitted (Pending Zone Lead review).',
    )
    return redirect('shifts:volunteer_schedule')


@role_required(User.Role.VOLUNTEER)
def volunteer_schedule_view(request):
    """Volunteer My Schedule page showing all signups and withdrawal/cancellation actions."""
    context = selectors.get_volunteer_schedule_context(request.user, request.GET)
    context['page_title'] = 'My Schedule'
    context['cancel_form'] = VolunteerSignupCancelForm()
    return render(request, 'shifts/volunteer_schedule.html', context)


@require_GET
@role_required(User.Role.VOLUNTEER)
@background_poll
def live_volunteer_schedule_api(request):
    """JSON 5-second live-polling endpoint for the Volunteer My Schedule & Notifications workspace."""
    context = selectors.get_volunteer_schedule_context(request.user, request.GET)
    context['cancel_form'] = VolunteerSignupCancelForm()
    html = render_to_string(
        'shifts/partials/_volunteer_schedule_results.html',
        context,
        request=request,
    )
    return JsonResponse({
        'server_time': timezone.now().isoformat(),
        'status_filter': context['status_filter'],
        'confirmed_count': context['confirmed_count'],
        'pending_count': context['pending_count'],
        'unread_notifications_count': context['unread_notifications_count'],
        'html': html,
    })


@require_POST
@role_required(User.Role.VOLUNTEER)
def volunteer_notification_read_view(request, notification_id: int):
    """Mark a single schedule-change notification as read for the authenticated Volunteer."""
    notification = get_object_or_404(Notification, pk=notification_id)
    if (
        notification.recipient_id != request.user.id
        or notification.notification_type != Notification.Type.SHIFT_SCHEDULE_CHANGED
    ):
        raise PermissionDenied('You do not have permission to access this notification.')

    services.mark_notification_read(actor=request.user, notification=notification)
    next_target = request.POST.get('next', '').strip()
    if next_target == 'dashboard':
        return redirect('core:volunteer_dashboard')
    status_filter = request.POST.get('status', '').strip()
    if status_filter and status_filter in Signup.Status.values:
        return redirect(f"{redirect('shifts:volunteer_schedule').url}?status={status_filter}")
    return redirect('shifts:volunteer_schedule')


@require_POST
@role_required(User.Role.VOLUNTEER)
def volunteer_notifications_read_all_view(request):
    """Mark all unread schedule-change notifications for the authenticated Volunteer as read."""
    count = services.mark_all_notifications_read(actor=request.user)
    if count:
        messages.success(request, f'Marked {count} notification(s) as read.')
    else:
        messages.info(request, 'You have no unread schedule notifications.')
    next_target = request.POST.get('next', '').strip()
    if next_target == 'dashboard':
        return redirect('core:volunteer_dashboard')
    status_filter = request.POST.get('status', '').strip()
    if status_filter and status_filter in Signup.Status.values:
        return redirect(f"{redirect('shifts:volunteer_schedule').url}?status={status_filter}")
    return redirect('shifts:volunteer_schedule')


@require_POST
@role_required(User.Role.VOLUNTEER)
def volunteer_signup_withdraw_view(request, signup_id: int):
    """Withdraw a Volunteer's own PENDING signup (reason optional)."""
    signup = get_object_or_404(Signup.objects.select_related('shift'), pk=signup_id)
    if signup.volunteer_id != request.user.id:
        raise PermissionDenied('You do not have permission to withdraw this signup.')

    form = VolunteerSignupCancelForm(request.POST)
    reason = form.cleaned_data['cancellation_reason'] if form.is_valid() else ''
    try:
        services.withdraw_pending_signup(actor=request.user, signup=signup, reason=reason)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.info(request, f'Withdrew your pending request for "{signup.shift.title}".')
    return redirect('shifts:volunteer_schedule')


@require_POST
@role_required(User.Role.VOLUNTEER)
def volunteer_signup_cancel_view(request, signup_id: int):
    """Cancel a Volunteer's own CONFIRMED signup before shift start_time (reason optional)."""
    signup = get_object_or_404(Signup.objects.select_related('shift'), pk=signup_id)
    if signup.volunteer_id != request.user.id:
        raise PermissionDenied('You do not have permission to cancel this signup.')

    form = VolunteerSignupCancelForm(request.POST)
    reason = form.cleaned_data['cancellation_reason'] if form.is_valid() else ''
    try:
        services.cancel_confirmed_signup(actor=request.user, signup=signup, reason=reason)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.warning(request, f'Cancelled your confirmed shift "{signup.shift.title}".')
    return redirect('shifts:volunteer_schedule')


# --- Zone Lead Notifications, Pending Requests, Roster & Attendance (M5) ---

@role_required(User.Role.ZONE_LEAD)
def zone_lead_notifications_view(request):
    """Compatibility redirect: Zone Lead notification inbox now lives in the unified centre."""
    target = f"{reverse('core:notification_centre')}?category=signups"
    if (request.GET.get('filter') or '').strip() == 'unread':
        target += '&status=unread'
    return redirect(target)


@require_POST
@role_required(User.Role.ZONE_LEAD)
def zone_lead_notification_read_view(request, notification_id: int):
    """Mark a single notification as read if owned by the authenticated Zone Lead."""
    notification = get_object_or_404(Notification, pk=notification_id)
    if notification.recipient_id != request.user.id:
        raise PermissionDenied('You do not have permission to access this notification.')

    services.mark_notification_read(actor=request.user, notification=notification)
    target = f"{reverse('core:notification_centre')}?category=signups"
    if (request.POST.get('filter') or '').strip() == 'unread':
        target += '&status=unread'
    return redirect(target)


@require_POST
@role_required(User.Role.ZONE_LEAD)
def zone_lead_notifications_read_all_view(request):
    """Mark all unread notifications for the authenticated Zone Lead as read."""
    count = services.mark_all_notifications_read(actor=request.user)
    if count:
        messages.success(request, f'Marked {count} notification(s) as read.')
    else:
        messages.info(request, 'You have no unread notifications.')
    return redirect(f"{reverse('core:notification_centre')}?category=signups")


@role_required(User.Role.ZONE_LEAD)
def zone_lead_request_list_view(request):
    """Zone-scoped PENDING volunteer signup requests queue."""
    context = selectors.get_zone_lead_pending_requests_context(request.user, request.GET)
    context['page_title'] = 'Signup Requests'
    return render(request, 'shifts/zone_lead_request_list.html', context)


@require_GET
@role_required(User.Role.ZONE_LEAD)
@background_poll
def live_zone_lead_request_list_api(request):
    """JSON live-polling endpoint for the Zone Lead's pending requests queue."""
    context = selectors.get_zone_lead_pending_requests_context(request.user, request.GET)
    html = render_to_string(
        'shifts/partials/_zone_lead_request_list_results.html',
        context,
        request=request,
    )
    unread_count = Notification.objects.filter(
        recipient=request.user,
        notification_type=Notification.Type.SIGNUP_REQUESTED,
        is_read=False,
    ).count()
    return JsonResponse({
        'server_time': timezone.now().isoformat(),
        'assigned_zone_id': context['assigned_zone'].id if context['assigned_zone'] else None,
        'pending_count': len(context['signups']),
        'unread_notifications_count': unread_count,
        'html': html,
    })


@role_required(User.Role.ZONE_LEAD)
def zone_lead_signup_detail_view(request, signup_id: int):
    """Zone-scoped signup request review page with Approve / Reject / Cancel controls."""
    signup = _authorized_zone_lead_signup_or_403(request.user, signup_id)
    context = selectors.get_signup_review_detail_context(signup=signup, actor=request.user)
    context['page_title'] = f'Review Request: {signup.shift.title}'
    context['reject_form'] = ZoneLeadRejectForm()
    context['cancel_form'] = ZoneLeadCancelSignupForm()
    active_restriction = ShiftApplicationRestriction.objects.filter(signup=signup, active=True).first()
    context['active_restriction'] = active_restriction
    context['can_remove_restriction'] = (
        is_zone_lead(request.user) and signup.shift.zone.zone_lead_id == request.user.id
    )
    required_ack = None
    if active_restriction is not None:
        from shifts.services import get_required_restriction_ack_recipient
        required_ack = get_required_restriction_ack_recipient(restriction=active_restriction)
    context['can_acknowledge_restriction'] = (
        required_ack is not None and required_ack.id == request.user.id
    )
    return render(request, 'shifts/zone_lead_signup_detail.html', context)


@require_POST
@role_required(User.Role.ZONE_LEAD)
def zone_lead_signup_approve_view(request, signup_id: int):
    """Approve a PENDING signup in the authenticated Zone Lead's assigned zone."""
    signup = _authorized_zone_lead_signup_or_403(request.user, signup_id)
    try:
        services.approve_signup(actor=request.user, signup=signup)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(
            request,
            f'Confirmed {signup.volunteer.username} for shift "{signup.shift.title}".',
        )
    return redirect('shifts:zone_lead_signup_detail', signup_id=signup.id)


@require_POST
@role_required(User.Role.ZONE_LEAD)
def zone_lead_signup_reject_view(request, signup_id: int):
    """Reject a PENDING signup in the authenticated Zone Lead's assigned zone with mandatory reason."""
    signup = _authorized_zone_lead_signup_or_403(request.user, signup_id)
    form = ZoneLeadRejectForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'A non-empty rejection reason is required.')
        return redirect('shifts:zone_lead_signup_detail', signup_id=signup.id)

    try:
        services.reject_signup(
            actor=request.user,
            signup=signup,
            rejection_reason=form.cleaned_data['rejection_reason'],
            decline_future_applications=form.cleaned_data.get('decline_future_applications', False),
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.warning(
            request,
            f'Rejected signup request from {signup.volunteer.username} for "{signup.shift.title}".',
        )
    return redirect('shifts:zone_lead_signup_detail', signup_id=signup.id)


@require_POST
@role_required(User.Role.ZONE_LEAD)
def zone_lead_signup_cancel_view(request, signup_id: int):
    """Cancel an active volunteer signup in the Zone Lead's assigned zone before shift start."""
    signup = _authorized_zone_lead_signup_or_403(request.user, signup_id)
    form = ZoneLeadCancelSignupForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'A non-empty cancellation reason is required.')
        return redirect('shifts:zone_lead_signup_detail', signup_id=signup.id)

    try:
        services.cancel_signup_by_zone_lead(
            actor=request.user,
            signup=signup,
            reason=form.cleaned_data['cancellation_reason'],
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.warning(
            request,
            f'Cancelled {signup.volunteer.username}\'s signup for "{signup.shift.title}".',
        )
    return redirect('shifts:zone_lead_signup_detail', signup_id=signup.id)


@require_GET
@role_required(User.Role.ZONE_LEAD)
@background_poll
def live_zone_lead_dashboard_api(request):
    """JSON 5-second live-polling endpoint for the Zone Lead operational dashboard."""
    context = selectors.get_zone_lead_dashboard_context(request.user)
    html = render_to_string(
        'shifts/partials/_zone_lead_dashboard_content.html',
        context,
        request=request,
    )
    return JsonResponse({
        'server_time': timezone.now().isoformat(),
        'assigned_zone_id': context['assigned_zone'].id if context['assigned_zone'] else None,
        'total_shifts_count': context['total_shifts_count'],
        'pending_requests_count': context['pending_requests_count'],
        'confirmed_roster_count': context['confirmed_roster_count'],
        'attendance_records_count': context['attendance_records_count'],
        'html': html,
    })


@role_required(User.Role.ZONE_LEAD)
def zone_lead_shift_detail_view(request, shift_id: int):
    """Read-only Shift oversight page + Shift Tasks & Completion Report workspace for Zone Lead."""
    shift = _authorized_zone_lead_shift_or_403(request.user, shift_id)
    context = selectors.get_zone_lead_shift_detail_context(user=request.user, shift=shift)
    context['page_title'] = f'Shift Overview: {shift.title}'
    context['direct_verify_form'] = TaskDirectVerifyForm()
    context['reject_submission_form'] = TaskRejectSubmissionForm()
    report_initial = {}
    if context['completion_report'] and context['completion_report'].current_revision:
        rev = context['completion_report'].current_revision
        report_initial = {
            'outcome': rev.outcome,
            'summary_remarks': rev.summary_remarks,
            'optional_tasks_notes': rev.optional_tasks_notes,
        }
    context['report_form'] = ShiftCompletionReportForm(initial=report_initial)
    can_shift_chat = can_access_shift_chat(request.user, shift)
    can_event_chat = can_access_event_chat(request.user, shift.event)
    ev_unread, sh_unread = get_unread_counts_for_rooms(
        user=request.user,
        event_ids=[shift.event_id] if can_event_chat else [],
        shift_ids=[shift.id] if can_shift_chat else [],
    )
    context['can_access_shift_chat'] = can_shift_chat
    context['can_access_event_chat'] = can_event_chat
    context['shift_unread_chat_count'] = sh_unread.get(shift.id, 0)
    context['event_unread_chat_count'] = ev_unread.get(shift.event_id, 0)
    return render(request, 'shifts/zone_lead_shift_detail.html', context)


@role_required(User.Role.ZONE_LEAD)
def zone_lead_roster_attendance_view(request):
    """Confirmed volunteer roster and 1:1 attendance management scoped to the Zone Lead's zone."""
    context = selectors.get_zone_lead_roster_and_attendance_context(request.user, request.GET)
    context['page_title'] = 'Confirmed Roster & Attendance'
    context['attendance_form'] = AttendanceRecordForm()
    return render(request, 'shifts/zone_lead_attendance_list.html', context)


def _zone_lead_attendance_redirect(request, signup: Signup):
    next_target = request.POST.get('next', '').strip()
    if next_target == 'detail':
        return redirect('shifts:zone_lead_signup_detail', signup_id=signup.id)
    if next_target == 'dashboard':
        return redirect('core:zone_lead_dashboard')
    if next_target == 'shift_detail':
        return redirect('shifts:zone_lead_shift_detail', shift_id=signup.shift_id)
    return redirect('shifts:zone_lead_attendance_list')


@require_POST
@role_required(User.Role.ZONE_LEAD)
def zone_lead_attendance_record_view(request, signup_id: int):
    """Record 1:1 Attendance for a CONFIRMED signup in the Zone Lead's assigned zone."""
    signup = _authorized_zone_lead_signup_or_403(request.user, signup_id)
    form = AttendanceRecordForm(request.POST)
    if not form.is_valid():
        error_msgs = [err for errs in form.errors.values() for err in errs]
        messages.error(request, '; '.join(error_msgs) or 'Invalid attendance details submitted.')
        return _zone_lead_attendance_redirect(request, signup)

    try:
        attendance = services.record_attendance(
            actor=request.user,
            signup=signup,
            status=form.cleaned_data['status'],
            check_in_time=form.cleaned_data['check_in_time'],
            remarks=form.cleaned_data['remarks'],
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(
            request,
            f'Recorded {attendance.get_status_display()} attendance for {signup.volunteer.username}.',
        )

    return _zone_lead_attendance_redirect(request, signup)


# --- Admin Global Pending Requests & Emergency Overrides (M5) ---

@role_required(User.Role.ADMIN)
def admin_pending_requests_view(request):
    """Admin global view of all PENDING volunteer signup requests across all Events & Zones."""
    context = selectors.get_admin_pending_requests_context(request.GET)
    context['page_title'] = 'Pending Signup Requests'
    return render(request, 'shifts/admin_pending_request_list.html', context)


@require_GET
@role_required(User.Role.ADMIN)
@background_poll
def live_admin_pending_requests_api(request):
    """JSON live-polling endpoint for Admin global pending requests."""
    context = selectors.get_admin_pending_requests_context(request.GET)
    html = render_to_string(
        'shifts/partials/_admin_pending_request_list_results.html',
        context,
        request=request,
    )
    return JsonResponse({
        'server_time': timezone.now().isoformat(),
        'total_pending_count': context['total_pending_count'],
        'filtered_count': len(context['signups']),
        'html': html,
    })


@role_required(User.Role.ADMIN)
def admin_signup_detail_view(request, signup_id: int):
    """Admin request details, audit history, and emergency approve/reject/attendance forms."""
    signup = _signup_for_review_or_404(signup_id)
    context = selectors.get_signup_review_detail_context(signup=signup, actor=request.user)
    context['page_title'] = f'Admin Signup Review: {signup.shift.title}'
    context['override_approve_form'] = AdminOverrideApproveForm()
    context['override_reject_form'] = AdminOverrideRejectForm()
    context['override_attendance_form'] = AdminOverrideAttendanceForm()
    context['override_cancel_form'] = AdminOverrideCancelSignupForm()
    active_restriction = ShiftApplicationRestriction.objects.filter(signup=signup, active=True).first()
    context['active_restriction'] = active_restriction
    context['can_remove_restriction'] = is_admin(request.user)
    required_ack = None
    if active_restriction is not None:
        from shifts.services import get_required_restriction_ack_recipient
        required_ack = get_required_restriction_ack_recipient(restriction=active_restriction)
    context['can_acknowledge_restriction'] = (
        required_ack is not None and required_ack.id == request.user.id
    )
    return render(request, 'shifts/admin_signup_detail.html', context)


@require_POST
@role_required(User.Role.ADMIN)
def admin_signup_approve_view(request, signup_id: int):
    """Admin emergency signup approval requiring mandatory override reason (capacity & overlap enforced)."""
    signup = _signup_for_review_or_404(signup_id)
    form = AdminOverrideApproveForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'A non-empty emergency override reason is required.')
        return redirect('shifts:admin_signup_detail', signup_id=signup.id)

    try:
        services.approve_signup(
            actor=request.user,
            signup=signup,
            override_reason=form.cleaned_data['override_reason'],
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(
            request,
            f'Emergency override approved {signup.volunteer.username} for "{signup.shift.title}".',
        )
    return redirect('shifts:admin_signup_detail', signup_id=signup.id)


@require_POST
@role_required(User.Role.ADMIN)
def admin_signup_reject_view(request, signup_id: int):
    """Admin emergency signup rejection requiring both override reason and rejection reason."""
    signup = _signup_for_review_or_404(signup_id)
    form = AdminOverrideRejectForm(request.POST)
    if not form.is_valid():
        error_msgs = [err for errs in form.errors.values() for err in errs]
        messages.error(
            request,
            '; '.join(error_msgs) or 'Both an emergency override reason and rejection reason are required.',
        )
        return redirect('shifts:admin_signup_detail', signup_id=signup.id)

    try:
        services.reject_signup(
            actor=request.user,
            signup=signup,
            rejection_reason=form.cleaned_data['rejection_reason'],
            override_reason=form.cleaned_data['override_reason'],
            decline_future_applications=form.cleaned_data.get('decline_future_applications', False),
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.warning(
            request,
            f'Emergency override rejected {signup.volunteer.username} for "{signup.shift.title}".',
        )
    return redirect('shifts:admin_signup_detail', signup_id=signup.id)


@require_POST
@role_required(User.Role.ADMIN)
def admin_signup_cancel_view(request, signup_id: int):
    """Admin emergency cancellation of a CONFIRMED signup requiring both mandatory reasons.

    Reuses ``services.cancel_signup_by_zone_lead`` (pre-start, attendance, task detachment,
    notification and lock ordering) with ``require_confirmed=True`` so pending requests
    cannot be cancelled through the confirmed-signup action, and records the
    ``ADMIN_OVERRIDE_SIGNUP_CANCELLED`` audit entry with the override reason.
    """
    signup = _signup_for_review_or_404(signup_id)
    form = AdminOverrideCancelSignupForm(request.POST)
    if not form.is_valid():
        error_msgs = [err for errs in form.errors.values() for err in errs]
        messages.error(
            request,
            '; '.join(error_msgs)
            or 'Both an emergency override reason and a cancellation reason are required.',
        )
        return redirect('shifts:admin_signup_detail', signup_id=signup.id)

    try:
        services.cancel_signup_by_zone_lead(
            actor=request.user,
            signup=signup,
            reason=form.cleaned_data['cancellation_reason'],
            override_reason=form.cleaned_data['override_reason'],
            require_confirmed=True,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.warning(
            request,
            f'Emergency override cancelled {signup.volunteer.username}\'s signup for "{signup.shift.title}".',
        )
    return redirect('shifts:admin_signup_detail', signup_id=signup.id)


@require_POST
@role_required(User.Role.ADMIN)
def admin_signup_attendance_view(request, signup_id: int):
    """Admin emergency attendance recording requiring mandatory override reason."""
    signup = _signup_for_review_or_404(signup_id)
    form = AdminOverrideAttendanceForm(request.POST)
    if not form.is_valid():
        error_msgs = [err for errs in form.errors.values() for err in errs]
        messages.error(
            request,
            '; '.join(error_msgs) or 'A valid attendance status and emergency override reason are required.',
        )
        return redirect('shifts:admin_signup_detail', signup_id=signup.id)

    try:
        attendance = services.record_attendance(
            actor=request.user,
            signup=signup,
            status=form.cleaned_data['status'],
            check_in_time=form.cleaned_data['check_in_time'],
            remarks=form.cleaned_data['remarks'],
            override_reason=form.cleaned_data['override_reason'],
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(
            request,
            f'Emergency override recorded {attendance.get_status_display()} attendance for {signup.volunteer.username}.',
        )
    return redirect('shifts:admin_signup_detail', signup_id=signup.id)



# --- Shift Application Restriction Reversal / Acknowledgement (Issue #9) ---

@role_required(User.Role.ZONE_LEAD)
def zone_lead_remove_application_restriction(request, restriction_id: int):
    """Zone Lead confirmation page + action for removing an application restriction."""
    restriction = get_object_or_404(
        ShiftApplicationRestriction.objects.select_related('volunteer', 'shift', 'shift__zone'),
        pk=restriction_id,
    )
    if not (
        is_zone_lead(request.user)
        and restriction.shift.zone.zone_lead_id == request.user.id
    ):
        raise PermissionDenied('You are not the assigned Zone Lead for this shift.')
    if request.method == 'POST':
        reversal_reason = (request.POST.get('reversal_reason') or '').strip()
        try:
            services.reverse_application_restriction(
                actor=request.user,
                restriction=restriction,
                reversal_reason=reversal_reason,
            )
        except ValidationError as exc:
            messages.error(request, '; '.join(exc.messages))
        else:
            messages.success(
                request,
                f'Removed application restriction for {format_user_attribution(restriction.volunteer)} on "{restriction.shift.title}".',
            )
        return redirect('shifts:zone_lead_signup_detail', signup_id=restriction.signup_id)
    return render(
        request,
        'shifts/application_restriction_remove_confirm.html',
        {
            'restriction': restriction,
            'volunteer_name': format_user_attribution(restriction.volunteer),
            'shift_name': restriction.shift.title,
            'confirm_url': reverse('shifts:zone_lead_remove_application_restriction', args=[restriction.id]),
            'cancel_url': reverse('shifts:zone_lead_signup_detail', args=[restriction.signup_id]),
        },
    )


@role_required(User.Role.ADMIN)
def admin_remove_application_restriction(request, restriction_id: int):
    """Admin confirmation page + action for removing an application restriction."""
    restriction = get_object_or_404(
        ShiftApplicationRestriction.objects.select_related('volunteer', 'shift', 'shift__zone'),
        pk=restriction_id,
    )
    if request.method == 'POST':
        reversal_reason = (request.POST.get('reversal_reason') or '').strip()
        try:
            services.reverse_application_restriction(
                actor=request.user,
                restriction=restriction,
                reversal_reason=reversal_reason,
            )
        except ValidationError as exc:
            messages.error(request, '; '.join(exc.messages))
        else:
            messages.success(
                request,
                f'Removed application restriction for {format_user_attribution(restriction.volunteer)} on "{restriction.shift.title}".',
            )
        return redirect('shifts:admin_signup_detail', signup_id=restriction.signup_id)
    return render(
        request,
        'shifts/application_restriction_remove_confirm.html',
        {
            'restriction': restriction,
            'volunteer_name': format_user_attribution(restriction.volunteer),
            'shift_name': restriction.shift.title,
            'confirm_url': reverse('shifts:admin_remove_application_restriction', args=[restriction.id]),
            'cancel_url': reverse('shifts:admin_signup_detail', args=[restriction.signup_id]),
        },
    )


@role_required(User.Role.ZONE_LEAD)
def zone_lead_acknowledge_application_restriction(request, restriction_id: int):
    """Zone Lead acknowledgement action for a restriction requiring their ack."""
    restriction = get_object_or_404(
        ShiftApplicationRestriction.objects.select_related('volunteer', 'shift', 'shift__zone'),
        pk=restriction_id,
    )
    if request.method == 'POST':
        try:
            services.acknowledge_application_restriction(
                actor=request.user,
                restriction=restriction,
            )
        except (ValidationError, PermissionDenied) as exc:
            messages.error(request, '; '.join(getattr(exc, 'messages', [str(exc)])))
        else:
            messages.success(
                request,
                f'Acknowledged application restriction for {format_user_attribution(restriction.volunteer)} on "{restriction.shift.title}".',
            )
        return redirect('shifts:zone_lead_signup_detail', signup_id=restriction.signup_id)
    return render(
        request,
        'shifts/application_restriction_acknowledge_confirm.html',
        {
            'restriction': restriction,
            'volunteer_name': format_user_attribution(restriction.volunteer),
            'shift_name': restriction.shift.title,
            'confirm_url': reverse('shifts:zone_lead_acknowledge_application_restriction', args=[restriction.id]),
            'cancel_url': reverse('shifts:zone_lead_signup_detail', args=[restriction.signup_id]),
        },
    )


@role_required(User.Role.ADMIN)
def admin_acknowledge_application_restriction(request, restriction_id: int):
    """Admin acknowledgement action for a restriction requiring their ack."""
    restriction = get_object_or_404(
        ShiftApplicationRestriction.objects.select_related('volunteer', 'shift', 'shift__zone'),
        pk=restriction_id,
    )
    if request.method == 'POST':
        try:
            services.acknowledge_application_restriction(
                actor=request.user,
                restriction=restriction,
            )
        except (ValidationError, PermissionDenied) as exc:
            messages.error(request, '; '.join(getattr(exc, 'messages', [str(exc)])))
        else:
            messages.success(
                request,
                f'Acknowledged application restriction for {format_user_attribution(restriction.volunteer)} on "{restriction.shift.title}".',
            )
        return redirect('shifts:admin_signup_detail', signup_id=restriction.signup_id)
    return render(
        request,
        'shifts/application_restriction_acknowledge_confirm.html',
        {
            'restriction': restriction,
            'volunteer_name': format_user_attribution(restriction.volunteer),
            'shift_name': restriction.shift.title,
            'confirm_url': reverse('shifts:admin_acknowledge_application_restriction', args=[restriction.id]),
            'cancel_url': reverse('shifts:admin_signup_detail', args=[restriction.signup_id]),
        },
    )


# --- Shift Task & Completion Management Views (P0) ---

@role_required(User.Role.ZONE_LEAD)
def zone_lead_task_create_view(request, shift_id: int):
    """Create a ShiftTask inside a PUBLISHED Shift in the Zone Lead's assigned zone."""
    shift = _authorized_zone_lead_shift_or_403(request.user, shift_id)
    if shift.status != Shift.Status.PUBLISHED:
        messages.error(request, 'Tasks can only be created for active Published shifts.')
        return redirect('shifts:zone_lead_shift_detail', shift_id=shift.id)

    if request.method == 'POST':
        form = ShiftTaskForm(request.POST, shift=shift)
        if form.is_valid():
            try:
                task = services.create_shift_task(
                    actor=request.user,
                    shift=shift,
                    data=form.cleaned_data,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f'Task "{task.title}" created and assigned.')
                return redirect('shifts:zone_lead_task_detail', task_id=task.id)
    else:
        form = ShiftTaskForm(shift=shift)

    return render(
        request,
        'shifts/zone_lead_task_form.html',
        {
            'page_title': f'Create Task: {shift.title}',
            'shift': shift,
            'form': form,
            'is_edit': False,
        },
    )


@role_required(User.Role.ZONE_LEAD)
def zone_lead_task_detail_view(request, task_id: int):
    """Zone Lead view of task details, submission history, and verification/rework actions."""
    task = _authorized_zone_lead_task_or_403(request.user, task_id)
    context = selectors.get_zone_lead_task_detail_context(task=task)
    context['page_title'] = f'Task: {task.title}'
    context['direct_verify_form'] = TaskDirectVerifyForm()
    context['reject_form'] = TaskRejectSubmissionForm()
    return render(request, 'shifts/zone_lead_task_detail.html', context)


@role_required(User.Role.ZONE_LEAD)
def zone_lead_task_edit_view(request, task_id: int):
    """Edit task details or reassign confirmed primary/collaborating volunteers."""
    task = _authorized_zone_lead_task_or_403(request.user, task_id)
    if task.status == ShiftTask.Status.VERIFIED and not task.needs_reassignment:
        messages.error(request, 'Verified tasks cannot be edited.')
        return redirect('shifts:zone_lead_task_detail', task_id=task.id)

    initial_collabs = list(
        ShiftTaskCollaborator.objects.filter(task=task).values_list('volunteer_id', flat=True)
    )
    if request.method == 'POST':
        form = ShiftTaskForm(request.POST, shift=task.shift)
        if form.is_valid():
            try:
                updated = services.update_shift_task(
                    actor=request.user,
                    task=task,
                    data=form.cleaned_data,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f'Task "{updated.title}" updated.')
                return redirect('shifts:zone_lead_task_detail', task_id=updated.id)
    else:
        form = ShiftTaskForm(
            shift=task.shift,
            initial={
                'title': task.title,
                'description': task.description,
                'is_required': task.is_required,
                'primary_assignee': task.primary_assignee_id,
                'collaborators': initial_collabs,
                'deadline': task.deadline,
            },
        )

    return render(
        request,
        'shifts/zone_lead_task_form.html',
        {
            'page_title': f'Edit Task: {task.title}',
            'shift': task.shift,
            'task': task,
            'form': form,
            'is_edit': True,
        },
    )


@require_POST
@role_required(User.Role.ZONE_LEAD)
def zone_lead_task_verify_direct_view(request, task_id: int):
    """Zone Lead direct verification without requiring a volunteer submission."""
    task = _authorized_zone_lead_task_or_403(request.user, task_id)
    form = TaskDirectVerifyForm(request.POST)
    remarks = form.cleaned_data['remarks'] if form.is_valid() else ''

    try:
        services.direct_verify_task(actor=request.user, task=task, remarks=remarks)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(request, f'Task "{task.title}" directly verified by Zone Lead.')

    if request.POST.get('next', '').strip() == 'shift_detail':
        return redirect('shifts:zone_lead_shift_detail', shift_id=task.shift_id)
    return redirect('shifts:zone_lead_task_detail', task_id=task.id)


@require_POST
@role_required(User.Role.ZONE_LEAD)
def zone_lead_submission_approve_view(request, task_id: int, submission_id: int):
    """Zone Lead approves a volunteer's PENDING_REVIEW completion submission."""
    task = _authorized_zone_lead_task_or_403(request.user, task_id)
    submission = get_object_or_404(TaskSubmission, pk=submission_id, task=task)
    remarks = (request.POST.get('remarks') or '').strip()

    try:
        services.approve_task_submission(
            actor=request.user,
            task=task,
            submission=submission,
            remarks=remarks,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(request, f'Submission #{submission.submission_number} verified for "{task.title}".')

    if request.POST.get('next', '').strip() == 'shift_detail':
        return redirect('shifts:zone_lead_shift_detail', shift_id=task.shift_id)
    return redirect('shifts:zone_lead_task_detail', task_id=task.id)


@require_POST
@role_required(User.Role.ZONE_LEAD)
def zone_lead_submission_reject_view(request, task_id: int, submission_id: int):
    """Zone Lead rejects a volunteer submission with mandatory rework reason."""
    task = _authorized_zone_lead_task_or_403(request.user, task_id)
    submission = get_object_or_404(TaskSubmission, pk=submission_id, task=task)
    form = TaskRejectSubmissionForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'A non-empty rework reason is required when rejecting a submission.')
        if request.POST.get('next', '').strip() == 'shift_detail':
            return redirect('shifts:zone_lead_shift_detail', shift_id=task.shift_id)
        return redirect('shifts:zone_lead_task_detail', task_id=task.id)

    try:
        services.reject_task_submission(
            actor=request.user,
            task=task,
            submission=submission,
            reason=form.cleaned_data['reason'],
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.warning(request, f'Submission #{submission.submission_number} rejected; rework requested.')

    if request.POST.get('next', '').strip() == 'shift_detail':
        return redirect('shifts:zone_lead_shift_detail', shift_id=task.shift_id)
    return redirect('shifts:zone_lead_task_detail', task_id=task.id)


@require_POST
@role_required(User.Role.ZONE_LEAD)
def zone_lead_report_submit_view(request, shift_id: int):
    """Zone Lead submits or revises a ShiftCompletionReport with an immutable snapshot."""
    shift = _authorized_zone_lead_shift_or_403(request.user, shift_id)
    form = ShiftCompletionReportForm(request.POST)
    if not form.is_valid():
        error_msgs = [err for errs in form.errors.values() for err in errs]
        messages.error(request, '; '.join(error_msgs) or 'Invalid completion report submission.')
        return redirect('shifts:zone_lead_shift_detail', shift_id=shift.id)

    try:
        report = services.submit_shift_completion_report(
            actor=request.user,
            shift=shift,
            outcome=form.cleaned_data['outcome'],
            summary_remarks=form.cleaned_data['summary_remarks'],
            optional_tasks_notes=form.cleaned_data['optional_tasks_notes'],
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(
            request,
            f'Shift completion report ({report.get_outcome_display()}, v{report.current_revision.version_number}) submitted for Organizer review.',
        )
    return redirect('shifts:zone_lead_shift_detail', shift_id=shift.id)


@role_required(User.Role.VOLUNTEER)
def volunteer_task_list_view(request):
    """Volunteer list of ShiftTasks where the user is an actively confirmed assignee or collaborator."""
    context = selectors.get_volunteer_tasks_context(request.user)
    context['page_title'] = 'My Tasks'
    return render(request, 'shifts/volunteer_task_list.html', context)


@role_required(User.Role.VOLUNTEER)
def volunteer_task_detail_view(request, task_id: int):
    """Volunteer view of assigned task instructions, role, progress, and submission history."""
    task = _authorized_volunteer_task_or_403(request.user, task_id)
    context = selectors.get_volunteer_task_detail_context(user=request.user, task=task)
    context['page_title'] = f'Task: {task.title}'
    context['submit_form'] = TaskCompletionSubmitForm()
    return render(request, 'shifts/volunteer_task_detail.html', context)


@require_POST
@role_required(User.Role.VOLUNTEER)
def volunteer_task_start_view(request, task_id: int):
    """Assigned volunteer (primary or collaborator) starts task progress (-> IN_PROGRESS)."""
    task = _authorized_volunteer_task_or_403(request.user, task_id)
    try:
        services.start_task_progress(actor=request.user, task=task)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(request, f'Task "{task.title}" marked In Progress.')
    return redirect('shifts:volunteer_task_detail', task_id=task.id)


@require_POST
@role_required(User.Role.VOLUNTEER)
def volunteer_task_submit_view(request, task_id: int):
    """Strictly primary assignee submits task completion for Zone Lead verification."""
    task = _authorized_volunteer_task_or_403(request.user, task_id)
    form = TaskCompletionSubmitForm(request.POST)
    notes = form.cleaned_data['completion_notes'] if form.is_valid() else ''

    try:
        submission = services.submit_task_completion(
            actor=request.user,
            task=task,
            completion_notes=notes,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(
            request,
            f'Completion submission #{submission.submission_number} sent for Zone Lead verification.',
        )
    return redirect('shifts:volunteer_task_detail', task_id=task.id)


@require_POST
@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def organizer_report_review_view(request, shift_id: int):
    """Organizer (event owner) or Admin reviews a submitted ShiftCompletionReport."""
    shift = _authorized_shift_or_403(request.user, shift_id)
    report = get_object_or_404(ShiftCompletionReport, shift=shift)
    form = ShiftReportReviewForm(request.POST)
    if not form.is_valid():
        error_msgs = [err for errs in form.errors.values() for err in errs]
        messages.error(request, '; '.join(error_msgs) or 'Invalid report review submission.')
        return redirect('shifts:shift_detail', shift_id=shift.id)

    try:
        review = services.review_shift_completion_report(
            actor=request.user,
            report=report,
            decision=form.cleaned_data['decision'],
            review_notes=form.cleaned_data['review_notes'],
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(
            request,
            f'Report review recorded ({review.get_decision_display()}) on v{review.revision.version_number}.',
        )
    return redirect('shifts:shift_detail', shift_id=shift.id)
