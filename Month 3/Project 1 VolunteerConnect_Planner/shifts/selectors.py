"""Selectors for Volunteer discovery/schedule (M4), Zone Lead operations, Notifications, and Admin pending requests (M5)."""
from collections import defaultdict
from datetime import date

from django.core.paginator import Paginator
from django.db.models import Count, F, Q
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from audit.selectors import prepare_audit_entries_for_display
from chat.selectors import get_unread_counts_for_rooms
from core.formatting import format_shift_moment, format_user_attribution
from core.permissions import is_admin, is_organizer, is_zone_lead
from events.models import Announcement, Event, Zone
from shifts.models import (
    Attendance,
    Notification,
    Shift,
    ShiftCompletionReport,
    ShiftTask,
    ShiftTaskCollaborator,
    Signup,
)
from shifts.performance_selectors import (
    get_volunteer_performance_profile,
    get_volunteer_performance_profiles,
)


def _format_cancellation_summary(signup: Signup) -> str:
    """Return a clear source label distinguishing withdrawal, volunteer, zone-lead, and shift cancel."""
    if signup.status != Signup.Status.CANCELLED:
        return ''
    type_label = signup.get_cancellation_type_display() if signup.cancellation_type else 'Cancelled'
    if signup.cancelled_by_id:
        return f'{type_label} ({format_user_attribution(signup.cancelled_by)})'
    return type_label


def evaluate_volunteer_shift_attempts(
    *,
    shift: Shift,
    attempts: list[Signup],
    remaining_seats: int,
    has_overlap: bool,
    now=None,
) -> dict:
    """Evaluate active/historical Signup state, notices, and apply/reapply/withdraw/cancel flags."""
    current_ts = now or timezone.now()
    active_signup = next(
        (s for s in attempts if s.status in (Signup.Status.PENDING, Signup.Status.CONFIRMED)),
        None,
    )
    previous_attempts = [
        s for s in attempts if s.status in (Signup.Status.REJECTED, Signup.Status.CANCELLED)
    ]
    latest_signup = active_signup or (attempts[0] if attempts else None)

    is_shift_open = (
        shift.status == Shift.Status.PUBLISHED
        and shift.event.status == Event.Status.PUBLISHED
    )
    before_start = current_ts < shift.start_time
    shift_was_cancelled = (
        shift.status == Shift.Status.CANCELLED
        or any(
            s.status == Signup.Status.CANCELLED
            and s.cancellation_type == Signup.CancellationType.SHIFT_CANCELLED
            for s in attempts
        )
    )

    eligible_to_submit = (
        active_signup is None
        and is_shift_open
        and before_start
        and not shift_was_cancelled
        and remaining_seats > 0
        and not has_overlap
    )
    is_reapplication = bool(previous_attempts)
    can_apply = eligible_to_submit and not is_reapplication
    can_reapply = eligible_to_submit and is_reapplication

    can_withdraw = bool(
        active_signup is not None
        and active_signup.status == Signup.Status.PENDING
    )
    can_cancel = bool(
        active_signup is not None
        and active_signup.status == Signup.Status.CONFIRMED
        and before_start
        and getattr(active_signup, 'attendance', None) is None
    )

    reapply_notice = ''
    reapply_notice_kind = 'info'
    if shift_was_cancelled:
        reapply_notice = 'This shift is no longer available.'
        reapply_notice_kind = 'warning'
    elif active_signup is None and latest_signup is not None:
        if latest_signup.status == Signup.Status.REJECTED:
            base = 'Your previous application was declined.'
            kind = 'error'
        elif latest_signup.cancellation_type == Signup.CancellationType.VOLUNTEER_WITHDRAWN:
            base = 'You withdrew your previous application.'
            kind = 'info'
        elif latest_signup.cancellation_type == Signup.CancellationType.ZONE_LEAD_CANCELLED:
            base = 'Your previous signup was cancelled.'
            kind = 'warning'
        else:
            base = 'You cancelled your previous signup.'
            kind = 'warning'

        if can_reapply:
            reapply_notice = f'{base} You may apply again.'
            reapply_notice_kind = kind
        elif not is_shift_open:
            reapply_notice = 'This shift is no longer available.'
            reapply_notice_kind = 'warning'
        elif not before_start:
            reapply_notice = f'{base} Reapplication is closed because the shift has already started.'
            reapply_notice_kind = 'warning'
        elif remaining_seats <= 0:
            reapply_notice = f'{base} This shift is currently full.'
            reapply_notice_kind = 'warning'
        elif has_overlap:
            reapply_notice = f'{base} You have an overlapping confirmed shift.'
            reapply_notice_kind = 'error'

    return {
        'active_signup': active_signup,
        'latest_signup': latest_signup,
        'previous_attempts': previous_attempts,
        'can_apply': can_apply,
        'can_reapply': can_reapply,
        'can_withdraw': can_withdraw,
        'can_cancel': can_cancel,
        'has_started': not before_start,
        'shift_was_cancelled': shift_was_cancelled,
        'reapply_notice': reapply_notice,
        'reapply_notice_kind': reapply_notice_kind,
    }


def get_discoverable_shifts_context(user: User, params) -> dict:
    """Return discoverable shifts (plus cancelled shifts with prior volunteer attempts) with filters."""
    search_query = (params.get('q') or '').strip()
    event_filter = (params.get('event') or '').strip()
    zone_filter = (params.get('zone') or '').strip()
    date_filter = (params.get('date') or '').strip()
    available_only = (params.get('available_only') or '').strip() in {'1', 'true', 'on'}

    now = timezone.now()
    published_events = Event.objects.filter(status=Event.Status.PUBLISHED).order_by('start_date', 'title')
    zones = Zone.objects.filter(event__status=Event.Status.PUBLISHED).select_related('event').order_by('event__title', 'name')

    shifts_qs = (
        Shift.objects.filter(
            Q(status=Shift.Status.PUBLISHED, event__status=Event.Status.PUBLISHED)
            | Q(status=Shift.Status.CANCELLED, event__status=Event.Status.PUBLISHED, signups__volunteer=user)
        )
        .distinct()
        .select_related('event', 'zone', 'zone__zone_lead')
        .annotate(
            confirmed_count=Count(
                'signups',
                filter=Q(signups__status=Signup.Status.CONFIRMED),
                distinct=True,
            )
        )
        .order_by('start_time', 'id')
    )

    # Find Shift is an application surface only. Shift applications close at the
    # start time, so started shifts (and therefore every ended shift, where
    # end_time <= now) are history-only: they stay in the Volunteer Schedule,
    # signup records, Shift Detail and Event Chat history instead of discovery.
    shifts_qs = shifts_qs.filter(start_time__gt=now)

    if search_query:
        shifts_qs = shifts_qs.filter(
            Q(title__icontains=search_query)
            | Q(description__icontains=search_query)
            | Q(event__title__icontains=search_query)
            | Q(event__location__icontains=search_query)
            | Q(zone__name__icontains=search_query)
        )

    if event_filter.isdigit():
        event_id = int(event_filter)
        shifts_qs = shifts_qs.filter(event_id=event_id)
        zones = zones.filter(event_id=event_id)

    if zone_filter.isdigit():
        shifts_qs = shifts_qs.filter(zone_id=int(zone_filter))

    if date_filter:
        try:
            parsed_date = date.fromisoformat(date_filter)
        except ValueError:
            date_filter = ''
        else:
            shifts_qs = shifts_qs.filter(start_time__date=parsed_date)

    if available_only:
        # The base queryset above already guarantees start_time__gt=now.
        shifts_qs = shifts_qs.filter(
            status=Shift.Status.PUBLISHED,
            event__status=Event.Status.PUBLISHED,
            confirmed_count__lt=F('capacity'),
        )

    shifts_list = list(shifts_qs)
    attempts_by_shift: dict[int, list[Signup]] = defaultdict(list)
    if shifts_list:
        for attempt in (
            Signup.objects.filter(volunteer=user, shift__in=shifts_list)
            .select_related('cancelled_by', 'reviewed_by', 'attendance')
            .order_by('shift_id', '-created_at', '-id')
        ):
            attempts_by_shift[attempt.shift_id].append(attempt)

    confirmed_windows = list(
        Signup.objects.filter(volunteer=user, status=Signup.Status.CONFIRMED)
        .select_related('shift')
        .values_list('shift_id', 'shift__start_time', 'shift__end_time', 'shift__title')
    )

    for shift in shifts_list:
        shift.remaining_seats = max(shift.capacity - shift.confirmed_count, 0)
        shift.has_overlap = any(
            sid != shift.id and s_start < shift.end_time and s_end > shift.start_time
            for sid, s_start, s_end, _ in confirmed_windows
        )
        attempts = attempts_by_shift.get(shift.id, [])
        eval_state = evaluate_volunteer_shift_attempts(
            shift=shift,
            attempts=attempts,
            remaining_seats=shift.remaining_seats,
            has_overlap=shift.has_overlap,
            now=now,
        )
        shift.user_signup = eval_state['latest_signup']
        shift.active_signup = eval_state['active_signup']
        shift.previous_attempts = eval_state['previous_attempts']
        shift.can_apply = eval_state['can_apply']
        shift.can_reapply = eval_state['can_reapply']
        shift.has_started = eval_state['has_started']
        shift.shift_was_cancelled = eval_state['shift_was_cancelled']
        shift.reapply_notice = eval_state['reapply_notice']
        shift.reapply_notice_kind = eval_state['reapply_notice_kind']

    return {
        'shifts': shifts_list,
        'events': published_events,
        'zones': zones,
        'search_query': search_query,
        'event_filter': event_filter,
        'zone_filter': zone_filter,
        'date_filter': date_filter,
        'available_only': available_only,
    }


