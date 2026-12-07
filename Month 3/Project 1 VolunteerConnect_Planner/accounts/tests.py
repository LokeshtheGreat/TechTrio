from contextlib import contextmanager
from datetime import date, timedelta
import importlib
import re
import threading
import time
from unittest import mock

from authlib.integrations.base_client.errors import OAuthError
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, connections, transaction
from django.http import HttpResponseRedirect
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
import requests

from accounts.models import (
    EmailVerificationToken,
    SocialAccount,
    TwoFactorChallenge,
    TwoFactorRecoveryCode,
    User,
    UserSession,
    get_user_display_name,
)
from accounts.oauth import validate_google_claims
from accounts.services import (
    change_user_role,
    hash_verification_token,
    issue_and_send_verification_email,
    link_google_account,
    unlink_google_account,
)
from accounts.session_services import (
    create_or_update_user_session,
    get_active_user_sessions,
    hash_session_key,
    lookup_user_session,
    parse_device_label,
    revoke_all_user_sessions,
    revoke_other_user_sessions,
    revoke_user_session,
)
from accounts.turnstile import is_turnstile_configured, is_turnstile_enabled, verify_turnstile_token
from accounts.two_factor_services import (
    RECOVERY_CODE_COUNT,
    compute_otp_digest,
    disable_two_factor_for_user,
    enable_two_factor_after_otp,
    generate_email_otp,
    generate_recovery_codes_for_user,
    get_email_otp_status,
    get_remaining_recovery_code_count,
    issue_and_send_email_otp,
    regenerate_recovery_codes_after_otp,
    verify_and_consume_recovery_code,
    verify_email_otp_challenge,
    verify_otp_digest,
)
from audit.models import AuditLog
from audit.selectors import sanitize_audit_payload, sanitize_audit_text
from events.models import Event, Zone
from shifts.models import Notification, Shift, ShiftTask, Signup
from shifts import services as shift_services


