"""Read-only, O(1)-query Volunteer Trust & Performance Profile selectors."""
from collections.abc import Iterable
from datetime import timedelta

from django.db.models import Count, F, Q

from accounts.models import User
from events.models import Event, Zone
from shifts.models import Attendance, Shift, ShiftTask, ShiftTaskCollaborator, Signup

INSUFFICIENT_HISTORY_MIN_OUTCOMES = 3


def _format_percentage(value: float) -> str:
    """Format percentage concisely (whole numbers omit .0, others show 1 decimal)."""
    if value == int(value):
        return f'{int(value)}%'
    return f'{value:.1f}%'


def _resolve_scope(
    *,
    zone: Zone | None = None,
    event: Event | None = None,
    organizer: User | None = None,
    scope_label: str | None = None,
) -> tuple[Q, Q, Q, str, bool]:
    """Build consistent Q filters for Signup, ShiftTask, and ShiftTaskCollaborator."""
    if zone is not None:
        return (
            Q(shift__zone=zone),
            Q(shift__zone=zone),
            Q(task__shift__zone=zone),
            scope_label or f'Zone: {zone.name}',
            True,
        )
    if event is not None:
        return (
            Q(shift__event=event),
            Q(shift__event=event),
            Q(task__shift__event=event),
            scope_label or f'Event: {event.title}',
            True,
        )
    if organizer is not None:
        return (
            Q(shift__event__organizer=organizer),
            Q(shift__event__organizer=organizer),
            Q(task__shift__event__organizer=organizer),
            scope_label or 'Your Events',
            True,
        )
    return Q(), Q(), Q(), scope_label or 'All Platform Activity', False


def _empty_performance_profile(*, scope_label: str, is_scoped: bool) -> dict[str, object]:
    """Return a clean zero-history performance profile dictionary."""
    return {
        'scope_label': scope_label,
        'is_scoped': is_scoped,
        'has_history': False,
        'minimum_history_threshold': INSUFFICIENT_HISTORY_MIN_OUTCOMES,
        'verified_shifts_attended': 0,
        'present_count': 0,
        'late_count': 0,
        'absent_count': 0,
        'excused_count': 0,
        'unrecorded_confirmed_count': 0,
        'eligible_attendance_count': 0,
        'attendance_rate_eligible': False,
        'attendance_rate': None,
        'attendance_rate_display': 'Insufficient history',
        'attendance_supporting_text': '0 recorded outcomes (min. 3 required)',
        'punctuality_eligible': False,
        'punctuality_rate': None,
        'punctuality_display': 'Insufficient history',
        'punctuality_supporting_text': '0 attended shifts (min. 3 required)',
        'verified_tasks_total': 0,
        'verified_tasks_primary': 0,
        'verified_tasks_collaborator': 0,
        'scheduled_participation_hours': 0.0,
        'scheduled_participation_hours_display': '0.0 hrs',
        'volunteer_cancelled_count': 0,
    }


