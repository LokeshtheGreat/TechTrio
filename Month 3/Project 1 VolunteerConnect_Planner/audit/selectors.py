"""Read-only, role-scoped selectors for the AuditLog presentation layer."""
from django.core.paginator import Paginator
from django.db.models import Q, QuerySet
from django.utils.dateparse import parse_date

from audit.models import AuditLog
from audit.presentation import (
    build_action_filter_options,
    build_entity_type_filter_options,
    format_audit_state_json,
    get_entity_type_filter_value,
    prepare_audit_entries_for_display,
    resolve_entity_type_filter_value,
    sanitize_audit_payload,
    sanitize_audit_text,
)
from events.models import Announcement, Event, Zone
from shifts.models import (
    Attendance,
    Shift,
    ShiftCompletionReport,
    ShiftTask,
    Signup,
)

__all__ = [
    'format_audit_state_json',
    'prepare_audit_entries_for_display',
    'sanitize_audit_payload',
    'sanitize_audit_text',
    'get_admin_audit_logs_context',
    'get_event_bounded_audit_entries',
    'get_shift_bounded_audit_entries',
    'get_organizer_event_audit_logs_context',
]


def _apply_common_audit_filters(qs: QuerySet[AuditLog], params) -> tuple[QuerySet[AuditLog], dict]:
    actor_query = (params.get('actor') or '').strip()
    action_filter = (params.get('action') or '').strip()
    # Entity filter values are opaque; the stored entity-type code is resolved here,
    # server-side. Raw codes are still honoured as a legacy input for old links.
    entity_type_filter = resolve_entity_type_filter_value(params.get('entity_type'))
    result_filter = (params.get('result') or '').strip()
    date_from_raw = (params.get('date_from') or '').strip()
    date_to_raw = (params.get('date_to') or '').strip()

    if result_filter not in AuditLog.Result.values:
        result_filter = ''

    parsed_from = parse_date(date_from_raw) if date_from_raw else None
    parsed_to = parse_date(date_to_raw) if date_to_raw else None

    if actor_query:
        qs = qs.filter(
            Q(actor_username_snapshot__icontains=actor_query)
            | (Q(actor__username__icontains=actor_query) & Q(actor__is_deleted=False))
        )
    if action_filter:
        qs = qs.filter(action=action_filter)
    if entity_type_filter:
        qs = qs.filter(entity_type=entity_type_filter)
    if result_filter:
        qs = qs.filter(result=result_filter)
    if parsed_from is not None:
        qs = qs.filter(timestamp__date__gte=parsed_from)
    if parsed_to is not None:
        qs = qs.filter(timestamp__date__lte=parsed_to)

    filter_meta = {
        'actor_query': actor_query,
        'action_filter': action_filter,
        'entity_type_filter': (
            get_entity_type_filter_value(entity_type_filter) if entity_type_filter else ''
        ),
        'result_filter': result_filter,
        'date_from': parsed_from.isoformat() if parsed_from else '',
        'date_to': parsed_to.isoformat() if parsed_to else '',
        'date_error': (
            'Invalid date format ignored; use YYYY-MM-DD.'
            if (date_from_raw and parsed_from is None) or (date_to_raw and parsed_to is None)
            else ''
        ),
    }
    return qs, filter_meta


def _get_action_filter_options(qs: QuerySet[AuditLog]) -> list[dict[str, str]]:
    """Return friendly action filter options while keeping raw identifiers as values."""
    raw_actions = qs.order_by('action').values_list('action', flat=True).distinct()
    return build_action_filter_options(raw_actions)


def _get_entity_type_filter_options(qs: QuerySet[AuditLog]) -> list[dict[str, str]]:
    """Return friendly entity filter options with opaque server-mapped values."""
    raw_types = qs.order_by('entity_type').values_list('entity_type', flat=True).distinct()
    return build_entity_type_filter_options(raw_types)


def get_admin_audit_logs_context(params) -> dict:
    """Build paginated, filtered platform-wide AuditLog explorer context for Admins."""
    base_qs = AuditLog.objects.select_related('actor').order_by('-timestamp', '-id')
    filtered_qs, filter_meta = _apply_common_audit_filters(base_qs, params)

    paginator = Paginator(filtered_qs, 25)
    page_obj = paginator.get_page(params.get('page'))
    entries = prepare_audit_entries_for_display(list(page_obj.object_list))

    return {
        'page_obj': page_obj,
        'audit_entries': entries,
        'total_count': paginator.count,
        'action_choices': _get_action_filter_options(base_qs),
        'entity_type_choices': _get_entity_type_filter_options(base_qs),
        'result_choices': AuditLog.Result.choices,
        **filter_meta,
    }


