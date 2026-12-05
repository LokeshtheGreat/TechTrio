"""Focused boundary tests for Issue #2 session lifetime rules."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User, UserSession
from accounts.session_services import (
    create_or_update_user_session,
    hash_session_key,
    lookup_user_session,
    rotate_user_session_key,
)

PASSWORD = 'StrongPass!123'


class SessionBoundaryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='b_vol',
            email='b_vol@example.com',
            password=PASSWORD,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.client.force_login(self.user)

    def _tracked_session_key(self):
        key = self.client.session.session_key
        s = lookup_user_session(raw_session_key=key, user=self.user)
        if s is None:
            s = create_or_update_user_session(user=self.user, raw_session_key=key)
        return s

    # --- exactly 12 hours of inactivity ---

    def test_idle_timeout_exactly_12h_is_rejected(self):
        s = self._tracked_session_key()
        UserSession.objects.filter(pk=s.pk).update(
            last_seen_at=timezone.now() - timedelta(hours=12)
        )
        resp = self.client.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(resp.status_code, 302)

    def test_idle_timeout_just_under_12h_is_allowed(self):
        s = self._tracked_session_key()
        UserSession.objects.filter(pk=s.pk).update(
            last_seen_at=timezone.now() - timedelta(hours=11, minutes=59, seconds=59)
        )
        resp = self.client.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(resp.status_code, 200)

    # --- exactly seven days of absolute lifetime ---

    def test_absolute_timeout_exactly_7d_is_rejected(self):
        s = self._tracked_session_key()
        UserSession.objects.filter(pk=s.pk).update(
            created_at=timezone.now() - timedelta(days=7)
        )
        resp = self.client.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(resp.status_code, 302)

    def test_absolute_timeout_just_under_7d_is_allowed(self):
        s = self._tracked_session_key()
        UserSession.objects.filter(pk=s.pk).update(
            created_at=timezone.now() - timedelta(days=7) + timedelta(hours=1)
        )
        resp = self.client.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(resp.status_code, 200)

    # --- background polling must not renew session activity ---

    def test_background_poll_does_not_renew_last_seen(self):
        s = self._tracked_session_key()
        UserSession.objects.filter(pk=s.pk).update(
            last_seen_at=timezone.now() - timedelta(seconds=400)
        )
        old_seen = UserSession.objects.get(pk=s.pk).last_seen_at
        resp = self.client.get(reverse('core:live_notifications_summary'))
        self.assertEqual(resp.status_code, 200)
        s.refresh_from_db()
        self.assertEqual(s.last_seen_at, old_seen)

    # --- Google password setup rotation preserves PK, created_at, login_method ---

    def test_rotate_user_session_key_preserves_identity_fields(self):
        s = create_or_update_user_session(
            user=self.user,
            raw_session_key='google-key',
            login_method=UserSession.LoginMethod.GOOGLE,
        )
        rotated = rotate_user_session_key(
            user=self.user,
            old_raw_session_key='google-key',
            new_raw_session_key='rotated-key',
        )
        self.assertEqual(rotated.pk, s.pk)
        self.assertEqual(rotated.created_at, s.created_at)
        self.assertEqual(rotated.login_method, UserSession.LoginMethod.GOOGLE)
        self.assertNotEqual(rotated.session_key_hash, s.session_key_hash)

    # --- hash conflict must leave the conflicting row untouched ---

    def test_hash_conflict_raises_and_leaves_conflicting_row_untouched(self):
        s1 = create_or_update_user_session(user=self.user, raw_session_key='key-one')
        s2 = create_or_update_user_session(user=self.user, raw_session_key='key-two')
        with self.assertRaises(ValidationError):
            rotate_user_session_key(
                user=self.user,
                old_raw_session_key='key-one',
                new_raw_session_key='key-two',
            )
        s2.refresh_from_db()
        self.assertIsNone(s2.revoked_at)
        self.assertEqual(s2.session_key_hash, hash_session_key('key-two'))

    # --- JSON 401 for explicitly marked endpoints; HTML redirect for unmarked ---

    def test_expired_session_json_endpoint_returns_401_json(self):
        s = self._tracked_session_key()
        UserSession.objects.filter(pk=s.pk).update(
            last_seen_at=timezone.now() - timedelta(hours=12)
        )
        resp = self.client.get(reverse('core:live_notifications_summary'))
        self.assertEqual(resp.status_code, 401)
        self.assertTrue(resp['Content-Type'].startswith('application/json'))

    def test_expired_session_unmarked_endpoint_returns_html_redirect(self):
        s = self._tracked_session_key()
        UserSession.objects.filter(pk=s.pk).update(
            last_seen_at=timezone.now() - timedelta(hours=12)
        )
        resp = self.client.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(resp['Content-Type'].startswith('application/json'))