def get_volunteer_schedule_context(user: User, params) -> dict:
    """Return the Volunteer's current & historical signups with start-time and reapplication guards."""
    status_filter = (params.get('status') or '').strip()
    if status_filter not in Signup.Status.values:
        status_filter = ''

    all_signups = list(
        Signup.objects.filter(volunteer=user)
        .select_related(
            'shift',
            'shift__event',
            'shift__zone',
            'shift__zone__zone_lead',
            'cancelled_by',
            'reviewed_by',
            'attendance',
        )
        .order_by('-created_at', '-id')
    )

    shift_ids = {s.shift_id for s in all_signups}
    confirmed_counts = (
        dict(
            Signup.objects.filter(shift_id__in=shift_ids, status=Signup.Status.CONFIRMED)
            .values_list('shift_id')
            .annotate(total=Count('id'))
            .values_list('shift_id', 'total')
        )
        if shift_ids
        else {}
    )

    active_shift_ids = {
        s.shift_id
        for s in all_signups
        if s.status in (Signup.Status.PENDING, Signup.Status.CONFIRMED)
    }
    confirmed_windows = [
        (s.shift_id, s.shift.start_time, s.shift.end_time)
        for s in all_signups
        if s.status == Signup.Status.CONFIRMED
    ]
    shift_cancelled_ids = {
        s.shift_id
        for s in all_signups
        if (
            s.shift.status == Shift.Status.CANCELLED
            or (
                s.status == Signup.Status.CANCELLED
                and s.cancellation_type == Signup.CancellationType.SHIFT_CANCELLED
            )
        )
    }
    latest_id_by_shift: dict[int, int] = {}
    for s in all_signups:
        latest_id_by_shift.setdefault(s.shift_id, s.id)

    now = timezone.now()
    for signup in all_signups:
        shift = signup.shift
        before_start = now < shift.start_time
        confirmed_count = confirmed_counts.get(shift.id, 0)
        remaining_seats = max(shift.capacity - confirmed_count, 0)
        has_overlap = any(
            sid != shift.id and s_start < shift.end_time and s_end > shift.start_time
            for sid, s_start, s_end in confirmed_windows
        )
        is_latest_for_shift = latest_id_by_shift.get(shift.id) == signup.id
        shift_open = (
            shift.status == Shift.Status.PUBLISHED
            and shift.event.status == Event.Status.PUBLISHED
        )

        signup.before_start = before_start
        signup.has_started = not before_start
        signup.can_withdraw = signup.status == Signup.Status.PENDING
        signup.can_cancel = (
            signup.status == Signup.Status.CONFIRMED
            and before_start
            and getattr(signup, 'attendance', None) is None
        )
        signup.cancellation_summary = _format_cancellation_summary(signup)
        signup.is_latest_for_shift = is_latest_for_shift
        signup.can_reapply = (
            is_latest_for_shift
            and signup.status in (Signup.Status.REJECTED, Signup.Status.CANCELLED)
            and shift.id not in active_shift_ids
            and shift.id not in shift_cancelled_ids
            and shift_open
            and before_start
            and remaining_seats > 0
            and not has_overlap
        )
        signup.is_discoverable = (
            shift_open
            or (
                shift.status == Shift.Status.CANCELLED
                and shift.event.status == Event.Status.PUBLISHED
            )
        )
        if signup.status in (Signup.Status.REJECTED, Signup.Status.CANCELLED) and not signup.can_reapply:
            if shift.id in shift_cancelled_ids or not shift_open:
                signup.reapply_block_reason = 'Shift is no longer available'
            elif signup.shift_id in active_shift_ids:
                signup.reapply_block_reason = 'Active application exists'
            elif not before_start:
                signup.reapply_block_reason = 'Shift has already started'
            elif remaining_seats <= 0:
                signup.reapply_block_reason = 'Shift is full'
            elif has_overlap:
                signup.reapply_block_reason = 'Schedule conflict'
            else:
                signup.reapply_block_reason = ''
        else:
            signup.reapply_block_reason = ''

    confirmed_event_ids = list(
        dict.fromkeys(
            s.shift.event_id for s in all_signups if s.status == Signup.Status.CONFIRMED
        )
    )
    confirmed_shift_ids = [
        s.shift_id for s in all_signups if s.status == Signup.Status.CONFIRMED
    ]
    ev_unread, sh_unread = get_unread_counts_for_rooms(
        user=user,
        event_ids=confirmed_event_ids,
        shift_ids=confirmed_shift_ids,
    )
    for signup in all_signups:
        is_confirmed = signup.status == Signup.Status.CONFIRMED
        signup.can_access_event_chat = is_confirmed
        signup.can_access_shift_chat = is_confirmed
        signup.event_unread_chat_count = ev_unread.get(signup.shift.event_id, 0) if is_confirmed else 0
        signup.shift_unread_chat_count = sh_unread.get(signup.shift_id, 0) if is_confirmed else 0

    filtered_signups = (
        [s for s in all_signups if s.status == status_filter]
        if status_filter
        else all_signups
    )
    confirmed_count = sum(1 for s in all_signups if s.status == Signup.Status.CONFIRMED)
    pending_count = sum(1 for s in all_signups if s.status == Signup.Status.PENDING)
    notif_ctx = get_volunteer_notifications_context(user)

    return {
        'signups': filtered_signups,
        'history_signups': all_signups,
        'status_choices': Signup.Status.choices,
        'status_filter': status_filter,
        'confirmed_count': confirmed_count,
        'pending_count': pending_count,
        'volunteer_notifications': notif_ctx['volunteer_notifications'],
        'unread_notifications_count': notif_ctx['unread_notifications_count'],
    }