def _build_event_audit_scope_q(event: Event) -> Q:
    """Build a strict Q filter matching only AuditLog entities belonging to ``event``."""
    zone_ids = [str(pk) for pk in Zone.objects.filter(event=event).values_list('id', flat=True)]
    announcement_ids = [
        str(pk) for pk in Announcement.objects.filter(event=event).values_list('id', flat=True)
    ]
    shift_ids = [str(pk) for pk in Shift.objects.filter(event=event).values_list('id', flat=True)]
    signup_ids = [
        str(pk) for pk in Signup.objects.filter(shift__event=event).values_list('id', flat=True)
    ]
    attendance_ids = [
        str(pk)
        for pk in Attendance.objects.filter(signup__shift__event=event).values_list('id', flat=True)
    ]
    task_ids = [
        str(pk) for pk in ShiftTask.objects.filter(shift__event=event).values_list('id', flat=True)
    ]
    report_ids = [
        str(pk)
        for pk in ShiftCompletionReport.objects.filter(shift__event=event).values_list('id', flat=True)
    ]

    scope_q = Q(entity_type='Event', entity_id=str(event.id))
    for etype, ids in (
        ('Zone', zone_ids),
        ('Announcement', announcement_ids),
        ('Shift', shift_ids),
        ('Signup', signup_ids),
        ('Attendance', attendance_ids),
        ('ShiftTask', task_ids),
        ('ShiftCompletionReport', report_ids),
    ):
        if ids:
            scope_q |= Q(entity_type=etype, entity_id__in=ids)
    return scope_q


def _build_shift_audit_scope_q(shift: Shift) -> Q:
    """Build a strict Q filter matching only AuditLog entities belonging to ``shift``."""
    signup_ids = [str(pk) for pk in Signup.objects.filter(shift=shift).values_list('id', flat=True)]
    attendance_ids = [
        str(pk) for pk in Attendance.objects.filter(signup__shift=shift).values_list('id', flat=True)
    ]
    task_ids = [str(pk) for pk in ShiftTask.objects.filter(shift=shift).values_list('id', flat=True)]
    report_ids = [
        str(pk) for pk in ShiftCompletionReport.objects.filter(shift=shift).values_list('id', flat=True)
    ]

    scope_q = Q(entity_type='Shift', entity_id=str(shift.id))
    for etype, ids in (
        ('Signup', signup_ids),
        ('Attendance', attendance_ids),
        ('ShiftTask', task_ids),
        ('ShiftCompletionReport', report_ids),
    ):
        if ids:
            scope_q |= Q(entity_type=etype, entity_id__in=ids)
    return scope_q


def get_event_bounded_audit_entries(*, event: Event, limit: int = 12) -> list[AuditLog]:
    """Return bounded newest AuditLog entries scoped strictly to ``event``."""
    scope_q = _build_event_audit_scope_q(event)
    entries = list(
        AuditLog.objects.filter(scope_q)
        .select_related('actor')
        .order_by('-timestamp', '-id')[:limit]
    )
    return prepare_audit_entries_for_display(entries)


def get_shift_bounded_audit_entries(*, shift: Shift, limit: int = 15) -> list[AuditLog]:
    """Return bounded newest AuditLog entries scoped strictly to ``shift``."""
    scope_q = _build_shift_audit_scope_q(shift)
    entries = list(
        AuditLog.objects.filter(scope_q)
        .select_related('actor')
        .order_by('-timestamp', '-id')[:limit]
    )
    return prepare_audit_entries_for_display(entries)


def get_organizer_event_audit_logs_context(*, event: Event, params) -> dict:
    """Build paginated, filtered AuditLog explorer scoped strictly to one owned Event."""
    scope_q = _build_event_audit_scope_q(event)
    scoped_base = AuditLog.objects.filter(scope_q).select_related('actor').order_by('-timestamp', '-id')
    filtered_qs, filter_meta = _apply_common_audit_filters(scoped_base, params)

    paginator = Paginator(filtered_qs, 20)
    page_obj = paginator.get_page(params.get('page'))
    entries = prepare_audit_entries_for_display(list(page_obj.object_list))

    return {
        'event': event,
        'page_obj': page_obj,
        'audit_entries': entries,
        'total_count': paginator.count,
        'action_choices': _get_action_filter_options(scoped_base),
        'entity_type_choices': _get_entity_type_filter_options(scoped_base),
        'result_choices': AuditLog.Result.choices,
        **filter_meta,
    }
