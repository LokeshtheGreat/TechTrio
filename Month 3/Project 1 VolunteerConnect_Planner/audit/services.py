"""Transactional audit logging helpers for VolunteerConnect."""
import json
import re
from typing import Any

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import connections

from audit.models import AuditLog
from core.locks import maintenance_write_transaction

SYSTEM_RESET_ENTITY_TYPE = 'SystemReset'

OPERATIONAL_AUDIT_ENTITY_TYPES = (
    'Event',
    'EventRegistration',
    'Zone',
    'Announcement',
    'Shift',
    'Signup',
    'Attendance',
    'Notification',
    'ShiftTask',
    'ShiftTaskCollaborator',
    'TaskSubmission',
    'ShiftCompletionReport',
    'ShiftCompletionReportRevision',
    'ShiftCompletionReportReview',
)


def record_audit_log(
    *,
    actor,
    action: str,
    entity_type: str,
    entity_id,
    previous_state: dict | None = None,
    new_state: dict | None = None,
    reason: str = '',
    result: str = AuditLog.Result.SUCCESS,
    details: str = '',
) -> AuditLog:
    """Create an append-only AuditLog entry inside the caller's transaction."""
    actor_snapshot = (
        (getattr(actor, 'display_username', '') or 'Deleted User')
        if getattr(actor, 'is_deleted', False)
        else (getattr(actor, 'username', '') or '')
    )
    return AuditLog.objects.create(
        actor=actor if (actor and getattr(actor, 'is_authenticated', False)) else None,
        actor_username_snapshot=actor_snapshot,
        actor_role_snapshot=getattr(actor, 'role', '') or '',
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id),
        previous_state=previous_state,
        new_state=new_state,
        reason=reason,
        result=result,
        details=details,
    )


def record_failed_audit_log(
    *,
    actor,
    action: str,
    entity_type: str,
    entity_id,
    previous_state: dict | None = None,
    new_state: dict | None = None,
    reason: str = '',
    details: str = '',
) -> AuditLog:
    """Persist a FAILURE AuditLog entry in an independent transaction so it survives rollback."""
    with maintenance_write_transaction():
        return record_audit_log(
            actor=actor,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            previous_state=previous_state,
            new_state=new_state,
            reason=reason,
            result=AuditLog.Result.FAILURE,
            details=details,
        )


def purge_operational_audit_logs(*, using: str | None = None) -> int:
    """Narrowly scoped reset helper removing only operational AuditLog entries.

    Preserves ``AuditLog`` / ``AuditLogQuerySet`` append-only blocks for normal
    application code while deleting audit rows whose entity types correspond to
    deleted operational data.
    """
    conn = connections[using or 'default']
    if not conn.in_atomic_block:
        raise RuntimeError('Operational audit log purge must run inside an atomic transaction.')

    table = conn.ops.quote_name(AuditLog._meta.db_table)
    entity_col = conn.ops.quote_name('entity_type')
    placeholders = ', '.join(['%s'] * len(OPERATIONAL_AUDIT_ENTITY_TYPES))
    with conn.cursor() as cursor:
        cursor.execute(
            f'DELETE FROM {table} WHERE {entity_col} IN ({placeholders})',
            list(OPERATIONAL_AUDIT_ENTITY_TYPES),
        )
        return int(cursor.rowcount or 0)


def purge_non_reset_audit_logs_for_complete_reset(
    *,
    preserved_admin_id: int,
    using: str | None = None,
) -> int:
    """Narrowly scoped reset helper for Complete System Reset.

    Detaches ``actor_id`` on historical ``SystemReset`` logs belonging to any
    deleted Admin account (keeping ``actor_username_snapshot`` intact) and
    deletes all non-reset ``AuditLog`` entries before user deletion so Django's
    deletion collector never triggers ``AuditLogQuerySet.update()``.
    """
    conn = connections[using or 'default']
    if not conn.in_atomic_block:
        raise RuntimeError('Complete reset audit log purge must run inside an atomic transaction.')

    table = conn.ops.quote_name(AuditLog._meta.db_table)
    entity_col = conn.ops.quote_name('entity_type')
    actor_col = conn.ops.quote_name('actor_id')
    with conn.cursor() as cursor:
        cursor.execute(
            f'UPDATE {table} SET {actor_col} = NULL '
            f'WHERE {entity_col} = %s AND {actor_col} IS NOT NULL AND {actor_col} <> %s',
            [SYSTEM_RESET_ENTITY_TYPE, preserved_admin_id],
        )
        cursor.execute(
            f'DELETE FROM {table} WHERE {entity_col} <> %s',
            [SYSTEM_RESET_ENTITY_TYPE],
        )
        return int(cursor.rowcount or 0)


