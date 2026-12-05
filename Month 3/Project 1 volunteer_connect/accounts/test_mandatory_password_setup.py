"""Focused tests for mandatory password creation after Google authentication.

The requirement is enforced server-side by ``MandatoryPasswordSetupMiddleware`` and
completed through ``accounts:create_password``. Google sign-in, email verification,
Email OTP 2FA, sessions and Google account linking must keep working afterwards.
"""
import re
import time
from contextlib import contextmanager
from unittest import mock

from django.core import mail
from django.http import HttpResponseRedirect
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import SocialAccount, User

GOOGLE_TEST_SETTINGS = dict(
    GOOGLE_OAUTH_ENABLED=True,
    GOOGLE_OAUTH_CLIENT_ID='test-google-client-id.apps.googleusercontent.com',
    GOOGLE_OAUTH_CLIENT_SECRET='test-google-client-secret-not-real',
    GOOGLE_OAUTH_REDIRECT_URI='http://testserver/oauth/google/callback/',
    EMAIL_OTP_PEPPER='test-mandatory-password-setup-pepper',
    EMAIL_OTP_TTL_SECONDS=600,
    EMAIL_OTP_RESEND_COOLDOWN_SECONDS=0,
    EMAIL_OTP_MAX_ISSUES_PER_HOUR=10,
    EMAIL_OTP_MAX_ATTEMPTS=5,
)