def get_volunteer_performance_profiles(
    volunteer_ids: Iterable[int],
    *,
    zone: Zone | None = None,
    event: Event | None = None,
    organizer: User | None = None,
    scope_label: str | None = None,
) -> dict[int, dict[str, object]]:
    """Compute live read-only performance profiles for multiple volunteers in O(1) queries.

    Executes at most 4 database queries regardless of ``len(volunteer_ids)``:
      1. Grouped ``Signup`` + ``Attendance`` counts per ``volunteer_id``.
      2. Distinct attended shift windows for scheduled participation hours.
      3. Verified primary ``ShiftTask`` attributions.
      4. Verified ``ShiftTaskCollaborator`` attributions.
    """
    unique_ids = sorted({int(vid) for vid in volunteer_ids if vid is not None})
    signup_scope_q, task_scope_q, collab_scope_q, resolved_label, is_scoped = _resolve_scope(
        zone=zone,
        event=event,
        organizer=organizer,
        scope_label=scope_label,
    )
    if not unique_ids:
        return {}

    active_confirmed_q = (
        Q(
            status=Signup.Status.CONFIRMED,
            shift__status=Shift.Status.PUBLISHED,
        )
        & ~Q(shift__event__status=Event.Status.CANCELLED)
    )

    # 1. Signup + Attendance grouped aggregates (1 query)
    signup_stats_rows = (
        Signup.objects.filter(signup_scope_q, volunteer_id__in=unique_ids)
        .values('volunteer_id')
        .annotate(
            present_count=Count(
                'shift_id',
                filter=active_confirmed_q & Q(attendance__status=Attendance.Status.PRESENT),
                distinct=True,
            ),
            late_count=Count(
                'shift_id',
                filter=active_confirmed_q & Q(attendance__status=Attendance.Status.LATE),
                distinct=True,
            ),
            absent_count=Count(
                'shift_id',
                filter=active_confirmed_q & Q(attendance__status=Attendance.Status.ABSENT),
                distinct=True,
            ),
            excused_count=Count(
                'shift_id',
                filter=active_confirmed_q & Q(attendance__status=Attendance.Status.EXCUSED),
                distinct=True,
            ),
            unrecorded_confirmed_count=Count(
                'shift_id',
                filter=active_confirmed_q & Q(attendance__isnull=True),
                distinct=True,
            ),
            volunteer_cancelled_count=Count(
                'shift_id',
                filter=Q(
                    status=Signup.Status.CANCELLED,
                    cancellation_type=Signup.CancellationType.VOLUNTEER_CANCELLED,
                    cancelled_by_id=F('volunteer_id'),
                ),
                distinct=True,
            ),
        )
    )
    stats_by_vol = {row['volunteer_id']: row for row in signup_stats_rows}

    # 2. Scheduled participation hours from attended (PRESENT/LATE) non-cancelled shifts (1 query)
    duration_by_vol: dict[int, float] = {vid: 0.0 for vid in unique_ids}
    seen_vol_shifts: set[tuple[int, int]] = set()
    attended_windows = (
        Signup.objects.filter(
            signup_scope_q,
            active_confirmed_q,
            volunteer_id__in=unique_ids,
            attendance__status__in=[Attendance.Status.PRESENT, Attendance.Status.LATE],
            shift__end_time__gt=F('shift__start_time'),
        )
        .values_list('volunteer_id', 'shift_id', 'shift__start_time', 'shift__end_time')
    )
    for vol_id, shift_id, start_dt, end_dt in attended_windows:
        key = (vol_id, shift_id)
        if key in seen_vol_shifts or not start_dt or not end_dt:
            continue
        seen_vol_shifts.add(key)
        delta = end_dt - start_dt
        if isinstance(delta, timedelta) and delta.total_seconds() > 0:
            duration_by_vol[vol_id] = duration_by_vol.get(vol_id, 0.0) + delta.total_seconds()

    # 3. Verified primary tasks (1 query)
    primary_tasks_by_vol: dict[int, set[int]] = {vid: set() for vid in unique_ids}
    primary_rows = (
        ShiftTask.objects.filter(
            task_scope_q,
            primary_assignee_id__in=unique_ids,
            status=ShiftTask.Status.VERIFIED,
            needs_reassignment=False,
            shift__status=Shift.Status.PUBLISHED,
        )
        .exclude(shift__event__status=Event.Status.CANCELLED)
        .values_list('primary_assignee_id', 'id')
    )
    for vol_id, task_id in primary_rows:
        primary_tasks_by_vol.setdefault(vol_id, set()).add(task_id)

    # 4. Verified collaborator tasks (1 query)
    collab_tasks_by_vol: dict[int, set[int]] = {vid: set() for vid in unique_ids}
    collab_rows = (
        ShiftTaskCollaborator.objects.filter(
            collab_scope_q,
            volunteer_id__in=unique_ids,
            task__status=ShiftTask.Status.VERIFIED,
            task__needs_reassignment=False,
            task__shift__status=Shift.Status.PUBLISHED,
        )
        .exclude(task__shift__event__status=Event.Status.CANCELLED)
        .values_list('volunteer_id', 'task_id')
    )
    for vol_id, task_id in collab_rows:
        collab_tasks_by_vol.setdefault(vol_id, set()).add(task_id)

    profiles: dict[int, dict[str, object]] = {}
    for vid in unique_ids:
        row = stats_by_vol.get(vid)
        if row is None:
            profile = _empty_performance_profile(scope_label=resolved_label, is_scoped=is_scoped)
            # Still include verified tasks if any edge case assigned tasks without matching signup stats
            p_ids = primary_tasks_by_vol.get(vid, set())
            c_only_ids = collab_tasks_by_vol.get(vid, set()) - p_ids
            total_tasks = len(p_ids | c_only_ids)
            if total_tasks:
                profile['has_history'] = True
                profile['verified_tasks_total'] = total_tasks
                profile['verified_tasks_primary'] = len(p_ids)
                profile['verified_tasks_collaborator'] = len(c_only_ids)
            profiles[vid] = profile
            continue

        present_count = int(row['present_count'] or 0)
        late_count = int(row['late_count'] or 0)
        absent_count = int(row['absent_count'] or 0)
        excused_count = int(row['excused_count'] or 0)
        unrecorded_confirmed_count = int(row['unrecorded_confirmed_count'] or 0)
        volunteer_cancelled_count = int(row['volunteer_cancelled_count'] or 0)

        verified_attended = present_count + late_count
        eligible_attendance = verified_attended + absent_count

        if eligible_attendance >= INSUFFICIENT_HISTORY_MIN_OUTCOMES:
            att_rate = round((verified_attended / eligible_attendance) * 100.0, 1)
            att_display = _format_percentage(att_rate)
            att_support = f'{verified_attended} / {eligible_attendance} recorded'
            att_eligible = True
        else:
            att_rate = None
            att_display = 'Insufficient history'
            att_support = f'{verified_attended} / {eligible_attendance} recorded (min. {INSUFFICIENT_HISTORY_MIN_OUTCOMES} required)'
            att_eligible = False

        if verified_attended >= INSUFFICIENT_HISTORY_MIN_OUTCOMES:
            punct_rate = round((present_count / verified_attended) * 100.0, 1)
            punct_display = _format_percentage(punct_rate)
            punct_support = f'{present_count} / {verified_attended} on time'
            punct_eligible = True
        else:
            punct_rate = None
            punct_display = 'Insufficient history'
            punct_support = f'{present_count} / {verified_attended} on time (min. {INSUFFICIENT_HISTORY_MIN_OUTCOMES} attended required)'
            punct_eligible = False

        p_ids = primary_tasks_by_vol.get(vid, set())
        c_only_ids = collab_tasks_by_vol.get(vid, set()) - p_ids
        verified_tasks_primary = len(p_ids)
        verified_tasks_collaborator = len(c_only_ids)
        verified_tasks_total = verified_tasks_primary + verified_tasks_collaborator

        hours = round(duration_by_vol.get(vid, 0.0) / 3600.0, 1)

        has_history = bool(
            eligible_attendance > 0
            or excused_count > 0
            or unrecorded_confirmed_count > 0
            or verified_tasks_total > 0
            or volunteer_cancelled_count > 0
        )

        profiles[vid] = {
            'scope_label': resolved_label,
            'is_scoped': is_scoped,
            'has_history': has_history,
            'minimum_history_threshold': INSUFFICIENT_HISTORY_MIN_OUTCOMES,
            'verified_shifts_attended': verified_attended,
            'present_count': present_count,
            'late_count': late_count,
            'absent_count': absent_count,
            'excused_count': excused_count,
            'unrecorded_confirmed_count': unrecorded_confirmed_count,
            'eligible_attendance_count': eligible_attendance,
            'attendance_rate_eligible': att_eligible,
            'attendance_rate': att_rate,
            'attendance_rate_display': att_display,
            'attendance_supporting_text': att_support,
            'punctuality_eligible': punct_eligible,
            'punctuality_rate': punct_rate,
            'punctuality_display': punct_display,
            'punctuality_supporting_text': punct_support,
            'verified_tasks_total': verified_tasks_total,
            'verified_tasks_primary': verified_tasks_primary,
            'verified_tasks_collaborator': verified_tasks_collaborator,
            'scheduled_participation_hours': hours,
            'scheduled_participation_hours_display': f'{hours:.1f} hrs',
            'volunteer_cancelled_count': volunteer_cancelled_count,
        }

    return profiles


def get_volunteer_performance_profile(
    volunteer: User,
    *,
    zone: Zone | None = None,
    event: Event | None = None,
    organizer: User | None = None,
    scope_label: str | None = None,
) -> dict[str, object]:
    """Compute a single volunteer's live read-only performance profile."""
    _, _, _, resolved_label, is_scoped = _resolve_scope(
        zone=zone,
        event=event,
        organizer=organizer,
        scope_label=scope_label,
    )
    if volunteer is None or getattr(volunteer, 'pk', None) is None:
        return _empty_performance_profile(scope_label=resolved_label, is_scoped=is_scoped)
    return get_volunteer_performance_profiles(
        [volunteer.pk],
        zone=zone,
        event=event,
        organizer=organizer,
        scope_label=scope_label,
    ).get(
        volunteer.pk,
        _empty_performance_profile(scope_label=resolved_label, is_scoped=is_scoped),
    )