def get_volunteer_notifications_context(user: User, *, limit: int | None = None) -> dict:
    """Return recipient-scoped schedule-change notifications and unread count for a Volunteer."""
    base_qs = (
        Notification.objects.filter(
            recipient=user,
            notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
        )
        .select_related('shift', 'shift__event', 'shift__zone')
        .order_by('-last_notified_at', '-id')
    )
    unread_count = base_qs.filter(is_read=False).count()
    notifications_qs = base_qs[:limit] if limit is not None else base_qs
    return {
        'volunteer_notifications': list(notifications_qs),
        'unread_notifications_count': unread_count,
    }


def get_assigned_zone_for_user(user: User) -> Zone | None:
    """Return the single Zone assigned 1:1 to this Zone Lead, if any."""
    return Zone.objects.select_related('event', 'zone_lead').filter(zone_lead=user).first()


def _signup_is_reviewable(signup: Signup, actor: User | None = None) -> bool:
    """Independently verify live Signup, Shift, Event, and Zone Lead eligibility."""
    if signup.status != Signup.Status.PENDING:
        return False
    if signup.shift.status != Shift.Status.PUBLISHED:
        return False
    if signup.shift.event.status != Event.Status.PUBLISHED:
        return False
    if actor is not None and not is_admin(actor):
        return signup.shift.zone.zone_lead_id == actor.id
    return True


def _attach_confirmed_seat_counts(signups_list: list[Signup]) -> None:
    """Attach confirmed_count and remaining_seats onto each Signup's Shift without N+1 queries."""
    shift_ids = {s.shift_id for s in signups_list}
    if not shift_ids:
        return
    counts = dict(
        Signup.objects.filter(shift_id__in=shift_ids, status=Signup.Status.CONFIRMED)
        .values_list('shift_id')
        .annotate(total=Count('id'))
        .values_list('shift_id', 'total')
    )
    for signup in signups_list:
        confirmed = counts.get(signup.shift_id, 0)
        signup.shift_confirmed_count = confirmed
        signup.shift_remaining_seats = max(signup.shift.capacity - confirmed, 0)


_ZONE_LEAD_SIGNUP_NOTIFICATION_TYPES = {
    Notification.Type.SIGNUP_REQUESTED,
    Notification.Type.SIGNUP_APPROVED,
    Notification.Type.SIGNUP_REJECTED,
    Notification.Type.SIGNUP_CANCELLED,
}


def decorate_zone_lead_signup_notifications(user: User, notifications) -> None:
    """Attach live eligibility, privacy-safe status labels, and link guards to signup alerts."""
    for notif in notifications:
        if notif.notification_type not in _ZONE_LEAD_SIGNUP_NOTIFICATION_TYPES:
            continue
        signup = notif.signup
        is_currently_assigned = bool(
            signup is not None and signup.shift.zone.zone_lead_id == user.id
        )
        is_live_actionable = bool(
            is_currently_assigned
            and notif.notification_type == Notification.Type.SIGNUP_REQUESTED
            and notif.is_actionable
            and _signup_is_reviewable(signup, user)
        )
        notif.is_currently_assigned = is_currently_assigned
        notif.is_live_actionable = is_live_actionable
        notif.hide_open = not is_currently_assigned

        if not is_currently_assigned:
            notif.effective_status_label = notif.resolved_reason or 'No longer assigned to this zone'
        elif is_live_actionable:
            notif.effective_status_label = 'Pending Review'
        elif notif.resolved_reason:
            notif.effective_status_label = notif.resolved_reason
        elif signup is not None:
            notif.effective_status_label = signup.get_status_display()
        else:
            notif.effective_status_label = 'Resolved'


def get_zone_lead_pending_requests_context(user: User, params) -> dict:
    """Return actionable PENDING signup requests strictly scoped to the Zone Lead's assigned zone."""
    assigned_zone = get_assigned_zone_for_user(user)
    search_query = (params.get('q') or '').strip()
    shift_filter = (params.get('shift') or '').strip()

    if assigned_zone is None:
        return {
            'assigned_zone': None,
            'signups': [],
            'shift_groups': [],
            'shifts': Shift.objects.none(),
            'search_query': search_query,
            'shift_filter': shift_filter,
        }

    zone_shifts = list(
        Shift.objects.filter(
            zone=assigned_zone,
            status=Shift.Status.PUBLISHED,
            event__status=Event.Status.PUBLISHED,
        )
        .annotate(
            confirmed_count=Count(
                'signups',
                filter=Q(signups__status=Signup.Status.CONFIRMED),
                distinct=True,
            ),
            pending_count=Count(
                'signups',
                filter=Q(signups__status=Signup.Status.PENDING),
                distinct=True,
            ),
        )
        .order_by('start_time', 'id')
    )

    signups_qs = (
        Signup.objects.filter(
            shift__zone=assigned_zone,
            status=Signup.Status.PENDING,
            shift__status=Shift.Status.PUBLISHED,
            shift__event__status=Event.Status.PUBLISHED,
        )
        .select_related('volunteer', 'shift', 'shift__event', 'shift__zone')
        .order_by('shift__start_time', 'created_at', 'id')
    )

    if search_query:
        signups_qs = signups_qs.filter(
            (
                Q(volunteer__is_deleted=False)
                & (
                    Q(volunteer__username__icontains=search_query)
                    | Q(volunteer__first_name__icontains=search_query)
                    | Q(volunteer__last_name__icontains=search_query)
                )
            )
            | Q(shift__title__icontains=search_query)
        )

    if shift_filter.isdigit():
        signups_qs = signups_qs.filter(shift_id=int(shift_filter))

    signups_list = list(signups_qs)
    volunteer_ids = {s.volunteer_id for s in signups_list}
    shift_ids = {s.shift_id for s in signups_list}
    prior_attempts_map: dict[tuple[int, int], list[Signup]] = defaultdict(list)
    if volunteer_ids and shift_ids:
        for prior in (
            Signup.objects.filter(
                volunteer_id__in=volunteer_ids,
                shift_id__in=shift_ids,
                status__in=[Signup.Status.REJECTED, Signup.Status.CANCELLED],
            )
            .select_related('cancelled_by', 'reviewed_by')
            .order_by('-created_at', '-id')
        ):
            prior.cancellation_summary = _format_cancellation_summary(prior)
            prior_attempts_map[(prior.volunteer_id, prior.shift_id)].append(prior)

    shift_counts = {s.id: s for s in zone_shifts}
    grouped_map: dict[int, list[Signup]] = defaultdict(list)
    for signup in signups_list:
        shift_obj = shift_counts.get(signup.shift_id)
        confirmed = shift_obj.confirmed_count if shift_obj else 0
        signup.shift_confirmed_count = confirmed
        signup.shift_remaining_seats = max(signup.shift.capacity - confirmed, 0)
        signup.previous_attempts = prior_attempts_map.get((signup.volunteer_id, signup.shift_id), [])
        grouped_map[signup.shift_id].append(signup)

    now = timezone.now()
    shift_groups = []
    for shift_obj in zone_shifts:
        shift_signups = grouped_map.get(shift_obj.id)
        if not shift_signups:
            continue
        _annotate_shift_operational_metrics(shift_obj, now=now)
        shift_groups.append({
            'shift': shift_obj,
            'signups': shift_signups,
            'confirmed_count': shift_obj.confirmed_count,
            'remaining_seats': shift_obj.available_vacancies,
            'pending_count': len(shift_signups),
        })

    return {
        'assigned_zone': assigned_zone,
        'signups': signups_list,
        'shift_groups': shift_groups,
        'shifts': zone_shifts,
        'search_query': search_query,
        'shift_filter': shift_filter,
    }