@override_settings(**GOOGLE_TEST_SETTINGS)
class MandatoryPasswordSetupTests(TestCase):
    """Password setup is mandatory for passwordless accounts and cleared once saved."""

    @staticmethod
    def _mock_google_client(claims_payload):
        client = mock.MagicMock()
        client.authorize_redirect.side_effect = (
            lambda request, redirect_uri, **kw: HttpResponseRedirect(
                f'https://accounts.google.com/o/oauth2/v2/auth?redirect_uri={redirect_uri}'
            )
        )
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
    def _claims(**overrides):
        base = {
            'iss': 'https://accounts.google.com',
            'aud': 'test-google-client-id.apps.googleusercontent.com',
            'exp': time.time() + 300,
            'sub': 'google-sub-mandatory',
            'email': 'mandatory.google@example.com',
            'email_verified': True,
            'given_name': 'Mandy',
            'family_name': 'Google',
        }
        base.update(overrides)
        return base

    @staticmethod
    def _extract_last_otp() -> str:
        match = re.search(r'\b(\d{6})\b', mail.outbox[-1].body)
        if not match:
            raise AssertionError('Expected a 6-digit Email OTP in the last email body.')
        return match.group(1)

    def setUp(self):
        self.strong_password = 'VolPass!2026Strong'
        self.google_user = User.objects.create_user(
            username='mandatory_google_vol',
            email='mandatory.google@example.com',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.google_user.set_unusable_password()
        self.google_user.save(update_fields=['password'])
        self.social = SocialAccount.objects.create(
            user=self.google_user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id='google-sub-mandatory',
            email='mandatory.google@example.com',
            email_verified=True,
        )
        self.password_user = User.objects.create_user(
            username='mandatory_password_vol',
            email='mandatory.password@example.com',
            password=self.strong_password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

    def _google_login(self, claims=None):
        with self._patch_google_oauth(claims or self._claims()):
            self.client.get(reverse('accounts:google_login'))
            return self.client.get(reverse('accounts:google_callback'), {'state': 's', 'code': 'c'})

    def test_new_google_registration_requires_password_creation(self):
        claims = self._claims(sub='google-sub-new-mandatory', email='new.mandatory@example.com')
        with self._patch_google_oauth(claims):
            self.client.get(reverse('accounts:google_login'))
            cb = self.client.get(reverse('accounts:google_callback'), {'state': 's', 'code': 'c'})
            self.assertRedirects(cb, reverse('accounts:google_complete_registration'))
            done = self.client.post(
                reverse('accounts:google_complete_registration'),
                {'username': 'new_mandatory_vol'},
            )

        self.assertRedirects(
            done,
            reverse('accounts:create_password'),
            fetch_redirect_response=False,
        )
        created = User.objects.get(username='new_mandatory_vol')
        self.assertFalse(created.has_usable_password())
        self.assertTrue(created.is_email_verified)
        self.assertEqual(SocialAccount.objects.filter(user=created).count(), 1)

        page = self.client.get(reverse('accounts:create_password'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Create Your Password')

        # Setup remains pending: protected pages redirect until a password exists.
        for url in (reverse('core:volunteer_dashboard'), reverse('accounts:profile')):
            self.assertRedirects(
                self.client.get(url),
                reverse('accounts:create_password'),
                fetch_redirect_response=False,
            )

    def test_existing_google_only_user_is_required_to_create_password_on_next_login(self):
        resp = self._google_login()

        self.assertRedirects(
            resp,
            reverse('accounts:create_password'),
            fetch_redirect_response=False,
        )
        self.assertEqual(int(self.client.session['_auth_user_id']), self.google_user.id)
        self.assertTrue(
            SocialAccount.objects.filter(pk=self.social.pk, user=self.google_user).exists()
        )
        self.assertFalse(self.google_user.has_usable_password())

        page = self.client.get(reverse('accounts:create_password'))
        self.assertContains(page, 'Create Your Password')
        self.assertContains(page, 'Show passwords')

    def test_existing_password_user_is_not_redirected_to_setup(self):
        resp = self.client.post(
            reverse('accounts:login'),
            {'username': self.password_user.username, 'password': self.strong_password},
        )
        self.assertRedirects(resp, reverse('core:dashboard'), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse('core:volunteer_dashboard')).status_code, 200)
        self.assertEqual(self.client.get(reverse('accounts:profile')).status_code, 200)

        # Visiting the setup page is a no-op for accounts that already have a password.
        noop = self.client.get(reverse('accounts:create_password'))
        self.assertRedirects(noop, reverse('accounts:profile'), fetch_redirect_response=False)
        self.assertTrue(self.password_user.check_password(self.strong_password))

    def test_valid_matching_passwords_create_hashed_password_and_complete_onboarding(self):
        self.client.force_login(self.google_user)
        resp = self.client.post(
            reverse('accounts:create_password'),
            {'new_password1': self.strong_password, 'new_password2': self.strong_password},
        )
        self.assertRedirects(resp, reverse('core:dashboard'), fetch_redirect_response=False)

        self.google_user.refresh_from_db()
        self.assertTrue(self.google_user.has_usable_password())
        self.assertTrue(self.google_user.check_password(self.strong_password))
        self.assertNotEqual(self.google_user.password, self.strong_password)
        self.assertTrue(self.google_user.password.startswith('pbkdf2_'))
        self.assertIn('_auth_user_id', self.client.session)
        self.assertEqual(self.client.get(reverse('core:volunteer_dashboard')).status_code, 200)
        self.assertEqual(self.client.get(reverse('accounts:profile')).status_code, 200)

    def test_mismatched_passwords_are_rejected_and_setup_stays_pending(self):
        self.client.force_login(self.google_user)
        resp = self.client.post(
            reverse('accounts:create_password'),
            {'new_password1': self.strong_password, 'new_password2': 'Different!2026'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'match')

        self.google_user.refresh_from_db()
        self.assertFalse(self.google_user.has_usable_password())
        self.assertRedirects(
            self.client.get(reverse('core:volunteer_dashboard')),
            reverse('accounts:create_password'),
            fetch_redirect_response=False,
        )

    def test_invalid_password_is_rejected_by_django_validators(self):
        self.client.force_login(self.google_user)
        resp = self.client.post(
            reverse('accounts:create_password'),
            {'new_password1': 'password123', 'new_password2': 'password123'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'too common')

        self.google_user.refresh_from_db()
        self.assertFalse(self.google_user.has_usable_password())

    def test_unauthenticated_users_cannot_access_password_setup(self):
        setup_url = reverse('accounts:create_password')
        resp = self.client.get(setup_url)
        self.assertRedirects(
            resp,
            f"{reverse('accounts:login')}?next={setup_url}",
            fetch_redirect_response=False,
        )
        post = self.client.post(setup_url, {'new_password1': 'X', 'new_password2': 'X'})
        self.assertEqual(post.status_code, 302)
        self.assertFalse(self.client.session.get('_auth_user_id'))

    def test_protected_urls_cannot_be_used_to_bypass_password_setup(self):
        self.client.force_login(self.google_user)
        protected_urls = (
            reverse('core:dashboard'),
            reverse('core:volunteer_dashboard'),
            reverse('accounts:profile'),
            reverse('shifts:volunteer_schedule'),
            reverse('shifts:volunteer_shift_list'),
            reverse('events:volunteer_event_list'),
            reverse('core:notification_centre'),
        )
        for url in protected_urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertEqual(response['Location'], reverse('accounts:create_password'), url)

    def test_google_login_remains_available_after_password_creation(self):
        self.client.force_login(self.google_user)
        self.client.post(
            reverse('accounts:create_password'),
            {'new_password1': self.strong_password, 'new_password2': self.strong_password},
        )
        self.client.logout()

        resp = self._google_login()
        self.assertRedirects(resp, reverse('core:dashboard'), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.google_user.id)
        self.assertEqual(self.client.get(reverse('core:volunteer_dashboard')).status_code, 200)
        self.assertEqual(SocialAccount.objects.filter(user=self.google_user).count(), 1)

    def test_username_and_password_login_works_after_password_creation(self):
        self.client.force_login(self.google_user)
        self.client.post(
            reverse('accounts:create_password'),
            {'new_password1': self.strong_password, 'new_password2': self.strong_password},
        )
        self.client.logout()

        resp = self.client.post(
            reverse('accounts:login'),
            {'username': self.google_user.username, 'password': self.strong_password},
        )
        self.assertRedirects(resp, reverse('core:dashboard'), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.google_user.id)
        self.assertEqual(self.client.get(reverse('accounts:profile')).status_code, 200)

    def test_email_verification_and_two_factor_login_order_is_preserved(self):
        self.google_user.is_two_factor_enabled = True
        self.google_user.two_factor_method = User.TwoFactorMethod.EMAIL_OTP
        self.google_user.two_factor_enabled_at = timezone.now()
        self.google_user.save(
            update_fields=[
                'is_two_factor_enabled',
                'two_factor_method',
                'two_factor_enabled_at',
            ]
        )

        mail.outbox.clear()
        resp = self._google_login()
        self.assertRedirects(resp, reverse('accounts:two_factor_verify'))
        self.assertFalse(self.client.session.get('_auth_user_id'))
        self.assertEqual(len(mail.outbox), 1)

        verified = self.client.post(
            reverse('accounts:two_factor_verify'),
            {'verification_mode': 'otp', 'otp_code': self._extract_last_otp()},
        )
        self.assertRedirects(
            verified,
            reverse('accounts:create_password'),
            fetch_redirect_response=False,
        )
        self.assertEqual(int(self.client.session['_auth_user_id']), self.google_user.id)
        self.google_user.refresh_from_db()
        self.assertTrue(self.google_user.is_two_factor_enabled)
        self.assertFalse(self.google_user.has_usable_password())

        self.assertRedirects(
            self.client.get(reverse('core:volunteer_dashboard')),
            reverse('accounts:create_password'),
            fetch_redirect_response=False,
        )

    def test_password_setup_does_not_verify_an_unverified_email(self):
        unverified = User.objects.create_user(
            username='mandatory_unverified',
            email='mandatory.unverified@example.com',
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )
        unverified.set_unusable_password()
        unverified.save(update_fields=['password'])

        self.client.force_login(unverified)
        self.client.post(
            reverse('accounts:create_password'),
            {'new_password1': self.strong_password, 'new_password2': self.strong_password},
        )
        unverified.refresh_from_db()
        self.assertTrue(unverified.has_usable_password())
        self.assertFalse(unverified.is_email_verified)

    def test_deleted_and_anonymized_accounts_cannot_create_a_password(self):
        deleted = User.objects.create_user(
            username='mandatory_deleted',
            email='deleted+42@anonymized.invalid',
            password=None,
            role=User.Role.VOLUNTEER,
            is_active=False,
            is_deleted=True,
        )
        deleted.set_unusable_password()
        deleted.save(update_fields=['password'])

        self.client.force_login(deleted)
        resp = self.client.get(reverse('accounts:create_password'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse('accounts:login'), resp['Location'])
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

        post = self.client.post(
            reverse('accounts:create_password'),
            {'new_password1': self.strong_password, 'new_password2': self.strong_password},
        )
        self.assertEqual(post.status_code, 302)
        deleted.refresh_from_db()
        self.assertFalse(deleted.has_usable_password())

    def test_password_setup_does_not_duplicate_accounts_or_break_google_linking(self):
        user_count = User.objects.count()
        self.client.force_login(self.google_user)
        self.client.post(
            reverse('accounts:create_password'),
            {'new_password1': self.strong_password, 'new_password2': self.strong_password},
        )

        self.assertEqual(User.objects.count(), user_count)
        self.google_user.refresh_from_db()
        self.assertEqual(self.google_user.email, 'mandatory.google@example.com')
        linked = SocialAccount.objects.get(user=self.google_user)
        self.assertEqual(linked.provider_user_id, 'google-sub-mandatory')

        self.client.logout()
        resp = self._google_login()
        self.assertRedirects(resp, reverse('core:dashboard'), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.google_user.id)
        self.assertEqual(User.objects.count(), user_count)

    def test_password_setup_endpoint_is_csrf_protected(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.google_user)
        resp = csrf_client.post(
            reverse('accounts:create_password'),
            {'new_password1': self.strong_password, 'new_password2': self.strong_password},
        )
        self.assertEqual(resp.status_code, 403)
        self.google_user.refresh_from_db()
        self.assertFalse(self.google_user.has_usable_password())