_USERNAME_KEY_TO_ID_KEYS: dict[str, tuple[str, ...]] = {
    'username': ('user_id', 'volunteer_id'),
    'organizer_username': ('organizer_id',),
    'zone_lead_username': ('zone_lead_id',),
    'actor_username': ('actor_id',),
    'primary_assignee': ('primary_assignee_id',),
    'verified_by': ('verified_by_id',),
}
_USERNAME_JSON_KEYS = frozenset(_USERNAME_KEY_TO_ID_KEYS.keys())
_EMAIL_JSON_KEYS = frozenset({'email'})
_PII_JSON_KEYS = frozenset({'first_name', 'last_name', 'phone', 'skills_bio'})
_USER_ID_JSON_KEYS = (
    'user_id',
    'organizer_id',
    'zone_lead_id',
    'volunteer_id',
    'reviewed_by_id',
    'cancelled_by_id',
    'recorded_by_id',
    'created_by_id',
    'primary_assignee_id',
)


def _escape_sql_like(value: str) -> str:
    return value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def redact_exact_user_text(
    text: str | None,
    *,
    original_username: str,
    original_email: str,
    replacement_label: str = 'Deleted User',
) -> str:
    """Replace exact boundary-delimited username/@username and email references in text."""
    value = text or ''
    if not value:
        return ''
    if original_email:
        email_pattern = re.compile(
            rf'(?<![\w.+-]){re.escape(original_email)}(?![\w.-])',
            re.IGNORECASE,
        )
        value = email_pattern.sub('[REDACTED]', value)
    if original_username:
        at_pattern = re.compile(rf'(?<![\w@])@{re.escape(original_username)}(?![\w.-])')
        value = at_pattern.sub(replacement_label, value)
        bare_pattern = re.compile(rf'(?<![\w@.-]){re.escape(original_username)}(?![\w@.-])')
        value = bare_pattern.sub(replacement_label, value)
    return value


def _redact_json_for_deleted_user(
    node: Any,
    *,
    user_id: int,
    original_username: str,
    original_email: str,
    original_phone: str = '',
    replacement_label: str = 'Deleted User',
    assume_owner: bool = False,
) -> Any:
    if isinstance(node, dict):
        sibling_matches_user = assume_owner or any(
            node.get(k) == user_id for k in _USER_ID_JSON_KEYS if k in node
        ) or (
            bool(original_username) and node.get('username') == original_username
        ) or (
            bool(original_email)
            and isinstance(node.get('email'), str)
            and node.get('email', '').strip().lower() == original_email
        )
        redacted: dict[str, Any] = {}
        for key, val in node.items():
            lower_key = str(key).lower()
            if lower_key in _USERNAME_JSON_KEYS and isinstance(val, str):
                matching_id_keys = _USERNAME_KEY_TO_ID_KEYS[lower_key]
                key_matches_id = any(node.get(k) == user_id for k in matching_id_keys if k in node)
                if (
                    (original_username and val == original_username)
                    or key_matches_id
                    or (lower_key == 'username' and assume_owner)
                ):
                    redacted[key] = replacement_label
                else:
                    redacted[key] = val
            elif lower_key in _EMAIL_JSON_KEYS and isinstance(val, str):
                if (original_email and val.strip().lower() == original_email) or sibling_matches_user:
                    redacted[key] = '[REDACTED]'
                else:
                    redacted[key] = val
            elif lower_key in _PII_JSON_KEYS and isinstance(val, str):
                if sibling_matches_user or (
                    lower_key == 'phone' and original_phone and val.strip() == original_phone
                ):
                    redacted[key] = '[REDACTED]'
                else:
                    redacted[key] = val
            elif lower_key == 'collaborators' and isinstance(val, list):
                redacted[key] = [
                    replacement_label
                    if isinstance(item, str) and original_username and item == original_username
                    else _redact_json_for_deleted_user(
                        item,
                        user_id=user_id,
                        original_username=original_username,
                        original_email=original_email,
                        original_phone=original_phone,
                        replacement_label=replacement_label,
                    )
                    for item in val
                ]
            else:
                redacted[key] = _redact_json_for_deleted_user(
                    val,
                    user_id=user_id,
                    original_username=original_username,
                    original_email=original_email,
                    original_phone=original_phone,
                    replacement_label=replacement_label,
                )
        return redacted
    if isinstance(node, list):
        return [
            _redact_json_for_deleted_user(
                item,
                user_id=user_id,
                original_username=original_username,
                original_email=original_email,
                original_phone=original_phone,
                replacement_label=replacement_label,
            )
            for item in node
        ]
    if isinstance(node, str):
        return redact_exact_user_text(
            node,
            original_username=original_username,
            original_email=original_email,
            replacement_label=replacement_label,
        )
    return node


def _decode_json_value(raw_val: Any) -> Any:
    if raw_val is None or isinstance(raw_val, (dict, list)):
        return raw_val
    if isinstance(raw_val, (str, bytes, bytearray)):
        return json.loads(raw_val)
    return raw_val