def get_zone_lead_roster_and_attendance_context(user: User, params) -> dict:
    """Return CONFIRMED roster and attendance state scoped strictly to the Zone Lead's zone."""
    assigned_zone = get_assigned_zone_for_user(user)
    search_query = (params.get('q') or '').strip()
    shift_filter = (params.get('shift') or '').strip()
    attendance_filter = (params.get('attendance') or '').strip()
    if attendance_filter not in {'recorded', 'unrecorded'}:
        attendance_filter = ''

    if assigned_zone is None:
        return {
            'assigned_zone': None,
            'signups': [],
            'shift_groups': [],
            'shifts': Shift.objects.none(),
            'search_query': search_query,
            'shift_filter': shift_filter,
            'attendance_filter': attendance_filter,
            'attendance_choices': Attendance.Status.choices,
        }

    zone_shifts = list(
        Shift.objects.filter(zone=assigned_zone)
        .exclude(status=Shift.Status.DRAFT)
        .order_by('start_time', 'id')
    )

    roster_qs = (
        Signup.objects.filter(
            shift__zone=assigned_zone,
            status=Signup.Status.CONFIRMED,
        )
        .select_related('volunteer', 'shift', 'shift__event', 'shift__zone', 'attendance', 'attendance__recorded_by')
        .order_by('shift__start_time', 'volunteer__username', 'id')
    )

    if search_query:
        roster_qs = roster_qs.filter(
            (
                Q(volunteer__is_deleted=False)
                & (
                    Q(volunteer__username__icontains=search_query)
                    | Q(volunteer__first_name__icontains=search_query)
                    | Q(volunteer__last_name__icontains=search_query)
                )
            )
            | Q(shift__title__icontains=search_query)
        )
    if shift_filter.isdigit():
        roster_qs = roster_qs.filter(shift_id=int(shift_filter))
    if attendance_filter == 'recorded':
        roster_qs = roster_qs.filter(attendance__isnull=False)
    elif attendance_filter == 'unrecorded':
        roster_qs = roster_qs.filter(attendance__isnull=True)

    signups_list = list(roster_qs)
    roster_vol_ids = {s.volunteer_id for s in signups_list}
    performance_profiles = (
        get_volunteer_performance_profiles(roster_vol_ids, zone=assigned_zone)
        if roster_vol_ids
        else {}
    )
    grouped_map: dict[int, list[Signup]] = defaultdict(list)
    for signup in signups_list:
        signup.performance_profile = performance_profiles.get(signup.volunteer_id)
        grouped_map[signup.shift_id].append(signup)

    now = timezone.now()
    shift_groups = []
    for shift_obj in zone_shifts:
        shift_signups = grouped_map.get(shift_obj.id)
        if not shift_signups:
            continue
        _annotate_shift_operational_metrics(shift_obj, now=now)
        recorded_count = sum(1 for s in shift_signups if getattr(s, 'attendance', None) is not None)
        shift_groups.append({
            'shift': shift_obj,
            'signups': shift_signups,
            'confirmed_count': len(shift_signups),
            'recorded_count': recorded_count,
        })

    return {
        'assigned_zone': assigned_zone,
        'signups': signups_list,
        'shift_groups': shift_groups,
        'shifts': zone_shifts,
        'search_query': search_query,
        'shift_filter': shift_filter,
        'attendance_filter': attendance_filter,
        'attendance_choices': Attendance.Status.choices,
    }


def _annotate_shift_operational_metrics(shift: Shift, *, now=None) -> Shift:
    """Attach vacancy count and temporal schedule phase (Upcoming/Active Now/Shift Ended/Draft/Cancelled).

    Schedule phase reflects clock timing only and is kept strictly separate from
    task verification and ShiftCompletionReport work completion outcomes.
    """
    current_ts = now or timezone.now()
    confirmed = getattr(shift, 'confirmed_count', 0) or 0
    pending = getattr(shift, 'pending_count', 0) or 0
    attendance_total = getattr(shift, 'attendance_count', 0) or 0

    shift.confirmed_count = confirmed
    shift.pending_count = pending
    shift.attendance_count = attendance_total
    shift.available_vacancies = max(shift.capacity - confirmed, 0)

    if shift.status == Shift.Status.CANCELLED:
        shift.operational_phase = 'Cancelled'
        shift.phase_badge_class = 'badge-cancelled'
    elif shift.status == Shift.Status.DRAFT:
        shift.operational_phase = 'Draft'
        shift.phase_badge_class = 'badge-draft'
    elif current_ts < shift.start_time:
        shift.operational_phase = 'Upcoming'
        shift.phase_badge_class = 'badge-pending'
    elif current_ts < shift.end_time:
        shift.operational_phase = 'Active Now'
        shift.phase_badge_class = 'badge-published'
    else:
        shift.operational_phase = 'Shift Ended'
        shift.phase_badge_class = 'badge-completed'
    return shift


def _fetch_zone_shift_alerts(*, assigned_zone: Zone, zone_shifts: list[Shift]) -> list[dict]:
    """Fetch bounded shift updates, cancellations, and event announcements relevant to this Zone."""
    alerts: list[dict] = []
    shift_map = {str(s.id): s for s in zone_shifts}

    if shift_map:
        shift_logs = (
            AuditLog.objects.filter(
                entity_type='Shift',
                entity_id__in=list(shift_map.keys()),
                action__in=['SHIFT_UPDATED', 'SHIFT_CANCELLED', 'SHIFT_PUBLISHED'],
                result=AuditLog.Result.SUCCESS,
            )
            .order_by('-timestamp', '-id')[:6]
        )
        for entry in shift_logs:
            shift_obj = shift_map.get(entry.entity_id)
            if shift_obj is None:
                continue
            if entry.action == 'SHIFT_CANCELLED':
                summary = f'Cancelled: {entry.reason or shift_obj.cancellation_reason}'
                badge_class = 'badge-cancelled'
                label = 'Shift Cancelled'
            elif entry.action == 'SHIFT_PUBLISHED':
                summary = f'Published ({format_shift_moment(shift_obj.start_time)} IST)'
                badge_class = 'badge-published'
                label = 'Shift Published'
            else:
                summary = f'Updated schedule or capacity ({shift_obj.capacity} seats)'
                badge_class = 'badge-completed'
                label = 'Shift Updated'
            alerts.append({
                'kind': 'audit',
                'timestamp': entry.timestamp,
                'shift': shift_obj,
                'label': label,
                'badge_class': badge_class,
                'title': shift_obj.title,
                'summary': summary,
            })

    announcements = (
        Announcement.objects.filter(
            event=assigned_zone.event,
            is_active=True,
        )
        .order_by('-created_at', '-id')[:4]
    )
    for ann in announcements:
        alerts.append({
            'kind': 'announcement',
            'timestamp': ann.created_at,
            'shift': None,
            'label': 'Event Alert' if ann.is_system_generated else 'Announcement',
            'badge_class': 'badge-warning' if ann.priority in (Announcement.Priority.IMPORTANT, Announcement.Priority.URGENT) else 'badge-draft',
            'title': ann.title,
            'summary': ann.message,
        })

    alerts.sort(key=lambda item: item['timestamp'], reverse=True)
    return alerts[:8]


