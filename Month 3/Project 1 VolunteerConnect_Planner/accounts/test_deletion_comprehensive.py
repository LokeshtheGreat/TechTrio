"""Stage A6.6 tests: Comprehensive Account Deletion Lifecycle, Auth Rejection, Concurrency & Cross-Surface Regression."""
from datetime import timedelta
import re
import threading

from django.conf import settings
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.deletion_services import (
    AccountDeletionBlockedError,
    DeletionBlockerCode,
    delete_and_anonymize_user_account,
)
from accounts.models import (
    EmailVerificationToken,
    SocialAccount,
    TwoFactorChallenge,
    User,
)
from accounts.services import (
    VERIFICATION_RESULT_INVALID,
    authenticate_google_user,
    issue_and_send_verification_email,
    link_google_account,
    resend_verification_for_email,
    verify_email_token,
)
from accounts.session_services import create_or_update_user_session
from accounts.two_factor_services import issue_and_send_email_otp
from accounts.views import PENDING_2FA_LOGIN_SESSION_KEY, PENDING_DELETE_OTP_SESSION_KEY
from audit.models import AuditLog
from events import services as event_services
from events.models import Announcement, Event, Zone
from shifts.models import (
    Attendance,
    Shift,
    ShiftCompletionReport,
    ShiftCompletionReportRevision,
    ShiftTask,
    ShiftTaskCollaborator,
    Signup,
)