def redact_audit_logs_for_deleted_user(
    *,
    user_id: int,
    original_username: str,
    original_email: str,
    original_phone: str = '',
    replacement_label: str = 'Deleted User',
    using: str | None = None,
) -> int:
    """Narrowly scoped redactor scrubbing historical PII for an already-deleted User tombstone.

    Enforces three strict invariants so general code cannot abuse this helper:
      1. Must run inside an active atomic transaction.
      2. Target User must already have ``is_deleted=True`` in the database.
      3. Only rows matching the deleted user's identity/ID/exact token are touched,
         leaving ``AuditLogQuerySet.update()`` and ``delete()`` blocks intact.
    """
    conn = connections[using or 'default']
    if not conn.in_atomic_block:
        raise RuntimeError('Audit log redaction must run inside an atomic transaction.')

    UserModel = apps.get_model('accounts', 'User')
    if not isinstance(user_id, int) or user_id <= 0 or not UserModel.objects.filter(
        pk=user_id,
        is_deleted=True,
    ).exists():
        raise ValidationError('Audit redaction is restricted to deleted accounts.')

    clean_user = (original_username or '').strip()
    clean_email = (original_email or '').strip().lower()
    clean_phone = (original_phone or '').strip()

    table = conn.ops.quote_name(AuditLog._meta.db_table)
    where_clauses = [
        'actor_id = %s',
        "(entity_type = 'User' AND entity_id = %s)",
    ]
    params: list[Any] = [user_id, str(user_id)]

    if clean_user:
        user_like = f'%{_escape_sql_like(clean_user)}%'
        where_clauses.extend([
            'actor_username_snapshot = %s',
            'previous_state::text LIKE %s',
            'new_state::text LIKE %s',
            'reason LIKE %s',
            'details LIKE %s',
        ])
        params.extend([clean_user, user_like, user_like, user_like, user_like])

    if clean_email:
        email_like = f'%{_escape_sql_like(clean_email)}%'
        where_clauses.extend([
            'LOWER(COALESCE(previous_state::text, \'\')) LIKE %s',
            'LOWER(COALESCE(new_state::text, \'\')) LIKE %s',
            'LOWER(reason) LIKE %s',
            'LOWER(details) LIKE %s',
        ])
        params.extend([email_like, email_like, email_like, email_like])

    where_sql = ' OR '.join(where_clauses)
    updated_count = 0

    with conn.cursor() as cursor:
        cursor.execute(
            f'SELECT id, actor_id, actor_username_snapshot, entity_type, entity_id, '
            f'previous_state, new_state, reason, details '
            f'FROM {table} WHERE {where_sql} ORDER BY id FOR UPDATE',
            params,
        )
        rows = cursor.fetchall()
        for row_id, actor_id, actor_snap, entity_type, entity_id, raw_prev, raw_new, reason, details in rows:
            prev_obj = _decode_json_value(raw_prev)
            new_obj = _decode_json_value(raw_new)
            is_target_user_entity = entity_type == 'User' and str(entity_id) == str(user_id)

            new_snap = (
                replacement_label
                if (actor_id == user_id or (clean_user and actor_snap == clean_user))
                else actor_snap
            )
            redacted_prev = _redact_json_for_deleted_user(
                prev_obj,
                user_id=user_id,
                original_username=clean_user,
                original_email=clean_email,
                original_phone=clean_phone,
                replacement_label=replacement_label,
                assume_owner=is_target_user_entity,
            )
            redacted_new = _redact_json_for_deleted_user(
                new_obj,
                user_id=user_id,
                original_username=clean_user,
                original_email=clean_email,
                original_phone=clean_phone,
                replacement_label=replacement_label,
                assume_owner=is_target_user_entity,
            )
            redacted_reason = redact_exact_user_text(
                reason,
                original_username=clean_user,
                original_email=clean_email,
                replacement_label=replacement_label,
            )
            redacted_details = redact_exact_user_text(
                details,
                original_username=clean_user,
                original_email=clean_email,
                replacement_label=replacement_label,
            )

            if (
                new_snap == actor_snap
                and redacted_prev == prev_obj
                and redacted_new == new_obj
                and redacted_reason == (reason or '')
                and redacted_details == (details or '')
            ):
                continue

            cursor.execute(
                f'UPDATE {table} SET actor_username_snapshot = %s, '
                f'previous_state = %s, new_state = %s, reason = %s, details = %s '
                f'WHERE id = %s',
                [
                    new_snap,
                    json.dumps(redacted_prev, ensure_ascii=False) if redacted_prev is not None else None,
                    json.dumps(redacted_new, ensure_ascii=False) if redacted_new is not None else None,
                    redacted_reason,
                    redacted_details,
                    row_id,
                ],
            )
            updated_count += int(cursor.rowcount or 0)

    return updated_count
