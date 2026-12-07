"""Centralized, privacy-safe presentation layer for AuditLog records.

This module is the single source of truth for how audit records are shown to
humans. Stored action identifiers, entity types, and audit rows are never
altered here: only their display labels, safe entity descriptions, actor
descriptions, and result badges are derived for rendering.

Rules enforced here:
  * Raw internal action codes never reach a template (unknown -> "Other Activity").
  * Raw entity-type codes never reach a template (unknown -> "Related Activity").
  * Entity references are resolved only for an explicit allowlist of types and
    only through explicit user-facing fields (titles, names, safe usernames).
  * Primary keys, UUIDs, session identifiers, tokens, emails, and model/table
    names are never rendered.
  * Resolution runs in bounded batch queries over the already-authorized entry
    list, so this layer cannot widen access or introduce N+1 queries.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections import defaultdict
from typing import Any, Iterable

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ObjectDoesNotExist

from audit.models import AuditLog

# ---------------------------------------------------------------------------
# Action presentation
# ---------------------------------------------------------------------------

ACTION_FALLBACK_LABEL = 'Other Activity'

# Verified against the action identifiers emitted by application services.
# Stored identifiers stay unchanged; only these display labels are applied.
ACTION_LABELS: dict[str, str] = {
    # Event and zone management
    'EVENT_CREATED': 'Event Created',
    'EVENT_UPDATED': 'Event Updated',
    'EVENT_STATUS_CHANGED': 'Event Status Changed',
    'EVENT_ORGANIZER_REASSIGNED': 'Event Organizer Reassigned',
    'ZONE_CREATED': 'Zone Created',
    'ZONE_UPDATED': 'Zone Updated',
    'ZONE_LEAD_ASSIGNED': 'Zone Lead Assigned',
    'ZONE_LEAD_CHANGED': 'Zone Lead Changed',
    'ZONE_LEAD_REMOVED': 'Zone Lead Removed',
    # Shift and volunteer signup management
    'SHIFT_CREATED': 'Shift Created',
    'SHIFT_UPDATED': 'Shift Updated',
    'SHIFT_PUBLISHED': 'Shift Published',
    'SHIFT_CANCELLED': 'Shift Cancelled',
    'SIGNUP_CREATED': 'Volunteer Applied',
    'SIGNUP_APPROVED': 'Volunteer Application Approved',
    'SIGNUP_REJECTED': 'Volunteer Application Rejected',
    'SIGNUP_WITHDRAWN': 'Volunteer Withdrew Application',
    'SIGNUP_CANCELLED_BY_VOLUNTEER': 'Volunteer Cancelled Signup',
    'SIGNUP_CANCELLED_BY_ZONE_LEAD': 'Zone Lead Cancelled Signup',
    'SIGNUP_CANCELLED_BY_SHIFT': 'Signup Cancelled Due to Shift Cancellation',
    'ADMIN_OVERRIDE_SIGNUP_APPROVED': 'Admin Approved Signup',
    'ADMIN_OVERRIDE_SIGNUP_REJECTED': 'Admin Rejected Signup',
    'ADMIN_OVERRIDE_SIGNUP_CANCELLED': 'Admin Cancelled Signup',
    'ATTENDANCE_RECORDED': 'Attendance Recorded',
    'ADMIN_OVERRIDE_ATTENDANCE_RECORDED': 'Admin Updated Attendance',
    # Task management and completion
    'TASK_CREATED': 'Task Created',
    'TASK_UPDATED': 'Task Updated',
    'TASK_ASSIGNEES_CHANGED': 'Task Assignments Updated',
    'TASK_PROGRESS_UPDATED': 'Task Progress Updated',
    'TASK_COMPLETION_SUBMITTED': 'Task Completion Submitted',
    'TASK_COMPLETION_RESUBMITTED': 'Task Completion Resubmitted',
    'TASK_VERIFIED_SUBMISSION': 'Task Completion Verified',
    'TASK_VERIFIED_DIRECT': 'Task Marked as Completed',
    'TASK_REJECTED': 'Task Completion Rejected',
    'TASK_COLLABORATOR_REMOVED_BY_SIGNUP_CANCEL': (
        'Collaborator Removed Following Signup Cancellation'
    ),
    'TASK_PRIMARY_UNASSIGNED_BY_SIGNUP_CANCEL': (
        'Task Assignment Removed Following Signup Cancellation'
    ),
    # Shift reports and application restrictions
    'SHIFT_REPORT_SUBMITTED': 'Shift Report Submitted',
    'SHIFT_REPORT_REVISED': 'Shift Report Revised',
    'SHIFT_REPORT_REVIEWED': 'Shift Report Reviewed',
    'SHIFT_APPLICATION_RESTRICTION_CREATED': 'Volunteer Application Restriction Added',
    'SHIFT_APPLICATION_RESTRICTION_REMOVED': 'Volunteer Application Restriction Removed',
    'SHIFT_RESTRICTION_ACKNOWLEDGEMENT_RECORDED': 'Restriction Acknowledgement Recorded',
    # Announcements
    'ANNOUNCEMENT_CREATED': 'Announcement Created',
    'ANNOUNCEMENT_UPDATED': 'Announcement Updated',
    'ANNOUNCEMENT_DEACTIVATED': 'Announcement Deactivated',
    # Account management and security
    'USER_REGISTERED': 'Account Registered',
    'USER_REGISTERED_GOOGLE': 'Account Registered with Google',
    'USER_ROLE_CHANGED': 'User Role Changed',
    'USER_EMAIL_VERIFICATION_SENT': 'Verification Email Sent',
    'USER_EMAIL_VERIFIED': 'Email Address Verified',
    'USER_PASSWORD_SET': 'Password Created',
    'USER_PASSWORD_RESET': 'Password Reset',
    'USER_GOOGLE_LINKED': 'Google Account Linked',
    'USER_GOOGLE_UNLINKED': 'Google Account Unlinked',
    'USER_ACCOUNT_DELETION_REQUESTED': 'Account Deletion Requested',
    'USER_ACCOUNT_DELETION_APPROVED': 'Account Deletion Approved',
    'USER_ACCOUNT_DELETION_REJECTED': 'Account Deletion Request Rejected',
    'USER_ACCOUNT_DELETED': 'Account Deleted',
    'USER_ACCOUNT_DELETE_BLOCKED': 'Account Deletion Blocked',
    'USER_ACCOUNT_DELETE_REAUTH_FAILED': 'Account Deletion Verification Failed',
    'USER_ACCOUNT_DELETE_RATE_LIMITED': 'Account Deletion Rate Limit Triggered',
    'USER_SESSION_CREATED': 'User Session Created',
    'USER_SESSION_KEY_ROTATED': 'Session Security Key Renewed',
    'USER_SESSION_REVOKED': 'User Session Revoked',
    'USER_SESSIONS_BULK_REVOKED': 'All User Sessions Revoked',
    # Two-factor security events (verified emitted services actions)
    'TWO_FACTOR_OTP_SENT': 'Security Code Sent',
    'TWO_FACTOR_OTP_VERIFIED': 'Security Code Verified',
    'TWO_FACTOR_OTP_FAILED': 'Security Code Verification Failed',
    'TWO_FACTOR_OTP_LOCKED': 'Security Code Verification Locked',
    'TWO_FACTOR_OTP_DELIVERY_FAILED': 'Security Code Delivery Failed',
    'TWO_FACTOR_ENABLED': 'Two-Factor Authentication Enabled',
    'TWO_FACTOR_DISABLED': 'Two-Factor Authentication Disabled',
    'TWO_FACTOR_RECOVERY_CODES_GENERATED': 'Recovery Codes Generated',
    'TWO_FACTOR_RECOVERY_CODE_USED': 'Recovery Code Used',
    'TWO_FACTOR_RECOVERY_CODE_FAILED': 'Recovery Code Verification Failed',
    'TWO_FACTOR_RECOVERY_CODE_RATE_LIMITED': 'Recovery Code Rate Limit Triggered',
    # System governance
    'SYSTEM_OPERATIONAL_RESET': 'Operational Data Reset',
    'SYSTEM_COMPLETE_RESET': 'Complete System Reset',
}


def get_action_label(action: str | None) -> str:
    """Return the approved human label for a stored action identifier.

    Unknown or future identifiers never leak their raw code; they collapse to
    the neutral ``Other Activity`` label.
    """
    return ACTION_LABELS.get((action or '').strip(), ACTION_FALLBACK_LABEL)


# ---------------------------------------------------------------------------
# Entity presentation
# ---------------------------------------------------------------------------

ENTITY_FALLBACK_LABEL = 'Related Activity'
RESOLVED_ENTITY_FALLBACK_LABEL = 'Former Resource'

# Friendly captions for the entity column.
ENTITY_TYPE_LABELS: dict[str, str] = {
    'Event': 'Event',
    'Shift': 'Shift',
    'Zone': 'Zone',
    'Announcement': 'Announcement',
    'User': 'Account',
    'Signup': 'Volunteer Application',
    'Attendance': 'Attendance',
    'ShiftTask': 'Task',
    'ShiftCompletionReport': 'Shift Report',
    'ShiftApplicationRestriction': 'Application Restriction',
    'ShiftRestrictionAcknowledgement': 'Restriction Acknowledgement',
    'AccountDeletionRequest': 'Account Deletion Request',
    'UserSession': 'Session',
    'TwoFactorChallenge': 'Security Verification',
    'TwoFactorRecoveryCode': 'Recovery Code',
    'SystemReset': 'System',
    'EventRegistration': 'Event Registration',
    'Notification': 'Notification',
    'ShiftTaskCollaborator': 'Task Assignment',
    'TaskSubmission': 'Task Submission',
    'ShiftCompletionReportRevision': 'Shift Report Revision',
    'ShiftCompletionReportReview': 'Shift Report Review',
}

# Entity types that carry no viewer-facing identifier worth resolving, or whose
# identifiers are sensitive (session UUIDs, challenge UUIDs). They always render
# as a fixed, neutral description.
STATIC_ENTITY_LABELS: dict[str, str] = {
    'Attendance': 'Attendance Record',
    'ShiftApplicationRestriction': 'Application Restriction',
    'ShiftRestrictionAcknowledgement': 'Restriction Acknowledgement',
    'AccountDeletionRequest': 'Account Deletion Request',
    'UserSession': 'Session Security Activity',
    'TwoFactorChallenge': 'Security Verification',
    'TwoFactorRecoveryCode': 'Recovery Code Activity',
    'SystemReset': 'System Reset',
    'EventRegistration': 'Event Registration',
    'Notification': 'Notification',
    'ShiftTaskCollaborator': 'Task Assignment',
    'TaskSubmission': 'Task Completion Submission',
    'ShiftCompletionReportRevision': 'Shift Report Revision',
    'ShiftCompletionReportReview': 'Shift Report Review',
}


def get_entity_type_label(entity_type: str | None) -> str:
    """Return a friendly caption for a stored entity-type code."""
    return ENTITY_TYPE_LABELS.get((entity_type or '').strip(), ENTITY_FALLBACK_LABEL)


# ---------------------------------------------------------------------------
# Entity filter values (opaque, server-side mapped)
# ---------------------------------------------------------------------------

ENTITY_FILTER_VALUE_PREFIX = 'ec_'


def _entity_filter_key() -> bytes:
    """Return the server-only key used to derive opaque entity filter values.

    A predictable fallback would make every deployment's filter values identical
    and guessable, so a missing secret is a hard configuration error rather than
    a silently weaker default.

    Raises:
        ImproperlyConfigured: If Django's ``SECRET_KEY`` is absent or blank.
    """
    secret = getattr(settings, 'SECRET_KEY', '') or ''
    if not secret.strip():
        raise ImproperlyConfigured(
            'SECRET_KEY must be configured to derive opaque audit entity filter values.'
        )
    return f'{secret}:audit-entity-filter'.encode('utf-8')


def _entity_type_slugs() -> dict[str, str]:
    """Map every known stored entity-type code to a stable, opaque filter value.

    The value is a truncated keyed digest, so the stored code is not recoverable
    from the rendered HTML, filter links, or browser history. The map is derived
    (never persisted) and computed per call so settings overrides are respected.
    """
    return {
        entity_type: ENTITY_FILTER_VALUE_PREFIX
        + hmac.new(
            _entity_filter_key(),
            f'entity-type:{entity_type}'.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()[:16]
        for entity_type in ENTITY_TYPE_LABELS
    }


def get_entity_type_filter_value(entity_type: str | None) -> str:
    """Return the opaque filter value for a stored entity-type code ('' if unknown)."""
    return _entity_type_slugs().get((entity_type or '').strip(), '')


def resolve_entity_type_filter_value(raw_value: str | None) -> str:
    """Resolve an ``entity_type`` query value back to the stored entity-type code.

    Accepts the opaque filter value produced by :func:`get_entity_type_filter_value`
    and, for compatibility with previously issued links/tests, a raw stored code
    that the presentation layer already knows. Anything else resolves to ``''`` so
    an unvalidated value is never echoed back into the page or used in a query.
    """
    value = (raw_value or '').strip()
    if not value:
        return ''
    if value in ENTITY_TYPE_LABELS:
        return value
    for entity_type, slug in _entity_type_slugs().items():
        if hmac.compare_digest(slug, value):
            return entity_type
    return ''


def _parse_int_id(raw_id: str | None) -> int | None:
    if not raw_id:
        return None
    text = str(raw_id).strip()
    return int(text) if text.isdigit() else None


def _resolve_batch_names(entries: Iterable[AuditLog]) -> dict[tuple[str, str], str]:
    """Resolve safe display names for referenced entities in bounded batches.

    Only explicitly allowlisted entity types are queried, and only through the
    minimal safe fields listed below. Entities that no longer exist (or cannot
    be read) are simply absent from the result, which callers render as a
    neutral fallback.

    Authorization boundary: ``entries`` must already be scoped by the calling
    selector (admin platform scope, owned-event scope, or shift/task/signup
    scope). This function only ever fetches names for primary keys already
    present in that list, so it cannot widen what the viewer may see, and it
    never accepts viewer-supplied identifiers.
    """
    from events.models import Announcement, Event, Zone
    from shifts.models import Shift, ShiftCompletionReport, ShiftTask, Signup
    from accounts.models import User

    ids_by_type: dict[str, set[int]] = defaultdict(set)
    for entry in entries:
        pk = _parse_int_id(entry.entity_id)
        if pk is not None and entry.entity_type in {
            'Event',
            'Shift',
            'Zone',
            'Announcement',
            'User',
            'Signup',
            'ShiftTask',
            'ShiftCompletionReport',
        }:
            ids_by_type[entry.entity_type].add(pk)

    resolved: dict[tuple[str, str], str] = {}

    if ids_by_type['Event']:
        for obj in Event.objects.filter(pk__in=ids_by_type['Event']).only('id', 'title'):
            resolved[('Event', str(obj.pk))] = obj.title

    if ids_by_type['Shift']:
        for obj in Shift.objects.filter(pk__in=ids_by_type['Shift']).only('id', 'title'):
            resolved[('Shift', str(obj.pk))] = obj.title

    if ids_by_type['Zone']:
        # Zone names are not unique across events, so keep the owning event title as
        # the disambiguating context (both parts are user-facing fields, and the
        # composed description is sanitized again by ``_entity_description``).
        for obj in Zone.objects.select_related('event').filter(
            pk__in=ids_by_type['Zone']
        ).only('id', 'name', 'event__title'):
            resolved[('Zone', str(obj.pk))] = (
                f'{obj.name} ({obj.event.title})' if obj.event_id else obj.name
            )

    if ids_by_type['Announcement']:
        for obj in Announcement.objects.filter(pk__in=ids_by_type['Announcement']).only(
            'id', 'title'
        ):
            resolved[('Announcement', str(obj.pk))] = obj.title

    if ids_by_type['User']:
        for obj in User.objects.filter(pk__in=ids_by_type['User']).only(
            'id', 'username', 'is_deleted'
        ):
            resolved[('User', str(obj.pk))] = obj.display_username

    if ids_by_type['ShiftTask']:
        for obj in ShiftTask.objects.filter(pk__in=ids_by_type['ShiftTask']).only(
            'id', 'title'
        ):
            resolved[('ShiftTask', str(obj.pk))] = obj.title

    if ids_by_type['Signup']:
        for obj in Signup.objects.filter(pk__in=ids_by_type['Signup']).select_related(
            'shift'
        ).only('id', 'shift__title'):
            shift_title = obj.shift.title if obj.shift_id else ''
            resolved[('Signup', str(obj.pk))] = (
                f'Volunteer Application — {shift_title}'
                if shift_title
                else 'Volunteer Application'
            )

    if ids_by_type['ShiftCompletionReport']:
        for obj in ShiftCompletionReport.objects.filter(
            pk__in=ids_by_type['ShiftCompletionReport']
        ).select_related('shift').only('id', 'shift__title'):
            shift_title = obj.shift.title if obj.shift_id else ''
            resolved[('ShiftCompletionReport', str(obj.pk))] = (
                f'Shift Report — {shift_title}' if shift_title else 'Shift Report'
            )

    return resolved


def _entity_description(entry: AuditLog, resolved: dict[tuple[str, str], str]) -> str:
    """Return a safe, human description of the entry's referenced entity."""
    entity_type = (entry.entity_type or '').strip()
    static_label = STATIC_ENTITY_LABELS.get(entity_type)
    if static_label:
        return static_label
    name = resolved.get((entity_type, str(entry.entity_id)))
    if name:
        # Entity names are user-controlled free text (event/shift/task titles, zone
        # names, announcement titles, display names). Route every resolved name
        # through the shared sanitizer so emails, credentialed URLs, inline
        # secrets, and tokens cannot leak through the entity column. Stored rows
        # are never modified; only the rendered description is masked.
        safe_name = sanitize_audit_text(str(name)).strip()
        if safe_name:
            return safe_name
    if entity_type in ENTITY_TYPE_LABELS:
        # Known resource category whose record is gone or unreadable.
        return RESOLVED_ENTITY_FALLBACK_LABEL
    return ENTITY_FALLBACK_LABEL