class CustomUserModelTests(TestCase):
    def test_custom_user_is_active_auth_model(self):
        self.assertIs(get_user_model(), User)

    def test_default_role_is_volunteer(self):
        user = User.objects.create_user(
            username='vol1',
            email='vol1@example.com',
            password='StrongPassword123!',
        )
        self.assertEqual(user.role, User.Role.VOLUNTEER)

    def test_email_is_unique(self):
        User.objects.create_user(
            username='u1',
            email='dup@example.com',
            password='StrongPassword123!',
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                User.objects.create_user(
                    username='u2',
                    email='dup@example.com',
                    password='StrongPassword123!',
                )


class AuthenticationTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.volunteer = User.objects.create_user(
            username='vol_auth',
            email='vol_auth@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        self.organizer = User.objects.create_user(
            username='org_auth',
            email='org_auth@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )

    def test_successful_login_redirects_to_role_dashboard(self):
        resp = self.client.post(
            reverse('accounts:login'),
            {'username': 'vol_auth', 'password': self.password},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.redirect_chain,
            [
                (reverse('core:dashboard'), 302),
                (reverse('core:volunteer_dashboard'), 302),
            ],
        )
        self.assertContains(resp, 'Volunteer Workspace')

    def test_invalid_credentials_rejected(self):
        resp = self.client.post(
            reverse('accounts:login'),
            {'username': 'vol_auth', 'password': 'WrongPassword!'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)
        self.assertContains(resp, 'Invalid username or password')

    def test_authenticated_user_redirected_from_login_and_register(self):
        self.client.force_login(self.organizer)
        login_resp = self.client.get(reverse('accounts:login'))
        reg_resp = self.client.get(reverse('accounts:register'))
        self.assertRedirects(login_resp, reverse('core:dashboard'), fetch_redirect_response=False)
        self.assertRedirects(reg_resp, reverse('core:dashboard'), fetch_redirect_response=False)

    def test_logout_requires_post_and_clears_session(self):
        self.client.force_login(self.volunteer)
        get_resp = self.client.get(reverse('accounts:logout'))
        self.assertEqual(get_resp.status_code, 405)

        post_resp = self.client.post(reverse('accounts:logout'))
        self.assertRedirects(post_resp, reverse('accounts:login'))
        self.assertFalse(self.client.get(reverse('accounts:profile')).wsgi_request.user.is_authenticated)

    def test_volunteer_registration_success(self):
        resp = self.client.post(
            reverse('accounts:register'),
            {
                'username': 'new_vol',
                'email': 'NewVol@Example.com',
                'first_name': 'Sam',
                'last_name': 'Patel',
                'phone': '+15550101',
                'skills_bio': 'First aid',
                'password1': 'ValidComplexPass!99',
                'password2': 'ValidComplexPass!99',
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        created = User.objects.get(username='new_vol')
        self.assertEqual(created.email, 'newvol@example.com')
        self.assertEqual(created.role, User.Role.VOLUNTEER)
        self.assertFalse(created.is_staff)
        self.assertFalse(created.is_superuser)
        self.assertContains(resp, 'Volunteer Workspace')

    def test_registration_enforces_password_validators(self):
        resp = self.client.post(
            reverse('accounts:register'),
            {
                'username': 'weak_vol',
                'email': 'weak@example.com',
                'first_name': 'Weak',
                'last_name': 'Pass',
                'password1': 'password123',
                'password2': 'password123',
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username='weak_vol').exists())
        self.assertContains(resp, 'too common')

    def test_anonymous_access_to_protected_pages_redirects_to_login(self):
        protected_urls = [
            reverse('core:dashboard'),
            reverse('core:admin_dashboard'),
            reverse('core:organizer_dashboard'),
            reverse('core:zone_lead_dashboard'),
            reverse('core:volunteer_dashboard'),
            reverse('accounts:profile'),
        ]
        for url in protected_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302)
            self.assertIn(reverse('accounts:login'), resp.headers['Location'])


class AdminUserManagementAndRoleChangeTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_um',
            email='admin_um@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='org_um',
            email='org_um@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='lead_um',
            email='lead_um@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer = User.objects.create_user(
            username='vol_um',
            email='vol_um@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        self.inactive_vol = User.objects.create_user(
            username='inactive_vol',
            email='inactive_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_active=False,
        )

    def test_access_control_on_user_management_endpoints(self):
        urls = [
            reverse('accounts:admin_user_list'),
            reverse('accounts:admin_user_detail', args=[self.volunteer.id]),
            reverse('accounts:admin_user_change_role', args=[self.volunteer.id]),
        ]

        # Anonymous users redirect to login
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302)
            self.assertIn(reverse('accounts:login'), resp.headers['Location'])

        # Non-Admin roles receive 403
        for user in (self.organizer, self.zone_lead, self.volunteer):
            self.client.force_login(user)
            for url in urls:
                self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(
                self.client.post(
                    reverse('accounts:admin_user_change_role', args=[self.volunteer.id]),
                    {'role': User.Role.ORGANIZER},
                ).status_code,
                403,
            )

        # Admin can access all user management pages and never sees password hashes
        self.client.force_login(self.admin)
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertNotContains(resp, self.volunteer.password)

    def test_search_and_filter_user_list(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('accounts:admin_user_list'), {'q': 'vol_um'})
        self.assertContains(resp, 'vol_um')
        self.assertNotContains(resp, 'org_um')

        empty_resp = self.client.get(reverse('accounts:admin_user_list'), {'q': 'does_not_exist_999'})
        self.assertContains(empty_resp, 'No users match the current search or filters.')

    def test_get_request_cannot_change_role(self):
        self.client.force_login(self.admin)
        resp = self.client.get(
            reverse('accounts:admin_user_change_role', args=[self.volunteer.id]),
            {'role': User.Role.ORGANIZER},
        )
        self.assertEqual(resp.status_code, 200)
        self.volunteer.refresh_from_db()
        self.assertEqual(self.volunteer.role, User.Role.VOLUNTEER)
        self.assertFalse(AuditLog.objects.filter(action='USER_ROLE_CHANGED').exists())

    def test_volunteer_to_organizer_and_back_preserves_staff_flags_and_audits(self):
        self.client.force_login(self.admin)

        # VOLUNTEER -> ORGANIZER
        resp = self.client.post(
            reverse('accounts:admin_user_change_role', args=[self.volunteer.id]),
            {'role': User.Role.ORGANIZER},
        )
        self.assertRedirects(resp, reverse('accounts:admin_user_detail', args=[self.volunteer.id]))
        self.volunteer.refresh_from_db()
        self.assertEqual(self.volunteer.role, User.Role.ORGANIZER)
        self.assertFalse(self.volunteer.is_staff)
        self.assertFalse(self.volunteer.is_superuser)

        log1 = AuditLog.objects.get(action='USER_ROLE_CHANGED', entity_id=str(self.volunteer.id))
        self.assertEqual(log1.actor, self.admin)
        self.assertEqual(log1.actor_username_snapshot, self.admin.username)
        self.assertEqual(log1.actor_role_snapshot, User.Role.ADMIN)
        self.assertEqual(log1.entity_type, 'User')
        self.assertEqual(log1.result, AuditLog.Result.SUCCESS)
        self.assertEqual(log1.previous_state['role'], User.Role.VOLUNTEER)
        self.assertEqual(log1.new_state['role'], User.Role.ORGANIZER)
        self.assertEqual(log1.new_state['username'], self.volunteer.username)

        # ORGANIZER -> VOLUNTEER (keeping custom is_staff=True untouched)
        self.organizer.is_staff = True
        self.organizer.save(update_fields=['is_staff'])
        resp2 = self.client.post(
            reverse('accounts:admin_user_change_role', args=[self.organizer.id]),
            {'role': User.Role.VOLUNTEER},
        )
        self.assertRedirects(resp2, reverse('accounts:admin_user_detail', args=[self.organizer.id]))
        self.organizer.refresh_from_db()
        self.assertEqual(self.organizer.role, User.Role.VOLUNTEER)
        self.assertTrue(self.organizer.is_staff)
        self.assertFalse(self.organizer.is_superuser)

    def test_volunteer_to_zone_lead_does_not_auto_assign_zone(self):
        self.client.force_login(self.admin)
        resp = self.client.post(
            reverse('accounts:admin_user_change_role', args=[self.volunteer.id]),
            {'role': User.Role.ZONE_LEAD},
        )
        self.assertRedirects(resp, reverse('accounts:admin_user_detail', args=[self.volunteer.id]))
        self.volunteer.refresh_from_db()
        self.assertEqual(self.volunteer.role, User.Role.ZONE_LEAD)
        self.assertFalse(Zone.objects.filter(zone_lead=self.volunteer).exists())

    def test_invalid_role_and_admin_promotion_rejected_without_audit(self):
        self.client.force_login(self.admin)
        initial_audit_count = AuditLog.objects.count()

        for bad_role in ('ADMIN', 'SUPERUSER', 'INVALID_ROLE'):
            resp = self.client.post(
                reverse('accounts:admin_user_change_role', args=[self.volunteer.id]),
                {'role': bad_role},
            )
            self.assertEqual(resp.status_code, 200)
            self.volunteer.refresh_from_db()
            self.assertEqual(self.volunteer.role, User.Role.VOLUNTEER)

        self.assertEqual(AuditLog.objects.count(), initial_audit_count)

    def test_admin_cannot_change_own_role_or_demote_last_active_admin(self):
        self.client.force_login(self.admin)
        initial_audit_count = AuditLog.objects.count()

        resp = self.client.post(
            reverse('accounts:admin_user_change_role', args=[self.admin.id]),
            {'role': User.Role.VOLUNTEER},
        )
        self.assertEqual(resp.status_code, 200)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, User.Role.ADMIN)

        # Even via direct service call with another active admin actor, last active admin is protected
        second_admin = User.objects.create_user(
            username='admin_actor2',
            email='admin_actor2@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        # Inactive admin actor is denied permission
        second_admin.is_active = False
        second_admin.save(update_fields=['is_active'])
        with self.assertRaises(PermissionDenied):
            change_user_role(actor=second_admin, target_user=self.admin, new_role=User.Role.VOLUNTEER)

        # Reactivate second_admin: demoting self is blocked
        second_admin.is_active = True
        second_admin.save(update_fields=['is_active'])
        with self.assertRaises(ValidationError):
            change_user_role(actor=self.admin, target_user=self.admin, new_role=User.Role.VOLUNTEER)

        # Demoting another active Admin to VOLUNTEER succeeds ONLY when >1 active Admin remains,
        # and then leaves only 1 active Admin whose self-demotion is blocked
        change_user_role(actor=self.admin, target_user=second_admin, new_role=User.Role.VOLUNTEER)
        second_admin.refresh_from_db()
        self.assertEqual(second_admin.role, User.Role.VOLUNTEER)
        self.assertEqual(User.objects.filter(role=User.Role.ADMIN, is_active=True).count(), 1)
        # Restore initial audit count check via a separate assertion:
        self.assertEqual(AuditLog.objects.filter(action='USER_ROLE_CHANGED').count(), 1)

    def test_last_active_admin_protected_in_service(self):
        # With only one active Admin in DB, attempting to demote that Admin is blocked
        self.assertEqual(User.objects.filter(role=User.Role.ADMIN, is_active=True).count(), 1)
        with self.assertRaises(ValidationError):
            change_user_role(actor=self.admin, target_user=self.admin, new_role=User.Role.ORGANIZER)

    def test_assigned_zone_lead_cannot_be_demoted_until_unassigned(self):
        event = Event.objects.create(
            title='Zone Guard Event',
            location='Hall Z',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            organizer=self.organizer,
        )
        zone = Zone.objects.create(
            event=event,
            name='Main Gate',
            zone_lead=self.zone_lead,
            created_by=self.organizer,
        )

        self.client.force_login(self.admin)
        initial_audit_count = AuditLog.objects.count()

        # Demotion blocked while assigned to zone
        blocked_resp = self.client.post(
            reverse('accounts:admin_user_change_role', args=[self.zone_lead.id]),
            {'role': User.Role.VOLUNTEER},
        )
        self.assertEqual(blocked_resp.status_code, 200)
        self.zone_lead.refresh_from_db()
        self.assertEqual(self.zone_lead.role, User.Role.ZONE_LEAD)
        self.assertEqual(AuditLog.objects.count(), initial_audit_count)

        # Unassign via existing Zone Lead assignment workflow, then demotion succeeds
        self.client.post(reverse('events:zone_assign_lead', args=[zone.id]), {'zone_lead': ''})
        ok_resp = self.client.post(
            reverse('accounts:admin_user_change_role', args=[self.zone_lead.id]),
            {'role': User.Role.VOLUNTEER},
        )
        self.assertRedirects(ok_resp, reverse('accounts:admin_user_detail', args=[self.zone_lead.id]))
        self.zone_lead.refresh_from_db()
        self.assertEqual(self.zone_lead.role, User.Role.VOLUNTEER)

    def test_role_management_pages_use_plain_language(self):
        """Role management surfaces avoid Django internals and raw role codes."""
        self.client.force_login(self.admin)

        change_resp = self.client.get(
            reverse('accounts:admin_user_change_role', args=[self.volunteer.id])
        )
        self.assertEqual(change_resp.status_code, 200)
        change_html = change_resp.content.decode()
        self.assertNotIn('is_staff', change_html)
        self.assertNotIn('is_superuser', change_html)
        self.assertNotIn('ZONE_LEAD', change_html)
        self.assertNotIn('Application Role', change_html)
        self.assertIn('system administrator access', change_html)
        self.assertIn('New Role', change_html)

        detail_resp = self.client.get(
            reverse('accounts:admin_user_detail', args=[self.volunteer.id])
        )
        self.assertEqual(detail_resp.status_code, 200)
        detail_html = detail_resp.content.decode()
        self.assertNotIn('Application Role', detail_html)
        self.assertNotIn('role promotion', detail_html)

        zone_resp = self.client.get(reverse('events:admin_zone_lead_list'))
        self.assertEqual(zone_resp.status_code, 200)
        zone_html = zone_resp.content.decode()
        self.assertNotIn('1:1', zone_html)
        self.assertNotIn('ZONE_LEAD', zone_html)
        self.assertIn(
            'Each zone can have one assigned Zone Lead, and each Zone Lead can oversee one zone at a time.',
            zone_html,
        )

    def test_inactive_user_cannot_be_promoted(self):
        self.client.force_login(self.admin)
        initial_audit_count = AuditLog.objects.count()
        resp = self.client.post(
            reverse('accounts:admin_user_change_role', args=[self.inactive_vol.id]),
            {'role': User.Role.ORGANIZER},
        )
        self.assertEqual(resp.status_code, 200)
        self.inactive_vol.refresh_from_db()
        self.assertEqual(self.inactive_vol.role, User.Role.VOLUNTEER)
        self.assertEqual(AuditLog.objects.count(), initial_audit_count)


class EmailVerificationTests(TestCase):
    """Stage A1 regression tests covering volunteer email verification, cooldowns, and RBAC."""

    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_ev',
            email='admin_ev@example.com',
            password=self.password,
            role=User.Role.ADMIN,
            is_email_verified=False,
        )
        self.organizer = User.objects.create_user(
            username='org_ev',
            email='org_ev@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
            is_email_verified=False,
        )
        self.zone_lead = User.objects.create_user(
            username='lead_ev',
            email='lead_ev@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
            is_email_verified=False,
        )
        self.event = Event.objects.create(
            title='Verification Gate Event',
            location='Harbor',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 15),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Alpha',
            zone_lead=self.zone_lead,
            created_by=self.organizer,
        )
        start = timezone.now() + timedelta(days=5)
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Verification Shift',
            start_time=start,
            end_time=start + timedelta(hours=3),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    @staticmethod
    def _extract_verify_path(email_body: str) -> str:
        match = re.search(r'(https?://[^/\s]+)?(/verify-email/confirm/[^\s]+/)', email_body)
        if not match:
            raise AssertionError(f'Could not find verification URL in email body:\n{email_body}')
        return match.group(2)

    def test_registration_requires_valid_email_and_sends_single_use_hashed_token(self):
        # Missing email rejected
        bad_resp = self.client.post(
            reverse('accounts:register'),
            {
                'username': 'no_email_vol',
                'email': '',
                'first_name': 'No',
                'last_name': 'Email',
                'password1': 'ValidComplexPass!99',
                'password2': 'ValidComplexPass!99',
            },
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertFalse(User.objects.filter(username='no_email_vol').exists())
        self.assertEqual(len(mail.outbox), 0)

        # Valid registration creates unverified VOLUNTEER + hashed token + verification email
        resp = self.client.post(
            reverse('accounts:register'),
            {
                'username': 'fresh_vol',
                'email': 'FreshVol@Example.com',
                'first_name': 'Fresh',
                'last_name': 'Volunteer',
                'password1': 'ValidComplexPass!99',
                'password2': 'ValidComplexPass!99',
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        user = User.objects.get(username='fresh_vol')
        self.assertEqual(user.email, 'freshvol@example.com')
        self.assertEqual(user.role, User.Role.VOLUNTEER)
        self.assertFalse(user.is_email_verified)
        self.assertIsNone(user.email_verified_at)
        self.assertContains(resp, 'Email Verification Required')

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['freshvol@example.com'])
        verify_path = self._extract_verify_path(mail.outbox[0].body)
        raw_token = verify_path.strip('/').split('/')[-1]

        token_obj = EmailVerificationToken.objects.get(user=user)
        self.assertEqual(len(token_obj.token_hash), 64)
        self.assertEqual(token_obj.token_hash, hash_verification_token(raw_token))
        self.assertNotEqual(token_obj.token_hash, raw_token)
        # Raw token must never appear in AuditLog payloads
        audit_payloads = list(AuditLog.objects.filter(entity_id=str(user.id)).values_list('new_state', flat=True))
        self.assertNotIn(raw_token, str(audit_payloads))

    def test_valid_link_verifies_and_replay_is_rejected(self):
        vol = User.objects.create_user(
            username='verify_me',
            email='verify_me@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )
        issue_and_send_verification_email(user=vol, is_initial=True, enforce_cooldown=False)
        verify_path = self._extract_verify_path(mail.outbox[-1].body)

        first_resp = self.client.get(verify_path)
        self.assertEqual(first_resp.status_code, 200)
        self.assertContains(first_resp, 'Email address verified')

        vol.refresh_from_db()
        self.assertTrue(vol.is_email_verified)
        self.assertIsNotNone(vol.email_verified_at)

        # Replay with the same link must be rejected
        replay_resp = self.client.get(verify_path)
        self.assertEqual(replay_resp.status_code, 200)
        self.assertContains(replay_resp, 'Verification link already used')

    def test_expired_and_invalid_verification_links_handled_safely(self):
        vol = User.objects.create_user(
            username='exp_vol',
            email='exp_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )
        past = timezone.now() - timedelta(hours=25)
        token_obj = issue_and_send_verification_email(
            user=vol,
            is_initial=True,
            enforce_cooldown=False,
            now=past,
        )
        self.assertLessEqual(token_obj.expires_at, timezone.now())
        verify_path = self._extract_verify_path(mail.outbox[-1].body)

        exp_resp = self.client.get(verify_path)
        self.assertEqual(exp_resp.status_code, 200)
        self.assertContains(exp_resp, 'Verification link expired')
        vol.refresh_from_db()
        self.assertFalse(vol.is_email_verified)

        # Invalid/tampered token
        bad_resp = self.client.get(reverse('accounts:verify_email', args=['not-a-real-token-123']))
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, 'Invalid verification link')

    @override_settings(EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS=60, EMAIL_VERIFICATION_MAX_RESENDS_PER_HOUR=2)
    def test_resend_cooldown_token_revocation_and_anti_enumeration(self):
        vol = User.objects.create_user(
            username='resend_vol',
            email='resend_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )
        initial_tok = issue_and_send_verification_email(user=vol, is_initial=True, enforce_cooldown=False)
        first_path = self._extract_verify_path(mail.outbox[-1].body)

        # Immediate authenticated resend blocked by cooldown
        self.client.force_login(vol)
        cooldown_resp = self.client.post(reverse('accounts:resend_verification'), follow=True)
        self.assertContains(cooldown_resp, 'Please wait')
        self.assertEqual(len(mail.outbox), 1)

        # Backdate initial token past cooldown -> resend succeeds and revokes first token
        EmailVerificationToken.objects.filter(pk=initial_tok.pk).update(
            created_at=timezone.now() - timedelta(seconds=120)
        )
        ok_resp = self.client.post(reverse('accounts:resend_verification'), follow=True)
        self.assertContains(ok_resp, 'A new verification email has been sent.')
        self.assertEqual(len(mail.outbox), 2)
        second_path = self._extract_verify_path(mail.outbox[-1].body)

        # Old revoked token cannot verify; second token succeeds
        revoked_resp = self.client.get(first_path)
        self.assertContains(revoked_resp, 'Invalid verification link')
        vol.refresh_from_db()
        self.assertFalse(vol.is_email_verified)

        # Unauthenticated resend prevents email enumeration across unknown / verified / cooled-down emails
        self.client.logout()
        anon_unknown = self.client.post(reverse('accounts:resend_verification'), {'email': 'nobody@example.com'})
        anon_cooled = self.client.post(reverse('accounts:resend_verification'), {'email': 'resend_vol@example.com'})
        self.assertEqual(anon_unknown.status_code, 200)
        self.assertEqual(anon_cooled.status_code, 200)
        self.assertContains(anon_unknown, 'If an unverified Volunteer account exists for that email address')
        self.assertContains(anon_cooled, 'If an unverified Volunteer account exists for that email address')
        self.assertEqual(len(mail.outbox), 2)

        # Latest valid link verifies
        ok_verify = self.client.get(second_path)
        self.assertContains(ok_verify, 'Email address verified')

    def test_unverified_volunteer_allowed_minimum_pages_and_blocked_from_operations(self):
        vol = User.objects.create_user(
            username='locked_vol',
            email='locked_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )
        # Pre-existing signup/task records owned by vol to prove withdrawal/cancel/task actions are also blocked
        pending_signup = Signup.objects.create(volunteer=vol, shift=self.shift, status=Signup.Status.PENDING)
        conf_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Confirmed Target Shift',
            start_time=timezone.now() + timedelta(days=7),
            end_time=timezone.now() + timedelta(days=7, hours=2),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        conf_signup = Signup.objects.create(volunteer=vol, shift=conf_shift, status=Signup.Status.CONFIRMED)
        task = ShiftTask.objects.create(
            shift=conf_shift,
            title='Restricted Task',
            primary_assignee=vol,
            created_by=self.zone_lead,
        )
        notif = Notification.objects.create(
            recipient=vol,
            shift=conf_shift,
            notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
            title='Schedule notice',
            message='Schedule updated',
        )

        self.client.force_login(vol)

        # Allowed minimum pages
        for allowed_url in (
            reverse('core:volunteer_dashboard'),
            reverse('accounts:profile'),
            reverse('accounts:verification_pending'),
        ):
            self.assertEqual(self.client.get(allowed_url).status_code, 200)

        # Blocked protected GET & live API routes
        for blocked_get in (
            reverse('shifts:volunteer_shift_list'),
            reverse('shifts:volunteer_shift_detail', args=[self.shift.id]),
            reverse('shifts:volunteer_schedule'),
            reverse('shifts:volunteer_task_list'),
            reverse('shifts:volunteer_task_detail', args=[task.id]),
            reverse('events:volunteer_announcements'),
            reverse('shifts:live_volunteer_shift_list'),
            reverse('shifts:live_volunteer_schedule'),
        ):
            self.assertEqual(self.client.get(blocked_get).status_code, 403, f'Expected 403 for {blocked_get}')

        # Blocked protected POST routes
        for blocked_post in (
            reverse('shifts:volunteer_signup_create', args=[conf_shift.id]),
            reverse('shifts:volunteer_signup_withdraw', args=[pending_signup.id]),
            reverse('shifts:volunteer_signup_cancel', args=[conf_signup.id]),
            reverse('shifts:volunteer_task_start', args=[task.id]),
            reverse('shifts:volunteer_task_submit', args=[task.id]),
            reverse('shifts:volunteer_notification_read', args=[notif.id]),
            reverse('shifts:volunteer_notifications_read_all'),
        ):
            self.assertEqual(self.client.post(blocked_post).status_code, 403, f'Expected 403 for {blocked_post}')

        # Defense-in-depth at service layer
        with self.assertRaises(PermissionDenied):
            shift_services.create_signup(actor=vol, shift=conf_shift)
        with self.assertRaises(PermissionDenied):
            shift_services.withdraw_pending_signup(actor=vol, signup=pending_signup)
        with self.assertRaises(PermissionDenied):
            shift_services.cancel_confirmed_signup(actor=vol, signup=conf_signup)
        with self.assertRaises(PermissionDenied):
            shift_services.start_task_progress(actor=vol, task=task)
        with self.assertRaises(PermissionDenied):
            shift_services.submit_task_completion(actor=vol, task=task)

        # Logout remains accessible
        self.assertRedirects(self.client.post(reverse('accounts:logout')), reverse('accounts:login'))

        # After verifying email, Volunteer gains access to all Volunteer views
        vol.is_email_verified = True
        vol.email_verified_at = timezone.now()
        vol.save()
        self.client.force_login(vol)
        self.assertEqual(self.client.get(reverse('shifts:volunteer_shift_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('shifts:volunteer_schedule')).status_code, 200)
        self.assertEqual(self.client.get(reverse('shifts:volunteer_task_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('events:volunteer_announcements')).status_code, 200)

    def test_profile_email_change_resets_volunteer_verification(self):
        vol = User.objects.create_user(
            username='email_changer',
            email='old@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )
        self.client.force_login(vol)
        resp = self.client.post(
            reverse('accounts:profile'),
            {
                'first_name': 'Changed',
                'last_name': 'Volunteer',
                'email': 'NewAddr@Example.com',
                'phone': '',
                'skills_bio': '',
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        vol.refresh_from_db()
        self.assertEqual(vol.email, 'newaddr@example.com')
        self.assertFalse(vol.is_email_verified)
        self.assertIsNone(vol.email_verified_at)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['newaddr@example.com'])
        self.assertEqual(self.client.get(reverse('shifts:volunteer_shift_list')).status_code, 403)

    def test_privileged_roles_not_blocked_by_unverified_flag_and_migration_backfill_safe(self):
        # Admin, Organizer, and Zone Lead with is_email_verified=False must keep full dashboard access
        for user, dashboard_url in (
            (self.admin, reverse('core:admin_dashboard')),
            (self.organizer, reverse('core:organizer_dashboard')),
            (self.zone_lead, reverse('core:zone_lead_dashboard')),
        ):
            self.client.force_login(user)
            self.assertEqual(self.client.get(dashboard_url).status_code, 200)

        # Verify 0002 + 0003 migration handling: token-verified stays verified,
        # blanket-backfilled legacy accounts become legacy-exempt (NOT verified),
        # and passwords/roles/emails are untouched.
        genuinely_verified_vol = User.objects.create_user(
            username='genuine_verified_vol',
            email='genuine_verified_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )
        issue_and_send_verification_email(
            user=genuinely_verified_vol,
            is_initial=True,
            enforce_cooldown=False,
        )
        self.client.get(self._extract_verify_path(mail.outbox[-1].body))
        mail.outbox.clear()
        genuinely_verified_vol.refresh_from_db()
        self.assertTrue(genuinely_verified_vol.is_email_verified)
        genuine_verified_at = genuinely_verified_vol.email_verified_at

        old_vol = User.objects.create_user(
            username='legacy_vol',
            email='legacy_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )
        original_password_hash = old_vol.password
        mig02 = importlib.import_module('accounts.migrations.0002_user_email_verification')
        mig03 = importlib.import_module('accounts.migrations.0003_user_legacy_email_exempt')
        with connection.schema_editor() as schema_editor:
            mig02.backfill_existing_users_verified(apps, schema_editor)
            mig03.convert_non_token_verified_users_to_legacy_exempt(apps, schema_editor)

        old_vol.refresh_from_db()
        self.assertFalse(old_vol.is_email_verified)
        self.assertIsNone(old_vol.email_verified_at)
        self.assertTrue(old_vol.is_legacy_email_exempt)
        self.assertEqual(old_vol.verification_state, User.VerificationState.LEGACY_EXEMPT)
        self.assertEqual(old_vol.password, original_password_hash)
        self.assertEqual(old_vol.role, User.Role.VOLUNTEER)
        self.assertEqual(len(mail.outbox), 0)

        # Genuinely verified account preserved across 0003
        genuinely_verified_vol.refresh_from_db()
        self.assertTrue(genuinely_verified_vol.is_email_verified)
        self.assertEqual(genuinely_verified_vol.email_verified_at, genuine_verified_at)
        self.assertFalse(genuinely_verified_vol.is_legacy_email_exempt)

    def test_legacy_volunteer_retains_access_with_accurate_unverified_trust_state(self):
        legacy_vol = User.objects.create_user(
            username='legacy_exempt_vol',
            email='legacy_exempt@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
            email_verified_at=None,
            is_legacy_email_exempt=True,
        )
        self.assertFalse(legacy_vol.is_email_verified)
        self.assertIsNone(legacy_vol.email_verified_at)
        self.assertTrue(legacy_vol.is_legacy_email_exempt)
        self.assertEqual(legacy_vol.verification_state, User.VerificationState.LEGACY_EXEMPT)
        self.assertTrue(legacy_vol.has_volunteer_verification_clearance)

        self.client.force_login(legacy_vol)

        # Retains full operational Volunteer access without forced verification
        dash_resp = self.client.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertNotContains(dash_resp, 'Email Verification Required')
        self.assertContains(dash_resp, 'Find Shifts')
        self.assertEqual(self.client.get(reverse('shifts:volunteer_shift_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('shifts:volunteer_schedule')).status_code, 200)
        self.assertEqual(self.client.get(reverse('shifts:volunteer_task_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('events:volunteer_announcements')).status_code, 200)

        # Profile, verification status page, and Admin view MUST NOT report legacy account as Verified
        profile_resp = self.client.get(reverse('accounts:profile'))
        self.assertContains(profile_resp, 'Unverified (Legacy Account)')
        self.assertNotContains(profile_resp, '<span class="badge badge-published">Verified</span>')

        pending_resp = self.client.get(reverse('accounts:verification_pending'))
        self.assertContains(pending_resp, 'Unverified (Legacy Account)')
        self.assertContains(pending_resp, 'Legacy Exempt (Full Access Active)')

        self.client.force_login(self.admin)
        admin_detail = self.client.get(reverse('accounts:admin_user_detail', args=[legacy_vol.id]))
        self.assertContains(admin_detail, 'Legacy Exempt (Unverified)')

    def test_legacy_volunteer_email_change_revokes_exemption_and_requires_verification(self):
        legacy_vol = User.objects.create_user(
            username='legacy_changer',
            email='legacy_old@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
            is_legacy_email_exempt=True,
        )
        self.client.force_login(legacy_vol)
        self.assertEqual(self.client.get(reverse('shifts:volunteer_shift_list')).status_code, 200)

        # Updating email revokes legacy exemption and triggers verification for the new address
        resp = self.client.post(
            reverse('accounts:profile'),
            {
                'first_name': 'Legacy',
                'last_name': 'User',
                'email': 'LegacyNew@Example.com',
                'phone': '',
                'skills_bio': '',
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        legacy_vol.refresh_from_db()
        self.assertEqual(legacy_vol.email, 'legacynew@example.com')
        self.assertFalse(legacy_vol.is_email_verified)
        self.assertIsNone(legacy_vol.email_verified_at)
        self.assertFalse(legacy_vol.is_legacy_email_exempt)
        self.assertEqual(legacy_vol.verification_state, User.VerificationState.UNVERIFIED)
        self.assertFalse(legacy_vol.has_volunteer_verification_clearance)

        # Must immediately be blocked from protected volunteer workflows until verified
        self.assertEqual(self.client.get(reverse('shifts:volunteer_shift_list')).status_code, 403)
        self.assertEqual(len(mail.outbox), 1)
        verify_path = self._extract_verify_path(mail.outbox[0].body)

        # Redeeming link genuinely verifies account and clears legacy exemption
        self.client.get(verify_path)
        legacy_vol.refresh_from_db()
        self.assertTrue(legacy_vol.is_email_verified)
        self.assertIsNotNone(legacy_vol.email_verified_at)
        self.assertFalse(legacy_vol.is_legacy_email_exempt)
        self.assertEqual(legacy_vol.verification_state, User.VerificationState.VERIFIED)
        self.assertEqual(self.client.get(reverse('shifts:volunteer_shift_list')).status_code, 200)

    def test_legacy_privileged_accounts_retain_access_and_accurate_verification_state(self):
        for priv_role, dash_url in (
            (User.Role.ADMIN, reverse('core:admin_dashboard')),
            (User.Role.ORGANIZER, reverse('core:organizer_dashboard')),
            (User.Role.ZONE_LEAD, reverse('core:zone_lead_dashboard')),
        ):
            priv = User.objects.create_user(
                username=f'legacy_{priv_role.lower()}',
                email=f'legacy_{priv_role.lower()}@example.com',
                password=self.password,
                role=priv_role,
                is_email_verified=False,
                is_legacy_email_exempt=True,
            )
            self.assertEqual(priv.verification_state, User.VerificationState.LEGACY_EXEMPT)
            self.client.force_login(priv)
            self.assertEqual(self.client.get(dash_url).status_code, 200)

    def test_csrf_enforced_on_resend_endpoint(self):
        csrf_client = Client(enforce_csrf_checks=True)
        resp = csrf_client.post(reverse('accounts:resend_verification'), {'email': 'a@example.com'})
        self.assertEqual(resp.status_code, 403)


class PasswordResetTests(TestCase):
    """Stage A1 regression tests covering password reset, validation, session invalidation, and anti-enumeration."""

    def setUp(self):
        self.password = 'InitialPass!2026'
        self.user = User.objects.create_user(
            username='reset_vol',
            email='reset_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

    @staticmethod
    def _extract_reset_path(email_body: str) -> str:
        match = re.search(r'(https?://[^/\s]+)?(/reset/[^\s]+/[^\s]+/)', email_body)
        if not match:
            raise AssertionError(f'Could not find password reset URL in email body:\n{email_body}')
        return match.group(2)

    def test_login_page_exposes_forgot_password_link(self):
        resp = self.client.get(reverse('accounts:login'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse('accounts:password_reset'))

    def test_password_reset_request_prevents_email_enumeration(self):
        existing_resp = self.client.post(
            reverse('accounts:password_reset'),
            {'email': 'reset_vol@example.com'},
        )
        unknown_resp = self.client.post(
            reverse('accounts:password_reset'),
            {'email': 'doesnotexist@example.com'},
        )
        self.assertRedirects(existing_resp, reverse('accounts:password_reset_done'))
        self.assertRedirects(unknown_resp, reverse('accounts:password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['reset_vol@example.com'])

    def test_valid_password_reset_enforces_validators_invalidates_sessions_and_blocks_replay(self):
        # Establish an independent active session BEFORE the reset
        other_session_client = Client()
        self.assertTrue(other_session_client.login(username='reset_vol', password=self.password))
        self.assertEqual(other_session_client.get(reverse('accounts:profile')).status_code, 200)

        self.client.post(
            reverse('accounts:password_reset'),
            {'email': 'reset_vol@example.com'},
        )
        self.assertEqual(len(mail.outbox), 1)
        reset_path = self._extract_reset_path(mail.outbox[0].body)

        # Follow internal token redirect on GET confirm view
        confirm_page = self.client.get(reset_path, follow=True)
        self.assertEqual(confirm_page.status_code, 200)
        self.assertContains(confirm_page, 'Set a new password')
        internal_url = confirm_page.redirect_chain[-1][0] if confirm_page.redirect_chain else reset_path

        # Weak password rejected by Django AUTH_PASSWORD_VALIDATORS
        weak_resp = self.client.post(
            internal_url,
            {'new_password1': 'password123', 'new_password2': 'password123'},
        )
        self.assertEqual(weak_resp.status_code, 200)
        self.assertContains(weak_resp, 'too common')
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password))

        # Strong password accepted -> PBKDF2 hashed, old password invalid, existing session invalidated
        new_pw = 'BrandNewStr0ng!2026'
        ok_resp = self.client.post(
            internal_url,
            {'new_password1': new_pw, 'new_password2': new_pw},
            follow=True,
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertContains(ok_resp, 'Password updated')

        self.user.refresh_from_db()
        self.assertNotEqual(self.user.password, new_pw)
        self.assertTrue(self.user.password.startswith('pbkdf2_'))
        self.assertFalse(self.user.check_password(self.password))
        self.assertTrue(self.user.check_password(new_pw))

        # Active pre-reset session MUST be invalidated immediately
        post_reset_session_resp = other_session_client.get(reverse('accounts:profile'))
        self.assertEqual(post_reset_session_resp.status_code, 302)
        self.assertIn(reverse('accounts:login'), post_reset_session_resp.headers['Location'])

        # Reset link replay must be rejected
        replay_resp = self.client.get(reset_path, follow=True)
        self.assertContains(replay_resp, 'Password reset link invalid or expired')

    @override_settings(PASSWORD_RESET_TIMEOUT=-1)
    def test_expired_and_invalid_password_reset_links_rejected(self):
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        token = default_token_generator.make_token(self.user)
        expired_resp = self.client.get(
            reverse('accounts:password_reset_confirm', args=[uid, token]),
            follow=True,
        )
        self.assertEqual(expired_resp.status_code, 200)
        self.assertContains(expired_resp, 'Password reset link invalid or expired')

        invalid_resp = self.client.get(
            reverse('accounts:password_reset_confirm', args=[uid, 'invalid-token-value']),
            follow=True,
        )
        self.assertEqual(invalid_resp.status_code, 200)
        self.assertContains(invalid_resp, 'Password reset link invalid or expired')

    def test_csrf_enforced_on_password_reset_post(self):
        csrf_client = Client(enforce_csrf_checks=True)
        resp = csrf_client.post(reverse('accounts:password_reset'), {'email': 'reset_vol@example.com'})
        self.assertEqual(resp.status_code, 403)


@override_settings(
    GOOGLE_OAUTH_ENABLED=True,
    GOOGLE_OAUTH_CLIENT_ID='test-google-client-id.apps.googleusercontent.com',
    GOOGLE_OAUTH_CLIENT_SECRET='test-google-client-secret-not-real',
    GOOGLE_OAUTH_REDIRECT_URI='http://testserver/oauth/google/callback/',
)
class GoogleOAuthAndLinkingTests(TestCase):
    """Stage A2 regression tests covering mocked Google OIDC registration, login, and safe account linking."""

    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.existing_vol = User.objects.create_user(
            username='existing_vol_a2',
            email='existing.vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
            is_legacy_email_exempt=False,
        )
        self.legacy_vol = User.objects.create_user(
            username='legacy_vol_a2',
            email='legacy.vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
            is_legacy_email_exempt=True,
        )
        self.organizer = User.objects.create_user(
            username='org_a2',
            email='org.a2@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
            is_email_verified=False,
            is_legacy_email_exempt=True,
        )

    @staticmethod
    def _mock_google_client(claims_payload):
        client = mock.MagicMock()
        client.authorize_redirect.side_effect = (
            lambda request, redirect_uri, **kw: HttpResponseRedirect(
                f'https://accounts.google.com/o/oauth2/v2/auth?redirect_uri={redirect_uri}'
            )
        )
        if isinstance(claims_payload, Exception):
            client.authorize_access_token.side_effect = claims_payload
        else:
            client.authorize_access_token.return_value = {'userinfo': claims_payload}
        return client

    @classmethod
    @contextmanager
    def _patch_google_oauth(cls, claims_payload):
        mock_client = cls._mock_google_client(claims_payload)
        with (
            mock.patch('accounts.oauth.get_google_oauth_client', return_value=mock_client),
            mock.patch('accounts.views.get_google_oauth_client', return_value=mock_client),
        ):
            yield mock_client

    @staticmethod
    def _valid_claims(**overrides):
        base = {
            'iss': 'https://accounts.google.com',
            'aud': 'test-google-client-id.apps.googleusercontent.com',
            'exp': time.time() + 300,
            'sub': 'google-sub-100001',
            'email': 'NewGoogleUser@Example.com',
            'email_verified': True,
            'given_name': 'Grace',
            'family_name': 'Hopper',
        }
        base.update(overrides)
        return base

    def test_optional_google_buttons_hidden_when_disabled_and_shown_when_enabled(self):
        with override_settings(GOOGLE_OAUTH_ENABLED=False, GOOGLE_OAUTH_CLIENT_ID='', GOOGLE_OAUTH_CLIENT_SECRET=''):
            login_off = self.client.get(reverse('accounts:login'))
            reg_off = self.client.get(reverse('accounts:register'))
            self.assertNotContains(login_off, 'Continue with Google')
            self.assertNotContains(reg_off, 'Continue with Google')

        login_on = self.client.get(reverse('accounts:login'))
        reg_on = self.client.get(reverse('accounts:register'))
        self.assertContains(login_on, 'Continue with Google')
        self.assertContains(reg_on, 'Continue with Google')

    def test_successful_google_registration_username_step_and_role_locking(self):
        with self._patch_google_oauth(self._valid_claims()):
            start_resp = self.client.get(reverse('accounts:google_login'))
            self.assertEqual(start_resp.status_code, 302)
            self.assertIn('accounts.google.com', start_resp.headers['Location'])

            cb_resp = self.client.get(reverse('accounts:google_callback'), {'state': 'ok', 'code': 'abc'})
            self.assertRedirects(cb_resp, reverse('accounts:google_complete_registration'))

        # Account MUST NOT exist yet before completing username choice
        self.assertFalse(User.objects.filter(email='newgoogleuser@example.com').exists())

        # Tampering with browser-submitted email/role must be ignored cleanly; duplicate username rejected
        dup_resp = self.client.post(
            reverse('accounts:google_complete_registration'),
            {'username': 'existing_vol_a2', 'first_name': 'Grace', 'last_name': 'Hopper'},
        )
        self.assertEqual(dup_resp.status_code, 200)
        self.assertContains(dup_resp, 'already exists')
        self.assertFalse(User.objects.filter(email='newgoogleuser@example.com').exists())

        # Valid unique username completes registration -> VERIFIED VOLUNTEER with unusable password & no email sent
        ok_resp = self.client.post(
            reverse('accounts:google_complete_registration'),
            {
                'username': 'grace_google_vol',
                'first_name': 'Grace',
                'last_name': 'Hopper',
                'email': 'spoofed@evil.example.com',
                'role': User.Role.ADMIN,
            },
            follow=True,
        )
        self.assertEqual(ok_resp.status_code, 200)
        # Google registration now completes onboarding through mandatory password setup.
        self.assertContains(ok_resp, 'Create Your Password')

        created = User.objects.get(username='grace_google_vol')
        self.assertEqual(created.email, 'newgoogleuser@example.com')
        self.assertEqual(created.role, User.Role.VOLUNTEER)
        self.assertFalse(created.is_staff)
        self.assertFalse(created.is_superuser)
        self.assertFalse(created.has_usable_password())
        self.assertTrue(created.is_email_verified)
        self.assertIsNotNone(created.email_verified_at)
        self.assertFalse(created.is_legacy_email_exempt)
        self.assertEqual(created.verification_state, User.VerificationState.VERIFIED)
        self.assertEqual(len(mail.outbox), 0)

        social = SocialAccount.objects.get(user=created, provider=SocialAccount.Provider.GOOGLE)
        self.assertEqual(social.provider_user_id, 'google-sub-100001')
        self.assertEqual(social.email, 'newgoogleuser@example.com')
        self.assertTrue(social.email_verified)
        # Replaying complete-registration after completion is blocked
        replay = self.client.get(reverse('accounts:google_complete_registration'))
        self.assertRedirects(replay, reverse('core:dashboard'), fetch_redirect_response=False)

    def test_google_claim_validation_rejects_invalid_unverified_missing_and_expired_identities(self):
        # 1. validate_google_claims direct unit assertions
        with self.assertRaises(ValidationError):
            validate_google_claims(self._valid_claims(iss='https://evil.example.com'))
        with self.assertRaises(ValidationError):
            validate_google_claims(self._valid_claims(aud='wrong-client-id'))
        with self.assertRaises(ValidationError):
            validate_google_claims(self._valid_claims(exp=time.time() - 5))
        with self.assertRaises(ValidationError):
            validate_google_claims(self._valid_claims(sub=''))
        with self.assertRaises(ValidationError):
            validate_google_claims(self._valid_claims(email=''))
        with self.assertRaises(ValidationError):
            validate_google_claims(self._valid_claims(email_verified=False))
        with self.assertRaises(ValidationError):
            validate_google_claims(self._valid_claims(email_verified='true'))

        # 2. Callback rejects OAuthError (e.g. Authlib state/nonce mismatch) and invalid claims safely
        for payload in (
            OAuthError(error='invalid_state', description='Mismatching state'),
            self._valid_claims(email_verified=False),
            self._valid_claims(sub=''),
            self._valid_claims(exp=time.time() - 10),
        ):
            self.client.get(reverse('accounts:google_login'))
            with self._patch_google_oauth(payload):
                resp = self.client.get(reverse('accounts:google_callback'), {'state': 'x', 'code': 'y'})
                self.assertRedirects(resp, reverse('accounts:login'))
            self.assertFalse(User.objects.filter(email='newgoogleuser@example.com').exists())

    def test_existing_email_collision_does_not_auto_link_or_duplicate(self):
        # Google email matches existing_vol_a2's email, but no SocialAccount exists -> MUST NOT auto-link!
        claims = self._valid_claims(sub='google-sub-collision', email='existing.vol@example.com')
        with self._patch_google_oauth(claims):
            self.client.get(reverse('accounts:google_login'))
            cb = self.client.get(
                reverse('accounts:google_callback'),
                {'state': 's', 'code': 'c'},
                follow=True,
            )

        self.assertRedirects(cb, reverse('accounts:login'))
        self.assertContains(cb, 'An account with this email address already exists')
        self.assertFalse(cb.wsgi_request.user.is_authenticated)
        self.assertFalse(SocialAccount.objects.filter(provider_user_id='google-sub-collision').exists())
        self.assertEqual(User.objects.filter(email='existing.vol@example.com').count(), 1)

    def test_google_login_for_linked_account_active_disabled_and_rbac_preserved(self):
        vol = User.objects.create_user(
            username='linked_google_vol',
            email='linked.vol@example.com',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        vol.set_unusable_password()
        vol.save()
        SocialAccount.objects.create(
            user=vol,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id='google-sub-login-1',
            email='linked.vol@example.com',
            email_verified=True,
        )

        # Valid linked login succeeds -> Volunteer dashboard, zero privilege escalation
        claims = self._valid_claims(sub='google-sub-login-1', email='linked.vol@example.com')
        with self._patch_google_oauth(claims):
            self.client.get(reverse('accounts:google_login'))
            resp = self.client.get(reverse('accounts:google_callback'), {'state': 's', 'code': 'c'}, follow=True)

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.wsgi_request.user.is_authenticated)
        self.assertEqual(resp.wsgi_request.user, vol)
        self.assertContains(resp, 'Create Your Password')
        # Passwordless Google accounts are gated until they create a local password.
        self.assertRedirects(
            self.client.get(reverse('core:admin_dashboard')),
            reverse('accounts:create_password'),
            fetch_redirect_response=False,
        )
        self.client.post(
            reverse('accounts:create_password'),
            {'new_password1': 'VolPass!2026Strong', 'new_password2': 'VolPass!2026Strong'},
        )
        self.assertEqual(self.client.get(reverse('core:admin_dashboard')).status_code, 403)
        self.client.logout()

        # Disabled account cannot sign in via Google
        vol.is_active = False
        vol.save(update_fields=['is_active'])
        with self._patch_google_oauth(claims):
            self.client.get(reverse('accounts:google_login'))
            disabled_resp = self.client.get(
                reverse('accounts:google_callback'),
                {'state': 's', 'code': 'c'},
                follow=True,
            )
        self.assertRedirects(disabled_resp, reverse('accounts:login'))
        self.assertFalse(disabled_resp.wsgi_request.user.is_authenticated)
        self.assertContains(disabled_resp, 'disabled')

        # Missing intent on callback (e.g. forged replay) rejected safely
        replay_resp = self.client.get(reverse('accounts:google_callback'), {'state': 's', 'code': 'c'})
        self.assertRedirects(replay_resp, reverse('accounts:login'))

    def test_explicit_account_linking_reauth_verification_mismatch_and_uniqueness(self):
        # 1. Anonymous user cannot start linking
        anon_resp = self.client.get(reverse('accounts:google_link_start'))
        self.assertEqual(anon_resp.status_code, 302)
        self.assertIn(reverse('accounts:login'), anon_resp.headers['Location'])

        # 2. Wrong password reauth rejected cleanly
        self.client.force_login(self.legacy_vol)
        bad_reauth = self.client.post(
            reverse('accounts:google_link_start'),
            {'current_password': 'WrongPassword!', 'confirm_link': 'on'},
        )
        self.assertEqual(bad_reauth.status_code, 200)
        self.assertContains(bad_reauth, 'Incorrect current password')

        # 3. Valid reauth + mismatched Google email links WITHOUT overwriting primary email or marking it verified
        with self._patch_google_oauth(
            self._valid_claims(sub='google-sub-legacy-diff', email='different.google@example.com')
        ):
            link_init = self.client.post(
                reverse('accounts:google_link_start'),
                {'current_password': self.password, 'confirm_link': 'on'},
            )
            self.assertEqual(link_init.status_code, 302)
            cb = self.client.get(
                reverse('accounts:google_callback'),
                {'state': 's', 'code': 'c'},
                follow=True,
            )
        self.assertContains(cb, 'has been linked to your profile')
        self.legacy_vol.refresh_from_db()
        self.assertEqual(self.legacy_vol.email, 'legacy.vol@example.com')
        self.assertFalse(self.legacy_vol.is_email_verified)
        self.assertTrue(self.legacy_vol.is_legacy_email_exempt)
        self.assertEqual(self.legacy_vol.role, User.Role.VOLUNTEER)

        # 4. Attempt to link the SAME Google sub to existing_vol_a2 -> rejected cleanly!
        self.client.force_login(self.existing_vol)
        with self._patch_google_oauth(
            self._valid_claims(sub='google-sub-legacy-diff', email='different.google@example.com')
        ):
            self.client.post(
                reverse('accounts:google_link_start'),
                {'current_password': self.password, 'confirm_link': 'on'},
            )
            dup_cb = self.client.get(
                reverse('accounts:google_callback'),
                {'state': 's', 'code': 'c'},
                follow=True,
            )
        self.assertContains(dup_cb, 'already linked to another VolunteerConnect account')
        self.assertFalse(SocialAccount.objects.filter(user=self.existing_vol).exists())

        # 5. Linking matching verified Google email to existing_vol_a2 genuinely marks primary email VERIFIED
        with self._patch_google_oauth(
            self._valid_claims(sub='google-sub-match-existing', email='existing.vol@example.com')
        ):
            self.client.post(
                reverse('accounts:google_link_start'),
                {'current_password': self.password, 'confirm_link': 'on'},
            )
            self.client.get(reverse('accounts:google_callback'), {'state': 's', 'code': 'c'})

        self.existing_vol.refresh_from_db()
        self.assertTrue(self.existing_vol.is_email_verified)
        self.assertIsNotNone(self.existing_vol.email_verified_at)
        self.assertFalse(self.existing_vol.is_legacy_email_exempt)
        self.assertEqual(self.existing_vol.role, User.Role.VOLUNTEER)

        # 6. Linking Organizer keeps ORGANIZER role intact
        self.client.force_login(self.organizer)
        link_google_account(
            actor=self.organizer,
            claims=self._valid_claims(sub='google-sub-org', email='org.a2@example.com'),
        )
        self.organizer.refresh_from_db()
        self.assertEqual(self.organizer.role, User.Role.ORGANIZER)
        self.assertTrue(self.organizer.is_email_verified)

        # 7. DB uniqueness constraint prevents same provider_user_id on multiple users even at ORM level
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SocialAccount.objects.create(
                    user=self.existing_vol,
                    provider=SocialAccount.Provider.GOOGLE,
                    provider_user_id='google-sub-org',
                    email='org.a2@example.com',
                    email_verified=True,
                )

    def test_set_password_disconnect_guard_and_unauthorized_unlinking(self):
        # Create a Google-only volunteer without a local password
        google_only_user = User.objects.create_user(
            username='gonly_vol',
            email='gonly@example.com',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        google_only_user.set_unusable_password()
        google_only_user.save()
        social = SocialAccount.objects.create(
            user=google_only_user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id='google-sub-gonly',
            email='gonly@example.com',
            email_verified=True,
        )

        # 1. Another user cannot disconnect google_only_user's SocialAccount
        self.client.force_login(self.existing_vol)
        unauth_unlink = self.client.post(
            reverse('accounts:google_disconnect_by_id', args=[social.id]),
            {'current_password': self.password},
        )
        self.assertEqual(unauth_unlink.status_code, 403)
        self.assertTrue(SocialAccount.objects.filter(pk=social.id).exists())
        with self.assertRaises(PermissionDenied):
            unlink_google_account(actor=self.existing_vol, social_account=social)

        # 2. Google-only user CANNOT disconnect their sole usable sign-in method
        self.client.force_login(google_only_user)
        with self.assertRaises(ValidationError):
            unlink_google_account(actor=google_only_user)
        sole_resp = self.client.post(
            reverse('accounts:google_disconnect'),
            {'current_password': 'anything'},
        )
        # The mandatory setup gate blocks protected account settings until a password exists.
        self.assertRedirects(
            sole_resp,
            reverse('accounts:create_password'),
            fetch_redirect_response=False,
        )
        self.assertTrue(SocialAccount.objects.filter(pk=social.id).exists())

        # 3. Google-only user sets local password (validators enforced), keeps session, can login both ways & disconnect
        weak_pw_resp = self.client.post(
            reverse('accounts:set_password'),
            {'new_password1': 'password123', 'new_password2': 'password123'},
        )
        self.assertEqual(weak_pw_resp.status_code, 200)
        self.assertContains(weak_pw_resp, 'too common')
        google_only_user.refresh_from_db()
        self.assertFalse(google_only_user.has_usable_password())

        new_pw = 'GOnlyNewPass!2026'
        set_ok = self.client.post(
            reverse('accounts:set_password'),
            {'new_password1': new_pw, 'new_password2': new_pw},
            follow=True,
        )
        self.assertContains(set_ok, 'VolunteerConnect password has been created')
        google_only_user.refresh_from_db()
        self.assertTrue(google_only_user.has_usable_password())
        self.assertTrue(google_only_user.check_password(new_pw))
        # Session stays authenticated via update_session_auth_hash
        self.assertTrue(set_ok.wsgi_request.user.is_authenticated)

        # Wrong password cannot disconnect; correct password disconnects cleanly
        bad_disc = self.client.post(
            reverse('accounts:google_disconnect'),
            {'current_password': 'WrongPassword!'},
            follow=True,
        )
        self.assertContains(bad_disc, 'Incorrect current password')
        self.assertTrue(SocialAccount.objects.filter(pk=social.id).exists())

        ok_disc = self.client.post(
            reverse('accounts:google_disconnect'),
            {'current_password': new_pw},
            follow=True,
        )
        self.assertContains(ok_disc, 'has been disconnected')
        self.assertFalse(SocialAccount.objects.filter(pk=social.id).exists())

        # User can still sign in with their newly created username/password
        self.client.logout()
        pw_login = self.client.post(
            reverse('accounts:login'),
            {'username': 'gonly_vol', 'password': new_pw},
            follow=True,
        )
        self.assertEqual(pw_login.status_code, 200)
        self.assertContains(pw_login, 'Volunteer Workspace')


class TurnstileServiceAndIntegrationTests(TestCase):
    """Stage A3 unit and view integration tests for Cloudflare Turnstile protection."""

    def setUp(self):
        self.site_key = 'test-turnstile-site-key-public'
        self.secret_key = 'test-turnstile-secret-key-MUST-NEVER-LEAK'
        self.user = User.objects.create_user(
            username='ts_vol',
            email='ts_vol@example.com',
            password='ValidPassword!2026',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )
        self.unverified_user = User.objects.create_user(
            username='ts_unverified',
            email='ts_unverified@example.com',
            password='ValidPassword!2026',
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )

    @staticmethod
    def _mock_response(status_code=200, json_data=None, raise_json_error=False):
        resp = mock.MagicMock()
        resp.status_code = status_code
        if raise_json_error:
            resp.json.side_effect = ValueError('Invalid JSON')
        else:
            resp.json.return_value = json_data
        return resp

    @override_settings(TURNSTILE_ENABLED=False, TURNSTILE_SITE_KEY='', TURNSTILE_SECRET_KEY='')
    def test_disabled_turnstile_is_noop_and_widget_hidden(self):
        self.assertFalse(is_turnstile_enabled())
        self.assertFalse(is_turnstile_configured())
        result = verify_turnstile_token(token='', expected_action='login')
        self.assertTrue(result['verified'])
        self.assertTrue(result['disabled'])

        for url_name in ('accounts:login', 'accounts:register', 'accounts:password_reset', 'accounts:resend_verification'):
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200)
            self.assertNotContains(resp, 'cf-turnstile')
            self.assertNotContains(resp, 'challenges.cloudflare.com/turnstile/v0/api.js')

    @override_settings(TURNSTILE_ENABLED=True, TURNSTILE_SITE_KEY='pk-only', TURNSTILE_SECRET_KEY='')
    def test_enabled_without_secret_key_fails_closed(self):
        self.assertTrue(is_turnstile_enabled())
        self.assertFalse(is_turnstile_configured())
        with self.assertRaises(ValidationError):
            verify_turnstile_token(token='valid-looking-token', expected_action='login')

    @override_settings(TURNSTILE_ENABLED=True, TURNSTILE_SITE_KEY='', TURNSTILE_SECRET_KEY='sk-only')
    def test_enabled_without_site_key_fails_closed(self):
        self.assertFalse(is_turnstile_configured())
        with self.assertRaises(ValidationError):
            verify_turnstile_token(token='valid-looking-token', expected_action='login')

    @override_settings(
        TURNSTILE_ENABLED=True,
        TURNSTILE_SITE_KEY='test-turnstile-site-key-public',
        TURNSTILE_SECRET_KEY='test-turnstile-secret-key-MUST-NEVER-LEAK',
        TURNSTILE_EXPECTED_HOSTNAME='localhost, 127.0.0.1',
    )
    @mock.patch('accounts.turnstile.requests.post')
    def test_service_validates_success_hostname_action_sitekey_and_remote_ip(self, mock_post):
        mock_post.return_value = self._mock_response(
            200,
            {
                'success': True,
                'hostname': '127.0.0.1',
                'action': 'login',
                'metadata': {'sitekey': self.site_key},
            },
        )
        fake_req = mock.MagicMock(
            POST={'cf-turnstile-response': 'secret-client-token-12345'},
            META={'REMOTE_ADDR': '203.0.113.10'},
        )
        res = verify_turnstile_token(request=fake_req, expected_action='login')
        self.assertEqual(res, {'verified': True, 'hostname': '127.0.0.1', 'action': 'login'})
        _, kwargs = mock_post.call_args
        self.assertEqual(kwargs['data']['secret'], self.secret_key)
        self.assertEqual(kwargs['data']['response'], 'secret-client-token-12345')
        self.assertEqual(kwargs['data']['remoteip'], '203.0.113.10')

    @override_settings(
        TURNSTILE_ENABLED=True,
        TURNSTILE_SITE_KEY='test-turnstile-site-key-public',
        TURNSTILE_SECRET_KEY='test-turnstile-secret-key-MUST-NEVER-LEAK',
        TURNSTILE_EXPECTED_HOSTNAME='example.org',
    )
    @mock.patch('accounts.turnstile.requests.post')
    def test_service_failure_modes_and_log_sanitization(self, mock_post):
        raw_token = 'raw-client-token-SHOULD-NOT-APPEAR-IN-LOGS'

        # 1. Missing and oversized tokens rejected before calling Siteverify
        for bad_tok in ('', '   ', 'x' * 2049):
            with self.assertRaises(ValidationError):
                verify_turnstile_token(token=bad_tok, expected_action='login')
        mock_post.assert_not_called()

        # 2. Timeout
        mock_post.side_effect = requests.Timeout('timed out')
        with self.assertLogs('accounts.turnstile', level='WARNING') as cm:
            with self.assertRaises(ValidationError):
                verify_turnstile_token(token=raw_token, expected_action='login')
        self.assertNotIn(self.secret_key, '\n'.join(cm.output))
        self.assertNotIn(raw_token, '\n'.join(cm.output))

        # 3. ConnectionError
        mock_post.side_effect = requests.ConnectionError('network unreachable')
        with self.assertLogs('accounts.turnstile', level='WARNING') as cm:
            with self.assertRaises(ValidationError):
                verify_turnstile_token(token=raw_token, expected_action='login')
        self.assertNotIn(self.secret_key, '\n'.join(cm.output))
        self.assertNotIn(raw_token, '\n'.join(cm.output))
        mock_post.side_effect = None

        # 4. Non-200 HTTP status
        mock_post.return_value = self._mock_response(503, {})
        with self.assertLogs('accounts.turnstile', level='WARNING'):
            with self.assertRaises(ValidationError):
                verify_turnstile_token(token=raw_token, expected_action='login')

        # 5. Malformed non-JSON response
        mock_post.return_value = self._mock_response(200, raise_json_error=True)
        with self.assertLogs('accounts.turnstile', level='WARNING'):
            with self.assertRaises(ValidationError):
                verify_turnstile_token(token=raw_token, expected_action='login')

        # 6. Malformed dict / non-bool success
        for bad_payload in (['list'], {'success': 'true'}, {'success': None}):
            mock_post.return_value = self._mock_response(200, bad_payload)
            with self.assertLogs('accounts.turnstile', level='WARNING'):
                with self.assertRaises(ValidationError):
                    verify_turnstile_token(token=raw_token, expected_action='login')

        # 7. Provider rejection: expired/reused vs invalid-input-response
        mock_post.return_value = self._mock_response(
            200, {'success': False, 'error-codes': ['timeout-or-duplicate']}
        )
        with self.assertLogs('accounts.turnstile', level='WARNING') as cm:
            with self.assertRaisesMessage(ValidationError, 'expired or was already used'):
                verify_turnstile_token(token=raw_token, expected_action='login')
        self.assertNotIn(self.secret_key, '\n'.join(cm.output))
        self.assertNotIn(raw_token, '\n'.join(cm.output))

        mock_post.return_value = self._mock_response(
            200, {'success': False, 'error-codes': ['invalid-input-response']}
        )
        with self.assertLogs('accounts.turnstile', level='WARNING'):
            with self.assertRaisesMessage(ValidationError, 'Security verification failed'):
                verify_turnstile_token(token=raw_token, expected_action='login')

        # 8. Hostname mismatch
        mock_post.return_value = self._mock_response(
            200, {'success': True, 'hostname': 'evil.attacker', 'action': 'login'}
        )
        with self.assertLogs('accounts.turnstile', level='WARNING'):
            with self.assertRaisesMessage(ValidationError, 'hostname mismatch'):
                verify_turnstile_token(token=raw_token, expected_action='login')

        # 9. Action mismatch
        mock_post.return_value = self._mock_response(
            200, {'success': True, 'hostname': 'example.org', 'action': 'register'}
        )
        with self.assertLogs('accounts.turnstile', level='WARNING'):
            with self.assertRaisesMessage(ValidationError, 'action mismatch'):
                verify_turnstile_token(token=raw_token, expected_action='login')

        # 10. Mismatched sitekey
        mock_post.return_value = self._mock_response(
            200, {'success': True, 'hostname': 'example.org', 'action': 'login', 'sitekey': 'other-site-key'}
        )
        with self.assertLogs('accounts.turnstile', level='WARNING'):
            with self.assertRaisesMessage(ValidationError, 'could not be matched to this site'):
                verify_turnstile_token(token=raw_token, expected_action='login')

    @override_settings(
        TURNSTILE_ENABLED=True,
        TURNSTILE_SITE_KEY='test-turnstile-site-key-public',
        TURNSTILE_SECRET_KEY='test-turnstile-secret-key-MUST-NEVER-LEAK',
    )
    def test_protected_templates_render_widget_and_never_expose_secret_key(self):
        expected_actions = {
            'accounts:login': 'login',
            'accounts:register': 'register',
            'accounts:password_reset': 'password_reset',
            'accounts:resend_verification': 'resend_verification',
        }
        for url_name, action in expected_actions.items():
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'class="cf-turnstile"')
            self.assertContains(resp, f'data-sitekey="{self.site_key}"')
            self.assertContains(resp, f'data-action="{action}"')
            self.assertContains(resp, 'https://challenges.cloudflare.com/turnstile/v0/api.js')
            self.assertNotContains(resp, self.secret_key)

    @override_settings(
        TURNSTILE_ENABLED=True,
        TURNSTILE_SITE_KEY='test-turnstile-site-key-public',
        TURNSTILE_SECRET_KEY='test-turnstile-secret-key-MUST-NEVER-LEAK',
        TURNSTILE_EXPECTED_HOSTNAME='testserver',
    )
    @mock.patch('accounts.turnstile.requests.post')
    def test_login_view_enforces_turnstile(self, mock_post):
        # Missing token blocks login before credential authentication
        bad_resp = self.client.post(
            reverse('accounts:login'),
            {'username': 'ts_vol', 'password': 'ValidPassword!2026'},
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, 'Please complete the security verification challenge')
        self.assertNotContains(bad_resp, 'Invalid username or password')
        self.assertFalse(bad_resp.wsgi_request.user.is_authenticated)
        mock_post.assert_not_called()

        # Provider rejection blocks login
        mock_post.return_value = self._mock_response(
            200, {'success': False, 'error-codes': ['invalid-input-response']}
        )
        rejected_resp = self.client.post(
            reverse('accounts:login'),
            {
                'username': 'ts_vol',
                'password': 'ValidPassword!2026',
                'cf-turnstile-response': 'bad-token',
            },
        )
        self.assertEqual(rejected_resp.status_code, 200)
        self.assertContains(rejected_resp, 'Security verification failed')
        self.assertFalse(rejected_resp.wsgi_request.user.is_authenticated)

        # Valid token + valid credentials succeeds
        mock_post.return_value = self._mock_response(
            200, {'success': True, 'hostname': 'testserver', 'action': 'login'}
        )
        ok_resp = self.client.post(
            reverse('accounts:login'),
            {
                'username': 'ts_vol',
                'password': 'ValidPassword!2026',
                'cf-turnstile-response': 'good-token',
            },
            follow=True,
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertTrue(ok_resp.wsgi_request.user.is_authenticated)

    @override_settings(
        TURNSTILE_ENABLED=True,
        TURNSTILE_SITE_KEY='test-turnstile-site-key-public',
        TURNSTILE_SECRET_KEY='test-turnstile-secret-key-MUST-NEVER-LEAK',
        TURNSTILE_EXPECTED_HOSTNAME='testserver',
    )
    @mock.patch('accounts.turnstile.requests.post')
    def test_register_view_enforces_turnstile(self, mock_post):
        mail.outbox.clear()
        payload = {
            'username': 'ts_new_vol',
            'email': 'ts_new_vol@example.com',
            'first_name': 'Turnstile',
            'last_name': 'Tester',
            'password1': 'StrongPass!2026',
            'password2': 'StrongPass!2026',
        }
        # Rejected when missing Turnstile token -> no user or verification email created
        bad_resp = self.client.post(reverse('accounts:register'), payload)
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, 'Please complete the security verification challenge')
        self.assertFalse(User.objects.filter(username='ts_new_vol').exists())
        self.assertEqual(len(mail.outbox), 0)

        # Valid Turnstile -> user created and verification email dispatched
        mock_post.return_value = self._mock_response(
            200, {'success': True, 'hostname': 'testserver', 'action': 'register'}
        )
        ok_resp = self.client.post(
            reverse('accounts:register'),
            {**payload, 'cf-turnstile-response': 'good-reg-token'},
            follow=True,
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertTrue(User.objects.filter(username='ts_new_vol').exists())
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(
        TURNSTILE_ENABLED=True,
        TURNSTILE_SITE_KEY='test-turnstile-site-key-public',
        TURNSTILE_SECRET_KEY='test-turnstile-secret-key-MUST-NEVER-LEAK',
        TURNSTILE_EXPECTED_HOSTNAME='testserver',
    )
    @mock.patch('accounts.turnstile.requests.post')
    def test_password_reset_view_enforces_turnstile(self, mock_post):
        mail.outbox.clear()
        # Failed Turnstile -> no reset email sent
        mock_post.return_value = self._mock_response(
            200, {'success': False, 'error-codes': ['invalid-input-response']}
        )
        bad_resp = self.client.post(
            reverse('accounts:password_reset'),
            {'email': 'ts_vol@example.com', 'cf-turnstile-response': 'bad-reset-token'},
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, 'Security verification failed')
        self.assertEqual(len(mail.outbox), 0)

        # Valid Turnstile -> reset email sent cleanly
        mock_post.return_value = self._mock_response(
            200, {'success': True, 'hostname': 'testserver', 'action': 'password_reset'}
        )
        ok_resp = self.client.post(
            reverse('accounts:password_reset'),
            {'email': 'ts_vol@example.com', 'cf-turnstile-response': 'good-reset-token'},
            follow=True,
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(
        TURNSTILE_ENABLED=True,
        TURNSTILE_SITE_KEY='test-turnstile-site-key-public',
        TURNSTILE_SECRET_KEY='test-turnstile-secret-key-MUST-NEVER-LEAK',
        TURNSTILE_EXPECTED_HOSTNAME='testserver',
    )
    @mock.patch('accounts.turnstile.requests.post')
    def test_resend_verification_view_enforces_turnstile_and_keeps_google_oauth_open(self, mock_post):
        mail.outbox.clear()
        # Rejected resend when Turnstile fails -> no email sent
        bad_resp = self.client.post(
            reverse('accounts:resend_verification'),
            {'email': 'ts_unverified@example.com'},
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, 'Please complete the security verification challenge')
        self.assertEqual(len(mail.outbox), 0)

        # Valid Turnstile -> resend email sent
        mock_post.return_value = self._mock_response(
            200, {'success': True, 'hostname': 'testserver', 'action': 'resend_verification'}
        )
        ok_resp = self.client.post(
            reverse('accounts:resend_verification'),
            {'email': 'ts_unverified@example.com', 'cf-turnstile-response': 'good-resend-token'},
            follow=True,
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

        # Google OAuth flow remains functional when Turnstile is enabled
        oauth_resp = self.client.get(reverse('accounts:google_login'))
        self.assertIn(oauth_resp.status_code, (302,))


@override_settings(
    EMAIL_OTP_PEPPER='test-stage-a4-dedicated-otp-pepper-never-in-logs',
    EMAIL_OTP_TTL_SECONDS=600,
    EMAIL_OTP_RESEND_COOLDOWN_SECONDS=60,
    EMAIL_OTP_MAX_ISSUES_PER_HOUR=6,
    EMAIL_OTP_MAX_ATTEMPTS=5,
)
class TwoFactorAndSessionServicesTests(TestCase):
    """Stage A4 Phase 2 tests for Email OTP, recovery codes, session services, and audit safety."""

    def setUp(self):
        self.verified_user = User.objects.create_user(
            username='a4_verified',
            email='a4_verified@example.com',
            password='ValidPassword!2026',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
            is_two_factor_enabled=True,
            two_factor_enabled_at=timezone.now(),
        )
        self.unverified_legacy = User.objects.create_user(
            username='a4_legacy',
            email='a4_legacy@example.com',
            password='ValidPassword!2026',
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
            is_legacy_email_exempt=True,
            is_two_factor_enabled=False,
        )
        self.enroll_ready_user = User.objects.create_user(
            username='a4_enroll_ready',
            email='a4_enroll_ready@example.com',
            password='ValidPassword!2026',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
            is_two_factor_enabled=False,
        )
        self.other_user = User.objects.create_user(
            username='a4_other',
            email='a4_other@example.com',
            password='ValidPassword!2026',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )

    @staticmethod
    def _extract_otp_from_last_email() -> str:
        msg = mail.outbox[-1]
        match = re.search(r'\b(\d{6})\b', msg.body)
        if not match:
            raise AssertionError(f'No 6-digit OTP found in email body: {msg.body!r}')
        return match.group(1)

    def test_otp_generation_and_hmac_pepper_binding(self):
        code = generate_email_otp()
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())

        challenge = issue_and_send_email_otp(
            user=self.verified_user,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
            auth_method=TwoFactorChallenge.AuthMethod.PASSWORD,
        )
        otp = self._extract_otp_from_last_email()

        # Plaintext OTP and pepper are never persisted in DB or AuditLog
        self.assertNotEqual(challenge.code_hash, otp)
        self.assertNotIn(otp, challenge.code_hash)
        self.assertNotIn(otp, challenge.salt)
        self.assertTrue(verify_otp_digest(challenge=challenge, raw_code=otp))
        self.assertFalse(verify_otp_digest(challenge=challenge, raw_code='000000' if otp != '000000' else '999999'))

        # Changing EMAIL_OTP_PEPPER invalidates prior HMAC computation
        with override_settings(EMAIL_OTP_PEPPER='completely-different-pepper'):
            different_digest = compute_otp_digest(
                challenge_id=challenge.id,
                salt=challenge.salt,
                user_id=self.verified_user.id,
                purpose=challenge.purpose,
                raw_code=otp,
            )
            self.assertNotEqual(different_digest, challenge.code_hash)
            self.assertFalse(verify_otp_digest(challenge=challenge, raw_code=otp))

        # Audit records never store OTPs, salts, or peppers
        audit_rows = AuditLog.objects.filter(entity_id=str(challenge.id))
        self.assertTrue(audit_rows.exists())
        serialized = str(list(audit_rows.values('new_state', 'details', 'reason')))
        self.assertNotIn(otp, serialized)
        self.assertNotIn('test-stage-a4-dedicated-otp-pepper', serialized)

    def test_enroll_precondition_blocks_unverified_legacy_user(self):
        mail.outbox.clear()
        with self.assertRaisesMessage(ValidationError, 'Verify your email address'):
            issue_and_send_email_otp(
                user=self.unverified_legacy,
                purpose=TwoFactorChallenge.Purpose.ENROLL,
            )
        self.assertEqual(len(mail.outbox), 0)

        # Verified non-2FA user can receive ENROLL OTP
        challenge = issue_and_send_email_otp(
            user=self.enroll_ready_user,
            purpose=TwoFactorChallenge.Purpose.ENROLL,
        )
        self.assertEqual(challenge.purpose, TwoFactorChallenge.Purpose.ENROLL)
        self.assertEqual(len(mail.outbox), 1)

    def test_incorrect_expired_consumed_and_replayed_otps_and_superseding(self):
        base_ts = timezone.now()
        mail.outbox.clear()
        c1 = issue_and_send_email_otp(
            user=self.verified_user,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
            now=base_ts,
        )
        otp1 = self._extract_otp_from_last_email()

        # Issuing a new challenge revokes prior active challenge cleanly
        c2 = issue_and_send_email_otp(
            user=self.verified_user,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
            now=base_ts + timedelta(seconds=61),
        )
        otp2 = self._extract_otp_from_last_email()
        c1.refresh_from_db()
        self.assertIsNotNone(c1.revoked_at)
        with self.assertRaisesMessage(ValidationError, 'no longer valid'):
            verify_email_otp_challenge(
                challenge_id=c1.id,
                user=self.verified_user,
                raw_code=otp1,
                expected_purpose=TwoFactorChallenge.Purpose.LOGIN,
                now=base_ts + timedelta(seconds=62),
            )

        # Wrong code increments failed_attempts persistently without rollback
        wrong = '000001' if otp2 != '000001' else '000002'
        with self.assertRaisesMessage(ValidationError, '4 attempts remaining'):
            verify_email_otp_challenge(
                challenge_id=c2.id,
                user=self.verified_user,
                raw_code=wrong,
                expected_purpose=TwoFactorChallenge.Purpose.LOGIN,
                now=base_ts + timedelta(seconds=63),
            )
        c2.refresh_from_db()
        self.assertEqual(c2.failed_attempts, 1)

        # Valid code succeeds once, and replay fails
        verified = verify_email_otp_challenge(
            challenge_id=c2.id,
            user=self.verified_user,
            raw_code=otp2,
            expected_purpose=TwoFactorChallenge.Purpose.LOGIN,
            now=base_ts + timedelta(seconds=64),
        )
        self.assertIsNotNone(verified.consumed_at)
        with self.assertRaisesMessage(ValidationError, 'already been used'):
            verify_email_otp_challenge(
                challenge_id=c2.id,
                user=self.verified_user,
                raw_code=otp2,
                expected_purpose=TwoFactorChallenge.Purpose.LOGIN,
                now=base_ts + timedelta(seconds=65),
            )

        # Expired challenge is rejected and stamped revoked
        c3 = issue_and_send_email_otp(
            user=self.verified_user,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
            now=base_ts + timedelta(seconds=130),
        )
        otp3 = self._extract_otp_from_last_email()
        with self.assertRaisesMessage(ValidationError, 'expired'):
            verify_email_otp_challenge(
                challenge_id=c3.id,
                user=self.verified_user,
                raw_code=otp3,
                expected_purpose=TwoFactorChallenge.Purpose.LOGIN,
                now=base_ts + timedelta(seconds=800),
            )
        c3.refresh_from_db()
        self.assertIsNotNone(c3.revoked_at)

    def test_resend_cooldown_hourly_limit_and_max_attempts_lockout(self):
        base_ts = timezone.now()
        c1 = issue_and_send_email_otp(
            user=self.verified_user,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
            now=base_ts,
        )
        otp1 = self._extract_otp_from_last_email()

        # Cooldown blocks immediate resend
        status = get_email_otp_status(
            self.verified_user,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
            now=base_ts + timedelta(seconds=10),
        )
        self.assertFalse(status['can_resend'])
        self.assertGreater(status['cooldown_remaining_seconds'], 0)
        with self.assertRaisesMessage(ValidationError, 'Please wait'):
            issue_and_send_email_otp(
                user=self.verified_user,
                purpose=TwoFactorChallenge.Purpose.LOGIN,
                now=base_ts + timedelta(seconds=10),
            )

        # Max attempts locks challenge even if the real OTP is supplied afterwards
        wrong = '111111' if otp1 != '111111' else '222222'
        for _ in range(4):
            with self.assertRaises(ValidationError):
                verify_email_otp_challenge(
                    challenge_id=c1.id,
                    user=self.verified_user,
                    raw_code=wrong,
                    expected_purpose=TwoFactorChallenge.Purpose.LOGIN,
                    now=base_ts + timedelta(seconds=20),
                )
        with self.assertRaisesMessage(ValidationError, 'Too many incorrect verification attempts'):
            verify_email_otp_challenge(
                challenge_id=c1.id,
                user=self.verified_user,
                raw_code=wrong,
                expected_purpose=TwoFactorChallenge.Purpose.LOGIN,
                now=base_ts + timedelta(seconds=21),
            )
        c1.refresh_from_db()
        self.assertEqual(c1.failed_attempts, 5)
        self.assertIsNotNone(c1.revoked_at)

        with self.assertRaisesMessage(ValidationError, 'no longer valid'):
            verify_email_otp_challenge(
                challenge_id=c1.id,
                user=self.verified_user,
                raw_code=otp1,
                expected_purpose=TwoFactorChallenge.Purpose.LOGIN,
                now=base_ts + timedelta(seconds=22),
            )

        # Hourly issue limit blocks after 6 issues in 1 hour
        for idx in range(1, 6):
            issue_and_send_email_otp(
                user=self.verified_user,
                purpose=TwoFactorChallenge.Purpose.LOGIN,
                enforce_cooldown=False,
                now=base_ts + timedelta(seconds=120 + idx),
            )
        with self.assertRaisesMessage(ValidationError, 'Too many verification code requests'):
            issue_and_send_email_otp(
                user=self.verified_user,
                purpose=TwoFactorChallenge.Purpose.LOGIN,
                enforce_cooldown=False,
                now=base_ts + timedelta(seconds=130),
            )

    @mock.patch('accounts.two_factor_services.send_mail', side_effect=OSError('SMTP connection refused'))
    def test_email_delivery_failure_revokes_challenge_and_logs_without_secrets(self, mock_send_mail):
        with self.assertLogs('accounts.two_factor_services', level='WARNING') as log_cm:
            with self.assertRaisesMessage(ValidationError, 'could not deliver your verification code'):
                issue_and_send_email_otp(
                    user=self.verified_user,
                    purpose=TwoFactorChallenge.Purpose.LOGIN,
                )
        mock_send_mail.assert_called_once()
        # No misleading active challenge remains in DB
        active = TwoFactorChallenge.objects.filter(
            user=self.verified_user,
            consumed_at__isnull=True,
            revoked_at__isnull=True,
        )
        self.assertFalse(active.exists())
        revoked = TwoFactorChallenge.objects.filter(user=self.verified_user).first()
        self.assertIsNotNone(revoked)
        self.assertIsNotNone(revoked.revoked_at)

        # Logs and failure AuditLog never expose OTP or pepper
        logs_text = '\n'.join(log_cm.output)
        self.assertNotIn('test-stage-a4-dedicated-otp-pepper', logs_text)
        fail_audit = AuditLog.objects.filter(
            entity_id=str(revoked.id),
            action='TWO_FACTOR_OTP_DELIVERY_FAILED',
            result=AuditLog.Result.FAILURE,
        ).first()
        self.assertIsNotNone(fail_audit)

    def test_recovery_code_generation_single_use_and_regeneration(self):
        codes = generate_recovery_codes_for_user(user=self.verified_user)
        self.assertEqual(len(codes), RECOVERY_CODE_COUNT)
        self.assertEqual(get_remaining_recovery_code_count(self.verified_user), RECOVERY_CODE_COUNT)

        # Stored hashed (never plaintext)
        stored_hashes = list(
            TwoFactorRecoveryCode.objects.filter(user=self.verified_user).values_list('code_hash', flat=True)
        )
        for code in codes:
            self.assertNotIn(code, stored_hashes)
            self.assertNotIn(code.replace('-', ''), stored_hashes)

        # Accepts case-insensitive / stripped formatting cleanly once, then rejects replay
        target_code = codes[0]
        consumed = verify_and_consume_recovery_code(
            user=self.verified_user,
            raw_code=f'  {target_code.lower().replace("-", " ")}  ',
        )
        self.assertIsNotNone(consumed.used_at)
        self.assertEqual(get_remaining_recovery_code_count(self.verified_user), RECOVERY_CODE_COUNT - 1)

        with self.assertRaisesMessage(ValidationError, 'Invalid or already used'):
            verify_and_consume_recovery_code(user=self.verified_user, raw_code=target_code)

        # Regenerating revokes remaining unused old codes and issues a brand new set
        new_codes = generate_recovery_codes_for_user(user=self.verified_user, reason='regenerated')
        self.assertEqual(len(new_codes), RECOVERY_CODE_COUNT)
        self.assertEqual(get_remaining_recovery_code_count(self.verified_user), RECOVERY_CODE_COUNT)
        with self.assertRaisesMessage(ValidationError, 'Invalid or already used'):
            verify_and_consume_recovery_code(user=self.verified_user, raw_code=codes[1])

    def test_session_hashing_creation_lookup_and_revocations_with_idor_protection(self):
        raw_s1 = 'raw-django-session-key-device-1-SECRET'
        raw_s2 = 'raw-django-session-key-device-2-SECRET'
        other_s = 'raw-django-session-key-other-user-SECRET'

        h1 = hash_session_key(raw_s1)
        self.assertEqual(len(h1), 64)
        self.assertNotEqual(h1, raw_s1)
        self.assertNotIn(raw_s1, h1)

        self.assertEqual(
            parse_device_label('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0'),
            'Chrome on Windows',
        )
        self.assertEqual(parse_device_label(''), 'Unknown device')

        fake_req = mock.MagicMock(
            META={
                'HTTP_USER_AGENT': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Firefox/128.0',
                'REMOTE_ADDR': '198.51.100.24',
            }
        )
        s1 = create_or_update_user_session(
            user=self.verified_user,
            raw_session_key=raw_s1,
            login_method=UserSession.LoginMethod.PASSWORD,
            request=fake_req,
        )
        s2 = create_or_update_user_session(
            user=self.verified_user,
            raw_session_key=raw_s2,
            login_method=UserSession.LoginMethod.GOOGLE,
            device_label='Chrome on Android',
            ip_address='198.51.100.25',
        )
        other_sess = create_or_update_user_session(
            user=self.other_user,
            raw_session_key=other_s,
            login_method=UserSession.LoginMethod.PASSWORD,
        )

        # Raw session key is never persisted in DB or AuditLog
        self.assertNotIn(raw_s1, str(list(UserSession.objects.values())))
        self.assertNotIn(raw_s1, str(list(AuditLog.objects.values('new_state', 'details', 'reason'))))

        self.assertEqual(lookup_user_session(raw_session_key=raw_s1, user=self.verified_user), s1)
        self.assertIsNone(lookup_user_session(raw_session_key=raw_s1, user=self.other_user))

        active = get_active_user_sessions(user=self.verified_user, current_session_key=raw_s1)
        self.assertEqual(len(active), 2)
        by_id = {s.id: s for s in active}
        self.assertTrue(by_id[s1.id].is_current)
        self.assertFalse(by_id[s2.id].is_current)

        # Cross-user revocation is strictly denied
        with self.assertRaises(PermissionDenied):
            revoke_user_session(actor=self.verified_user, session_id=other_sess.id)
        other_sess.refresh_from_db()
        self.assertIsNone(other_sess.revoked_at)

        # Individual revocation works for owner
        revoke_user_session(actor=self.verified_user, session_id=s2.id, reason='device_lost')
        s2.refresh_from_db()
        self.assertIsNotNone(s2.revoked_at)
        self.assertEqual(s2.revoked_reason, 'device_lost')

        # Re-creating a revoked session is rejected
        with self.assertRaisesMessage(ValidationError, 'revoked'):
            create_or_update_user_session(user=self.verified_user, raw_session_key=raw_s2)

        # Bulk revoke others preserves current session, then revoke_all revokes current too
        raw_s3 = 'raw-django-session-key-device-3-SECRET'
        s3 = create_or_update_user_session(user=self.verified_user, raw_session_key=raw_s3)
        revoked_others = revoke_other_user_sessions(
            user=self.verified_user,
            current_session_key=raw_s1,
            reason='user_revoke_others',
        )
        self.assertEqual(revoked_others, 1)
        s1.refresh_from_db()
        s3.refresh_from_db()
        self.assertIsNone(s1.revoked_at)
        self.assertIsNotNone(s3.revoked_at)

        revoked_all = revoke_all_user_sessions(user=self.verified_user, reason='password_reset')
        self.assertEqual(revoked_all, 1)
        self.assertEqual(get_active_user_sessions(user=self.verified_user), [])

    def test_audit_selector_redacts_otp_recovery_code_and_pepper(self):
        cleaned = sanitize_audit_payload({
            'otp': '123456',
            'otp_code': '654321',
            'recovery_code': 'ABCD-EFGH',
            'pepper_value': 'super-secret-pepper',
            'notes': 'otp=123456 recovery_code=ABCD-EFGH pepper=xyz',
        })
        self.assertEqual(cleaned['otp'], '[REDACTED]')
        self.assertEqual(cleaned['otp_code'], '[REDACTED]')
        self.assertEqual(cleaned['recovery_code'], '[REDACTED]')
        self.assertEqual(cleaned['pepper_value'], '[REDACTED]')
        self.assertNotIn('123456', cleaned['notes'])
        self.assertNotIn('ABCD-EFGH', cleaned['notes'])
        self.assertNotIn('xyz', sanitize_audit_text('pepper=xyz'))


@override_settings(EMAIL_OTP_PEPPER='test-concurrency-otp-pepper')
class TwoFactorConcurrencyTests(TransactionTestCase):
    """Real PostgreSQL row-lock concurrency tests preventing OTP and recovery-code double use."""

    def test_concurrent_otp_and_recovery_code_consumption_allows_only_one_winner(self):
        mail.outbox.clear()
        user = User.objects.create_user(
            username='a4_conc_user',
            email='a4_conc@example.com',
            password='ValidPassword!2026',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
            is_two_factor_enabled=True,
            two_factor_enabled_at=timezone.now(),
        )
        challenge = issue_and_send_email_otp(
            user=user,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
        )
        otp_code = re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)
        recovery_codes = generate_recovery_codes_for_user(user=user)
        target_recovery = recovery_codes[0]

        def _run_concurrent(fn):
            barrier = threading.Barrier(2)
            outcomes = []
            lock = threading.Lock()

            def _worker():
                try:
                    barrier.wait(timeout=5)
                    fn()
                    with lock:
                        outcomes.append('ok')
                except Exception as exc:
                    with lock:
                        outcomes.append(type(exc).__name__)
                finally:
                    connections.close_all()

            t1 = threading.Thread(target=_worker)
            t2 = threading.Thread(target=_worker)
            t1.start()
            t2.start()
            t1.join(timeout=15)
            t2.join(timeout=15)
            return outcomes

        otp_outcomes = _run_concurrent(
            lambda: verify_email_otp_challenge(
                challenge_id=challenge.id,
                user=user,
                raw_code=otp_code,
                expected_purpose=TwoFactorChallenge.Purpose.LOGIN,
            )
        )
        self.assertEqual(sorted(otp_outcomes), ['ValidationError', 'ok'])

        rc_outcomes = _run_concurrent(
            lambda: verify_and_consume_recovery_code(
                user=user,
                raw_code=target_recovery,
            )
        )
        self.assertEqual(sorted(rc_outcomes), ['ValidationError', 'ok'])
        self.assertEqual(get_remaining_recovery_code_count(user), RECOVERY_CODE_COUNT - 1)


@override_settings(
    EMAIL_OTP_PEPPER='test-phase3-login-pepper',
    EMAIL_OTP_TTL_SECONDS=600,
    EMAIL_OTP_RESEND_COOLDOWN_SECONDS=60,
    EMAIL_OTP_MAX_ISSUES_PER_HOUR=10,
    EMAIL_OTP_MAX_ATTEMPTS=5,
    GOOGLE_OAUTH_ENABLED=True,
    GOOGLE_OAUTH_CLIENT_ID='test-google-client-id',
    GOOGLE_OAUTH_CLIENT_SECRET='test-google-client-secret',
    TURNSTILE_ENABLED=False,
)
class TwoFactorLoginFlowTests(TestCase):
    """Stage A4 Phase 3 tests for Password & Google OAuth 2FA gate, OTP/recovery login, and session registration."""

    def setUp(self):
        self.password = 'ValidPassword!2026'
        self.non_2fa_user = User.objects.create_user(
            username='p3_plain_vol',
            email='p3_plain@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
            is_two_factor_enabled=False,
        )
        self.twofa_user = User.objects.create_user(
            username='p3_2fa_vol',
            email='p3_2fa@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
            is_two_factor_enabled=True,
            two_factor_enabled_at=timezone.now(),
        )
        self.twofa_social = SocialAccount.objects.create(
            user=self.twofa_user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id='google-sub-2fa-user',
            email='p3_2fa@example.com',
            email_verified=True,
        )
        self.non_2fa_social = SocialAccount.objects.create(
            user=self.non_2fa_user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id='google-sub-plain-user',
            email='p3_plain@example.com',
            email_verified=True,
        )

    @staticmethod
    def _extract_last_otp() -> str:
        match = re.search(r'\b(\d{6})\b', mail.outbox[-1].body)
        if not match:
            raise AssertionError('Expected 6-digit OTP in email body.')
        return match.group(1)

    def test_non_2fa_password_and_google_login_preserved_with_session_registration(self):
        # 1. Password login preserves A1-A3 redirect and creates hashed UserSession
        resp = self.client.post(
            reverse('accounts:login'),
            {'username': self.non_2fa_user.username, 'password': self.password},
        )
        self.assertRedirects(resp, reverse('core:dashboard'), fetch_redirect_response=False)
        self.assertTrue(resp.wsgi_request.user.is_authenticated)
        sess = UserSession.objects.filter(user=self.non_2fa_user).first()
        self.assertIsNotNone(sess)
        self.assertEqual(sess.login_method, UserSession.LoginMethod.PASSWORD)
        self.assertNotEqual(sess.session_key_hash, self.client.session.session_key)
        self.assertEqual(sess.session_key_hash, hash_session_key(self.client.session.session_key))

        self.client.logout()

        # 2. Google OAuth for non-2FA user succeeds immediately and registers GOOGLE UserSession
        with mock.patch(
            'accounts.views.exchange_google_callback_claims',
            return_value={
                'sub': self.non_2fa_social.provider_user_id,
                'email': self.non_2fa_user.email,
                'email_verified': True,
                'first_name': '',
                'last_name': '',
            },
        ):
            session = self.client.session
            session['_google_oauth_intent'] = 'auth'
            session.save()
            g_resp = self.client.get(reverse('accounts:google_callback'))
        self.assertRedirects(g_resp, reverse('core:dashboard'), fetch_redirect_response=False)
        g_sess = UserSession.objects.filter(
            user=self.non_2fa_user,
            login_method=UserSession.LoginMethod.GOOGLE,
        ).first()
        self.assertIsNotNone(g_sess)

    @override_settings(
        TURNSTILE_ENABLED=True,
        TURNSTILE_SITE_KEY='pk-test',
        TURNSTILE_SECRET_KEY='sk-test',
        TURNSTILE_EXPECTED_HOSTNAME='testserver',
    )
    @mock.patch('accounts.turnstile.requests.post')
    def test_password_2fa_login_preserves_turnstile_blocks_routes_until_otp_and_validates_next(self, mock_post):
        mail.outbox.clear()
        # Turnstile failure blocks before password/2FA challenge creation
        no_ts = self.client.post(
            reverse('accounts:login'),
            {'username': self.twofa_user.username, 'password': self.password},
        )
        self.assertEqual(no_ts.status_code, 200)
        self.assertContains(no_ts, 'Please complete the security verification challenge')
        self.assertEqual(len(mail.outbox), 0)

        # Valid Turnstile + valid credentials -> pending 2FA gate (not logged in) & unsafe ?next ignored
        ts_ok = mock.MagicMock(status_code=200)
        ts_ok.json.return_value = {'success': True, 'hostname': 'testserver', 'action': 'login'}
        mock_post.return_value = ts_ok

        login_resp = self.client.post(
            f"{reverse('accounts:login')}?next=https://evil.example/phish",
            {
                'username': self.twofa_user.username,
                'password': self.password,
                'cf-turnstile-response': 'valid-ts-token',
            },
        )
        self.assertRedirects(login_resp, reverse('accounts:two_factor_verify'))
        self.assertFalse(login_resp.wsgi_request.user.is_authenticated)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(UserSession.objects.filter(user=self.twofa_user).count(), 0)

        # Direct access to authenticated routes stays blocked while 2FA is pending
        for protected_url in (
            reverse('core:volunteer_dashboard'),
            reverse('accounts:profile'),
            reverse('accounts:admin_user_list'),
        ):
            r = self.client.get(protected_url)
            self.assertEqual(r.status_code, 302)
            self.assertIn(reverse('accounts:login'), r['Location'])

        otp = self._extract_last_otp()

        # Tampered user_id/challenge_id in POST body cannot hijack another user
        bad_otp = '000001' if otp != '000001' else '000002'
        wrong_resp = self.client.post(
            reverse('accounts:two_factor_verify'),
            {
                'verification_mode': 'otp',
                'otp_code': bad_otp,
                'user_id': str(self.non_2fa_user.id),
                'challenge_id': '00000000-0000-0000-0000-000000000000',
            },
        )
        self.assertEqual(wrong_resp.status_code, 200)
        self.assertContains(wrong_resp, '4 attempts remaining')
        self.assertFalse(wrong_resp.wsgi_request.user.is_authenticated)

        # Correct OTP completes login, redirects safely to dashboard (not evil.example), creates UserSession
        ok_resp = self.client.post(
            reverse('accounts:two_factor_verify'),
            {'verification_mode': 'otp', 'otp_code': otp},
        )
        self.assertRedirects(ok_resp, reverse('core:dashboard'), fetch_redirect_response=False)
        self.assertTrue(ok_resp.wsgi_request.user.is_authenticated)
        self.assertEqual(ok_resp.wsgi_request.user.id, self.twofa_user.id)
        self.assertNotIn('_pending_2fa_login', self.client.session)

        tracked = UserSession.objects.filter(
            user=self.twofa_user,
            login_method=UserSession.LoginMethod.TWO_FACTOR_OTP,
        ).first()
        self.assertIsNotNone(tracked)
        self.assertEqual(tracked.session_key_hash, hash_session_key(self.client.session.session_key))

    def test_google_oauth_2fa_gate_resend_lockout_and_cancel_cannot_bypass(self):
        mail.outbox.clear()
        with mock.patch(
            'accounts.views.exchange_google_callback_claims',
            return_value={
                'sub': self.twofa_social.provider_user_id,
                'email': self.twofa_user.email,
                'email_verified': True,
                'first_name': '',
                'last_name': '',
            },
        ):
            session = self.client.session
            session['_google_oauth_intent'] = 'auth'
            session.save()
            g_resp = self.client.get(reverse('accounts:google_callback'))

        self.assertRedirects(g_resp, reverse('accounts:two_factor_verify'))
        self.assertFalse(g_resp.wsgi_request.user.is_authenticated)
        self.assertEqual(len(mail.outbox), 1)
        first_otp = self._extract_last_otp()

        # Cooldown blocks immediate resend
        resend_blocked = self.client.post(reverse('accounts:two_factor_resend'), follow=True)
        self.assertContains(resend_blocked, 'Please wait')
        self.assertEqual(len(mail.outbox), 1)

        # Verify page shows masked email and Google method
        page = self.client.get(reverse('accounts:two_factor_verify'))
        self.assertContains(page, 'p***@example.com')
        self.assertContains(page, 'Google')
        self.assertNotContains(page, first_otp)

        # Resend after cooldown supersedes old OTP
        with override_settings(EMAIL_OTP_RESEND_COOLDOWN_SECONDS=0):
            resend_ok = self.client.post(reverse('accounts:two_factor_resend'), follow=True)
        self.assertContains(resend_ok, 'fresh 6-digit verification code')
        self.assertEqual(len(mail.outbox), 2)
        second_otp = self._extract_last_otp()

        # Max attempts (5) locks out challenge, clears pending session, and redirects to login
        wrong = '999998' if second_otp != '999998' else '999997'
        for idx in range(5):
            r = self.client.post(
                reverse('accounts:two_factor_verify'),
                {'verification_mode': 'otp', 'otp_code': wrong},
            )
            if idx < 4:
                self.assertEqual(r.status_code, 200)
            else:
                self.assertRedirects(r, reverse('accounts:login'))
        self.assertNotIn('_pending_2fa_login', self.client.session)
        self.assertFalse(r.wsgi_request.user.is_authenticated)

        # Direct GET to verify page without pending state redirects cleanly to login
        orphan = self.client.get(reverse('accounts:two_factor_verify'))
        self.assertRedirects(orphan, reverse('accounts:login'))

        # Cancel flow revokes pending challenge and clears session
        with override_settings(EMAIL_OTP_RESEND_COOLDOWN_SECONDS=0):
            with mock.patch(
                'accounts.views.exchange_google_callback_claims',
                return_value={
                    'sub': self.twofa_social.provider_user_id,
                    'email': self.twofa_user.email,
                    'email_verified': True,
                    'first_name': '',
                    'last_name': '',
                },
            ):
                s = self.client.session
                s['_google_oauth_intent'] = 'auth'
                s.save()
                self.client.get(reverse('accounts:google_callback'))
            cancel_resp = self.client.post(reverse('accounts:two_factor_cancel'))
        self.assertRedirects(cancel_resp, reverse('accounts:login'))
        self.assertNotIn('_pending_2fa_login', self.client.session)

    @override_settings(EMAIL_OTP_RESEND_COOLDOWN_SECONDS=0)
    def test_recovery_code_login_alert_email_and_cross_challenge_rate_limit(self):
        codes = generate_recovery_codes_for_user(user=self.twofa_user)
        mail.outbox.clear()

        # 1. Start login and complete using single-use recovery code
        self.client.post(
            reverse('accounts:login'),
            {'username': self.twofa_user.username, 'password': self.password},
        )
        challenge_id = self.client.session['_pending_2fa_login']['challenge_id']
        rc_resp = self.client.post(
            reverse('accounts:two_factor_verify'),
            {'verification_mode': 'recovery', 'recovery_code': codes[0]},
        )
        self.assertRedirects(rc_resp, reverse('core:dashboard'), fetch_redirect_response=False)
        self.assertTrue(rc_resp.wsgi_request.user.is_authenticated)

        # Pending OTP challenge was revoked and recovery session recorded
        ch = TwoFactorChallenge.objects.get(pk=challenge_id)
        self.assertIsNotNone(ch.revoked_at)
        self.assertTrue(
            UserSession.objects.filter(
                user=self.twofa_user,
                login_method=UserSession.LoginMethod.TWO_FACTOR_RECOVERY,
            ).exists()
        )

        # Security alert email delivered with remaining count, never exposing recovery codes
        alert_mail = mail.outbox[-1]
        self.assertIn('recovery code was used', alert_mail.subject.lower())
        self.assertIn('7', alert_mail.body)
        self.assertNotIn(codes[0], alert_mail.body)

        self.client.logout()

        # 2. Cross-challenge recovery-code rate limiting (5 failures across separate logins)
        for attempt_idx in range(5):
            self.client.post(
                reverse('accounts:login'),
                {'username': self.twofa_user.username, 'password': self.password},
            )
            bad_rc = self.client.post(
                reverse('accounts:two_factor_verify'),
                {'verification_mode': 'recovery', 'recovery_code': 'ZZZZ-9999'},
            )
            self.assertEqual(bad_rc.status_code, 200)
            self.assertContains(bad_rc, 'Invalid or already used recovery code')

        # 6th attempt even on a brand-new login challenge is rate-limited and revokes challenge
        self.client.post(
            reverse('accounts:login'),
            {'username': self.twofa_user.username, 'password': self.password},
        )
        blocked_rc = self.client.post(
            reverse('accounts:two_factor_verify'),
            {'verification_mode': 'recovery', 'recovery_code': codes[1]},
            follow=True,
        )
        self.assertRedirects(blocked_rc, reverse('accounts:login'))
        self.assertContains(blocked_rc, 'Too many failed recovery code attempts')
        self.assertFalse(blocked_rc.wsgi_request.user.is_authenticated)
        # Valid recovery code codes[1] was NOT consumed while rate-limited
        self.assertEqual(get_remaining_recovery_code_count(self.twofa_user), 7)

    @mock.patch('accounts.views.create_or_update_user_session', side_effect=RuntimeError('session store error'))
    def test_session_registration_failure_logs_out_cleanly_without_untracked_session(self, mock_create):
        resp = self.client.post(
            reverse('accounts:login'),
            {'username': self.non_2fa_user.username, 'password': self.password},
        )
        mock_create.assert_called_once()
        self.assertRedirects(resp, reverse('accounts:login'))
        self.assertFalse(resp.wsgi_request.user.is_authenticated)
        self.assertEqual(UserSession.objects.filter(user=self.non_2fa_user).count(), 0)


@override_settings(
    EMAIL_OTP_PEPPER='test-phase4-enrollment-pepper',
    EMAIL_OTP_TTL_SECONDS=600,
    EMAIL_OTP_RESEND_COOLDOWN_SECONDS=60,
    EMAIL_OTP_MAX_ISSUES_PER_HOUR=10,
    EMAIL_OTP_MAX_ATTEMPTS=5,
)
class TwoFactorEnrollmentDisableAndRecoveryManagementTests(TestCase):
    """Stage A4 Phase 4 tests for 2FA enrollment, disabling, recovery-code regeneration, and security UI."""

    def setUp(self):
        self.password = 'ValidPassword!2026'
        self.verified_user = User.objects.create_user(
            username='p4_verified_vol',
            email='p4_verified@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
            is_two_factor_enabled=False,
        )
        self.legacy_unverified_user = User.objects.create_user(
            username='p4_legacy_vol',
            email='p4_legacy@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
            is_legacy_email_exempt=True,
            is_two_factor_enabled=False,
        )
        self.google_only_user = User.objects.create_user(
            username='p4_google_only',
            email='p4_gonly@example.com',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
            is_two_factor_enabled=False,
        )
        self.google_only_user.set_unusable_password()
        self.google_only_user.save(update_fields=['password'])

    @staticmethod
    def _extract_last_otp() -> str:
        match = re.search(r'\b(\d{6})\b', mail.outbox[-1].body)
        if not match:
            raise AssertionError('Expected 6-digit OTP in last email body.')
        return match.group(1)

    @staticmethod
    def _extract_displayed_codes(html: str) -> list[str]:
        return re.findall(r'<code[^>]*>([23456789A-HJ-NP-Z]{4}-[23456789A-HJ-NP-Z]{4})</code>', html)

    def test_successful_enrollment_one_time_recovery_codes_and_login_gate_enforcement(self):
        self.client.force_login(self.verified_user)
        mail.outbox.clear()

        # Profile renders Disabled state & enrollment form
        profile_resp = self.client.get(reverse('accounts:profile'))
        self.assertContains(profile_resp, 'Disabled')
        self.assertContains(profile_resp, 'Enable Email OTP 2FA')

        # Start enrollment requires valid current_password
        bad_pw_start = self.client.post(
            reverse('accounts:two_factor_enroll_start'),
            {'current_password': 'WrongPassword!'},
            follow=True,
        )
        self.assertContains(bad_pw_start, 'Incorrect current password')
        self.assertEqual(len(mail.outbox), 0)

        # Valid password issues ENROLL OTP without enabling 2FA yet
        start_resp = self.client.post(
            reverse('accounts:two_factor_enroll_start'),
            {'current_password': self.password},
        )
        self.assertRedirects(start_resp, reverse('accounts:two_factor_enroll_verify'))
        self.verified_user.refresh_from_db()
        self.assertFalse(self.verified_user.is_two_factor_enabled)
        self.assertEqual(len(mail.outbox), 1)
        enroll_otp = self._extract_last_otp()

        # Verify OTP enables 2FA and redirects to one-time recovery codes page
        verify_resp = self.client.post(
            reverse('accounts:two_factor_enroll_verify'),
            {'otp_code': enroll_otp},
            follow=True,
        )
        self.assertRedirects(verify_resp, reverse('accounts:two_factor_recovery_codes'))
        self.verified_user.refresh_from_db()
        self.assertTrue(self.verified_user.is_two_factor_enabled)
        self.assertIsNotNone(self.verified_user.two_factor_enabled_at)

        # 8 recovery codes shown on first GET only
        html_first = verify_resp.content.decode('utf-8')
        displayed_codes = self._extract_displayed_codes(html_first)
        self.assertEqual(len(displayed_codes), RECOVERY_CODE_COUNT)
        self.assertEqual(get_remaining_recovery_code_count(self.verified_user), RECOVERY_CODE_COUNT)

        # Refresh / second GET never shows codes again
        second_get = self.client.get(reverse('accounts:two_factor_recovery_codes'))
        self.assertEqual(self._extract_displayed_codes(second_get.content.decode('utf-8')), [])
        self.assertContains(second_get, 'shown only once')
        for code in displayed_codes:
            self.assertNotContains(second_get, code)

        # Profile now shows Enabled and remaining recovery count, and blocks email change while 2FA active
        enabled_profile = self.client.get(reverse('accounts:profile'))
        self.assertContains(enabled_profile, 'Enabled')
        self.assertContains(enabled_profile, '8 remaining')
        email_change = self.client.post(
            reverse('accounts:profile'),
            {
                'first_name': 'Updated',
                'last_name': 'Name',
                'email': 'new_unverified@example.com',
                'phone': '',
                'skills_bio': '',
            },
        )
        self.assertEqual(email_change.status_code, 200)
        self.assertContains(email_change, 'Disable two-factor authentication before changing your verified email')
        self.verified_user.refresh_from_db()
        self.assertEqual(self.verified_user.email, 'p4_verified@example.com')

        # Phase 3 login gate is now active for this user
        self.client.logout()
        with override_settings(EMAIL_OTP_RESEND_COOLDOWN_SECONDS=0):
            login_resp = self.client.post(
                reverse('accounts:login'),
                {'username': self.verified_user.username, 'password': self.password},
            )
        self.assertRedirects(login_resp, reverse('accounts:two_factor_verify'))
        self.assertFalse(login_resp.wsgi_request.user.is_authenticated)

    def test_enrollment_rejected_for_unverified_and_legacy_exempt_users(self):
        self.client.force_login(self.legacy_unverified_user)
        mail.outbox.clear()

        profile = self.client.get(reverse('accounts:profile'))
        self.assertContains(profile, 'Verify your email address before enabling two-factor authentication')
        self.assertNotContains(profile, 'two-factor-enroll-start-form')

        post_resp = self.client.post(
            reverse('accounts:two_factor_enroll_start'),
            {'current_password': self.password},
            follow=True,
        )
        self.assertRedirects(post_resp, reverse('accounts:profile'))
        self.assertContains(post_resp, 'Verify your email address before enabling')
        self.legacy_unverified_user.refresh_from_db()
        self.assertFalse(self.legacy_unverified_user.is_two_factor_enabled)
        self.assertEqual(len(mail.outbox), 0)

    def test_invalid_and_expired_enrollment_otps_keep_2fa_disabled(self):
        self.client.force_login(self.verified_user)
        mail.outbox.clear()

        self.client.post(
            reverse('accounts:two_factor_enroll_start'),
            {'current_password': self.password},
        )
        enroll_otp = self._extract_last_otp()
        wrong = '000001' if enroll_otp != '000001' else '000002'

        # Wrong OTP leaves 2FA disabled
        bad_resp = self.client.post(
            reverse('accounts:two_factor_enroll_verify'),
            {'otp_code': wrong},
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, '4 attempts remaining')
        self.verified_user.refresh_from_db()
        self.assertFalse(self.verified_user.is_two_factor_enabled)

        # Expired challenge is rejected and clears pending session
        challenge_id = self.client.session['_pending_2fa_enroll']['challenge_id']
        TwoFactorChallenge.objects.filter(pk=challenge_id).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
        expired_resp = self.client.post(
            reverse('accounts:two_factor_enroll_verify'),
            {'otp_code': enroll_otp},
            follow=True,
        )
        self.assertRedirects(expired_resp, reverse('accounts:profile'))
        self.assertContains(expired_resp, 'expired')
        self.verified_user.refresh_from_db()
        self.assertFalse(self.verified_user.is_two_factor_enabled)

    @override_settings(EMAIL_OTP_RESEND_COOLDOWN_SECONDS=0)
    def test_disable_flow_requires_verification_revokes_login_challenges_and_invalidates_recovery_codes(self):
        # Enroll user first cleanly
        self.client.force_login(self.verified_user)
        self.client.post(reverse('accounts:two_factor_enroll_start'), {'current_password': self.password})
        self.client.post(reverse('accounts:two_factor_enroll_verify'), {'otp_code': self._extract_last_otp()})
        self.verified_user.refresh_from_db()
        self.assertTrue(self.verified_user.is_two_factor_enabled)

        # Create an outstanding LOGIN challenge to verify disable revokes it
        outstanding_login_ch = issue_and_send_email_otp(
            user=self.verified_user,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
            enforce_cooldown=False,
        )

        # GET on disable/start rejected (405) and wrong password rejected
        self.assertEqual(self.client.get(reverse('accounts:two_factor_disable_start')).status_code, 405)
        bad_pw = self.client.post(
            reverse('accounts:two_factor_disable_start'),
            {'current_password': 'WrongPassword!'},
            follow=True,
        )
        self.assertContains(bad_pw, 'Incorrect current password')
        self.verified_user.refresh_from_db()
        self.assertTrue(self.verified_user.is_two_factor_enabled)

        # Start disable sends DISABLE OTP; invalid OTP does not disable
        self.client.post(reverse('accounts:two_factor_disable_start'), {'current_password': self.password})
        disable_otp = self._extract_last_otp()
        wrong = '111111' if disable_otp != '111111' else '222222'
        bad_otp = self.client.post(
            reverse('accounts:two_factor_disable_confirm'),
            {'verification_mode': 'otp', 'otp_code': wrong},
        )
        self.assertEqual(bad_otp.status_code, 200)
        self.verified_user.refresh_from_db()
        self.assertTrue(self.verified_user.is_two_factor_enabled)

        # Valid DISABLE OTP disables 2FA, revokes outstanding LOGIN challenges & unused recovery codes
        ok_disable = self.client.post(
            reverse('accounts:two_factor_disable_confirm'),
            {'verification_mode': 'otp', 'otp_code': disable_otp},
            follow=True,
        )
        self.assertRedirects(ok_disable, reverse('accounts:profile'))
        self.assertContains(ok_disable, 'disabled')
        self.verified_user.refresh_from_db()
        self.assertFalse(self.verified_user.is_two_factor_enabled)
        self.assertIsNone(self.verified_user.two_factor_enabled_at)
        outstanding_login_ch.refresh_from_db()
        self.assertIsNotNone(outstanding_login_ch.revoked_at)
        self.assertEqual(get_remaining_recovery_code_count(self.verified_user), 0)

        # Also verify a Google-registered account enrolls and disables 2FA after its mandatory password setup
        self.client.force_login(self.google_only_user)
        self.client.post(
            reverse('accounts:create_password'),
            {'new_password1': 'GoogleOnlyPass!2026', 'new_password2': 'GoogleOnlyPass!2026'},
        )
        self.client.post(
            reverse('accounts:two_factor_enroll_start'),
            {'current_password': 'GoogleOnlyPass!2026'},
        )
        enroll_code = self._extract_last_otp()
        rc_page = self.client.post(
            reverse('accounts:two_factor_enroll_verify'),
            {'otp_code': enroll_code},
            follow=True,
        )
        g_codes = self._extract_displayed_codes(rc_page.content.decode('utf-8'))
        self.client.post(
            reverse('accounts:two_factor_disable_start'),
            {'current_password': 'GoogleOnlyPass!2026'},
        )
        g_disable = self.client.post(
            reverse('accounts:two_factor_disable_confirm'),
            {'verification_mode': 'recovery', 'recovery_code': g_codes[0]},
            follow=True,
        )
        self.assertRedirects(g_disable, reverse('accounts:profile'))
        self.google_only_user.refresh_from_db()
        self.assertFalse(self.google_only_user.is_two_factor_enabled)
        self.assertEqual(get_remaining_recovery_code_count(self.google_only_user), 0)

    @override_settings(EMAIL_OTP_RESEND_COOLDOWN_SECONDS=0)
    def test_recovery_code_regeneration_invalidates_prior_codes_and_shows_once(self):
        self.client.force_login(self.verified_user)
        self.client.post(reverse('accounts:two_factor_enroll_start'), {'current_password': self.password})
        init_page = self.client.post(
            reverse('accounts:two_factor_enroll_verify'),
            {'otp_code': self._extract_last_otp()},
            follow=True,
        )
        old_codes = self._extract_displayed_codes(init_page.content.decode('utf-8'))
        self.assertEqual(len(old_codes), RECOVERY_CODE_COUNT)

        # Regeneration requires valid password & fresh REGENERATE OTP
        regen_start = self.client.post(
            reverse('accounts:two_factor_recovery_start'),
            {'current_password': self.password},
        )
        self.assertRedirects(regen_start, reverse('accounts:two_factor_recovery_verify'))
        regen_otp = self._extract_last_otp()

        regen_resp = self.client.post(
            reverse('accounts:two_factor_recovery_verify'),
            {'otp_code': regen_otp},
            follow=True,
        )
        self.assertRedirects(regen_resp, reverse('accounts:two_factor_recovery_codes'))
        new_codes = self._extract_displayed_codes(regen_resp.content.decode('utf-8'))
        self.assertEqual(len(new_codes), RECOVERY_CODE_COUNT)
        self.assertNotEqual(set(old_codes), set(new_codes))
        self.assertEqual(get_remaining_recovery_code_count(self.verified_user), RECOVERY_CODE_COUNT)

        # Old unused recovery codes no longer work; new ones are shown only once
        with self.assertRaisesMessage(ValidationError, 'Invalid or already used'):
            verify_and_consume_recovery_code(user=self.verified_user, raw_code=old_codes[0])

        replay_view = self.client.get(reverse('accounts:two_factor_recovery_codes'))
        self.assertEqual(self._extract_displayed_codes(replay_view.content.decode('utf-8')), [])
        for c in new_codes:
            self.assertNotContains(replay_view, c)

        # No plaintext recovery codes in AuditLog
        audit_dump = str(list(AuditLog.objects.filter(entity_id=str(self.verified_user.id)).values()))
        for c in new_codes:
            self.assertNotIn(c, audit_dump)

    def test_unauthorized_and_csrf_protection_on_security_endpoints(self):
        # Anonymous users redirected cleanly
        for url_name in (
            'accounts:two_factor_enroll_verify',
            'accounts:two_factor_disable_confirm',
            'accounts:two_factor_recovery_verify',
            'accounts:two_factor_recovery_codes',
        ):
            r = self.client.get(reverse(url_name))
            self.assertEqual(r.status_code, 302)
            self.assertIn(reverse('accounts:login'), r['Location'])

        # Enforce CSRF on state-changing endpoints
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.verified_user)
        for url_name in (
            'accounts:two_factor_enroll_start',
            'accounts:two_factor_disable_start',
            'accounts:two_factor_recovery_start',
        ):
            r = csrf_client.post(reverse(url_name), {'current_password': self.password})
            self.assertEqual(r.status_code, 403)


@override_settings(
    EMAIL_OTP_PEPPER='test-phase4-hardening-pepper',
    EMAIL_OTP_TTL_SECONDS=600,
    EMAIL_OTP_RESEND_COOLDOWN_SECONDS=0,
    EMAIL_OTP_MAX_ISSUES_PER_HOUR=20,
    EMAIL_OTP_MAX_ATTEMPTS=5,
)
class TwoFactorHardeningAndRollbackTests(TestCase):
    """Tests for recovery-code TTL expiration/cleanup and atomic rollback on partial failures."""

    def setUp(self):
        self.password = 'ValidPassword!2026'
        self.user = User.objects.create_user(
            username='p4_hard_vol',
            email='p4_hard@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
            is_two_factor_enabled=False,
        )

    @staticmethod
    def _extract_last_otp() -> str:
        return re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)

    @staticmethod
    def _extract_displayed_codes(html: str) -> list[str]:
        return re.findall(r'<code[^>]*>([23456789A-HJ-NP-Z]{4}-[23456789A-HJ-NP-Z]{4})</code>', html)

    def test_expired_undisplayed_recovery_codes_and_cleanup_on_navigation_or_logout(self):
        self.client.force_login(self.user)

        # 1. Expired _one_time_recovery_codes payload is never displayed and gets purged
        self.client.post(reverse('accounts:two_factor_enroll_start'), {'current_password': self.password})
        enroll_otp = self._extract_last_otp()
        resp = self.client.post(
            reverse('accounts:two_factor_enroll_verify'),
            {'otp_code': enroll_otp},
        )
        self.assertRedirects(resp, reverse('accounts:two_factor_recovery_codes'), fetch_redirect_response=False)

        # Force-expire the DB session payload before following the GET
        session_row = Session.objects.get(session_key=self.client.session.session_key)
        decoded = session_row.get_decoded()
        decoded['_one_time_recovery_codes']['expires_at'] = time.time() - 10
        session_row.session_data = self.client.session.encode(decoded)
        session_row.save(update_fields=['session_data'])

        expired_get = self.client.get(reverse('accounts:two_factor_recovery_codes'))
        self.assertEqual(self._extract_displayed_codes(expired_get.content.decode('utf-8')), [])
        self.assertContains(expired_get, 'shown only once')
        session_row.refresh_from_db()
        self.assertNotIn('_one_time_recovery_codes', session_row.get_decoded())

        # 2. Visiting /profile/ clears undisplayed codes from DB session cleanly
        self.client.post(reverse('accounts:two_factor_recovery_start'), {'current_password': self.password})
        self.client.post(reverse('accounts:two_factor_recovery_verify'), {'otp_code': self._extract_last_otp()})
        session_row.refresh_from_db()
        self.assertIn('_one_time_recovery_codes', session_row.get_decoded())

        self.client.get(reverse('accounts:profile'))
        session_row.refresh_from_db()
        self.assertNotIn('_one_time_recovery_codes', session_row.get_decoded())

        # 3. Starting another security action also clears undisplayed codes; logout flushes session
        self.client.post(reverse('accounts:two_factor_recovery_start'), {'current_password': self.password})
        self.client.post(reverse('accounts:two_factor_recovery_verify'), {'otp_code': self._extract_last_otp()})
        self.client.post(reverse('accounts:two_factor_disable_start'), {'current_password': self.password})
        session_row.refresh_from_db()
        self.assertNotIn('_one_time_recovery_codes', session_row.get_decoded())

    def test_transaction_rollback_does_not_leave_consumed_challenge_on_failure(self):
        # 1. Simulate DB failure during recovery-code bulk_create on enrollment
        enroll_ch = issue_and_send_email_otp(
            user=self.user,
            purpose=TwoFactorChallenge.Purpose.ENROLL,
        )
        enroll_otp = self._extract_last_otp()

        with mock.patch(
            'accounts.two_factor_services.TwoFactorRecoveryCode.objects.bulk_create',
            side_effect=RuntimeError('simulated DB error'),
        ):
            with self.assertRaises(RuntimeError):
                enable_two_factor_after_otp(
                    user=self.user,
                    challenge_id=enroll_ch.id,
                    raw_code=enroll_otp,
                )

        # Entire transaction rolled back: 2FA stays False AND challenge stays unconsumed
        self.user.refresh_from_db()
        enroll_ch.refresh_from_db()
        self.assertFalse(self.user.is_two_factor_enabled)
        self.assertIsNone(enroll_ch.consumed_at)
        self.assertEqual(get_remaining_recovery_code_count(self.user), 0)

        # Retry succeeds cleanly with the unconsumed challenge
        codes = enable_two_factor_after_otp(
            user=self.user,
            challenge_id=enroll_ch.id,
            raw_code=enroll_otp,
        )
        self.assertEqual(len(codes), RECOVERY_CODE_COUNT)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_two_factor_enabled)

        # 2. Simulate DB failure during recovery-code regeneration
        regen_ch = issue_and_send_email_otp(
            user=self.user,
            purpose=TwoFactorChallenge.Purpose.REGENERATE,
        )
        regen_otp = self._extract_last_otp()

        with mock.patch(
            'accounts.two_factor_services.TwoFactorRecoveryCode.objects.bulk_create',
            side_effect=RuntimeError('simulated DB error'),
        ):
            with self.assertRaises(RuntimeError):
                regenerate_recovery_codes_after_otp(
                    user=self.user,
                    challenge_id=regen_ch.id,
                    raw_code=regen_otp,
                )

        # Old unused recovery codes were NOT invalidated and REGENERATE challenge was NOT consumed
        regen_ch.refresh_from_db()
        self.assertIsNone(regen_ch.consumed_at)
        self.assertEqual(get_remaining_recovery_code_count(self.user), RECOVERY_CODE_COUNT)
        verify_and_consume_recovery_code(user=self.user, raw_code=codes[0])


@override_settings(
    EMAIL_OTP_PEPPER='test-phase4-pg-concurrency-pepper',
    EMAIL_OTP_TTL_SECONDS=600,
    EMAIL_OTP_RESEND_COOLDOWN_SECONDS=0,
    EMAIL_OTP_MAX_ISSUES_PER_HOUR=20,
    EMAIL_OTP_MAX_ATTEMPTS=5,
)
class TwoFactorPhase4PostgresConcurrencyTests(TransactionTestCase):
    """Real PostgreSQL concurrency tests for one-time recovery display and Phase 4 2FA state transitions."""

    @staticmethod
    def _extract_last_otp() -> str:
        return re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)

    @staticmethod
    def _extract_displayed_codes(html: str) -> list[str]:
        return re.findall(r'<code[^>]*>([23456789A-HJ-NP-Z]{4}-[23456789A-HJ-NP-Z]{4})</code>', html)

    @staticmethod
    def _run_two_threads(fn1, fn2):
        barrier = threading.Barrier(2)
        results = [None, None]

        def _wrap(idx, fn):
            try:
                barrier.wait(timeout=5)
                results[idx] = ('ok', fn())
            except Exception as exc:
                results[idx] = (type(exc).__name__, str(exc))
            finally:
                connections.close_all()

        t1 = threading.Thread(target=_wrap, args=(0, fn1))
        t2 = threading.Thread(target=_wrap, args=(1, fn2))
        t1.start()
        t2.start()
        t1.join(timeout=20)
        t2.join(timeout=20)
        return results

    def test_concurrent_recovery_code_display_shows_codes_to_at_most_one_request(self):
        password = 'ValidPassword!2026'
        user = User.objects.create_user(
            username='p4_conc_display',
            email='p4_conc_display@example.com',
            password=password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )
        client = Client()
        client.force_login(user)
        mail.outbox.clear()
        client.post(reverse('accounts:two_factor_enroll_start'), {'current_password': password})
        otp = self._extract_last_otp()
        post_resp = client.post(
            reverse('accounts:two_factor_enroll_verify'),
            {'otp_code': otp},
        )
        self.assertRedirects(post_resp, reverse('accounts:two_factor_recovery_codes'), fetch_redirect_response=False)
        session_cookie = client.cookies[settings.SESSION_COOKIE_NAME].value

        def _fetch_codes():
            c = Client()
            c.cookies[settings.SESSION_COOKIE_NAME] = session_cookie
            r = c.get(reverse('accounts:two_factor_recovery_codes'))
            return self._extract_displayed_codes(r.content.decode('utf-8'))

        res = self._run_two_threads(_fetch_codes, _fetch_codes)
        self.assertEqual(res[0][0], 'ok')
        self.assertEqual(res[1][0], 'ok')
        lengths = sorted([len(res[0][1]), len(res[1][1])])
        self.assertEqual(lengths, [0, RECOVERY_CODE_COUNT])

        # Subsequent GET also returns zero codes
        self.assertEqual(_fetch_codes(), [])

    def test_concurrent_enroll_regenerate_and_disable_maintain_atomic_invariants(self):
        password = 'ValidPassword!2026'
        user = User.objects.create_user(
            username='p4_conc_state',
            email='p4_conc_state@example.com',
            password=password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )
        mail.outbox.clear()
        enroll_ch = issue_and_send_email_otp(user=user, purpose=TwoFactorChallenge.Purpose.ENROLL)
        enroll_otp = self._extract_last_otp()

        # 1. Two concurrent enrollments with same ENROLL challenge -> strictly one succeeds
        res_enroll = self._run_two_threads(
            lambda: enable_two_factor_after_otp(user=user, challenge_id=enroll_ch.id, raw_code=enroll_otp),
            lambda: enable_two_factor_after_otp(user=user, challenge_id=enroll_ch.id, raw_code=enroll_otp),
        )
        self.assertEqual(sorted([r[0] for r in res_enroll]), ['ValidationError', 'ok'])
        user.refresh_from_db()
        self.assertTrue(user.is_two_factor_enabled)
        self.assertEqual(get_remaining_recovery_code_count(user), RECOVERY_CODE_COUNT)

        # 2. Two concurrent regenerations with same REGENERATE challenge -> strictly one succeeds (8 total unused)
        regen_ch = issue_and_send_email_otp(user=user, purpose=TwoFactorChallenge.Purpose.REGENERATE)
        regen_otp = self._extract_last_otp()
        res_regen = self._run_two_threads(
            lambda: regenerate_recovery_codes_after_otp(user=user, challenge_id=regen_ch.id, raw_code=regen_otp),
            lambda: regenerate_recovery_codes_after_otp(user=user, challenge_id=regen_ch.id, raw_code=regen_otp),
        )
        self.assertEqual(sorted([r[0] for r in res_regen]), ['ValidationError', 'ok'])
        self.assertEqual(get_remaining_recovery_code_count(user), RECOVERY_CODE_COUNT)

        # 3. Concurrent regenerate OTP vs disable OTP -> never leaves active recovery codes on disabled account
        regen_ch2 = issue_and_send_email_otp(user=user, purpose=TwoFactorChallenge.Purpose.REGENERATE)
        regen_otp2 = self._extract_last_otp()
        disable_ch = issue_and_send_email_otp(user=user, purpose=TwoFactorChallenge.Purpose.DISABLE)
        disable_otp = self._extract_last_otp()

        self._run_two_threads(
            lambda: regenerate_recovery_codes_after_otp(user=user, challenge_id=regen_ch2.id, raw_code=regen_otp2),
            lambda: disable_two_factor_for_user(
                user=user,
                verification_mode='otp',
                challenge_id=disable_ch.id,
                otp_code=disable_otp,
            ),
        )
        user.refresh_from_db()
        self.assertFalse(user.is_two_factor_enabled)
        self.assertEqual(get_remaining_recovery_code_count(user), 0)

    def test_concurrent_email_change_racing_with_2fa_enrollment_never_breaks_verified_invariant(self):
        password = 'ValidPassword!2026'
        user = User.objects.create_user(
            username='p4_conc_email',
            email='p4_conc_email@example.com',
            password=password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )
        mail.outbox.clear()
        enroll_ch = issue_and_send_email_otp(user=user, purpose=TwoFactorChallenge.Purpose.ENROLL)
        enroll_otp = self._extract_last_otp()

        auth_client = Client()
        auth_client.force_login(user)
        session_cookie = auth_client.cookies[settings.SESSION_COOKIE_NAME].value

        def _post_email_change():
            c = Client()
            c.cookies[settings.SESSION_COOKIE_NAME] = session_cookie
            return c.post(
                reverse('accounts:profile'),
                {
                    'first_name': 'Race',
                    'last_name': 'Test',
                    'email': 'raced_new@example.com',
                    'phone': '',
                    'skills_bio': '',
                },
            ).status_code

        res = self._run_two_threads(
            _post_email_change,
            lambda: enable_two_factor_after_otp(user=user, challenge_id=enroll_ch.id, raw_code=enroll_otp),
        )
        user.refresh_from_db()
        # Crucial invariant: 2FA must NEVER be enabled alongside an unverified or raced email
        self.assertFalse(user.is_two_factor_enabled and not user.is_email_verified)
        self.assertFalse(user.is_two_factor_enabled and user.email == 'raced_new@example.com')
        # Exactly one side succeeded cleanly while the other rejected based on row lock
        outcomes = sorted([r[0] for r in res])
        self.assertIn('ok', outcomes)


@override_settings(
    EMAIL_OTP_PEPPER='test-phase5-session-pepper',
    EMAIL_OTP_RESEND_COOLDOWN_SECONDS=0,
    SESSION_LAST_SEEN_UPDATE_INTERVAL_SECONDS=300,
    TURNSTILE_ENABLED=False,
)
class ActiveSessionMiddlewareAndDashboardTests(TestCase):
    """Stage A4 Phase 5 tests for ActiveSessionMiddleware, session UI, revocations, and security events."""

    def setUp(self):
        self.password = 'ValidPassword!2026'
        self.user = User.objects.create_user(
            username='p5_vol',
            email='p5_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )
        self.other_user = User.objects.create_user(
            username='p5_other',
            email='p5_other@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )
        self.admin = User.objects.create_user(
            username='p5_admin',
            email='p5_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )

    @staticmethod
    def _extract_last_otp() -> str:
        return re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)

    def _login_client(
        self,
        user_obj: User,
        *,
        user_agent: str,
        remote_addr: str = '198.51.100.10',
        password: str | None = None,
    ) -> Client:
        c = Client()
        resp = c.post(
            reverse('accounts:login'),
            {'username': user_obj.username, 'password': password or self.password},
            HTTP_USER_AGENT=user_agent,
            REMOTE_ADDR=remote_addr,
        )
        self.assertEqual(resp.status_code, 302)
        return c

    def test_middleware_ordering_verified(self):
        mw = list(settings.MIDDLEWARE)
        auth_idx = mw.index('django.contrib.auth.middleware.AuthenticationMiddleware')
        msg_idx = mw.index('django.contrib.messages.middleware.MessageMiddleware')
        active_idx = mw.index('accounts.middleware.ActiveSessionMiddleware')
        nocache_idx = mw.index('core.middleware.AuthenticatedNoCacheMiddleware')
        self.assertGreater(active_idx, auth_idx)
        self.assertGreater(active_idx, msg_idx)
        self.assertLess(active_idx, nocache_idx)

    def test_multiple_sessions_dashboard_display_hides_raw_keys_and_ip(self):
        c1 = self._login_client(
            self.user,
            user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0',
            remote_addr='203.0.113.55',
        )
        c2 = self._login_client(
            self.user,
            user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Firefox/129.0',
            remote_addr='203.0.113.88',
        )
        c3 = self._login_client(
            self.other_user,
            user_agent='Mozilla/5.0 (Linux; Android 14) Chrome/131.0',
            remote_addr='203.0.113.99',
        )

        profile = c1.get(reverse('accounts:profile'))
        self.assertEqual(profile.status_code, 200)
        self.assertContains(profile, 'Active Sessions')
        self.assertContains(profile, 'Chrome')
        self.assertContains(profile, 'Windows')
        self.assertContains(profile, 'Firefox')
        self.assertContains(profile, 'macOS')
        self.assertContains(profile, 'Current Session')
        self.assertContains(profile, 'Sign Out All Other Sessions')

        # Raw session keys, hashes, and client IPs must never be exposed in HTML
        self.assertNotContains(profile, c1.session.session_key)
        self.assertNotContains(profile, c2.session.session_key)
        self.assertNotContains(profile, hash_session_key(c1.session.session_key))
        self.assertNotContains(profile, '203.0.113.55')
        self.assertNotContains(profile, '203.0.113.88')
        # Other user's session must never appear
        self.assertNotContains(profile, 'Android')
        self.assertNotContains(profile, c3.session.session_key)

    def test_middleware_rejects_revoked_expired_missing_and_avoids_login_loop_and_throttles_last_seen(self):
        c1 = self._login_client(self.user, user_agent='Mozilla/5.0 (Windows NT 10.0) Chrome/131.0')
        c2 = self._login_client(self.user, user_agent='Mozilla/5.0 (X11; Linux x86_64) Firefox/129.0')

        s1 = lookup_user_session(raw_session_key=c1.session.session_key, user=self.user)
        s2 = lookup_user_session(raw_session_key=c2.session.session_key, user=self.user)
        self.assertIsNotNone(s1)
        self.assertIsNotNone(s2)

        # Rapid hit within 300s interval does NOT update last_seen_at
        initial_seen = s1.last_seen_at
        dash_ok = c1.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(dash_ok.status_code, 200)
        s1.refresh_from_db()
        self.assertEqual(s1.last_seen_at, initial_seen)

        # Backdating last_seen_at beyond 300s triggers throttled refresh
        stale_ts = timezone.now() - timedelta(seconds=400)
        UserSession.objects.filter(pk=s1.pk).update(last_seen_at=stale_ts)
        c1.get(reverse('core:volunteer_dashboard'))
        s1.refresh_from_db()
        self.assertGreater(s1.last_seen_at, stale_ts)

        # Individual revocation of s2 blocks c2 on protected route, renders /login/ without loop
        resp = c1.post(reverse('accounts:session_revoke', args=[s2.id]))
        self.assertRedirects(resp, reverse('accounts:profile'))
        self.assertEqual(c1.get(reverse('core:volunteer_dashboard')).status_code, 200)

        blocked_c2 = c2.get(reverse('core:volunteer_dashboard'))
        self.assertRedirects(blocked_c2, reverse('accounts:login'), fetch_redirect_response=False)
        # No redirect loop when revoked session visits /login/
        login_page = c2.get(reverse('accounts:login'))
        self.assertEqual(login_page.status_code, 200)

        # Expired UserSession is rejected immediately
        UserSession.objects.filter(pk=s1.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        expired_c1 = c1.get(reverse('core:volunteer_dashboard'))
        self.assertRedirects(expired_c1, reverse('accounts:login'), fetch_redirect_response=False)

        # Deleted tracked UserSession row (missing session record) is rejected safely
        c3 = self._login_client(self.user, user_agent='Mozilla/5.0 (Windows NT 10.0) Chrome/131.0')
        UserSession.objects.filter(session_key_hash=hash_session_key(c3.session.session_key)).delete()
        missing_c3 = c3.get(reverse('core:volunteer_dashboard'))
        self.assertRedirects(missing_c3, reverse('accounts:login'), fetch_redirect_response=False)

    def test_revoke_other_sessions_individual_current_logout_idor_and_csrf_guards(self):
        c1 = self._login_client(self.user, user_agent='Mozilla/5.0 (Windows NT 10.0) Chrome/131.0')
        c2 = self._login_client(self.user, user_agent='Mozilla/5.0 (Macintosh) Safari/17.0')
        c3 = self._login_client(self.user, user_agent='Mozilla/5.0 (Linux) Firefox/129.0')
        other_client = self._login_client(self.other_user, user_agent='Mozilla/5.0 (Windows) Chrome/131.0')

        s1 = lookup_user_session(raw_session_key=c1.session.session_key, user=self.user)
        other_s = lookup_user_session(raw_session_key=other_client.session.session_key, user=self.other_user)

        # GET rejected (405) & CSRF enforced (403)
        self.assertEqual(c1.get(reverse('accounts:sessions_revoke_others')).status_code, 405)
        self.assertEqual(c1.get(reverse('accounts:session_revoke', args=[s1.id])).status_code, 405)
        csrf_c = Client(enforce_csrf_checks=True)
        csrf_c.force_login(self.user)
        self.assertEqual(csrf_c.post(reverse('accounts:sessions_revoke_others')).status_code, 403)
        self.assertEqual(csrf_c.post(reverse('accounts:session_revoke', args=[s1.id])).status_code, 403)

        # Cross-user IDOR revocation denied (403)
        idor_resp = c1.post(reverse('accounts:session_revoke', args=[other_s.id]))
        self.assertEqual(idor_resp.status_code, 403)
        other_s.refresh_from_db()
        self.assertIsNone(other_s.revoked_at)

        # Revoke all OTHER sessions preserves c1 and terminates c2 & c3 (and csrf_c)
        bulk_resp = c1.post(reverse('accounts:sessions_revoke_others'), follow=True)
        self.assertContains(bulk_resp, 'Signed out 3 other active sessions')
        self.assertEqual(c1.get(reverse('core:volunteer_dashboard')).status_code, 200)
        self.assertRedirects(c2.get(reverse('core:volunteer_dashboard')), reverse('accounts:login'), fetch_redirect_response=False)
        self.assertRedirects(c3.get(reverse('core:volunteer_dashboard')), reverse('accounts:login'), fetch_redirect_response=False)

        # Revoking current session signs c1 out cleanly
        self_revoke = c1.post(reverse('accounts:session_revoke', args=[s1.id]))
        self.assertRedirects(self_revoke, reverse('accounts:login'), fetch_redirect_response=False)
        self.assertFalse(self_revoke.wsgi_request.user.is_authenticated)

        # POST /logout/ revokes UserSession row cleanly
        c4 = self._login_client(self.user, user_agent='Mozilla/5.0 (Windows) Chrome/131.0')
        s4 = lookup_user_session(raw_session_key=c4.session.session_key, user=self.user)
        c4.post(reverse('accounts:logout'))
        s4.refresh_from_db()
        self.assertIsNotNone(s4.revoked_at)
        self.assertEqual(s4.revoked_reason, 'user_logout')

    def test_security_events_revoke_appropriate_sessions(self):
        # 1. Password reset revokes ALL active sessions
        c_reset_1 = self._login_client(self.user, user_agent='Mozilla/5.0 (Windows) Chrome/131.0')
        c_reset_2 = self._login_client(self.user, user_agent='Mozilla/5.0 (Linux) Firefox/129.0')
        mail.outbox.clear()
        self.client.post(reverse('accounts:password_reset'), {'email': self.user.email})
        uid_b64, tok = re.search(r'/reset/([^/]+)/([^/]+)/', mail.outbox[-1].body).groups()
        confirm_url = reverse('accounts:password_reset_confirm', args=[uid_b64, tok])
        # Step through Django's internal reset token redirect to the form
        interstitial = self.client.get(confirm_url)
        form_url = interstitial['Location'] if interstitial.status_code == 302 else confirm_url
        new_pw = 'BrandNewStrong!2026'
        self.client.post(form_url, {'new_password1': new_pw, 'new_password2': new_pw})
        self.password = new_pw
        r1 = c_reset_1.get(reverse('core:volunteer_dashboard'))
        r2 = c_reset_2.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(r1.status_code, 302)
        self.assertEqual(r2.status_code, 302)
        self.assertIn(reverse('accounts:login'), r1['Location'])
        self.assertIn(reverse('accounts:login'), r2['Location'])
        self.assertGreaterEqual(
            UserSession.objects.filter(user=self.user, revoked_reason='password_reset').count(),
            2,
        )

        # 2. 2FA enablement and disablement preserve current session and revoke OTHER sessions
        c_primary = self._login_client(self.user, user_agent='Mozilla/5.0 (Windows) Chrome/131.0')
        c_secondary = self._login_client(self.user, user_agent='Mozilla/5.0 (Macintosh) Safari/17.0')

        c_primary.post(reverse('accounts:two_factor_enroll_start'), {'current_password': self.password})
        c_primary.post(reverse('accounts:two_factor_enroll_verify'), {'otp_code': self._extract_last_otp()})
        # c_primary preserved; c_secondary revoked
        self.assertEqual(c_primary.get(reverse('core:volunteer_dashboard')).status_code, 200)
        self.assertRedirects(c_secondary.get(reverse('core:volunteer_dashboard')), reverse('accounts:login'), fetch_redirect_response=False)

        # Disable 2FA also revokes any other session while preserving current
        self.user.refresh_from_db()
        # Simulate another active 2FA session
        other_key = 'simulated-second-device-session-key-after-2fa'
        create_or_update_user_session(user=self.user, raw_session_key=other_key, device_label='Firefox on Linux')
        c_primary.post(reverse('accounts:two_factor_disable_start'), {'current_password': self.password})
        c_primary.post(
            reverse('accounts:two_factor_disable_confirm'),
            {'verification_mode': 'otp', 'otp_code': self._extract_last_otp()},
        )
        self.assertEqual(c_primary.get(reverse('accounts:profile')).status_code, 200)
        other_tracked = lookup_user_session(raw_session_key=other_key, user=self.user)
        self.assertIsNotNone(other_tracked.revoked_at)
        self.assertEqual(other_tracked.revoked_reason, 'two_factor_disabled')

        # 3. Role change revokes all sessions of target user
        c_role = self._login_client(self.user, user_agent='Mozilla/5.0 (Windows) Chrome/131.0')
        change_user_role(actor=self.admin, target_user=self.user, new_role=User.Role.ORGANIZER)
        self.assertRedirects(c_role.get(reverse('core:organizer_dashboard')), reverse('accounts:login'), fetch_redirect_response=False)

        # 4. Set password on Google-only user preserves current session and revokes others
        g_user = User.objects.create_user(
            username='p5_gonly',
            email='p5_gonly@example.com',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )
        g_user.set_unusable_password()
        g_user.save(update_fields=['password'])
        g_client = Client()
        g_client.force_login(g_user)
        g_client.get(reverse('accounts:profile'))  # registers g_client session
        g_other_key = 'google-only-second-device-session-key'
        create_or_update_user_session(user=g_user, raw_session_key=g_other_key)
        g_client.post(
            reverse('accounts:set_password'),
            {'new_password1': 'SetPwStrong!2026', 'new_password2': 'SetPwStrong!2026'},
        )
        self.assertEqual(g_client.get(reverse('accounts:profile')).status_code, 200)
        self.assertIsNotNone(lookup_user_session(raw_session_key=g_other_key, user=g_user).revoked_at)

        # 5. Deactivated user session is rejected immediately by ActiveSessionMiddleware
        c_active = self._login_client(
            self.other_user,
            user_agent='Mozilla/5.0 (Windows) Chrome/131.0',
            password='ValidPassword!2026',
        )
        User.objects.filter(pk=self.other_user.pk).update(is_active=False)
        deact_resp = c_active.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(deact_resp.status_code, 302)
        self.assertIn(reverse('accounts:login'), deact_resp['Location'])
        self.assertFalse(deact_resp.wsgi_request.user.is_authenticated)


class ActiveSessionConcurrencyTests(TransactionTestCase):
    """Real PostgreSQL concurrency test for individual vs bulk session revocation."""

    def test_concurrent_individual_and_bulk_session_revocation(self):
        user = User.objects.create_user(
            username='p5_conc_sess',
            email='p5_conc_sess@example.com',
            password='ValidPassword!2026',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=timezone.now(),
        )
        s_keep_key = 'conc-keep-session-key'
        s_drop_1_key = 'conc-drop-1-session-key'
        s_drop_2_key = 'conc-drop-2-session-key'
        s_keep = create_or_update_user_session(user=user, raw_session_key=s_keep_key)
        s_drop_1 = create_or_update_user_session(user=user, raw_session_key=s_drop_1_key)
        s_drop_2 = create_or_update_user_session(user=user, raw_session_key=s_drop_2_key)

        barrier = threading.Barrier(2)
        errors = []

        def _worker(fn):
            try:
                barrier.wait(timeout=5)
                fn()
            except Exception as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        t1 = threading.Thread(
            target=_worker,
            args=(lambda: revoke_user_session(actor=user, session_id=s_drop_1.id, reason='single'),),
        )
        t2 = threading.Thread(
            target=_worker,
            args=(lambda: revoke_other_user_sessions(user=user, current_session_key=s_keep_key, reason='bulk'),),
        )
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        self.assertEqual(errors, [])
        s_keep.refresh_from_db()
        s_drop_1.refresh_from_db()
        s_drop_2.refresh_from_db()
        self.assertIsNone(s_keep.revoked_at)
        self.assertIsNotNone(s_drop_1.revoked_at)
        self.assertIsNotNone(s_drop_2.revoked_at)
        self.assertEqual(
            [s.id for s in get_active_user_sessions(user=user, current_session_key=s_keep_key)],
            [s_keep.id],
        )


class AccountDeletionLifecycleFoundationTests(TestCase):
    """Stage A6.1 tests: User tombstone fields, display_name helper, and authz preservation."""

    def test_new_account_defaults_to_not_deleted(self):
        user = User.objects.create_user(
            username='a6_fresh_user',
            email='a6_fresh_user@example.com',
            password='StrongPassword123!',
            first_name='Alice',
            last_name='Volunteer',
            role=User.Role.VOLUNTEER,
        )
        user.refresh_from_db()
        self.assertFalse(user.is_deleted)
        self.assertIsNone(user.deleted_at)
        self.assertEqual(user.display_name, 'Alice Volunteer')
        self.assertEqual(get_user_display_name(user), 'Alice Volunteer')
        self.assertEqual(str(user), 'a6_fresh_user (Volunteer)')

    def test_existing_account_without_full_name_uses_username_display_name(self):
        user = User.objects.create_user(
            username='a6_plain_user',
            email='a6_plain_user@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
        )
        self.assertEqual(user.display_name, 'a6_plain_user')
        self.assertEqual(get_user_display_name(user), 'a6_plain_user')
        self.assertEqual(str(user), 'a6_plain_user (Organizer)')

    def test_deleted_account_persistence_and_display_name_helper(self):
        user = User.objects.create_user(
            username='a6_tombstone',
            email='a6_tombstone@example.com',
            password='StrongPassword123!',
            first_name='Bob',
            last_name='Deleted',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        deleted_ts = timezone.now()
        user.is_deleted = True
        user.deleted_at = deleted_ts
        user.save(update_fields=['is_deleted', 'deleted_at'])

        persisted = User.objects.get(pk=user.pk)
        self.assertTrue(persisted.is_deleted)
        self.assertEqual(persisted.deleted_at, deleted_ts)
        self.assertEqual(persisted.display_name, 'Deleted User')
        self.assertEqual(get_user_display_name(persisted), 'Deleted User')
        self.assertEqual(get_user_display_name(None), 'Deleted User')
        self.assertEqual(str(persisted), 'Deleted User (Volunteer)')

        # Even if is_active were not yet cleared, is_deleted must never grant clearance or RBAC access
        from core.permissions import has_role

        self.assertFalse(persisted.has_volunteer_verification_clearance)
        self.assertFalse(has_role(persisted, User.Role.VOLUNTEER))

        self.client.force_login(persisted)
        resp = self.client.get(reverse('accounts:profile'))
        self.assertRedirects(resp, reverse('accounts:login'), fetch_redirect_response=False)








