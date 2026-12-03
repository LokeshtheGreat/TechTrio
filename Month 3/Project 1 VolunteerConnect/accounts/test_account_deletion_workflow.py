"""Stage A6.4 tests: Account Deletion Workflow, Password & OTP Reauthentication, and Security."""
from datetime import timedelta
import re
from unittest import mock

from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from accounts.deletion_services import (
    AccountDeletionBlockedError,
    DELETE_ACCOUNT_CONFIRMATION_PHRASE,
    evaluate_account_deletion_eligibility,
)
from accounts.models import SocialAccount, TwoFactorChallenge, User
from accounts.services import authenticate_google_user, register_google_volunteer
from accounts.views import PENDING_DELETE_OTP_SESSION_KEY
from audit.models import AuditLog
from events.models import Event, Zone
from shifts.models import Shift, Signup


def _extract_otp_from_mail() -> str:
    assert mail.outbox, 'Expected an OTP email in mail.outbox.'
    body = mail.outbox[-1].body
    match = re.search(r'\b(\d{6})\b', body)
    assert match is not None, f'Could not find 6-digit OTP in email body: {body!r}'
    return match.group(1)


class AccountDeletionWorkflowTests(TestCase):
    """End-to-end view/workflow tests for Stage A6.4 Account Deletion & Reauthentication."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()

        self.organizer = User.objects.create_user(
            username='wf_organizer',
            email='wf_organizer@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='wf_volunteer',
            email='wf_volunteer@example.com',
            password='StrongPassword123!',
            first_name='Alice',
            last_name='Tester',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.google_user = User.objects.create_user(
            username='wf_google_vol',
            email='wf_google_vol@example.com',
            password=None,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            is_two_factor_enabled=False,
        )
        self.google_user.set_unusable_password()
        self.google_user.save(update_fields=['password'])
        SocialAccount.objects.create(
            user=self.google_user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id='google-sub-wf-999',
            email='wf_google_vol@example.com',
            email_verified=True,
        )

    def test_profile_links_to_preflight_and_anonymous_and_deleted_users_blocked(self):
        # Anonymous users cannot access preflight or OTP start
        self.assertRedirects(
            self.client.get(reverse('accounts:account_delete')),
            f"{reverse('accounts:login')}?next={reverse('accounts:account_delete')}",
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.post(reverse('accounts:account_delete_otp_start')),
            f"{reverse('accounts:login')}?next={reverse('accounts:account_delete_otp_start')}",
            fetch_redirect_response=False,
        )

        # Authenticated user sees link from Profile and can view preflight without mutating state
        self.client.force_login(self.volunteer)
        prof_resp = self.client.get(reverse('accounts:profile'))
        self.assertEqual(prof_resp.status_code, 200)
        self.assertContains(prof_resp, reverse('accounts:account_delete'))

        del_resp = self.client.get(reverse('accounts:account_delete'))
        self.assertEqual(del_resp.status_code, 200)
        self.assertContains(del_resp, 'Permanent &amp; Immediate Deletion')
        self.assertContains(del_resp, 'Deleted User')
        self.assertContains(del_resp, DELETE_ACCOUNT_CONFIRMATION_PHRASE)
        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)

        # Deleted tombstone user cannot access preflight
        deleted = User.objects.create_user(
            username='deleted_user_99999',
            email='deleted+99999@anonymized.invalid',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_active=False,
            is_deleted=True,
            deleted_at=self.now,
        )
        self.client.force_login(deleted)
        resp = self.client.get(reverse('accounts:account_delete'))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

    def test_ineligible_preflight_shows_sanitized_blockers_without_db_ids(self):
        ev = Event.objects.create(
            title='Harbor Cleanup Spring',
            location='Main Dock',
            start_date=self.today,
            end_date=self.today + timedelta(days=5),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.client.force_login(self.organizer)
        resp = self.client.get(reverse('accounts:account_delete'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Harbor Cleanup Spring (PUBLISHED)')
        self.assertNotContains(resp, f'ID: {ev.id}')
        self.assertNotContains(resp, 'account-delete-confirm-form')

    def test_password_reauth_confirmation_validation_and_rate_limiting(self):
        self.client.force_login(self.volunteer)
        url = reverse('accounts:account_delete')

        # Missing/wrong confirmation phrase does NOT consume password rate-limit attempts
        bad_phrase = self.client.post(
            url,
            data={
                'current_password': 'StrongPassword123!',
                'confirmation_phrase': 'wrong phrase',
                'confirm_permanent_deletion': 'on',
            },
        )
        self.assertEqual(bad_phrase.status_code, 200)
        self.assertContains(bad_phrase, 'DELETE MY ACCOUNT')
        self.assertFalse(AuditLog.objects.filter(action='USER_ACCOUNT_DELETE_REAUTH_FAILED').exists())

        # Unchecked box rejected
        unchecked = self.client.post(
            url,
            data={
                'current_password': 'StrongPassword123!',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
            },
        )
        self.assertEqual(unchecked.status_code, 200)
        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)

        # Wrong password rejected & never logs plaintext password, and rate limits after 5 failures
        sentinel_bad_pw = 'SuperSecretWrongPass987!'
        for _ in range(5):
            fail_resp = self.client.post(
                url,
                data={
                    'current_password': sentinel_bad_pw,
                    'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                    'confirm_permanent_deletion': 'on',
                },
            )
            self.assertEqual(fail_resp.status_code, 200)
            self.assertContains(fail_resp, 'Incorrect current password.')

        for entry in AuditLog.objects.filter(actor=self.volunteer):
            self.assertNotIn(sentinel_bad_pw, f'{entry.details}|{entry.reason}|{entry.new_state}')

        # 6th attempt is rate-limited even with the CORRECT password!
        locked_resp = self.client.post(
            url,
            data={
                'current_password': 'StrongPassword123!',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
            },
        )
        self.assertEqual(locked_resp.status_code, 200)
        self.assertContains(locked_resp, 'Too many failed password confirmation attempts')
        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)

    def test_successful_password_deletion_anonymizes_logs_out_and_allows_email_reuse(self):
        vol_id = self.volunteer.id
        orig_email = self.volunteer.email
        self.client.force_login(self.volunteer)

        resp = self.client.post(
            reverse('accounts:account_delete'),
            data={
                'current_password': 'StrongPassword123!',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
            },
        )
        self.assertRedirects(resp, reverse('accounts:account_deleted'))

        confirm_page = self.client.get(reverse('accounts:account_deleted'))
        self.assertEqual(confirm_page.status_code, 200)
        self.assertContains(confirm_page, 'Account Deleted')
        self.assertNotContains(confirm_page, 'wf_volunteer')
        self.assertNotContains(confirm_page, orig_email)

        # Session invalidated immediately
        self.assertRedirects(
            self.client.get(reverse('accounts:profile')),
            f"{reverse('accounts:login')}?next={reverse('accounts:profile')}",
            fetch_redirect_response=False,
        )

        self.volunteer.refresh_from_db()
        self.assertTrue(self.volunteer.is_deleted)
        self.assertFalse(self.volunteer.is_active)
        self.assertEqual(self.volunteer.email, f'deleted+{vol_id}@anonymized.invalid')

        # Tombstone rejected by password login and password reset
        login_resp = self.client.post(
            reverse('accounts:login'),
            data={'username': 'wf_volunteer', 'password': 'StrongPassword123!'},
        )
        self.assertEqual(login_resp.status_code, 200)
        self.assertFalse(login_resp.wsgi_request.user.is_authenticated)

        mail.outbox.clear()
        self.client.post(reverse('accounts:password_reset'), data={'email': orig_email})
        self.assertEqual(len(mail.outbox), 0)

        # Released original email can register a brand-new account cleanly
        reg_resp = self.client.post(
            reverse('accounts:register'),
            data={
                'username': 'wf_volunteer_reborn',
                'email': orig_email,
                'first_name': 'Alice',
                'last_name': 'Reborn',
                'password1': 'BrandNewPass456!',
                'password2': 'BrandNewPass456!',
            },
        )
        self.assertEqual(reg_resp.status_code, 302)
        reborn = User.objects.get(username='wf_volunteer_reborn')
        self.assertNotEqual(reborn.id, vol_id)
        self.assertEqual(reborn.email, orig_email)
        self.assertFalse(reborn.is_deleted)

    def test_google_only_otp_workflow_works_with_2fa_disabled_and_enforces_expiry_attempts_single_use(self):
        self.client.force_login(self.google_user)
        mail.outbox.clear()

        # GET /profile/delete/otp/start/ must not be allowed
        self.assertEqual(self.client.get(reverse('accounts:account_delete_otp_start')).status_code, 405)

        # Start OTP challenge
        start_resp = self.client.post(reverse('accounts:account_delete_otp_start'))
        self.assertRedirects(start_resp, reverse('accounts:account_delete'))
        self.assertEqual(len(mail.outbox), 1)
        otp1 = _extract_otp_from_mail()

        # OTP value must not appear in templates or AuditLogs
        page = self.client.get(reverse('accounts:account_delete'))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, otp1)
        for entry in AuditLog.objects.filter(actor=self.google_user):
            self.assertNotIn(otp1, f'{entry.details}|{entry.reason}|{entry.new_state}')

        # Wrong OTP increments failed attempts and locks out at 5
        for idx in range(5):
            bad_otp_resp = self.client.post(
                reverse('accounts:account_delete'),
                data={
                    'otp_code': '000000' if otp1 != '000000' else '111111',
                    'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                    'confirm_permanent_deletion': 'on',
                },
            )
            self.assertEqual(bad_otp_resp.status_code, 200)
        self.assertContains(bad_otp_resp, 'Too many incorrect verification attempts')
        self.assertNotIn(PENDING_DELETE_OTP_SESSION_KEY, self.client.session)

        # Simulate expired challenge
        challenge2 = TwoFactorChallenge.objects.create(
            user=self.google_user,
            purpose=TwoFactorChallenge.Purpose.DELETE_ACCOUNT,
            salt='saltsaltsaltsalt',
            code_hash='deadbeef',
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        session = self.client.session
        session[PENDING_DELETE_OTP_SESSION_KEY] = {
            'user_id': self.google_user.id,
            'challenge_id': str(challenge2.id),
            'expires_at': timezone.now().timestamp() + 300,
        }
        session.save()
        expired_resp = self.client.post(
            reverse('accounts:account_delete'),
            data={
                'otp_code': '123456',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
            },
        )
        self.assertEqual(expired_resp.status_code, 200)
        self.assertNotIn(PENDING_DELETE_OTP_SESSION_KEY, self.client.session)

        # Issue a fresh OTP bypassing cooldown via existing timestamps
        TwoFactorChallenge.objects.filter(user=self.google_user).update(
            created_at=timezone.now() - timedelta(minutes=5)
        )
        mail.outbox.clear()
        self.client.post(reverse('accounts:account_delete_otp_start'))
        otp2 = _extract_otp_from_mail()
        challenge3_id = self.client.session[PENDING_DELETE_OTP_SESSION_KEY]['challenge_id']

        # Verify OTP cannot be reused if deletion aborts inside A6.3 after OTP verification
        blocked_eligibility = evaluate_account_deletion_eligibility(self.google_user)
        with mock.patch(
            'accounts.views.delete_and_anonymize_user_account',
            side_effect=AccountDeletionBlockedError(blocked_eligibility),
        ):
            raced = self.client.post(
                reverse('accounts:account_delete'),
                data={
                    'otp_code': otp2,
                    'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                    'confirm_permanent_deletion': 'on',
                },
            )
            self.assertEqual(raced.status_code, 200)

        self.assertNotIn(PENDING_DELETE_OTP_SESSION_KEY, self.client.session)
        c3 = TwoFactorChallenge.objects.get(pk=challenge3_id)
        self.assertIsNotNone(c3.consumed_at)

        # Attempting to replay the consumed session challenge fails
        session = self.client.session
        session[PENDING_DELETE_OTP_SESSION_KEY] = {
            'user_id': self.google_user.id,
            'challenge_id': str(challenge3_id),
            'expires_at': timezone.now().timestamp() + 300,
        }
        session.save()
        replay_resp = self.client.post(
            reverse('accounts:account_delete'),
            data={
                'otp_code': otp2,
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
            },
        )
        self.assertEqual(replay_resp.status_code, 200)
        self.google_user.refresh_from_db()
        self.assertFalse(self.google_user.is_deleted)

        # Issue final valid OTP and complete deletion
        TwoFactorChallenge.objects.filter(user=self.google_user).update(
            created_at=timezone.now() - timedelta(minutes=5)
        )
        mail.outbox.clear()
        self.client.post(reverse('accounts:account_delete_otp_start'))
        otp3 = _extract_otp_from_mail()

        done_resp = self.client.post(
            reverse('accounts:account_delete'),
            data={
                'otp_code': otp3,
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
            },
        )
        self.assertRedirects(done_resp, reverse('accounts:account_deleted'))
        self.google_user.refresh_from_db()
        self.assertTrue(self.google_user.is_deleted)
        self.assertEqual(SocialAccount.objects.filter(user=self.google_user).count(), 0)

        # Google OAuth with same sub & email no longer authenticates into deleted user; routes to fresh signup
        auth_user, outcome = authenticate_google_user(
            claims={'sub': 'google-sub-wf-999', 'email': 'wf_google_vol@example.com', 'email_verified': True}
        )
        self.assertIsNone(auth_user)
        self.assertEqual(outcome, 'needs_registration')

        fresh_google = register_google_volunteer(
            username='wf_google_reborn',
            claims={'sub': 'google-sub-wf-999', 'email': 'wf_google_vol@example.com', 'email_verified': True},
        )
        self.assertNotEqual(fresh_google.id, self.google_user.id)

    def test_google_only_unverified_email_rejected_for_deletion_otp(self):
        unverified_google = User.objects.create_user(
            username='wf_unver_google',
            email='wf_unver_google@example.com',
            password=None,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )
        unverified_google.set_unusable_password()
        unverified_google.save(update_fields=['password'])

        self.client.force_login(unverified_google)
        mail.outbox.clear()
        resp = self.client.post(reverse('accounts:account_delete_otp_start'))
        self.assertRedirects(resp, reverse('accounts:account_delete'))
        self.assertEqual(len(mail.outbox), 0)

        post_resp = self.client.post(
            reverse('accounts:account_delete'),
            data={
                'otp_code': '123456',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
            },
        )
        self.assertEqual(post_resp.status_code, 200)
        unverified_google.refresh_from_db()
        self.assertFalse(unverified_google.is_deleted)

    def test_eligibility_changing_after_preflight_blocks_deletion(self):
        self.client.force_login(self.volunteer)
        preflight = self.client.get(reverse('accounts:account_delete'))
        self.assertEqual(preflight.status_code, 200)
        self.assertContains(preflight, 'Eligible')

        # Simulate responsibility added after preflight page was loaded
        ev = Event.objects.create(
            title='Mid-Flight Event',
            location='Pier 1',
            start_date=self.today,
            end_date=self.today + timedelta(days=3),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        zone = Zone.objects.create(event=ev, name='Pier Zone', created_by=self.organizer)
        future_shift = Shift.objects.create(
            event=ev,
            zone=zone,
            title='Mid-Flight Shift',
            start_time=self.now + timedelta(hours=12),
            end_time=self.now + timedelta(hours=14),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        Signup.objects.create(
            volunteer=self.volunteer,
            shift=future_shift,
            status=Signup.Status.PENDING,
        )

        blocked_post = self.client.post(
            reverse('accounts:account_delete'),
            data={
                'current_password': 'StrongPassword123!',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
            },
        )
        self.assertEqual(blocked_post.status_code, 200)
        self.assertContains(blocked_post, 'Mid-Flight Shift')
        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)

    def test_csrf_enforced_and_in_flight_password_reset_token_rejects_tombstone(self):
        # 1. CSRF check on account deletion POST
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.volunteer)
        csrf_resp = csrf_client.post(
            reverse('accounts:account_delete'),
            data={
                'current_password': 'StrongPassword123!',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
            },
        )
        self.assertEqual(csrf_resp.status_code, 403)
        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)

        # 2. Pre-deletion password reset link rejects user once deleted
        uidb64 = urlsafe_base64_encode(force_bytes(self.volunteer.pk))
        token = default_token_generator.make_token(self.volunteer)

        self.client.force_login(self.volunteer)
        self.client.post(
            reverse('accounts:account_delete'),
            data={
                'current_password': 'StrongPassword123!',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
            },
        )
        self.volunteer.refresh_from_db()
        self.assertTrue(self.volunteer.is_deleted)

        reset_resp = self.client.get(
            reverse('accounts:password_reset_confirm', args=[uidb64, token]),
            follow=True,
        )
        self.assertEqual(reset_resp.status_code, 200)
        self.assertContains(reset_resp, 'invalid', status_code=200)
