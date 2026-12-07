"""Isolated QA-only fixture baseline verification and cleanup for Stage A1 E2E tests.

Strictly operates under ``config.settings_qa`` and ``assert_qa_database_safe()``.
Never modifies or deletes any existing QA seed data (``QA-*`` / ``qa_*``).
"""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import uuid

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connections  # noqa: E402
from django.db.models import Max, Q  # noqa: E402
from django.utils import timezone  # noqa: E402

from accounts.models import (  # noqa: E402
    EmailVerificationToken,
    TwoFactorChallenge,
    TwoFactorRecoveryCode,
    User,
    UserSession,
)
from audit.models import AuditLog  # noqa: E402
from core.locks import maintenance_write_transaction  # noqa: E402
from core.qa_catalog import QA_ACCOUNTS  # noqa: E402
from core.qa_safety import assert_qa_database_safe  # noqa: E402
from events.models import Announcement, Event, Zone  # noqa: E402
from shifts.models import (  # noqa: E402
    Attendance,
    Notification,
    Shift,
    ShiftCompletionReport,
    Signup,
)


def _require_safe_qa_db() -> dict[str, str]:
    if getattr(settings, 'SETTINGS_MODULE', '') != 'config.settings_qa':
        raise RuntimeError(
            f'Refusing to execute Stage A1 QA guard under {settings.SETTINGS_MODULE!r}.'
        )
    return assert_qa_database_safe()


SYNTHETIC_USER_PREFIXES = ('e2e_a1_', 'e2e_a4_')
PROTECTED_QA_USERNAMES = frozenset(acc.username for acc in QA_ACCOUNTS)
QA_SESSION_WATERMARK_AUDIT_ACTIONS = (
    'USER_SESSION_CREATED',
    'USER_SESSION_REVOKED',
)


def capture_qa_session_watermark() -> dict[str, object]:
    """Capture pre-run QA session and AuditLog watermarks without touching DB rows."""
    _require_safe_qa_db()
    max_audit_id = AuditLog.objects.aggregate(max_id=Max('id'))['max_id'] or 0
    existing_qa_session_ids = [
        str(sid)
        for sid in UserSession.objects.filter(
            user__username__in=PROTECTED_QA_USERNAMES
        ).values_list('id', flat=True)
    ]
    return {
        'max_audit_id': int(max_audit_id),
        'captured_at': timezone.now().isoformat(),
        'existing_qa_session_ids': existing_qa_session_ids,
    }


def snapshot_counts() -> dict[str, int]:
    return {
        'users': User.objects.count(),
        'email_verification_tokens': EmailVerificationToken.objects.count(),
        'two_factor_challenges': TwoFactorChallenge.objects.count(),
        'two_factor_recovery_codes': TwoFactorRecoveryCode.objects.count(),
        'user_sessions': UserSession.objects.count(),
        'events': Event.objects.count(),
        'zones': Zone.objects.count(),
        'shifts': Shift.objects.count(),
        'signups': Signup.objects.count(),
        'attendances': Attendance.objects.count(),
        'notifications': Notification.objects.count(),
        'announcements': Announcement.objects.count(),
        'audit_logs': AuditLog.objects.count(),
        'completion_reports': ShiftCompletionReport.objects.count(),
    }


def verify_qa_user_state(username: str) -> dict[str, object]:
    """Read-only verification of newly registered E2E test user fields."""
    _require_safe_qa_db()
    user = User.objects.get(username=username)
    return {
        'id': user.id,
        'username': user.username,
        'email': user.email,
        'role': user.role,
        'is_email_verified': user.is_email_verified,
        'is_two_factor_enabled': user.is_two_factor_enabled,
        'two_factor_method': user.two_factor_method,
        'is_staff': user.is_staff,
        'is_superuser': user.is_superuser,
        'token_count': EmailVerificationToken.objects.filter(user=user).count(),
        'active_session_count': UserSession.objects.filter(
            user=user, revoked_at__isnull=True
        ).count(),
        'recovery_code_count': TwoFactorRecoveryCode.objects.filter(
            user=user, used_at__isnull=True
        ).count(),
    }