def get_zone_lead_dashboard_context(user: User) -> dict:
    """Build complete Zone Lead operational workspace context without N+1 queries."""
    assigned_zone = get_assigned_zone_for_user(user)

    if assigned_zone is None:
        return {
            'assigned_zone': None,
            'total_shifts_count': 0,
            'pending_requests_count': 0,
            'confirmed_roster_count': 0,
            'attendance_records_count': 0,
            'unrecorded_attendance_count': 0,
            'zone_shifts': [],
            'pending_shift_groups': [],
            'attendance_shift_groups': [],
            'shift_alerts': [],
            'attendance_choices': Attendance.Status.choices,
        }

    now = timezone.now()
    zone_shifts = list(
        Shift.objects.filter(zone=assigned_zone)
        .select_related('event', 'zone', 'completion_report')
        .annotate(
            confirmed_count=Count(
                'signups',
                filter=Q(signups__status=Signup.Status.CONFIRMED),
                distinct=True,
            ),
            pending_count=Count(
                'signups',
                filter=Q(signups__status=Signup.Status.PENDING),
                distinct=True,
            ),
            attendance_count=Count(
                'signups__attendance',
                filter=Q(signups__status=Signup.Status.CONFIRMED),
                distinct=True,
            ),
        )
        .order_by('start_time', 'id')
    )

    task_stats_by_shift = {
        row['shift_id']: row
        for row in ShiftTask.objects.filter(shift__zone=assigned_zone)
        .values('shift_id')
        .annotate(
            total_tasks=Count('id'),
            verified_tasks=Count('id', filter=Q(status=ShiftTask.Status.VERIFIED)),
            awaiting_verification=Count('id', filter=Q(status=ShiftTask.Status.AWAITING_VERIFICATION)),
            reassignment_needed=Count('id', filter=Q(needs_reassignment=True)),
        )
    }

    total_shifts_count = len(zone_shifts)
    confirmed_roster_count = 0
    attendance_records_count = 0
    for shift_obj in zone_shifts:
        _annotate_shift_operational_metrics(shift_obj, now=now)
        t_stats = task_stats_by_shift.get(shift_obj.id, {})
        shift_obj.total_tasks_count = t_stats.get('total_tasks', 0)
        shift_obj.verified_tasks_count = t_stats.get('verified_tasks', 0)
        shift_obj.awaiting_verification_count = t_stats.get('awaiting_verification', 0)
        shift_obj.reassignment_needed_count = t_stats.get('reassignment_needed', 0)
        try:
            shift_obj.report_obj = shift_obj.completion_report
        except ShiftCompletionReport.DoesNotExist:
            shift_obj.report_obj = None
        confirmed_roster_count += shift_obj.confirmed_count
        attendance_records_count += shift_obj.attendance_count

    unrecorded_attendance_count = max(confirmed_roster_count - attendance_records_count, 0)

    # Actionable PENDING requests in assigned zone (only PUBLISHED shifts under PUBLISHED event)
    pending_signups = list(
        Signup.objects.filter(
            shift__zone=assigned_zone,
            status=Signup.Status.PENDING,
            shift__status=Shift.Status.PUBLISHED,
            shift__event__status=Event.Status.PUBLISHED,
        )
        .select_related('volunteer', 'shift')
        .order_by('shift__start_time', 'created_at', 'id')
    )
    pending_requests_count = len(pending_signups)
    pending_by_shift: dict[int, list[Signup]] = defaultdict(list)
    for signup in pending_signups:
        pending_by_shift[signup.shift_id].append(signup)

    pending_shift_groups = []
    for shift_obj in zone_shifts:
        items = pending_by_shift.get(shift_obj.id)
        if items:
            pending_shift_groups.append({
                'shift': shift_obj,
                'signups': items,
                'pending_count': len(items),
                'confirmed_count': shift_obj.confirmed_count,
                'remaining_seats': shift_obj.available_vacancies,
            })

    # Confirmed volunteers + attendance grouped by shift
    confirmed_signups = list(
        Signup.objects.filter(
            shift__zone=assigned_zone,
            status=Signup.Status.CONFIRMED,
        )
        .select_related('volunteer', 'shift', 'attendance', 'attendance__recorded_by')
        .order_by('shift__start_time', 'volunteer__username', 'id')
    )
    confirmed_by_shift: dict[int, list[Signup]] = defaultdict(list)
    for signup in confirmed_signups:
        confirmed_by_shift[signup.shift_id].append(signup)

    attendance_shift_groups = []
    for shift_obj in zone_shifts:
        items = confirmed_by_shift.get(shift_obj.id)
        if items:
            attendance_shift_groups.append({
                'shift': shift_obj,
                'signups': items,
                'confirmed_count': len(items),
                'recorded_count': shift_obj.attendance_count,
            })

    shift_alerts = _fetch_zone_shift_alerts(
        assigned_zone=assigned_zone,
        zone_shifts=zone_shifts,
    )

    return {
        'assigned_zone': assigned_zone,
        'total_shifts_count': total_shifts_count,
        'pending_requests_count': pending_requests_count,
        'confirmed_roster_count': confirmed_roster_count,
        'attendance_records_count': attendance_records_count,
        'unrecorded_attendance_count': unrecorded_attendance_count,
        'zone_shifts': zone_shifts,
        'pending_shift_groups': pending_shift_groups,
        'attendance_shift_groups': attendance_shift_groups,
        'shift_alerts': shift_alerts,
        'attendance_choices': Attendance.Status.choices,
    }


