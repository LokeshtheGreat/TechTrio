"""Subprocess regression runner verifying strict QA E2E cleanup scoping under config.settings_qa."""
import argparse
from datetime import timedelta
import os
import secrets
import sys
from unittest.mock import patch

os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'

import django  # noqa: E402

django.setup()

from django.core.management.base import CommandError  # noqa: E402
from django.db import connections  # noqa: E402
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
from tests.e2e.qa_a1_guard import (  # noqa: E402
    _require_safe_qa_db,
    capture_qa_session_watermark,
    cleanup_a1_user,
    cleanup_a4_artifacts,
    snapshot_counts,
)


def _create_user_auth_bundle(
    *,
    user: User,
    key_prefix: str,
    now,
    session_audit_id_list: list[int],
    actor_override: User | None = None,
) -> dict[str, object]:
    """Create a full A1/A4 auth bundle (token, session, challenge, recovery code, audit logs)."""
    actor = actor_override if actor_override is not None else user
    token = EmailVerificationToken.objects.create(
        user=user,
        token_hash=secrets.token_hex(32),
        expires_at=now + timedelta(hours=24),
    )
    session = UserSession.objects.create(
        user=user,
        session_key_hash=secrets.token_hex(32),
        login_method=UserSession.LoginMethod.PASSWORD,
        device_label=f'{key_prefix} Chrome on Windows',
        expires_at=now + timedelta(days=7),
    )
    challenge = TwoFactorChallenge.objects.create(
        user=user,
        purpose=TwoFactorChallenge.Purpose.LOGIN,
        auth_method=TwoFactorChallenge.AuthMethod.PASSWORD,
        salt=secrets.token_hex(16),
        code_hash=secrets.token_hex(32),
        expires_at=now + timedelta(minutes=10),
    )
    recovery = TwoFactorRecoveryCode.objects.create(
        user=user,
        code_hash=secrets.token_hex(32),
    )

    log_session = AuditLog.objects.create(
        actor=actor,
        action='USER_SESSION_CREATED',
        entity_type='UserSession',
        entity_id=str(session.id),
        result=AuditLog.Result.SUCCESS,
    )
    log_otp = AuditLog.objects.create(
        actor=actor,
        action='TWO_FACTOR_OTP_SENT',
        entity_type='TwoFactorChallenge',
        entity_id=str(challenge.id),
        result=AuditLog.Result.SUCCESS,
    )
    log_enabled = AuditLog.objects.create(
        actor=actor,
        action='TWO_FACTOR_ENABLED',
        entity_type='User',
        entity_id=str(user.id),
        result=AuditLog.Result.SUCCESS,
    )
    session_audit_id_list.extend([log_session.id, log_otp.id, log_enabled.id])
    return {
        'token': token,
        'session': session,
        'challenge': challenge,
        'recovery': recovery,
        'audit_ids': [log_session.id, log_otp.id, log_enabled.id],
    }


def _raw_delete_test_audit_logs(audit_ids: list[int]) -> None:
    if not audit_ids:
        return
    conn = connections['default']
    table = conn.ops.quote_name(AuditLog._meta.db_table)
    placeholders = ', '.join(['%s'] * len(audit_ids))
    with conn.cursor() as cursor:
        cursor.execute(f'DELETE FROM {table} WHERE id IN ({placeholders})', audit_ids)