def _delete_synthetic_users(
    *,
    user_filter: Q | None,
) -> dict[str, int]:
    """Delete synthetic E2E users, their child auth/session objects, and scoped AuditLogs."""
    if user_filter is None:
        return {'users': 0, 'sessions': 0, 'challenges': 0, 'recovery_codes': 0, 'tokens': 0}

    conn = connections['default']
    audit_table = conn.ops.quote_name(AuditLog._meta.db_table)

    # Defense-in-depth: never touch superusers, staff, qa_* prefix, or any QA_ACCOUNTS username.
    user_ids = list(
        User.objects.filter(user_filter)
        .filter(is_superuser=False, is_staff=False)
        .exclude(username__startswith='qa_')
        .exclude(username__in=PROTECTED_QA_USERNAMES)
        .values_list('id', flat=True)
    )
    if not user_ids:
        return {'users': 0, 'sessions': 0, 'challenges': 0, 'recovery_codes': 0, 'tokens': 0}

    # Collect exact child entity IDs BEFORE deleting child records.
    token_ids = list(
        EmailVerificationToken.objects.filter(user_id__in=user_ids).values_list('id', flat=True)
    )
    challenge_ids = list(
        TwoFactorChallenge.objects.filter(user_id__in=user_ids).values_list('id', flat=True)
    )
    recovery_ids = list(
        TwoFactorRecoveryCode.objects.filter(user_id__in=user_ids).values_list('id', flat=True)
    )
    session_ids = list(
        UserSession.objects.filter(user_id__in=user_ids).values_list('id', flat=True)
    )

    EmailVerificationToken.objects.filter(id__in=token_ids).delete()
    TwoFactorChallenge.objects.filter(id__in=challenge_ids).delete()
    TwoFactorRecoveryCode.objects.filter(id__in=recovery_ids).delete()
    UserSession.objects.filter(id__in=session_ids).delete()

    # Delete ONLY AuditLog records associated with these synthetic user IDs or exact entity IDs.
    with conn.cursor() as cursor:
        user_ph = ', '.join(['%s'] * len(user_ids))
        predicates = [
            f"(entity_type = %s AND entity_id IN ({user_ph}))",
            f'actor_id IN ({user_ph})',
        ]
        params: list[object] = ['User', *[str(uid) for uid in user_ids], *user_ids]

        for entity_type, entity_id_list in (
            ('UserSession', session_ids),
            ('TwoFactorChallenge', challenge_ids),
            ('TwoFactorRecoveryCode', recovery_ids),
            ('EmailVerificationToken', token_ids),
        ):
            if entity_id_list:
                eid_ph = ', '.join(['%s'] * len(entity_id_list))
                predicates.append(f'(entity_type = %s AND entity_id IN ({eid_ph}))')
                params.extend([entity_type, *[str(eid) for eid in entity_id_list]])

        cursor.execute(f"DELETE FROM {audit_table} WHERE {' OR '.join(predicates)}", params)

    User.objects.filter(
        id__in=user_ids,
        is_superuser=False,
        is_staff=False,
    ).exclude(username__startswith='qa_').exclude(username__in=PROTECTED_QA_USERNAMES).delete()

    return {
        'users': len(user_ids),
        'sessions': len(session_ids),
        'challenges': len(challenge_ids),
        'recovery_codes': len(recovery_ids),
        'tokens': len(token_ids),
    }


def _delete_watermarked_qa_sessions(watermark: dict[str, object]) -> dict[str, int]:
    """Delete ONLY seeded QA UserSessions created after watermark and their session AuditLogs."""
    max_audit_id = int(watermark['max_audit_id'])
    captured_at_raw = str(watermark['captured_at'])
    captured_at = datetime.fromisoformat(captured_at_raw)
    if timezone.is_naive(captured_at):
        captured_at = timezone.make_aware(captured_at, timezone.get_current_timezone())

    existing_qa_session_ids = [
        uuid.UUID(str(raw_id)) for raw_id in (watermark.get('existing_qa_session_ids') or [])
    ]

    qa_user_ids = list(
        User.objects.filter(username__in=PROTECTED_QA_USERNAMES).values_list('id', flat=True)
    )
    if not qa_user_ids:
        return {'qa_sessions': 0, 'qa_session_audit_logs': 0}

    session_qs = UserSession.objects.filter(
        user_id__in=qa_user_ids,
        created_at__gte=captured_at,
    )
    if existing_qa_session_ids:
        session_qs = session_qs.exclude(id__in=existing_qa_session_ids)

    new_qa_session_ids = list(session_qs.values_list('id', flat=True))
    if not new_qa_session_ids:
        return {'qa_sessions': 0, 'qa_session_audit_logs': 0}

    new_qa_session_id_strs = [str(sid) for sid in new_qa_session_ids]
    UserSession.objects.filter(id__in=new_qa_session_ids, user_id__in=qa_user_ids).delete()

    conn = connections['default']
    audit_table = conn.ops.quote_name(AuditLog._meta.db_table)
    actor_ph = ', '.join(['%s'] * len(qa_user_ids))
    action_ph = ', '.join(['%s'] * len(QA_SESSION_WATERMARK_AUDIT_ACTIONS))
    sess_ph = ', '.join(['%s'] * len(new_qa_session_id_strs))
    with conn.cursor() as cursor:
        cursor.execute(
            f'DELETE FROM {audit_table} '
            f'WHERE id > %s '
            f'AND actor_id IN ({actor_ph}) '
            f'AND action IN ({action_ph}) '
            f'AND entity_type = %s '
            f'AND entity_id IN ({sess_ph})',
            [
                max_audit_id,
                *qa_user_ids,
                *QA_SESSION_WATERMARK_AUDIT_ACTIONS,
                'UserSession',
                *new_qa_session_id_strs,
            ],
        )
        deleted_audits = cursor.rowcount

    return {
        'qa_sessions': len(new_qa_session_ids),
        'qa_session_audit_logs': int(deleted_audits if deleted_audits is not None else 0),
    }