def get_zone_lead_shift_detail_context(*, user: User, shift: Shift) -> dict:
    """Build read-only Shift detail context + Task & Completion Report workspace for Zone Lead."""
    all_signups = list(
        Signup.objects.filter(shift=shift)
        .select_related('volunteer', 'attendance', 'attendance__recorded_by', 'reviewed_by', 'cancelled_by')
        .order_by('status', 'created_at', 'id')
    )
    pending_signups = []
    confirmed_signups = []
    attendance_count = 0
    is_event_and_shift_published = (
        shift.status == Shift.Status.PUBLISHED and shift.event.status == Event.Status.PUBLISHED
    )

    for signup in all_signups:
        if signup.status == Signup.Status.PENDING and is_event_and_shift_published:
            pending_signups.append(signup)
        elif signup.status == Signup.Status.CONFIRMED:
            confirmed_signups.append(signup)
            if getattr(signup, 'attendance', None) is not None:
                attendance_count += 1

    relevant_vol_ids = {s.volunteer_id for s in pending_signups + confirmed_signups}
    performance_profiles = (
        get_volunteer_performance_profiles(relevant_vol_ids, zone=shift.zone)
        if relevant_vol_ids
        else {}
    )
    for signup in pending_signups + confirmed_signups:
        signup.performance_profile = performance_profiles.get(signup.volunteer_id)

    shift.confirmed_count = len(confirmed_signups)
    shift.pending_count = len(pending_signups)
    shift.attendance_count = attendance_count
    _annotate_shift_operational_metrics(shift)

    shift_tasks = list(
        ShiftTask.objects.filter(shift=shift)
        .select_related('primary_assignee', 'verified_by', 'created_by')
        .prefetch_related(
            'collaborator_links__volunteer',
            'submissions__submitted_by',
            'submissions__reviewed_by',
        )
        .order_by('created_at', 'id')
    )
    incomplete_required_tasks = []
    incomplete_optional_tasks = []
    verified_tasks_count = 0
    for t in shift_tasks:
        t.collaborators_list = [link.volunteer for link in t.collaborator_links.all()]
        t.submissions_list = list(t.submissions.all())
        t.pending_submission = (
            next((s for s in t.submissions_list if s.decision == 'PENDING_REVIEW'), None)
            if (
                t.status == ShiftTask.Status.AWAITING_VERIFICATION
                and not t.needs_reassignment
                and t.primary_assignee_id is not None
            )
            else None
        )
        t.can_direct_verify = (
            shift.status == Shift.Status.PUBLISHED
            and not t.needs_reassignment
            and t.primary_assignee_id is not None
            and t.status in (
                ShiftTask.Status.PENDING,
                ShiftTask.Status.IN_PROGRESS,
                ShiftTask.Status.REWORK_REQUIRED,
            )
        )
        if t.status == ShiftTask.Status.VERIFIED and not t.needs_reassignment and t.primary_assignee_id is not None:
            verified_tasks_count += 1
        elif t.is_required:
            incomplete_required_tasks.append(t)
        else:
            incomplete_optional_tasks.append(t)

    completion_report = (
        ShiftCompletionReport.objects.filter(shift=shift)
        .select_related('current_revision', 'submitted_by')
        .prefetch_related('revisions__submitted_by', 'revisions__reviews__reviewed_by')
        .first()
    )
    report_revisions = list(completion_report.revisions.all()) if completion_report else []
    can_submit_or_revise_report = (
        shift.status == Shift.Status.PUBLISHED
        and shift.event.status != Event.Status.CANCELLED
        and (
            completion_report is None
            or completion_report.review_status == ShiftCompletionReport.ReviewStatus.REVISION_REQUESTED
        )
    )

    shift_history = prepare_audit_entries_for_display(
        AuditLog.objects.filter(entity_type='Shift', entity_id=str(shift.id))
        .select_related('actor')
        .order_by('-timestamp', '-id')[:15]
    )

    return {
        'assigned_zone': shift.zone,
        'event': shift.event,
        'shift': shift,
        'pending_signups': pending_signups,
        'confirmed_signups': confirmed_signups,
        'shift_tasks': shift_tasks,
        'total_tasks_count': len(shift_tasks),
        'verified_tasks_count': verified_tasks_count,
        'incomplete_required_tasks': incomplete_required_tasks,
        'incomplete_optional_tasks': incomplete_optional_tasks,
        'can_submit_completed_report': len(incomplete_required_tasks) == 0,
        'completion_report': completion_report,
        'report_revisions': report_revisions,
        'can_submit_or_revise_report': can_submit_or_revise_report,
        'shift_history': shift_history,
        'attendance_choices': Attendance.Status.choices,
    }


def get_zone_lead_task_detail_context(*, task: ShiftTask) -> dict:
    """Build detailed task review + full submission/audit history context for Zone Lead."""
    collaborators = [
        link.volunteer
        for link in ShiftTaskCollaborator.objects.filter(task=task).select_related('volunteer').order_by('volunteer__username')
    ]
    submissions = list(
        task.submissions.select_related('submitted_by', 'reviewed_by').order_by('-submission_number', '-id')
    )
    pending_submission = (
        next((s for s in submissions if s.decision == 'PENDING_REVIEW'), None)
        if (
            task.status == ShiftTask.Status.AWAITING_VERIFICATION
            and not task.needs_reassignment
            and task.primary_assignee_id is not None
        )
        else None
    )
    audit_history = prepare_audit_entries_for_display(
        AuditLog.objects.filter(entity_type='ShiftTask', entity_id=str(task.id))
        .select_related('actor')
        .order_by('-timestamp', '-id')[:25]
    )
    can_direct_verify = (
        task.shift.status == Shift.Status.PUBLISHED
        and not task.needs_reassignment
        and task.primary_assignee_id is not None
        and task.status in (
            ShiftTask.Status.PENDING,
            ShiftTask.Status.IN_PROGRESS,
            ShiftTask.Status.REWORK_REQUIRED,
        )
    )
    return {
        'task': task,
        'shift': task.shift,
        'event': task.shift.event,
        'zone': task.shift.zone,
        'collaborators': collaborators,
        'submissions': submissions,
        'pending_submission': pending_submission,
        'audit_history': audit_history,
        'can_direct_verify': can_direct_verify,
    }


def get_volunteer_tasks_context(user: User) -> dict:
    """Return all ShiftTasks assigned (as primary or collaborator) where volunteer is CONFIRMED on the Shift."""
    confirmed_shift_ids = set(
        Signup.objects.filter(volunteer=user, status=Signup.Status.CONFIRMED).values_list('shift_id', flat=True)
    )
    if not confirmed_shift_ids:
        return {'tasks': [], 'primary_tasks': [], 'collaborative_tasks': []}

    collab_task_ids = set(
        ShiftTaskCollaborator.objects.filter(volunteer=user, task__shift_id__in=confirmed_shift_ids)
        .values_list('task_id', flat=True)
    )
    tasks = list(
        ShiftTask.objects.filter(shift_id__in=confirmed_shift_ids)
        .filter(Q(primary_assignee=user) | Q(pk__in=collab_task_ids))
        .select_related('shift', 'shift__event', 'shift__zone', 'primary_assignee', 'verified_by')
        .order_by('shift__start_time', 'created_at', 'id')
    )
    primary_tasks = []
    collaborative_tasks = []
    for task in tasks:
        task.is_primary = task.primary_assignee_id == user.id
        task.is_collaborator = task.id in collab_task_ids
        if task.is_primary:
            primary_tasks.append(task)
        else:
            collaborative_tasks.append(task)

    return {
        'tasks': tasks,
        'primary_tasks': primary_tasks,
        'collaborative_tasks': collaborative_tasks,
    }


def get_volunteer_task_detail_context(*, user: User, task: ShiftTask) -> dict:
    """Build task detail + submission history context for an assigned CONFIRMED Volunteer."""
    collaborators = [
        link.volunteer
        for link in ShiftTaskCollaborator.objects.filter(task=task).select_related('volunteer').order_by('volunteer__username')
    ]
    submissions = list(
        task.submissions.select_related('submitted_by', 'reviewed_by').order_by('-submission_number', '-id')
    )
    is_primary = task.primary_assignee_id == user.id
    is_collaborator = any(c.id == user.id for c in collaborators)
    can_start_work = (
        (is_primary or is_collaborator)
        and task.shift.status == Shift.Status.PUBLISHED
        and task.shift.event.status != Event.Status.CANCELLED
        and task.status in (ShiftTask.Status.PENDING, ShiftTask.Status.REWORK_REQUIRED)
    )
    can_submit_completion = (
        is_primary
        and not task.needs_reassignment
        and task.shift.status == Shift.Status.PUBLISHED
        and task.shift.event.status != Event.Status.CANCELLED
        and task.status in (
            ShiftTask.Status.PENDING,
            ShiftTask.Status.IN_PROGRESS,
            ShiftTask.Status.REWORK_REQUIRED,
        )
    )
    return {
        'task': task,
        'shift': task.shift,
        'event': task.shift.event,
        'zone': task.shift.zone,
        'collaborators': collaborators,
        'submissions': submissions,
        'is_primary': is_primary,
        'is_collaborator': is_collaborator,
        'can_start_work': can_start_work,
        'can_submit_completion': can_submit_completion,
    }


