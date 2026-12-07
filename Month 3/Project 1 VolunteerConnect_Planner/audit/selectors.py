"""Read-only, role-scoped selectors and sensitive-data display sanitizers for AuditLog."""
import json
import re
from typing import Any

from django.core.paginator import Paginator
from django.db.models import Q, QuerySet
from django.utils.dateparse import parse_date

from audit.models import AuditLog
from events.models import Announcement, Event, Zone
from shifts.models import (
    Attendance,
    Shift,
    ShiftCompletionReport,
    ShiftTask,
    Signup,
)

SENSITIVE_KEY_TOKENS = (
    'password',
    'secret',
    'token',
    'otp',
    'recovery_code',
    'pepper',
    'api_key',
    'apikey',
    'session',
    'cookie',
    'database_url',
    'private_key',
    'credential',
    'phone',
    'csrf',
    'dsn',
)

_DB_URL_RE = re.compile(
    r'(?i)\b(?:postgres(?:ql)?|mysql|redis|amqps?|mongodb(?:\+srv)?)://[^\s"\'<>]+'
)
_AUTH_URL_RE = re.compile(r'(?i)\bhttps?://[^\s"\'<>:]+:[^\s"\'<>@]+@[^\s"\'<>]+')
_PASSWORD_HASH_RE = re.compile(
    r'\b(?:pbkdf2_sha256|pbkdf2_sha1|argon2|bcrypt_sha256|scrypt)\$[^\s"\'<>]+'
)
_BEARER_TOKEN_RE = re.compile(r'(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9\-._~+/]+=*')
_KV_SECRET_RE = re.compile(
    r'(?i)\b(password|passwd|pwd|secret|token|otp|recovery[_-]?code|pepper|api[_-]?key|session[_-]?(?:id|key)|'
    r'csrftoken|csrf[_-]?token|database[_-]?url|private[_-]?key|credential)\b'
    r'(\s*[:=]\s*)([^\s,;\]\}"\']+)'
)
_TOMBSTONE_USER_RE = re.compile(r'\bdeleted_user_\d+\b')
_TOMBSTONE_EMAIL_RE = re.compile(r'(?i)\bdeleted\+\d+@anonymized\.invalid\b')
_EMAIL_RE = re.compile(r'\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b')


def _mask_email(value: str) -> str:
    raw = (value or '').strip()
    if '@' not in raw:
        return '[REDACTED]'
    local, domain = raw.split('@', 1)
    prefix = local[:1] if local else ''
    return f'{prefix}***@{domain}'


def sanitize_audit_text(value: str | None) -> str:
    """Mask URLs with credentials, password hashes, tokens, inline secrets, and emails in text."""
    text = value or ''
    if not text:
        return ''
    text = _DB_URL_RE.sub('[REDACTED_URL]', text)
    text = _AUTH_URL_RE.sub('[REDACTED_URL]', text)
    text = _PASSWORD_HASH_RE.sub('[REDACTED_HASH]', text)
    text = _BEARER_TOKEN_RE.sub('[REDACTED_TOKEN]', text)
    text = _KV_SECRET_RE.sub(r'\1\2[REDACTED]', text)
    text = _TOMBSTONE_EMAIL_RE.sub('[REDACTED]', text)
    text = _TOMBSTONE_USER_RE.sub('Deleted User', text)
    text = _EMAIL_RE.sub(r'\1***@\2', text)
    return text


def sanitize_audit_payload(payload: Any) -> Any:
    """Recursively mask sensitive keys/PII/free-text secrets without mutating DB state."""
    if isinstance(payload, dict):
        cleaned: dict[str, Any] = {}
        for key, val in payload.items():
            lower_key = str(key).lower()
            if lower_key == 'email' and isinstance(val, str):
                cleaned[key] = _mask_email(val)
            elif any(tok in lower_key for tok in SENSITIVE_KEY_TOKENS):
                cleaned[key] = '[REDACTED]'
            else:
                cleaned[key] = sanitize_audit_payload(val)
        return cleaned
    if isinstance(payload, list):
        return [sanitize_audit_payload(item) for item in payload]
    if isinstance(payload, str):
        return sanitize_audit_text(payload)
    return payload


def format_audit_state_json(payload: Any) -> str:
    """Serialize a sanitized audit JSON state dict/list into readable indented text."""
    if payload is None:
        return ''
    sanitized = sanitize_audit_payload(payload)
    return json.dumps(sanitized, indent=2, sort_keys=True, ensure_ascii=False)


def prepare_audit_entries_for_display(entries: list[AuditLog]) -> list[AuditLog]:
    """Attach read-only display attributes (sanitized snapshots, free text, and JSON strings)."""
    for entry in entries:
        if entry.actor_id and getattr(entry.actor, 'is_deleted', False):
            entry.display_actor = 'Deleted User'
        else:
            entry.display_actor = sanitize_audit_text(entry.actor_username_snapshot or 'system')
        entry.display_role = sanitize_audit_text(entry.actor_role_snapshot or '—')
        entry.display_reason = sanitize_audit_text(entry.reason)
        entry.display_details = sanitize_audit_text(entry.details)
        entry.formatted_previous_state = format_audit_state_json(entry.previous_state)
        entry.formatted_new_state = format_audit_state_json(entry.new_state)
    return entries


def _apply_common_audit_filters(qs: QuerySet[AuditLog], params) -> tuple[QuerySet[AuditLog], dict]:
    actor_query = (params.get('actor') or '').strip()
    action_filter = (params.get('action') or '').strip()
    entity_type_filter = (params.get('entity_type') or '').strip()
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
        'entity_type_filter': entity_type_filter,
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


def get_admin_audit_logs_context(params) -> dict:
    """Build paginated, filtered platform-wide AuditLog explorer context for Admins."""
    base_qs = AuditLog.objects.select_related('actor').order_by('-timestamp', '-id')
    filtered_qs, filter_meta = _apply_common_audit_filters(base_qs, params)

    paginator = Paginator(filtered_qs, 25)
    page_obj = paginator.get_page(params.get('page'))
    entries = prepare_audit_entries_for_display(list(page_obj.object_list))

    action_choices = list(
        AuditLog.objects.order_by('action').values_list('action', flat=True).distinct()
    )
    entity_type_choices = list(
        AuditLog.objects.order_by('entity_type').values_list('entity_type', flat=True).distinct()
    )

    return {
        'page_obj': page_obj,
        'audit_entries': entries,
        'total_count': paginator.count,
        'action_choices': action_choices,
        'entity_type_choices': entity_type_choices,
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

    action_choices = list(
        AuditLog.objects.filter(scope_q).order_by('action').values_list('action', flat=True).distinct()
    )
    entity_type_choices = list(
        AuditLog.objects.filter(scope_q)
        .order_by('entity_type')
        .values_list('entity_type', flat=True)
        .distinct()
    )

    return {
        'event': event,
        'page_obj': page_obj,
        'audit_entries': entries,
        'total_count': paginator.count,
        'action_choices': action_choices,
        'entity_type_choices': entity_type_choices,
        'result_choices': AuditLog.Result.choices,
        **filter_meta,
    }
