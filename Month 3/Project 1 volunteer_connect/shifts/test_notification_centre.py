"""Comprehensive Django tests for the centralized Notification Centre across all 6 alert categories."""
from datetime import timedelta

from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from accounts.models import TwoFactorChallenge, User
from accounts.two_factor_services import (
    disable_two_factor_for_user,
    enable_two_factor_after_otp,
    regenerate_recovery_codes_after_otp,
)
from chat.models import ChatMessage, ChatReadCursor, ChatRoom
from chat.services import (
    advance_read_cursor,
    get_or_create_event_chat_room,
    get_or_create_shift_chat_room,
    send_chat_message,
)
from events.models import Announcement, Event, Zone
from events.services import create_announcement, update_event, update_event_status
from shifts.models import Notification, Shift, Signup
from shifts.notification_services import notify_security_event
from shifts.services import (
    approve_signup,
    cancel_confirmed_signup,
    cancel_shift,
    cancel_signup_by_zone_lead,
    create_shift,
    create_signup,
    publish_shift,
    reject_signup,
    update_shift,
    withdraw_pending_signup,
)


class NotificationCentreTests(TestCase):
    """Verify creation, privacy, deduplication, access control, read-state separation, and UI endpoints."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()
        self.password = 'StrongPass!123'

        self.admin = User.objects.create_user(
            username='nc_admin',
            email='nc_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.organizer = User.objects.create_user(
            username='nc_organizer',
            email='nc_organizer@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.other_organizer = User.objects.create_user(
            username='nc_other_org',
            email='nc_other_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead_a = User.objects.create_user(
            username='nc_lead_a',
            email='nc_lead_a@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.lead_b = User.objects.create_user(
            username='nc_lead_b',
            email='nc_lead_b@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.other_event_lead = User.objects.create_user(
            username='nc_other_lead',
            email='nc_other_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.vol_confirmed = User.objects.create_user(
            username='nc_vol_conf',
            email='nc_vol_conf@example.com',
            first_name='Alice',
            last_name='Volunteer',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_pending = User.objects.create_user(
            username='nc_vol_pend',
            email='nc_vol_pend@example.com',
            first_name='Bob',
            last_name='Applicant',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_unverified = User.objects.create_user(
            username='nc_vol_unver',
            email='nc_vol_unver@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )

        self.event = Event.objects.create(
            title='River Cleanup Drive',
            location='North Pier',
            start_date=self.today + timedelta(days=1),
            end_date=self.today + timedelta(days=3),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.other_event = Event.objects.create(
            title='South Park Expo',
            location='South Hall',
            start_date=self.today + timedelta(days=2),
            end_date=self.today + timedelta(days=4),
            status=Event.Status.PUBLISHED,
            organizer=self.other_organizer,
        )

        self.zone_a = Zone.objects.create(
            event=self.event,
            name='Alpha Dock',
            zone_lead=self.lead_a,
            created_by=self.organizer,
        )
        self.zone_b = Zone.objects.create(
            event=self.event,
            name='Bravo Gate',
            zone_lead=self.lead_b,
            created_by=self.organizer,
        )
        self.other_zone = Zone.objects.create(
            event=self.other_event,
            name='Other Hall Zone',
            zone_lead=self.other_event_lead,
            created_by=self.other_organizer,
        )

        self.shift_a = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Morning Dock Setup',
            start_time=self.now + timedelta(hours=4),
            end_time=self.now + timedelta(hours=7),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.shift_b = Shift.objects.create(
            event=self.event,
            zone=self.zone_b,
            title='Afternoon Gate Check',
            start_time=self.now + timedelta(hours=8),
            end_time=self.now + timedelta(hours=11),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

        self.confirmed_signup = Signup.objects.create(
            volunteer=self.vol_confirmed,
            shift=self.shift_a,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead_a,
            reviewed_at=self.now,
        )
        self.pending_signup = Signup.objects.create(
            volunteer=self.vol_pending,
            shift=self.shift_b,
            status=Signup.Status.PENDING,
        )

    def test_chat_notifications_exclude_sender_no_body_leak_and_cursor_independence(self):
        secret_msg = 'Meet near locker #42 with medical kit'
        event_room = get_or_create_event_chat_room(event=self.event)
        shift_room = get_or_create_shift_chat_room(shift=self.shift_a)

        msg1 = send_chat_message(actor=self.organizer, room=event_room, body=secret_msg)

        # Authorized Event Chat recipients (excluding organizer sender & pending volunteer)
        event_notifs = Notification.objects.filter(
            chat_message=msg1,
            notification_type=Notification.Type.CHAT_EVENT_MESSAGE,
        )
        recipients = set(event_notifs.values_list('recipient_id', flat=True))
        self.assertEqual(recipients, {self.admin.id, self.lead_a.id, self.lead_b.id, self.vol_confirmed.id})
        self.assertNotIn(self.organizer.id, recipients)
        self.assertNotIn(self.vol_pending.id, recipients)
        self.assertNotIn(self.other_event_lead.id, recipients)

        # Privacy: no message content or sender PII in Notification title/message
        for notif in event_notifs:
            self.assertNotIn(secret_msg, notif.message)
            self.assertNotIn(secret_msg, notif.title)
            self.assertNotIn(self.organizer.username, notif.message)
            self.assertNotIn(self.organizer.email, notif.message)

        # Shift Chat alert goes strictly to assigned lead_a and CONFIRMED volunteers (NOT Admin, Organizer, or lead_b)
        msg2 = send_chat_message(actor=self.vol_confirmed, room=shift_room, body='Shift check-in secret')
        shift_recipients = set(
            Notification.objects.filter(
                chat_message=msg2,
                notification_type=Notification.Type.CHAT_SHIFT_MESSAGE,
            ).values_list('recipient_id', flat=True)
        )
        self.assertEqual(shift_recipients, {self.lead_a.id})
        self.assertNotIn(self.admin.id, shift_recipients)
        self.assertNotIn(self.organizer.id, shift_recipients)
        self.assertNotIn(self.lead_b.id, shift_recipients)

        # Zone Lead sending in Shift Chat notifies only confirmed volunteers on that exact shift (NOT Admin/Organizer)
        msg2b = send_chat_message(actor=self.lead_a, room=shift_room, body='Shift briefing')
        shift_recipients_b = set(
            Notification.objects.filter(
                chat_message=msg2b,
                notification_type=Notification.Type.CHAT_SHIFT_MESSAGE,
            ).values_list('recipient_id', flat=True)
        )
        self.assertEqual(shift_recipients_b, {self.vol_confirmed.id})

        # Unrelated security alert must remain unread when opening Event Chat
        sec_notif = notify_security_event(
            user=self.vol_confirmed,
            title='Security notice',
            message='Account check logged.',
        )

        # Marking all notifications read in Notification Centre MUST NOT mutate ChatReadCursor
        self.client.force_login(self.vol_confirmed)
        self.assertEqual(
            ChatReadCursor.objects.filter(room=event_room, user=self.vol_confirmed).count(),
            0,
        )
        mark_resp = self.client.post(reverse('core:notification_mark_all_read'))
        self.assertEqual(mark_resp.status_code, 302)
        self.assertEqual(
            ChatReadCursor.objects.filter(room=event_room, user=self.vol_confirmed).count(),
            0,
        )

        # New Event Chat message arrives; visiting Event Chat clears ONLY that room's chat notifications
        msg3 = send_chat_message(actor=self.lead_a, room=event_room, body='Second ping')
        sec_notif.is_read = False
        sec_notif.save(update_fields=['is_read'])
        advance_read_cursor(actor=self.vol_confirmed, room=shift_room, message_id=msg2.id)

        chat_resp = self.client.get(reverse('chat:event_chat', args=[self.event.id]))
        self.assertEqual(chat_resp.status_code, 200)
        self.assertFalse(
            Notification.objects.filter(
                recipient=self.vol_confirmed,
                chat_room=event_room,
                is_read=False,
            ).exists()
        )
        self.assertTrue(Notification.objects.get(pk=sec_notif.pk).is_read is False)
        cursor = ChatReadCursor.objects.get(room=event_room, user=self.vol_confirmed)
        self.assertEqual(cursor.last_read_message_id, msg3.id)

    def test_event_and_shift_update_notifications(self):
        update_event(
            actor=self.organizer,
            event=self.event,
            data={
                'title': 'River Cleanup Drive v2',
                'description': 'Bring gloves',
                'location': 'North Pier',
                'start_date': self.event.start_date,
                'end_date': self.event.end_date,
                'status': Event.Status.PUBLISHED,
            },
        )
        event_notifs = Notification.objects.filter(
            notification_type=Notification.Type.EVENT_UPDATED,
            event=self.event,
        )
        event_recipients = set(event_notifs.values_list('recipient_id', flat=True))
        self.assertEqual(event_recipients, {self.lead_a.id, self.lead_b.id, self.vol_confirmed.id, self.vol_pending.id})

        # Shift created -> PUBLISHED notifies lead_a
        new_shift = create_shift(
            actor=self.organizer,
            event=self.event,
            data={
                'zone': self.zone_a,
                'title': 'Evening Cleanup',
                'description': '',
                'start_time': self.now + timedelta(days=2, hours=2),
                'end_time': self.now + timedelta(days=2, hours=5),
                'capacity': 4,
                'status': Shift.Status.PUBLISHED,
            },
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.lead_a,
                shift=new_shift,
                notification_type=Notification.Type.SHIFT_CREATED,
            ).exists()
        )

        # Draft shift -> publish_shift notifies lead_b
        draft_shift = create_shift(
            actor=self.organizer,
            event=self.event,
            data={
                'zone': self.zone_b,
                'title': 'Draft Shift',
                'description': '',
                'start_time': self.now + timedelta(days=2, hours=6),
                'end_time': self.now + timedelta(days=2, hours=8),
                'capacity': 4,
                'status': Shift.Status.DRAFT,
            },
        )
        self.assertFalse(
            Notification.objects.filter(shift=draft_shift, notification_type=Notification.Type.SHIFT_CREATED).exists()
        )
        publish_shift(actor=self.organizer, shift=draft_shift)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.lead_b,
                shift=draft_shift,
                notification_type=Notification.Type.SHIFT_CREATED,
            ).exists()
        )

        # update_shift zone reassignment notifies vol_confirmed + BOTH lead_a and lead_b
        update_shift(
            actor=self.organizer,
            shift=self.shift_a,
            data={
                'zone': self.zone_b,
                'title': self.shift_a.title,
                'description': '',
                'start_time': self.shift_a.start_time,
                'end_time': self.shift_a.end_time,
                'capacity': 6,
            },
        )
        sched_recips = set(
            Notification.objects.filter(
                shift=self.shift_a,
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
            ).values_list('recipient_id', flat=True)
        )
        self.assertTrue({self.vol_confirmed.id, self.lead_a.id, self.lead_b.id}.issubset(sched_recips))

        # cancel_shift notifies Zone Lead (lead_b now leads shift_a) + vol_confirmed
        cancel_shift(actor=self.organizer, shift=self.shift_a, reason='Weather alert')
        cancel_recips = set(
            Notification.objects.filter(
                shift=self.shift_a,
                notification_type=Notification.Type.SHIFT_CANCELLED,
            ).values_list('recipient_id', flat=True)
        )
        self.assertEqual(cancel_recips, {self.lead_b.id, self.vol_confirmed.id})

        # Unpublishing event triggers EVENT_UPDATED for Zone Leads
        update_event_status(actor=self.organizer, event=self.event, new_status=Event.Status.CANCELLED)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.lead_b,
                event=self.event,
                notification_type=Notification.Type.EVENT_UPDATED,
            ).exists()
        )

    def test_signup_lifecycle_notifications_and_withdraw_lookup_preserved(self):
        vol2 = User.objects.create_user(
            username='nc_vol_extra',
            email='nc_vol_extra@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        s_withdraw = create_signup(actor=vol2, shift=self.shift_a, notes='')
        withdraw_pending_signup(actor=vol2, signup=s_withdraw)
        # Preserve exact 1:1 (recipient, signup) expectation from shifts/tests.py
        req_notif = Notification.objects.get(recipient=self.lead_a, signup=s_withdraw)
        self.assertEqual(req_notif.notification_type, Notification.Type.SIGNUP_REQUESTED)
        self.assertFalse(req_notif.is_actionable)

        # Approve -> SIGNUP_APPROVED for vol_pending
        approve_signup(actor=self.lead_b, signup=self.pending_signup)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.vol_pending,
                signup=self.pending_signup,
                notification_type=Notification.Type.SIGNUP_APPROVED,
            ).exists()
        )

        # Volunteer cancels confirmed signup -> SIGNUP_CANCELLED to Zone Lead (without volunteer PII or signup FK collision)
        cancel_confirmed_signup(actor=self.vol_pending, signup=self.pending_signup, reason='Unavailable')
        lead_cancel_notif = Notification.objects.filter(
            recipient=self.lead_b,
            shift=self.shift_b,
            notification_type=Notification.Type.SIGNUP_CANCELLED,
        ).first()
        self.assertIsNotNone(lead_cancel_notif)
        self.assertIsNone(lead_cancel_notif.signup_id)
        self.assertNotIn(self.vol_pending.username, lead_cancel_notif.message)
        self.assertNotIn(self.vol_pending.email, lead_cancel_notif.message)

        # Reject -> SIGNUP_REJECTED with reason, zero reviewer PII
        s_rej = create_signup(actor=vol2, shift=self.shift_b, notes='')
        reject_signup(actor=self.lead_b, signup=s_rej, rejection_reason='Capacity reserved')
        rej_notif = Notification.objects.get(
            recipient=vol2,
            signup=s_rej,
            notification_type=Notification.Type.SIGNUP_REJECTED,
        )
        self.assertIn('Capacity reserved', rej_notif.message)
        self.assertNotIn(self.lead_b.username, rej_notif.message)

        # Zone Lead cancels confirmed signup -> SIGNUP_CANCELLED for volunteer
        cancel_signup_by_zone_lead(actor=self.lead_a, signup=self.confirmed_signup, reason='Role closed')
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.vol_confirmed,
                signup=self.confirmed_signup,
                notification_type=Notification.Type.SIGNUP_CANCELLED,
            ).exists()
        )

    def test_announcement_scoping_and_redirect_routes(self):
        ann = create_announcement(
            actor=self.organizer,
            data={
                'title': 'Pier Gate B Update',
                'message': 'Use East entrance today.',
                'priority': Announcement.Priority.URGENT,
                'event': self.event,
            },
        )
        ann_recipients = set(
            Notification.objects.filter(
                announcement=ann,
                notification_type=Notification.Type.ANNOUNCEMENT_PUBLISHED,
            ).values_list('recipient_id', flat=True)
        )
        self.assertIn(self.admin.id, ann_recipients)
        self.assertIn(self.lead_a.id, ann_recipients)
        self.assertIn(self.vol_confirmed.id, ann_recipients)
        self.assertNotIn(self.organizer.id, ann_recipients)  # author excluded
        self.assertNotIn(self.other_organizer.id, ann_recipients)
        self.assertNotIn(self.other_event_lead.id, ann_recipients)
        self.assertNotIn(self.vol_unverified.id, ann_recipients)

        # Clicking Open for Volunteer, Admin, and Zone Lead routes to valid destinations without 403/404
        for user, expected_url in (
            (self.vol_confirmed, reverse('events:volunteer_announcements')),
            (self.admin, reverse('events:admin_announcement_list')),
            (self.lead_a, reverse('events:zone_lead_announcements')),
        ):
            notif = Notification.objects.get(recipient=user, announcement=ann)
            self.client.force_login(user)
            resp = self.client.get(reverse('core:notification_open', args=[notif.id]))
            self.assertRedirects(resp, expected_url, fetch_redirect_response=False)

        # Platform-wide announcement + other event announcement authorization on /zone-lead/announcements/
        platform_ann = create_announcement(
            actor=self.admin,
            data={
                'title': 'Platform Maintenance Notice',
                'message': 'Scheduled overnight check.',
                'priority': Announcement.Priority.IMPORTANT,
                'event': None,
            },
        )
        other_ann = create_announcement(
            actor=self.other_organizer,
            data={
                'title': 'Other Event Only',
                'message': 'Should stay hidden from lead_a.',
                'priority': Announcement.Priority.NORMAL,
                'event': self.other_event,
            },
        )
        self.client.force_login(self.lead_a)
        zl_ann_resp = self.client.get(reverse('events:zone_lead_announcements'))
        self.assertEqual(zl_ann_resp.status_code, 200)
        self.assertContains(zl_ann_resp, ann.title)
        self.assertContains(zl_ann_resp, platform_ann.title)
        self.assertNotContains(zl_ann_resp, other_ann.title)

        # Role isolation across announcements endpoints
        self.assertEqual(self.client.get(reverse('events:volunteer_announcements')).status_code, 403)
        self.client.force_login(self.vol_confirmed)
        self.assertEqual(self.client.get(reverse('events:zone_lead_announcements')).status_code, 403)
        self.client.force_login(self.organizer)
        self.assertEqual(self.client.get(reverse('events:zone_lead_announcements')).status_code, 403)

    def test_zone_lead_stale_announcement_redirects_without_403(self):
        ann = create_announcement(
            actor=self.organizer,
            data={
                'title': 'Dock Briefing Update',
                'message': 'Meet at the East gate instead.',
                'priority': Announcement.Priority.NORMAL,
                'event': self.event,
            },
        )
        notif = Notification.objects.get(recipient=self.lead_a, announcement=ann)
        open_url = reverse('core:notification_open', args=[notif.id])
        self.client.force_login(self.lead_a)

        # Still assigned to the event: normal click-through is preserved
        self.assertRedirects(
            self.client.get(open_url),
            reverse('events:zone_lead_announcements'),
            fetch_redirect_response=False,
        )

        # Event unpublished: stale notification falls back to the announcements list, never a 403
        Event.objects.filter(pk=self.event.pk).update(status=Event.Status.DRAFT)
        unpublished_resp = self.client.get(open_url)
        self.assertEqual(unpublished_resp.status_code, 302)
        self.assertEqual(unpublished_resp['Location'], reverse('events:zone_lead_announcements'))
        Event.objects.filter(pk=self.event.pk).update(status=Event.Status.PUBLISHED)

        # Zone Lead reassigned away from every zone on the event: also a list fallback, never a 403
        replacement_lead = User.objects.create_user(
            username='nc_lead_c',
            email='nc_lead_c@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        Zone.objects.filter(pk=self.zone_a.pk).update(zone_lead=replacement_lead)
        reassigned_resp = self.client.get(open_url)
        self.assertEqual(reassigned_resp.status_code, 302)
        self.assertEqual(reassigned_resp['Location'], reverse('events:zone_lead_announcements'))

        # The fallback list exposes only what the reassigned Zone Lead may still see
        list_resp = self.client.get(reverse('events:zone_lead_announcements'))
        self.assertEqual(list_resp.status_code, 200)
        self.assertNotContains(list_resp, ann.title)

    def test_zone_lead_centre_integrates_inbox_eligibility_and_privacy(self):
        signup = create_signup(actor=self.vol_confirmed, shift=self.shift_b)
        notif = Notification.objects.get(recipient=self.lead_b, signup=signup)

        self.client.force_login(self.lead_b)
        centre = self.client.get(reverse('core:notification_centre'), {'category': 'signups'})
        self.assertEqual(centre.status_code, 200)
        self.assertContains(centre, notif.title, count=1)
        self.assertContains(centre, 'Pending Review')
        self.assertContains(centre, reverse('shifts:zone_lead_signup_detail', args=[signup.id]))
        self.assertNotContains(centre, self.vol_confirmed.email)
        self.assertNotContains(centre, self.vol_confirmed.username)

        # Legacy inbox route redirects to the same filtered centre (unread preserved)
        legacy = self.client.get(reverse('shifts:zone_lead_notifications'), {'filter': 'unread'})
        self.assertRedirects(
            legacy,
            f"{reverse('core:notification_centre')}?category=signups&status=unread",
            fetch_redirect_response=False,
        )

        # Other notification types remain available to the Zone Lead
        notify_security_event(
            user=self.lead_b,
            title='Security Notice',
            message='Account check logged.',
        )
        centre_all = self.client.get(reverse('core:notification_centre'))
        self.assertContains(centre_all, 'Security Notice')

        # Cross-lead isolation: Lead A never sees Lead B's signup alert
        self.client.force_login(self.lead_a)
        other_centre = self.client.get(reverse('core:notification_centre'), {'category': 'signups'})
        self.assertNotContains(other_centre, notif.title)

        # Centre mark-read preserves recipient ownership and updates the same row
        self.client.force_login(self.lead_b)
        self.client.post(reverse('core:notification_mark_read', args=[notif.id]))
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)
        self.assertIsNotNone(notif.read_at)

    def test_security_alerts_never_store_secrets_or_codes(self):
        challenge = TwoFactorChallenge.objects.create(
            user=self.vol_confirmed,
            purpose=TwoFactorChallenge.Purpose.ENROLL,
            salt='salt123456789012',
            code_hash='pbkdf2_sha256$1$salt$hash',
            expires_at=self.now + timedelta(minutes=10),
        )
        from accounts.two_factor_services import compute_otp_digest
        otp_raw = '654321'
        challenge.code_hash = compute_otp_digest(
            challenge_id=challenge.id,
            salt=challenge.salt,
            user_id=challenge.user_id,
            purpose=challenge.purpose,
            raw_code=otp_raw,
        )
        challenge.save(update_fields=['code_hash'])

        codes = enable_two_factor_after_otp(
            user=self.vol_confirmed,
            challenge_id=challenge.id,
            raw_code=otp_raw,
        )
        self.vol_confirmed.refresh_from_db()

        regen_chal = TwoFactorChallenge.objects.create(
            user=self.vol_confirmed,
            purpose=TwoFactorChallenge.Purpose.REGENERATE,
            salt='salt123456789012',
            code_hash='pending',
            expires_at=self.now + timedelta(minutes=10),
        )
        regen_chal.code_hash = compute_otp_digest(
            challenge_id=regen_chal.id,
            salt=regen_chal.salt,
            user_id=regen_chal.user_id,
            purpose=regen_chal.purpose,
            raw_code='777888',
        )
        regen_chal.save(update_fields=['code_hash'])
        new_codes = regenerate_recovery_codes_after_otp(
            user=self.vol_confirmed,
            challenge_id=regen_chal.id,
            raw_code='777888',
        )

        disable_two_factor_for_user(
            user=self.vol_confirmed,
            verification_mode='recovery',
            recovery_code=new_codes[0],
        )

        # Password reset confirmation emits SECURITY_ALERT without token/password
        uidb64 = urlsafe_base64_encode(force_bytes(self.vol_confirmed.pk))
        token = default_token_generator.make_token(self.vol_confirmed)
        new_pw = 'BrandNewSecret!987'
        token_url = reverse('accounts:password_reset_confirm', args=[uidb64, token])
        first_resp = self.client.post(token_url)
        self.assertEqual(first_resp.status_code, 302)
        set_password_url = reverse('accounts:password_reset_confirm', args=[uidb64, 'set-password'])
        reset_resp = self.client.post(
            set_password_url,
            {'new_password1': new_pw, 'new_password2': new_pw},
        )
        self.assertEqual(reset_resp.status_code, 302)

        sec_notifs = list(
            Notification.objects.filter(
                recipient=self.vol_confirmed,
                notification_type=Notification.Type.SECURITY_ALERT,
            )
        )
        self.assertGreaterEqual(len(sec_notifs), 4)
        combined = ' '.join(f'{n.title} {n.message}' for n in sec_notifs)
        for sensitive in [otp_raw, '777888', token, new_pw, *codes, *new_codes]:
            self.assertNotIn(sensitive, combined)

    def test_ownership_isolation_revoked_target_and_live_api(self):
        room = get_or_create_event_chat_room(event=self.event)
        msg = send_chat_message(actor=self.organizer, room=room, body='Check access')
        vol_notif = Notification.objects.get(recipient=self.vol_confirmed, chat_message=msg)

        # Unauthenticated API returns 401 with Cache-Control: no-store
        unauth_api = self.client.get(reverse('core:live_notifications_summary'))
        self.assertEqual(unauth_api.status_code, 401)
        self.assertIn('no-store', unauth_api['Cache-Control'])

        # Cross-user open & mark-read denied with 403
        self.client.force_login(self.vol_pending)
        self.assertEqual(self.client.get(reverse('core:notification_open', args=[vol_notif.id])).status_code, 403)
        self.assertEqual(self.client.post(reverse('core:notification_mark_read', args=[vol_notif.id])).status_code, 403)

        # Revoke volunteer participation -> opening CHAT_EVENT_MESSAGE notification returns 403 and leaves unread
        cancel_signup_by_zone_lead(actor=self.lead_a, signup=self.confirmed_signup, reason='Ended')
        self.client.force_login(self.vol_confirmed)
        revoked_open = self.client.get(reverse('core:notification_open', args=[vol_notif.id]))
        self.assertEqual(revoked_open.status_code, 403)
        vol_notif.refresh_from_db()
        self.assertFalse(vol_notif.is_read)

        # Live summary endpoint + Notification Centre render + filtering work cleanly
        centre_resp = self.client.get(reverse('core:notification_centre'))
        self.assertEqual(centre_resp.status_code, 200)
        self.assertContains(centre_resp, 'My Notifications')
        self.assertContains(centre_resp, 'data-global-notif-badge')

        live_resp = self.client.get(reverse('core:live_notifications_summary') + '?view=centre&status=unread')
        self.assertEqual(live_resp.status_code, 200)
        self.assertIn('no-store', live_resp['Cache-Control'])
        payload = live_resp.json()
        self.assertIn('unread_count', payload)
        self.assertIn('html', payload)

    def test_organizer_dashboard_metrics_and_admin_signup_routing(self):
        self.client.force_login(self.organizer)
        dash_resp = self.client.get(reverse('core:organizer_dashboard'))
        self.assertEqual(dash_resp.status_code, 200)

        admin_req_notif = Notification.objects.create(
            recipient=self.admin,
            signup=self.pending_signup,
            shift=self.shift_b,
            event=self.event,
            notification_type=Notification.Type.SIGNUP_REQUESTED,
            title='Pending review',
            message='Review signup request.',
            is_actionable=True,
        )
        self.client.force_login(self.admin)
        open_resp = self.client.get(reverse('core:notification_open', args=[admin_req_notif.id]))
        self.assertRedirects(
            open_resp,
            reverse('shifts:admin_signup_detail', args=[self.pending_signup.id]),
            fetch_redirect_response=True,
        )

        # Volunteer must not be able to open Admin signup routes
        self.client.force_login(self.vol_confirmed)
        self.assertEqual(
            self.client.get(reverse('shifts:admin_signup_detail', args=[self.pending_signup.id])).status_code,
            403,
        )

    def test_unverified_volunteer_and_blocked_delete_dedup(self):
        ann = create_announcement(
            actor=self.admin,
            data={
                'title': 'Verification Check Announcement',
                'message': 'Requires email verification clearance.',
                'priority': Announcement.Priority.NORMAL,
                'event': None,
            },
        )
        notif = Notification.objects.get(recipient=self.vol_confirmed, announcement=ann)
        self.vol_confirmed.is_email_verified = False
        self.vol_confirmed.save(update_fields=['is_email_verified'])

        self.client.force_login(self.vol_confirmed)
        open_resp = self.client.get(reverse('core:notification_open', args=[notif.id]))
        self.assertEqual(open_resp.status_code, 403)
        notif.refresh_from_db()
        self.assertFalse(notif.is_read)

        sec_notif = notify_security_event(
            user=self.vol_confirmed,
            title='Security check',
            message='Email change check.',
        )
        sec_resp = self.client.get(reverse('core:notification_open', args=[sec_notif.id]))
        self.assertRedirects(sec_resp, reverse('accounts:profile'), fetch_redirect_response=False)

        # Repeated blocked account deletion submits coalesce into a single unread SECURITY_ALERT
        self.client.force_login(self.organizer)
        self.client.post(
            reverse('accounts:account_delete'),
            {'current_password': self.password, 'confirmation_phrase': 'DELETE MY ACCOUNT'},
        )
        self.client.post(
            reverse('accounts:account_delete'),
            {'current_password': self.password, 'confirmation_phrase': 'DELETE MY ACCOUNT'},
        )
        blocked_alerts = Notification.objects.filter(
            recipient=self.organizer,
            notification_type=Notification.Type.SECURITY_ALERT,
            resolved_reason='security_delete_blocked',
            is_read=False,
        )
        self.assertEqual(blocked_alerts.count(), 1)

        # DB-level deduplication for audit-backed null event/shift security alerts
        audit_id = blocked_alerts.first().source_audit_log_id
        self.assertIsNotNone(audit_id)
        from audit.models import AuditLog
        dup = notify_security_event(
            user=self.organizer,
            title='Duplicate audit security alert',
            message='Should be ignored by unique_notif_recip_null_obj_audit_log.',
            target_kind='security_profile',
            audit_log=AuditLog.objects.get(pk=audit_id),
        )
        self.assertIsNone(dup)