def cleanup_a4_artifacts(
    *,
    run_tag: str | None = None,
    sweep_synthetic: bool = False,
    watermark: dict[str, object] | None = None,
    baseline_counts: dict[str, int] | None = None,
) -> dict[str, object]:
    """Clean scoped synthetic A1/A4 user records and optionally watermarked QA login sessions."""
    _require_safe_qa_db()
    user_filter: Q | None = None
    tag = (run_tag or '').strip()
    if sweep_synthetic:
        user_filter = Q()
        for prefix in SYNTHETIC_USER_PREFIXES:
            user_filter |= Q(username__startswith=prefix)
    elif tag:
        if not tag.isalnum() or len(tag) < 6:
            raise ValueError(f'Invalid run_tag: {run_tag!r}')
        user_filter = Q()
        for prefix in SYNTHETIC_USER_PREFIXES:
            user_filter |= Q(username__startswith=f'{prefix}{tag}')

    with maintenance_write_transaction():
        synthetic_deleted = _delete_synthetic_users(user_filter=user_filter)
        qa_watermark_deleted = (
            _delete_watermarked_qa_sessions(watermark)
            if watermark is not None
            else {'qa_sessions': 0, 'qa_session_audit_logs': 0}
        )

    after = snapshot_counts()
    if baseline_counts is not None and after != baseline_counts:
        raise RuntimeError(
            f'Stage A4/A1 E2E cleanup mismatch: expected {baseline_counts}, found {after}'
        )
    return {
        'run_tag': tag or None,
        'sweep_synthetic': sweep_synthetic,
        'deleted_synthetic_users': synthetic_deleted['users'],
        'deleted_synthetic': synthetic_deleted,
        'deleted_watermarked_qa': qa_watermark_deleted,
        'post_counts': after,
    }


def cleanup_a1_user(
    run_tag: str,
    *,
    baseline_counts: dict[str, int] | None = None,
) -> dict[str, object]:
    """Delete strictly synthetic e2e_a1_<run_tag>/e2e_a4_<run_tag> user and its records."""
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum() or len(tag) < 6:
        raise ValueError(f'Invalid run_tag: {run_tag!r}')
    result = cleanup_a4_artifacts(
        run_tag=tag,
        sweep_synthetic=False,
        watermark=None,
        baseline_counts=baseline_counts,
    )
    return {'run_tag': tag, 'post_counts': result['post_counts']}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Stage A1/A4 QA E2E guard CLI')
    subparsers = parser.add_subparsers(dest='command', required=True)

    subparsers.add_parser('snapshot')
    subparsers.add_parser('watermark')

    verify_p = subparsers.add_parser('verify-user')
    verify_p.add_argument('--username', required=True)

    cleanup_p = subparsers.add_parser('cleanup')
    cleanup_p.add_argument('--run-tag', required=True)
    cleanup_p.add_argument('--baseline-file', required=False)

    cleanup_a4_p = subparsers.add_parser('cleanup-a4')
    cleanup_a4_p.add_argument('--run-tag', required=False)
    cleanup_a4_p.add_argument('--sweep-synthetic', action='store_true')
    cleanup_a4_p.add_argument('--watermark-file', required=False)
    cleanup_a4_p.add_argument('--baseline-file', required=False)

    args = parser.parse_args(argv)
    if args.command == 'snapshot':
        _require_safe_qa_db()
        print(json.dumps(snapshot_counts()))
        return 0
    if args.command == 'watermark':
        print(json.dumps(capture_qa_session_watermark()))
        return 0
    if args.command == 'verify-user':
        print(json.dumps(verify_qa_user_state(args.username)))
        return 0
    if args.command == 'cleanup':
        baseline = None
        if args.baseline_file:
            baseline = json.loads(Path(args.baseline_file).read_text(encoding='utf-8'))
        print(json.dumps(cleanup_a1_user(args.run_tag, baseline_counts=baseline)))
        return 0
    if args.command == 'cleanup-a4':
        baseline = None
        if args.baseline_file:
            baseline = json.loads(Path(args.baseline_file).read_text(encoding='utf-8'))
        watermark = None
        if args.watermark_file:
            watermark = json.loads(Path(args.watermark_file).read_text(encoding='utf-8'))
        print(
            json.dumps(
                cleanup_a4_artifacts(
                    run_tag=args.run_tag,
                    sweep_synthetic=args.sweep_synthetic,
                    watermark=watermark,
                    baseline_counts=baseline,
                )
            )
        )
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