def get_organizer_shift_completion_context(*, shift: Shift, actor: User | None = None) -> dict:
    """Build read-only Roster, Task & Shift Completion Report review context for Organizer/Admin."""
    confirmed_signups = list(
        Signup.objects.filter(shift=shift, status=Signup.Status.CONFIRMED)
        .select_related('volunteer', 'attendance', 'attendance__recorded_by')
        .order_by('volunteer__username', 'id')
    )
    vol_ids = {s.volunteer_id for s in confirmed_signups}
    performance_profiles: dict[int, dict[str, object]] = {}
    performance_scope_label = f'Event: {shift.event.title}'
    if actor is not None:
        if is_admin(actor):
            performance_scope_label = 'All Platform Activity'
            if vol_ids:
                performance_profiles = get_volunteer_performance_profiles(vol_ids)
        elif is_organizer(actor) and shift.event.organizer_id == actor.id:
            if vol_ids:
                performance_profiles = get_volunteer_performance_profiles(vol_ids, event=shift.event)
    for signup in confirmed_signups:
        signup.performance_profile = performance_profiles.get(signup.volunteer_id)

    tasks = list(
        ShiftTask.objects.filter(shift=shift)
        .select_related('primary_assignee', 'verified_by')
        .prefetch_related('collaborator_links__volunteer', 'submissions__submitted_by', 'submissions__reviewed_by')
        .order_by('created_at', 'id')
    )
    for t in tasks:
        t.collaborators_list = [link.volunteer for link in t.collaborator_links.all()]
        t.submissions_list = list(t.submissions.all())

    completion_report = (
        ShiftCompletionReport.objects.filter(shift=shift)
        .select_related('current_revision', 'submitted_by')
        .prefetch_related('revisions__submitted_by', 'revisions__reviews__reviewed_by')
        .first()
    )
    revisions = list(completion_report.revisions.all()) if completion_report else []
    can_review_report = (
        completion_report is not None
        and completion_report.review_status == ShiftCompletionReport.ReviewStatus.PENDING_REVIEW
    )
    return {
        'confirmed_signups': confirmed_signups,
        'performance_scope_label': performance_scope_label,
        'shift_tasks': tasks,
        'completion_report': completion_report,
        'report_revisions': revisions,
        'can_review_report': can_review_report,
    }


def get_admin_pending_requests_context(params) -> dict:
    """Return all PENDING signup requests globally across every Event and Zone for Admin oversight."""
    search_query = (params.get('q') or '').strip()
    event_filter = (params.get('event') or '').strip()
    zone_filter = (params.get('zone') or '').strip()
    lead_status = (params.get('lead_status') or '').strip()
    if lead_status not in {'unassigned', 'assigned'}:
        lead_status = ''

    events = Event.objects.order_by('title')
    zones = Zone.objects.select_related('event').order_by('event__title', 'name')

    signups_qs = (
        Signup.objects.filter(status=Signup.Status.PENDING)
        .select_related('volunteer', 'shift', 'shift__event', 'shift__zone', 'shift__zone__zone_lead')
        .order_by('shift__start_time', 'created_at', 'id')
    )

    if search_query:
        signups_qs = signups_qs.filter(
            (
                Q(volunteer__is_deleted=False)
                & (
                    Q(volunteer__username__icontains=search_query)
                    | Q(volunteer__email__icontains=search_query)
                    | Q(volunteer__first_name__icontains=search_query)
                    | Q(volunteer__last_name__icontains=search_query)
                )
            )
            | Q(shift__title__icontains=search_query)
            | Q(shift__event__title__icontains=search_query)
            | Q(shift__zone__name__icontains=search_query)
        )

    if event_filter.isdigit():
        event_id = int(event_filter)
        signups_qs = signups_qs.filter(shift__event_id=event_id)
        zones = zones.filter(event_id=event_id)

    if zone_filter.isdigit():
        signups_qs = signups_qs.filter(shift__zone_id=int(zone_filter))

    if lead_status == 'unassigned':
        signups_qs = signups_qs.filter(shift__zone__zone_lead__isnull=True)
    elif lead_status == 'assigned':
        signups_qs = signups_qs.filter(shift__zone__zone_lead__isnull=False)

    signups_list = list(signups_qs)
    _attach_confirmed_seat_counts(signups_list)
    for signup in signups_list:
        signup.is_eligible = (
            signup.shift.status == Shift.Status.PUBLISHED
            and signup.shift.event.status == Event.Status.PUBLISHED
        )

    return {
        'signups': signups_list,
        'events': events,
        'zones': zones,
        'search_query': search_query,
        'event_filter': event_filter,
        'zone_filter': zone_filter,
        'lead_status': lead_status,
        'total_pending_count': Signup.objects.filter(status=Signup.Status.PENDING).count(),
    }


def get_signup_review_detail_context(*, signup: Signup, actor: User) -> dict:
    """Build detailed review context for Admin or currently assigned Zone Lead."""
    confirmed_count = Signup.objects.filter(
        shift=signup.shift,
        status=Signup.Status.CONFIRMED,
    ).count()
    remaining_seats = max(signup.shift.capacity - confirmed_count, 0)
    overlap_conflict = (
        Signup.objects.filter(
            volunteer=signup.volunteer,
            status=Signup.Status.CONFIRMED,
        )
        .exclude(shift=signup.shift)
        .filter(
            shift__start_time__lt=signup.shift.end_time,
            shift__end_time__gt=signup.shift.start_time,
        )
        .select_related('shift', 'shift__zone', 'shift__event')
        .first()
    )
    attendance = getattr(signup, 'attendance', None)
    has_started = timezone.now() >= signup.shift.start_time
    is_reviewable = _signup_is_reviewable(signup, actor)
    can_approve = is_reviewable and not has_started and remaining_seats > 0 and overlap_conflict is None

    audit_filter = Q(entity_type='Signup', entity_id=str(signup.id))
    if attendance is not None:
        audit_filter |= Q(entity_type='Attendance', entity_id=str(attendance.id))
    audit_history = prepare_audit_entries_for_display(
        AuditLog.objects.filter(audit_filter).select_related('actor').order_by('-timestamp', '-id')[:20]
    )

    previous_attempts = list(
        Signup.objects.filter(volunteer=signup.volunteer, shift=signup.shift)
        .exclude(pk=signup.pk)
        .select_related('reviewed_by', 'cancelled_by')
        .order_by('-created_at', '-id')
    )
    for attempt in previous_attempts:
        attempt.cancellation_summary = _format_cancellation_summary(attempt)

    can_zone_lead_cancel = (
        not is_admin(actor)
        and signup.shift.zone.zone_lead_id == actor.id
        and signup.status in (Signup.Status.PENDING, Signup.Status.CONFIRMED)
        and timezone.now() < signup.shift.start_time
        and attendance is None
    )

    performance_profile = None
    if signup.volunteer.role == User.Role.VOLUNTEER:
        if is_admin(actor):
            performance_profile = get_volunteer_performance_profile(signup.volunteer)
        elif is_zone_lead(actor) and signup.shift.zone.zone_lead_id == actor.id:
            performance_profile = get_volunteer_performance_profile(
                signup.volunteer,
                zone=signup.shift.zone,
            )

    return {
        'signup': signup,
        'shift': signup.shift,
        'event': signup.shift.event,
        'zone': signup.shift.zone,
        'confirmed_count': confirmed_count,
        'remaining_seats': remaining_seats,
        'overlap_conflict': overlap_conflict,
        'attendance': attendance,
        'has_started': has_started,
        'is_reviewable': is_reviewable,
        'can_approve': can_approve,
        'can_zone_lead_cancel': can_zone_lead_cancel,
        'previous_attempts': previous_attempts,
        'cancellation_summary': _format_cancellation_summary(signup),
        'performance_profile': performance_profile,
        'audit_history': audit_history,
    }