# ---------------------------------------------------------------------------
# Actor and result presentation
# ---------------------------------------------------------------------------

ACTOR_FALLBACK_LABEL = 'System'
DELETED_ACTOR_LABEL = 'Deleted User'

ROLE_LABELS: dict[str, str] = {
    'ADMIN': 'Admin',
    'ORGANIZER': 'Organizer',
    'ZONE_LEAD': 'Zone Lead',
    'VOLUNTEER': 'Volunteer',
}

RESULT_PRESENTATION: dict[str, tuple[str, str]] = {
    AuditLog.Result.SUCCESS: ('Success', 'badge-published'),
    AuditLog.Result.FAILURE: ('Failed', 'badge-rejected'),
}


# ---------------------------------------------------------------------------
# Sensitive-data sanitizers (applied to free text and JSON snapshots)
# ---------------------------------------------------------------------------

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
    # Never re-mask an already-redacted marker: without this lookahead a value such as
    # ``database_url=[REDACTED_URL]`` is re-masked to ``[REDACTED]]``.
    r'(\s*[:=]\s*)(?!\[REDACTED)([^\s,;\]\}"\']+)'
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


# ---------------------------------------------------------------------------
# Entry preparation (single entry point used by every audit interface)
# ---------------------------------------------------------------------------


def prepare_audit_entries_for_display(entries: Iterable[AuditLog]) -> list[AuditLog]:
    """Attach safe, presentation-only attributes to audit entries.

    Every audit-rendering interface (Admin Audit Explorer, Organizer Event Audit
    History, Shift/Task/Request history cards, Admin dashboard feed, and System
    Reset history) must go through this function so labels, entity resolution,
    actor descriptions, and result badges stay consistent.
    """
    entries = list(entries)
    resolved_names = _resolve_batch_names(entries)

    for entry in entries:
        # ``actor`` is nullable (on_delete=SET_NULL). A dangling actor reference must
        # degrade to the stored snapshot instead of raising during rendering.
        actor = None
        if entry.actor_id:
            try:
                actor = entry.actor
            except ObjectDoesNotExist:
                actor = None
        if getattr(actor, 'is_deleted', False):
            display_actor = DELETED_ACTOR_LABEL
        else:
            snapshot = (entry.actor_username_snapshot or '').strip()
            display_actor = sanitize_audit_text(snapshot) if snapshot else ACTOR_FALLBACK_LABEL
        entry.display_actor = display_actor

        role_label = ROLE_LABELS.get((entry.actor_role_snapshot or '').strip().upper(), '—')
        entry.display_role = role_label

        entry.display_reason = sanitize_audit_text(entry.reason)
        entry.display_details = sanitize_audit_text(entry.details)
        entry.formatted_previous_state = format_audit_state_json(entry.previous_state)
        entry.formatted_new_state = format_audit_state_json(entry.new_state)

        entry.display_action = get_action_label(entry.action)
        entry.display_entity = _entity_description(entry, resolved_names)
        entry.display_entity_type = get_entity_type_label(entry.entity_type)

        result_label, result_badge_class = RESULT_PRESENTATION.get(
            entry.result, (None, 'badge-draft')
        )
        entry.display_result = result_label
        entry.result_badge_class = result_badge_class

    return entries