def run_scoped_cleanup_regression() -> None:
    """Verify scoped cleanup deletes synthetic + watermarked data only and handles crashes/repeats."""
    _require_safe_qa_db()
    baseline = snapshot_counts()
    qa_user = User.objects.get(username='qa_vol_alex')

    tag = secrets.token_hex(4)
    fail_tag = secrets.token_hex(4)
    now = timezone.now()

    tracked_audit_ids: list[int] = []
    tracked_session_ids = []
    tracked_challenge_ids = []
    tracked_recovery_ids = []
    tracked_token_ids = []
    tracked_manual_user_ids: list[int] = []

    syn_user = None
    abandoned_user = None

    try:
        # 1. Pre-watermark legitimate records on seeded qa_vol_alex
        qa_pre = _create_user_auth_bundle(
            user=qa_user,
            key_prefix='qa-pre',
            now=now - timedelta(minutes=10),
            session_audit_id_list=tracked_audit_ids,
        )
        UserSession.objects.filter(pk=qa_pre['session'].id).update(
            created_at=now - timedelta(minutes=10)
        )
        tracked_session_ids.append(qa_pre['session'].id)
        tracked_challenge_ids.append(qa_pre['challenge'].id)
        tracked_recovery_ids.append(qa_pre['recovery'].id)
        tracked_token_ids.append(qa_pre['token'].id)

        # 2. Unrelated manually created QA user with pre-watermark records
        manual_user = User.objects.create_user(
            username=f'manual_qa_{tag}',
            email=f'manual_qa_{tag}@example.com',
            password=secrets.token_urlsafe(16),
            is_email_verified=True,
        )
        tracked_manual_user_ids.append(manual_user.id)
        manual_pre = _create_user_auth_bundle(
            user=manual_user,
            key_prefix='manual-pre',
            now=now - timedelta(minutes=10),
            session_audit_id_list=tracked_audit_ids,
        )
        tracked_session_ids.append(manual_pre['session'].id)
        tracked_challenge_ids.append(manual_pre['challenge'].id)
        tracked_recovery_ids.append(manual_pre['recovery'].id)
        tracked_token_ids.append(manual_pre['token'].id)

        # 3. Staff user carrying synthetic prefix to verify staff/superuser protection
        staff_spoof_user = User.objects.create_user(
            username=f'e2e_a4_{tag}_staff',
            email=f'e2e_a4_staff_{tag}@example.com',
            password=secrets.token_urlsafe(16),
            is_staff=True,
        )
        tracked_manual_user_ids.append(staff_spoof_user.id)

        # Capture watermark right before simulated E2E test activity
        watermark = capture_qa_session_watermark()

        # 4. Synthetic E2E user with full A1/A4 records & actor=None session audit
        syn_user = User.objects.create_user(
            username=f'e2e_a4_{tag}_vol',
            email=f'e2e_a4_{tag}@example.com',
            password=secrets.token_urlsafe(16),
            is_email_verified=True,
        )
        syn_bundle = _create_user_auth_bundle(
            user=syn_user,
            key_prefix='synthetic',
            now=timezone.now(),
            session_audit_id_list=tracked_audit_ids,
        )
        syn_system_audit = AuditLog.objects.create(
            actor=None,
            action='USER_SESSION_REVOKED',
            entity_type='UserSession',
            entity_id=str(syn_bundle['session'].id),
            result=AuditLog.Result.SUCCESS,
        )
        tracked_audit_ids.append(syn_system_audit.id)

        # 5. Post-watermark E2E transient session on seeded qa_vol_alex + logout audit
        qa_post_session = UserSession.objects.create(
            user=qa_user,
            session_key_hash=secrets.token_hex(32),
            login_method=UserSession.LoginMethod.PASSWORD,
            device_label='qa-e2e-post Chrome on Windows',
            expires_at=timezone.now() + timedelta(days=1),
        )
        qa_post_audit_created = AuditLog.objects.create(
            actor=qa_user,
            action='USER_SESSION_CREATED',
            entity_type='UserSession',
            entity_id=str(qa_post_session.id),
            result=AuditLog.Result.SUCCESS,
        )
        qa_post_audit_revoked = AuditLog.objects.create(
            actor=qa_user,
            action='USER_SESSION_REVOKED',
            entity_type='UserSession',
            entity_id=str(qa_post_session.id),
            result=AuditLog.Result.SUCCESS,
        )
        tracked_audit_ids.extend([qa_post_audit_created.id, qa_post_audit_revoked.id])

        # 6. Post-watermark session + audit on manual_qa user (must ALSO remain untouched)
        manual_post = _create_user_auth_bundle(
            user=manual_user,
            key_prefix='manual-post',
            now=timezone.now(),
            session_audit_id_list=tracked_audit_ids,
        )
        tracked_session_ids.append(manual_post['session'].id)
        tracked_challenge_ids.append(manual_post['challenge'].id)
        tracked_recovery_ids.append(manual_post['recovery'].id)
        tracked_token_ids.append(manual_post['token'].id)

        # Act 1: Run scoped cleanup with run_tag + watermark
        cleanup_result = cleanup_a4_artifacts(run_tag=tag, watermark=watermark)
        assert cleanup_result['deleted_synthetic']['users'] == 1
        assert cleanup_result['deleted_watermarked_qa']['qa_sessions'] == 1
        assert cleanup_result['deleted_watermarked_qa']['qa_session_audit_logs'] == 2

        # Verify synthetic user and all synthetic child/audit records are gone
        assert not User.objects.filter(pk=syn_user.id).exists()
        assert not UserSession.objects.filter(pk=syn_bundle['session'].id).exists()
        assert not TwoFactorChallenge.objects.filter(pk=syn_bundle['challenge'].id).exists()
        assert not TwoFactorRecoveryCode.objects.filter(pk=syn_bundle['recovery'].id).exists()
        assert not EmailVerificationToken.objects.filter(pk=syn_bundle['token'].id).exists()
        assert not AuditLog.objects.filter(id__in=syn_bundle['audit_ids']).exists()
        assert not AuditLog.objects.filter(pk=syn_system_audit.id).exists()

        # Verify post-watermark qa_vol_alex transient session and its 2 audit logs are gone
        assert not UserSession.objects.filter(pk=qa_post_session.id).exists()
        assert not AuditLog.objects.filter(pk=qa_post_audit_created.id).exists()
        assert not AuditLog.objects.filter(pk=qa_post_audit_revoked.id).exists()

        # Verify pre-existing qa_vol_alex records remain completely intact
        assert UserSession.objects.filter(pk=qa_pre['session'].id).exists()
        assert TwoFactorChallenge.objects.filter(pk=qa_pre['challenge'].id).exists()
        assert TwoFactorRecoveryCode.objects.filter(pk=qa_pre['recovery'].id).exists()
        assert EmailVerificationToken.objects.filter(pk=qa_pre['token'].id).exists()
        assert AuditLog.objects.filter(id__in=qa_pre['audit_ids']).count() == 3

        # Verify manually created QA user and ALL its pre+post watermark records remain intact
        assert User.objects.filter(pk=manual_user.id).exists()
        assert UserSession.objects.filter(pk=manual_pre['session'].id).exists()
        assert UserSession.objects.filter(pk=manual_post['session'].id).exists()
        assert TwoFactorChallenge.objects.filter(pk=manual_pre['challenge'].id).exists()
        assert TwoFactorChallenge.objects.filter(pk=manual_post['challenge'].id).exists()
        assert TwoFactorRecoveryCode.objects.filter(pk=manual_pre['recovery'].id).exists()
        assert TwoFactorRecoveryCode.objects.filter(pk=manual_post['recovery'].id).exists()
        assert AuditLog.objects.filter(id__in=manual_pre['audit_ids']).count() == 3
        assert AuditLog.objects.filter(id__in=manual_post['audit_ids']).count() == 3

        # Verify staff account with synthetic prefix was NOT deleted
        assert User.objects.filter(pk=staff_spoof_user.id).exists()

        # Verify operational domain counts & baseline SHIFT_CREATED log remain intact
        assert AuditLog.objects.filter(id=1, action='SHIFT_CREATED').exists()
        current_counts = snapshot_counts()
        for domain_key in (
            'events',
            'zones',
            'shifts',
            'signups',
            'attendances',
            'notifications',
            'announcements',
            'completion_reports',
        ):
            assert current_counts[domain_key] == baseline[domain_key]

        # Act 2: Repeated cleanup is idempotent and safe
        repeat_result = cleanup_a1_user(tag)
        assert repeat_result['post_counts'] == current_counts
        repeat_a4 = cleanup_a4_artifacts(run_tag=tag, watermark=watermark)
        assert repeat_a4['deleted_synthetic_users'] == 0
        assert repeat_a4['deleted_watermarked_qa']['qa_sessions'] == 0

        # Act 3: Simulated partial E2E failure (abandoned e2e_a1_* synthetic user swept on startup)
        abandoned_user = User.objects.create_user(
            username=f'e2e_a1_{fail_tag}_vol',
            email=f'e2e_a1_{fail_tag}@example.com',
            password=secrets.token_urlsafe(16),
            is_email_verified=False,
        )
        abandoned_bundle = _create_user_auth_bundle(
            user=abandoned_user,
            key_prefix='abandoned',
            now=timezone.now(),
            session_audit_id_list=tracked_audit_ids,
        )

        # Simulate startup crash-recovery sweep (NO watermark passed)
        sweep_result = cleanup_a4_artifacts(sweep_synthetic=True)
        assert sweep_result['deleted_synthetic']['users'] == 1
        assert not User.objects.filter(pk=abandoned_user.id).exists()
        assert not UserSession.objects.filter(pk=abandoned_bundle['session'].id).exists()
        assert not TwoFactorChallenge.objects.filter(pk=abandoned_bundle['challenge'].id).exists()
        assert not TwoFactorRecoveryCode.objects.filter(pk=abandoned_bundle['recovery'].id).exists()
        assert not AuditLog.objects.filter(id__in=abandoned_bundle['audit_ids']).exists()

        # Pre-existing seeded + manual QA records STILL survive startup sweep untouched
        assert UserSession.objects.filter(pk=qa_pre['session'].id).exists()
        assert TwoFactorRecoveryCode.objects.filter(pk=qa_pre['recovery'].id).exists()
        assert UserSession.objects.filter(pk=manual_post['session'].id).exists()
        assert AuditLog.objects.filter(id__in=qa_pre['audit_ids']).count() == 3
        assert AuditLog.objects.filter(id__in=manual_post['audit_ids']).count() == 3
    finally:
        with maintenance_write_transaction():
            EmailVerificationToken.objects.filter(id__in=tracked_token_ids).delete()
            TwoFactorChallenge.objects.filter(id__in=tracked_challenge_ids).delete()
            TwoFactorRecoveryCode.objects.filter(id__in=tracked_recovery_ids).delete()
            UserSession.objects.filter(id__in=tracked_session_ids).delete()
            _raw_delete_test_audit_logs(tracked_audit_ids)
            if syn_user is not None:
                User.objects.filter(pk=syn_user.id).delete()
            if abandoned_user is not None:
                User.objects.filter(pk=abandoned_user.id).delete()
            User.objects.filter(id__in=tracked_manual_user_ids).delete()

    assert snapshot_counts() == baseline


def run_safety_refusal_regression() -> None:
    """Verify QA safety guard fails closed against defaultdb or non-QA settings modules."""
    with patch.dict(os.environ, {'QA_DB_NAME': 'defaultdb'}):
        try:
            _require_safe_qa_db()
        except CommandError:
            pass
        else:
            raise AssertionError('Expected CommandError when QA_DB_NAME=defaultdb.')

    with patch('tests.e2e.qa_a1_guard.settings.SETTINGS_MODULE', 'config.settings', create=True):
        try:
            _require_safe_qa_db()
        except RuntimeError:
            pass
        else:
            raise AssertionError('Expected RuntimeError when SETTINGS_MODULE=config.settings.')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='QA E2E guard regression runner')
    parser.add_argument(
        'case',
        choices=('scoped-cleanup', 'safety-refusal'),
    )
    args = parser.parse_args(argv)
    if args.case == 'scoped-cleanup':
        run_scoped_cleanup_regression()
        return 0
    if args.case == 'safety-refusal':
        run_safety_refusal_regression()
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