ORGANIZER_SHIFT_LIST_PAGE_SIZE = 25


def get_organizer_shift_list_context(
    user: User,
    params,
    *,
    page_size: int = ORGANIZER_SHIFT_LIST_PAGE_SIZE,
) -> dict:
    """Return role-scoped, searchable, filtered, paginated shifts context for Organizer/Admin."""
    shifts_qs = Shift.objects.select_related('event', 'zone').order_by('start_time', 'id')
    events_qs = Event.objects.order_by('title', 'id')
    zones_qs = Zone.objects.select_related('event').order_by('event__title', 'name', 'id')

    if not is_admin(user):
        shifts_qs = shifts_qs.filter(event__organizer=user)
        events_qs = events_qs.filter(organizer=user)
        zones_qs = zones_qs.filter(event__organizer=user)

    search_query = (params.get('q') or '').strip()
    event_filter = (params.get('event') or '').strip()
    zone_filter = (params.get('zone') or '').strip()
    status_filter = (params.get('status') or '').strip()

    if search_query:
        shifts_qs = shifts_qs.filter(
            Q(title__icontains=search_query)
            | Q(description__icontains=search_query)
            | Q(event__title__icontains=search_query)
            | Q(zone__name__icontains=search_query)
        )

    if event_filter.isdigit():
        shifts_qs = shifts_qs.filter(event_id=int(event_filter))
        zones_qs = zones_qs.filter(event_id=int(event_filter))
    if zone_filter.isdigit():
        shifts_qs = shifts_qs.filter(zone_id=int(zone_filter))
    if status_filter and status_filter in Shift.Status.values:
        shifts_qs = shifts_qs.filter(status=status_filter)

    paginator = Paginator(shifts_qs, page_size)
    page_obj = paginator.get_page(params.get('page'))

    return {
        'shifts': page_obj,
        'page_obj': page_obj,
        'total_count': paginator.count,
        'events': events_qs,
        'zones': zones_qs,
        'status_choices': Shift.Status.choices,
        'search_query': search_query,
        'event_filter': event_filter,
        'zone_filter': zone_filter,
        'status_filter': status_filter,
    }


def get_organizer_dashboard_metrics(user: User, *, now=None) -> dict:
    """Compute bounded DB aggregate metrics scoped strictly to Events owned by this Organizer."""
    current_ts = now or timezone.now()

    event_stats = Event.objects.filter(organizer=user).aggregate(
        total_events_count=Count('id'),
        published_events_count=Count('id', filter=Q(status=Event.Status.PUBLISHED)),
    )

    shift_stats = Shift.objects.filter(event__organizer=user).aggregate(
        total_shifts_count=Count('id', distinct=True),
        upcoming_shifts_count=Count(
            'id',
            filter=Q(
                status=Shift.Status.PUBLISHED,
                event__status=Event.Status.PUBLISHED,
                start_time__gt=current_ts,
            ),
            distinct=True,
        ),
        active_shifts_count=Count(
            'id',
            filter=Q(
                status=Shift.Status.PUBLISHED,
                event__status=Event.Status.PUBLISHED,
                start_time__lte=current_ts,
                end_time__gt=current_ts,
            ),
            distinct=True,
        ),
        completed_shifts_count=Count(
            'id',
            filter=Q(
                completion_report__outcome=ShiftCompletionReport.Outcome.COMPLETED,
            )
            & ~Q(status=Shift.Status.CANCELLED)
            & ~Q(event__status=Event.Status.CANCELLED)
            & ~Q(
                completion_report__review_status=ShiftCompletionReport.ReviewStatus.REVISION_REQUESTED
            ),
            distinct=True,
        ),
    )

    signup_stats = Signup.objects.filter(shift__event__organizer=user).aggregate(
        confirmed_signups_count=Count('id', filter=Q(status=Signup.Status.CONFIRMED)),
        pending_signups_count=Count('id', filter=Q(status=Signup.Status.PENDING)),
    )

    return {
        **event_stats,
        **shift_stats,
        **signup_stats,
    }


NOTIFICATION_CATEGORY_TYPES = {
    'chat': [
        Notification.Type.CHAT_EVENT_MESSAGE,
        Notification.Type.CHAT_SHIFT_MESSAGE,
    ],
    'events': [Notification.Type.EVENT_UPDATED],
    'shifts': [
        Notification.Type.SHIFT_CREATED,
        Notification.Type.SHIFT_SCHEDULE_CHANGED,
        Notification.Type.SHIFT_CANCELLED,
        Notification.Type.SHIFT_APPLICATION_RESTRICTED,
        Notification.Type.SHIFT_APPLICATION_RESTRICTION_ACKNOWLEDGEMENT_REQUIRED,
        Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
    ],
    'signups': [
        Notification.Type.SIGNUP_REQUESTED,
        Notification.Type.SIGNUP_APPROVED,
        Notification.Type.SIGNUP_REJECTED,
        Notification.Type.SIGNUP_CANCELLED,
    ],
    'announcements': [Notification.Type.ANNOUNCEMENT_PUBLISHED],
    'security': [Notification.Type.SECURITY_ALERT],
}


def get_notification_centre_context(user: User, query_params=None) -> dict:
    """Return recipient-scoped unified Notification Centre queryset, counts, and filters."""
    params = query_params or {}
    category_filter = (params.get('category') or 'all').strip().lower()
    if category_filter not in {'all', *NOTIFICATION_CATEGORY_TYPES.keys()}:
        category_filter = 'all'

    status_filter = (params.get('status') or 'all').strip().lower()
    if status_filter not in {'all', 'unread'}:
        status_filter = 'all'

    base_qs = (
        Notification.objects.filter(recipient=user)
        .select_related(
            'event',
            'shift',
            'shift__event',
            'signup',
            'signup__shift',
            'announcement',
            'announcement__event',
            'chat_room',
            'chat_room__event',
            'chat_room__shift',
        )
        .order_by('-last_notified_at', '-id')
    )

    unread_total_count = Notification.objects.filter(recipient=user, is_read=False).count()

    filtered_qs = base_qs
    if category_filter != 'all':
        filtered_qs = filtered_qs.filter(
            notification_type__in=NOTIFICATION_CATEGORY_TYPES[category_filter]
        )
    if status_filter == 'unread':
        filtered_qs = filtered_qs.filter(is_read=False)

    paginator = Paginator(filtered_qs, 20)
    page_obj = paginator.get_page(params.get('page'))
    notifications_list = list(page_obj.object_list)
    if is_zone_lead(user):
        decorate_zone_lead_signup_notifications(user, notifications_list)

    return {
        'page_obj': page_obj,
        'notifications': notifications_list,
        'unread_total_count': unread_total_count,
        'total_matching_count': paginator.count,
        'category_filter': category_filter,
        'status_filter': status_filter,
        'category_choices': [
            ('all', 'All Alerts'),
            ('chat', 'Chat'),
            ('events', 'Events'),
            ('shifts', 'Shifts'),
            ('signups', 'Signups'),
            ('announcements', 'Announcement Alerts'),
            ('security', 'Account & Security'),
        ],
    }