# ---------------------------------------------------------------------------
# Filter option presentation
# ---------------------------------------------------------------------------


def build_action_filter_options(values: Iterable[str]) -> list[dict[str, str]]:
    """Build ``value``/``label`` filter options, keeping raw identifiers as values."""
    seen: set[str] = set()
    options: list[dict[str, str]] = []
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        options.append({'value': value, 'label': get_action_label(value)})
    return sorted(options, key=lambda option: (option['label'].lower(), option['value']))


def build_entity_type_filter_options(values: Iterable[str]) -> list[dict[str, str]]:
    """Build entity filter options with opaque values and friendly labels.

    Only entity types with an approved label are offered, so the raw stored code
    never appears as an option value or as visible text. Unlabelled (legacy or
    future) entity types still render in the table as ``Related Activity``; they
    are simply not filterable until a label is approved.
    """
    seen: set[str] = set()
    options: list[dict[str, str]] = []
    for value in values:
        entity_type = (value or '').strip()
        if not entity_type or entity_type in seen or entity_type not in ENTITY_TYPE_LABELS:
            continue
        seen.add(entity_type)
        options.append(
            {
                'value': get_entity_type_filter_value(entity_type),
                'label': get_entity_type_label(entity_type),
            }
        )
    return sorted(options, key=lambda option: (option['label'].lower(), option['value']))
