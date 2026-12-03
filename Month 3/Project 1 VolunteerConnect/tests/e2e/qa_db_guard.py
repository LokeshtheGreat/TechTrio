"""QA-only database inspection and explicit single-user cleanup helper for E2E security tests.

Runs strictly against ``config.settings_qa`` and calls ``assert_qa_database_safe()``
before every query or deletion so development and production databases can never be touched.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

# Ensure project root is importable when invoked as a module or script
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Force isolated QA settings module before importing/setting up Django
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connections  # noqa: E402

from accounts.models import User  # noqa: E402
from audit.models import AuditLog  # noqa: E402
from core.locks import maintenance_write_transaction  # noqa: E402
from core.qa_catalog import QA_ACCOUNTS  # noqa: E402
from core.qa_safety import assert_qa_database_safe  # noqa: E402

E2E_REG_USERNAME_PREFIX = 'e2e_reg_sec_'


def _require_safe_qa_db() -> dict[str, str]:
    if getattr(settings, 'SETTINGS_MODULE', '') != 'config.settings_qa':
        raise RuntimeError(
            f'Refusing to execute QA DB guard under settings module {settings.SETTINGS_MODULE!r}.'
        )
    return assert_qa_database_safe()


def _user_fingerprint(user: User) -> dict[str, object]:
    pwd_digest = hashlib.sha256((user.password or '').encode('utf-8')).hexdigest()
    return {
        'id': user.id,
        'role': user.role,
        'is_staff': bool(user.is_staff),
        'is_superuser': bool(user.is_superuser),
        'is_active': bool(user.is_active),
        'email': user.email,
        'password_sha256': pwd_digest,
    }


def take_baseline_snapshot() -> dict[str, object]:
    qa_info = _require_safe_qa_db()
    users = {
        user.username: _user_fingerprint(user)
        for user in User.objects.order_by('id')
    }
    return {
        'qa_db': qa_info,
        'user_count': len(users),
        'users': users,
    }


def verify_registration_and_baseline(
    *,
    baseline: dict[str, object],
    created_username: str,
    created_email: str,
) -> dict[str, object]:
    qa_info = _require_safe_qa_db()
    if not created_username.startswith(E2E_REG_USERNAME_PREFIX):
        raise ValueError(f'Test username must start with {E2E_REG_USERNAME_PREFIX!r}.')

    created_user = User.objects.filter(username=created_username).first()
    if created_user is None:
        raise AssertionError(
            f'Expected registered QA test user {created_username!r} in QA DB, but it was not created.'
        )

    assert created_user.role == User.Role.VOLUNTEER, (
        f'Privilege escalation detected! Expected role=VOLUNTEER, got {created_user.role!r}.'
    )
    assert created_user.is_staff is False, (
        f'Privilege escalation detected! Expected is_staff=False, got {created_user.is_staff!r}.'
    )
    assert created_user.is_superuser is False, (
        f'Privilege escalation detected! Expected is_superuser=False, got {created_user.is_superuser!r}.'
    )
    assert created_user.is_active is True, 'Newly registered volunteer user should be active.'
    assert created_user.email == created_email.lower(), (
        f'Expected email {created_email.lower()!r}, got {created_user.email!r}.'
    )

    baseline_users = baseline['users']
    other_users = {
        user.username: _user_fingerprint(user)
        for user in User.objects.exclude(pk=created_user.pk).order_by('id')
    }
    assert set(other_users.keys()) == set(baseline_users.keys()), (
        'Existing user set changed unexpectedly during registration test! '
        f'Added={set(other_users.keys()) - set(baseline_users.keys())}, '
        f'Removed={set(baseline_users.keys()) - set(other_users.keys())}'
    )
    for uname, before in baseline_users.items():
        after = other_users[uname]
        assert after == before, (
            f'Existing account {uname!r} was modified during registration test! '
            f'before={before}, after={after}'
        )

    return {
        'qa_db': qa_info,
        'created_user': {
            'id': created_user.id,
            'username': created_user.username,
            'role': created_user.role,
            'is_staff': created_user.is_staff,
            'is_superuser': created_user.is_superuser,
        },
        'existing_users_verified_unchanged': len(other_users),
    }


def cleanup_test_user(*, username: str, expected_baseline_count: int | None = None) -> dict[str, object]:
    qa_info = _require_safe_qa_db()
    protected_usernames = {acc.username for acc in QA_ACCOUNTS}
    if not username.startswith(E2E_REG_USERNAME_PREFIX):
        raise ValueError(
            f'Refusing cleanup: username {username!r} does not carry synthetic prefix {E2E_REG_USERNAME_PREFIX!r}.'
        )
    if username in protected_usernames:
        raise ValueError(f'Refusing cleanup: {username!r} is a protected seeded QA account.')

    deleted_count = 0
    with maintenance_write_transaction():
        qs = User.objects.filter(username=username)
        if qs.exists():
            # Delete strictly the single synthetic test account by exact primary key
            target = qs.get()
            if target.is_superuser or target.role != User.Role.VOLUNTEER:
                # Even if an assertion detected a bug earlier, guard against deleting seeded admins
                assert target.username not in protected_usernames
            target_id = target.pk
            conn = connections['default']
            table = conn.ops.quote_name(AuditLog._meta.db_table)
            with conn.cursor() as cursor:
                cursor.execute(
                    f"DELETE FROM {table} WHERE (entity_type = 'User' AND entity_id = %s) OR actor_id = %s",
                    [str(target_id), target_id],
                )
            target.delete()
            assert not User.objects.filter(pk=target_id).exists()
            deleted_count = 1

    remaining_count = User.objects.count()
    if expected_baseline_count is not None:
        assert remaining_count == expected_baseline_count, (
            f'Post-cleanup user count mismatch: expected {expected_baseline_count}, got {remaining_count}.'
        )

    return {
        'qa_db': qa_info,
        'username': username,
        'deleted_count': deleted_count,
        'remaining_user_count': remaining_count,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Isolated QA DB verification & cleanup for E2E tests.')
    subparsers = parser.add_subparsers(dest='command', required=True)

    subparsers.add_parser('snapshot', help='Print baseline QA user snapshot JSON.')

    verify_p = subparsers.add_parser('verify', help='Verify created test user and unchanged baseline.')
    verify_p.add_argument('--baseline-file', required=True)
    verify_p.add_argument('--username', required=True)
    verify_p.add_argument('--email', required=True)

    cleanup_p = subparsers.add_parser('cleanup', help='Delete only the synthetic E2E registration user.')
    cleanup_p.add_argument('--username', required=True)
    cleanup_p.add_argument('--expected-count', type=int, default=None)

    args = parser.parse_args(argv)
    if args.command == 'snapshot':
        print(json.dumps(take_baseline_snapshot()))
    elif args.command == 'verify':
        baseline = json.loads(Path(args.baseline_file).read_text(encoding='utf-8'))
        result = verify_registration_and_baseline(
            baseline=baseline,
            created_username=args.username,
            created_email=args.email,
        )
        print(json.dumps(result))
    elif args.command == 'cleanup':
        result = cleanup_test_user(
            username=args.username,
            expected_baseline_count=args.expected_count,
        )
        print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