class AccountDeletionRateLimitAndCancelTests(TestCase):
    """Verify OTP resend cooldown, hourly rate cap, cancel endpoint, and ineligible OTP blocking."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()
        self.organizer = User.objects.create_user(
            username='comp_org',
            email='comp_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.google_user = User.objects.create_user(
            username='comp_google_vol',
            email='comp_google_vol@example.com',
            password=None,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        SocialAccount.objects.create(
            user=self.google_user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id='comp-google-sub-1',
            email=self.google_user.email,
            email_verified=True,
        )

    def test_otp_start_enforces_cooldown_and_hourly_limit(self):
        self.client.force_login(self.google_user)
        mail.outbox.clear()

        first = self.client.post(reverse('accounts:account_delete_otp_start'))
        self.assertRedirects(first, reverse('accounts:account_delete'))
        self.assertEqual(len(mail.outbox), 1)
        first_cid = self.client.session[PENDING_DELETE_OTP_SESSION_KEY]['challenge_id']

        # Immediate second request hits resend cooldown and sends no new email
        second = self.client.post(reverse('accounts:account_delete_otp_start'), follow=True)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.client.session[PENDING_DELETE_OTP_SESSION_KEY]['challenge_id'], first_cid)

        # Backdate all challenges beyond 60s cooldown while remaining within the 1-hour window
        max_per_hour = int(getattr(settings, 'EMAIL_OTP_MAX_ISSUES_PER_HOUR', 6))
        for idx in range(max_per_hour - 1):
            TwoFactorChallenge.objects.create(
                user=self.google_user,
                purpose=TwoFactorChallenge.Purpose.DELETE_ACCOUNT,
                salt='salt123456789012',
                code_hash=f'hash-{idx}',
                expires_at=self.now + timedelta(minutes=10),
            )
        TwoFactorChallenge.objects.filter(user=self.google_user).update(
            created_at=self.now - timedelta(minutes=10),
        )

        mail.outbox.clear()
        capped = self.client.post(reverse('accounts:account_delete_otp_start'), follow=True)
        self.assertEqual(capped.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        self.assertContains(capped, 'Too many')

    def test_otp_cancel_requires_post_and_revokes_pending_challenge(self):
        self.client.force_login(self.google_user)
        self.client.post(reverse('accounts:account_delete_otp_start'))
        cid = self.client.session[PENDING_DELETE_OTP_SESSION_KEY]['challenge_id']

        self.assertEqual(self.client.get(reverse('accounts:account_delete_otp_cancel')).status_code, 405)

        cancel_resp = self.client.post(reverse('accounts:account_delete_otp_cancel'))
        # Assert the redirect target without following it: Google-only users are
        # redirected from /profile/ to /create-password/, which is unrelated here.
        self.assertEqual(cancel_resp.status_code, 302)
        self.assertEqual(cancel_resp.headers['Location'], reverse('accounts:profile'))
        self.assertNotIn(PENDING_DELETE_OTP_SESSION_KEY, self.client.session)

        challenge = TwoFactorChallenge.objects.get(pk=cid)
        self.assertIsNotNone(challenge.revoked_at)
        self.google_user.refresh_from_db()
        self.assertFalse(self.google_user.is_deleted)

    def test_ineligible_google_user_cannot_start_deletion_otp(self):
        event = Event.objects.create(
            title='Active Blocker Event',
            location='Civic Center',
            start_date=self.today + timedelta(days=2),
            end_date=self.today + timedelta(days=3),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        zone = Zone.objects.create(event=event, name='Main', created_by=self.organizer)
        shift = Shift.objects.create(
            event=event,
            zone=zone,
            title='Upcoming Shift',
            start_time=self.now + timedelta(days=2),
            end_time=self.now + timedelta(days=2, hours=2),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        Signup.objects.create(volunteer=self.google_user, shift=shift, status=Signup.Status.CONFIRMED)

        self.client.force_login(self.google_user)
        mail.outbox.clear()
        resp = self.client.post(reverse('accounts:account_delete_otp_start'), follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        self.assertNotIn(PENDING_DELETE_OTP_SESSION_KEY, self.client.session)
        self.assertContains(resp, 'Resolve all listed active responsibilities')


class DeletedAccountLifecycleRejectionTests(TestCase):
    """Verify deleted tombstones are rejected across login, OAuth, reset, verification, 2FA, and sessions."""

    def setUp(self):
        self.user = User.objects.create_user(
            username='rej_vol',
            email='rej_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )

    def test_deleted_user_rejected_by_login_reset_and_email_verification(self):
        mail.outbox.clear()
        issue_and_send_verification_email(user=self.user, is_initial=True, enforce_cooldown=False)
        match = re.search(r'/verify-email/confirm/([^/\s]+)/', mail.outbox[-1].body)
        self.assertIsNotNone(match)
        raw_verify_token = match.group(1)
        old_username = self.user.username
        old_email = self.user.email

        deleted = delete_and_anonymize_user_account(self.user)

        # 1. Password login rejected with old credentials and tombstone username
        for uname in (old_username, deleted.username):
            login_resp = self.client.post(
                reverse('accounts:login'),
                data={'username': uname, 'password': 'StrongPassword123!'},
            )
            self.assertEqual(login_resp.status_code, 200)
            self.assertFalse(login_resp.wsgi_request.user.is_authenticated)

        # 2. Password reset request sends zero emails for old or tombstone email
        mail.outbox.clear()
        for addr in (old_email, deleted.email):
            reset_req = self.client.post(
                reverse('accounts:password_reset'),
                data={'email': addr},
                follow=True,
            )
            self.assertEqual(reset_req.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

        # 3. Pre-deletion EmailVerificationToken and verification resend fail cleanly
        self.assertEqual(verify_email_token(raw_token=raw_verify_token), VERIFICATION_RESULT_INVALID)
        verify_http = self.client.get(reverse('accounts:verify_email', args=[raw_verify_token]), follow=True)
        self.assertEqual(verify_http.status_code, 200)
        resend_verification_for_email(email=old_email)
        resend_verification_for_email(email=deleted.email)
        self.assertEqual(len(mail.outbox), 0)
        deleted.refresh_from_db()
        self.assertFalse(deleted.is_email_verified)
        self.assertFalse(deleted.is_active)
        self.assertTrue(deleted.is_deleted)

    def test_deleted_user_rejected_by_oauth_active_session_and_inflight_2fa(self):
        # Log in normally, establish an active UserSession, and open an in-flight 2FA challenge
        self.user.is_email_verified = True
        self.user.is_two_factor_enabled = True
        self.user.save(update_fields=['is_email_verified', 'is_two_factor_enabled'])

        self.client.force_login(self.user)
        if not self.client.session.session_key:
            self.client.session.save()
        create_or_update_user_session(
            user=self.user,
            raw_session_key=self.client.session.session_key,
            device_label='Test Browser',
            ip_address='198.51.100.10',
        )

        # Anonymize the account while the browser session cookie still exists
        deleted = delete_and_anonymize_user_account(self.user)

        for protected_url in (
            reverse('accounts:profile'),
            reverse('core:dashboard'),
            reverse('shifts:volunteer_schedule'),
        ):
            resp = self.client.get(protected_url)
            self.assertRedirects(
                resp,
                f"{reverse('accounts:login')}?next={protected_url}",
                fetch_redirect_response=False,
            )

        # Even with a forced session on an in-flight 2FA challenge, deleted user is rejected
        user2 = User.objects.create_user(
            username='rej_2fa_vol',
            email='rej_2fa_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            is_two_factor_enabled=True,
        )
        mail.outbox.clear()
        challenge = issue_and_send_email_otp(
            user=user2,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
            auth_method=TwoFactorChallenge.AuthMethod.PASSWORD,
        )
        otp_match = re.search(r'\b(\d{6})\b', mail.outbox[-1].body)
        self.assertIsNotNone(otp_match)
        otp_code = otp_match.group(1)
        sess = self.client.session
        sess[PENDING_2FA_LOGIN_SESSION_KEY] = {
            'user_id': user2.id,
            'challenge_id': str(challenge.id),
            'auth_method': TwoFactorChallenge.AuthMethod.PASSWORD,
            'next': reverse('core:dashboard'),
            'expires_at': timezone.now().timestamp() + 300,
        }
        sess.save()

        deleted2 = delete_and_anonymize_user_account(user2)
        tfa_resp = self.client.post(
            reverse('accounts:two_factor_verify'),
            data={'otp_code': otp_code},
            follow=False,
        )
        self.assertRedirects(tfa_resp, reverse('accounts:login'), fetch_redirect_response=False)
        self.assertFalse(tfa_resp.wsgi_request.user.is_authenticated)

        # Google OAuth defensive checks against tombstone user
        SocialAccount.objects.create(
            user=deleted2,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id='stale-sub-tombstone',
            email='stale@example.com',
            email_verified=True,
        )
        auth_user, outcome = authenticate_google_user(
            claims={'sub': 'stale-sub-tombstone', 'email': 'stale@example.com', 'email_verified': True}
        )
        self.assertIsNone(auth_user)
        self.assertEqual(outcome, 'disabled')
        with self.assertRaises(PermissionDenied):
            link_google_account(
                actor=deleted2,
                claims={'sub': 'new-sub', 'email': 'new@example.com', 'email_verified': True},
            )


class TombstoneCrossSurfaceAndA5RegressionTests(TestCase):
    """Verify deleted organizer/lead/collaborator display & A5 metrics across remaining event/shift/audit pages."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()

        self.admin = User.objects.create_user(
            username='cs_admin',
            email='cs_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.active_org = User.objects.create_user(
            username='cs_active_org',
            email='cs_active_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.deleted_org = User.objects.create_user(
            username='cs_gone_org',
            email='cs_gone_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.deleted_collab = User.objects.create_user(
            username='cs_gone_collab',
            email='cs_gone_collab@example.com',
            password='StrongPassword123!',
            first_name='Gone',
            last_name='Collab',
            phone='555-7777',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.active_vol = User.objects.create_user(
            username='cs_active_vol',
            email='cs_active_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        self.event = Event.objects.create(
            title='Cross Surface Archive',
            location='City Hall',
            start_date=self.today - timedelta(days=12),
            end_date=self.today - timedelta(days=10),
            status=Event.Status.COMPLETED,
            organizer=self.deleted_org,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='West Wing',
            created_by=self.deleted_org,
        )
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Archive Setup',
            start_time=self.now - timedelta(days=11, hours=3),
            end_time=self.now - timedelta(days=11, hours=1),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.deleted_org,
        )
        Signup.objects.create(
            volunteer=self.active_vol,
            shift=self.shift,
            status=Signup.Status.CONFIRMED,
        )
        collab_signup = Signup.objects.create(
            volunteer=self.deleted_collab,
            shift=self.shift,
            status=Signup.Status.CONFIRMED,
        )
        Attendance.objects.create(
            signup=collab_signup,
            status=Attendance.Status.PRESENT,
            recorded_by=self.admin,
        )
        self.task = ShiftTask.objects.create(
            shift=self.shift,
            title='Stage Breakdown',
            primary_assignee=self.active_vol,
            status=ShiftTask.Status.VERIFIED,
            verified_by=self.admin,
            verified_at=self.now - timedelta(days=11),
            verification_method=ShiftTask.VerificationMethod.DIRECT,
            created_by=self.deleted_org,
        )
        ShiftTaskCollaborator.objects.create(
            task=self.task,
            volunteer=self.deleted_collab,
            added_by=self.admin,
        )
        report = ShiftCompletionReport.objects.create(
            shift=self.shift,
            outcome=ShiftCompletionReport.Outcome.COMPLETED,
            review_status=ShiftCompletionReport.ReviewStatus.ACKNOWLEDGED,
            submitted_by=self.admin,
        )
        rev = ShiftCompletionReportRevision.objects.create(
            report=report,
            version_number=1,
            outcome=ShiftCompletionReport.Outcome.COMPLETED,
            task_snapshot=[],
            submitted_by=self.admin,
        )
        report.current_revision = rev
        report.save(update_fields=['current_revision'])

        Announcement.objects.create(
            title=f'Thanks @{self.deleted_collab.username}',
            message=f'Coordinator @{self.deleted_org.username} closed the shift.',
            event=self.event,
            created_by=self.deleted_org,
        )
        Announcement.objects.create(
            title=f'Platform note for @{self.deleted_collab.username}',
            message=f'Recognized @{self.deleted_org.username} contribution.',
            event=None,
            created_by=self.deleted_org,
        )
        AuditLog.objects.create(
            actor=self.deleted_org,
            actor_username_snapshot=self.deleted_org.username,
            actor_role_snapshot=self.deleted_org.role,
            action='EVENT_UPDATED',
            entity_type='Event',
            entity_id=str(self.event.id),
            reason=f'Closed by @{self.deleted_org.username}',
        )

        self.tomb_org = delete_and_anonymize_user_account(self.deleted_org)
        self.tomb_collab = delete_and_anonymize_user_account(self.deleted_collab)

    def _assert_clean_html(self, html: str):
        self.assertIn('Deleted User', html)
        for forbidden in (
            'cs_gone_org',
            'cs_gone_collab',
            'Gone Collab',
            '555-7777',
            self.tomb_org.username,
            self.tomb_collab.username,
            '@anonymized.invalid',
        ):
            self.assertNotIn(forbidden, html)

    def test_cross_surface_templates_and_a5_metrics_render_deleted_user_safely(self):
        # Volunteer task detail shows active assignee + "Deleted User" collaborator, and volunteer announcements feed
        self.client.force_login(self.active_vol)
        for url in (
            reverse('shifts:volunteer_task_detail', args=[self.task.id]),
            reverse('events:volunteer_announcements'),
        ):
            v_resp = self.client.get(url)
            self.assertEqual(v_resp.status_code, 200, url)
            self._assert_clean_html(v_resp.content.decode())

        # Admin inspects event, zone, announcements, event audit logs, shift A5 table, and deleted volunteer profile
        self.client.force_login(self.admin)
        for url in (
            reverse('events:event_detail', args=[self.event.id]),
            reverse('events:zone_detail', args=[self.event.id, self.zone.id]),
            reverse('events:admin_announcement_list'),
            reverse('audit:organizer_event_audit_logs', args=[self.event.id]),
            reverse('shifts:shift_detail', args=[self.shift.id]),
            reverse('accounts:admin_user_detail', args=[self.tomb_collab.id]),
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            self._assert_clean_html(resp.content.decode())


class AccountDeletionComprehensiveConcurrencyTests(TransactionTestCase):
    """Verify PostgreSQL row-lock serialization for double-deletion and concurrent event creation."""

    def _run_barrier(self, callables):
        barrier = threading.Barrier(len(callables))
        outcomes = [None] * len(callables)

        def worker(idx, fn):
            from django.db import connections

            connections.close_all()
            try:
                barrier.wait(timeout=15)
                outcomes[idx] = ('ok', fn())
            except Exception as exc:  # pragma: no cover
                outcomes[idx] = ('err', exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=worker, args=(i, fn)) for i, fn in enumerate(callables)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
            self.assertFalse(t.is_alive(), 'Concurrent worker timed out')
        return outcomes

    def test_concurrent_double_deletion_allows_only_one_anonymization(self):
        volunteer = User.objects.create_user(
            username='race_double_del',
            email='race_double_del@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        outcomes = self._run_barrier([
            lambda: delete_and_anonymize_user_account(volunteer),
            lambda: delete_and_anonymize_user_account(volunteer),
        ])
        ok = [val for kind, val in outcomes if kind == 'ok']
        errs = [val for kind, val in outcomes if kind == 'err']

        self.assertEqual(len(ok), 1)
        self.assertEqual(len(errs), 1)
        self.assertIsInstance(errs[0], AccountDeletionBlockedError)
        self.assertIn(DeletionBlockerCode.ACCOUNT_ALREADY_DELETED, errs[0].eligibility.blocker_codes)
        self.assertEqual(
            AuditLog.objects.filter(action='USER_ACCOUNT_DELETED', entity_id=str(volunteer.id)).count(),
            1,
        )

    def test_concurrent_organizer_event_creation_vs_deletion_never_leaves_orphaned_active_event(self):
        organizer = User.objects.create_user(
            username='race_org_del',
            email='race_org_del@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        today = timezone.localdate()
        outcomes = self._run_barrier([
            lambda: delete_and_anonymize_user_account(organizer),
            lambda: event_services.create_event(
                actor=User.objects.get(pk=organizer.pk),
                data={
                    'title': 'Concurrent Event',
                    'location': 'North Hall',
                    'start_date': today + timedelta(days=5),
                    'end_date': today + timedelta(days=6),
                    'status': Event.Status.DRAFT,
                },
            ),
        ])

        del_kind, del_val = outcomes[0]
        evt_kind, evt_val = outcomes[1]

        self.assertNotEqual((del_kind, evt_kind), ('ok', 'ok'))
        organizer.refresh_from_db()
        if del_kind == 'ok':
            self.assertTrue(organizer.is_deleted)
            self.assertEqual(Event.objects.filter(organizer=organizer).count(), 0)
            self.assertIsInstance(evt_val, (PermissionDenied, ValidationError))
        else:
            self.assertFalse(organizer.is_deleted)
            self.assertEqual(evt_kind, 'ok')
            self.assertIsInstance(del_val, (AccountDeletionBlockedError, ValidationError))
