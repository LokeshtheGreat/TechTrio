"""Stage A7 tests: Shift-Signup-based Event & Shift Chat authorization, revocation, lifecycle, and concurrency."""
from datetime import timedelta
import threading

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from accounts.deletion_services import delete_and_anonymize_user_account
from accounts.models import User
from chat import selectors as chat_selectors
from chat import services as chat_services
from chat.models import ChatMessage, ChatReadCursor, ChatRoom
from core import services as core_services
from events.models import Event, EventRegistration, Zone
from shifts import services as shift_services
from shifts.models import Shift, Signup


class ChatAuthorizationAndLifecycleTests(TestCase):
    """Verify Event Chat & Shift Chat RBAC via Shift Signups, revocation, closure, and cursors."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()

        self.admin = User.objects.create_user(
            username='cauth_admin',
            email='cauth_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.owner_org = User.objects.create_user(
            username='cauth_owner_org',
            email='cauth_owner_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.other_org = User.objects.create_user(
            username='cauth_other_org',
            email='cauth_other_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.assigned_lead = User.objects.create_user(
            username='cauth_assigned_lead',
            email='cauth_assigned_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.zone2_lead = User.objects.create_user(
            username='cauth_zone2_lead',
            email='cauth_zone2_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.other_lead = User.objects.create_user(
            username='cauth_other_lead',
            email='cauth_other_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.confirmed_vol = User.objects.create_user(
            username='cauth_conf_vol',
            email='cauth_conf_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.zone2_vol = User.objects.create_user(
            username='cauth_zone2_vol',
            email='cauth_zone2_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.pending_vol = User.objects.create_user(
            username='cauth_pend_vol',
            email='cauth_pend_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.rejected_vol = User.objects.create_user(
            username='cauth_rej_vol',
            email='cauth_rej_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.legacy_only_vol = User.objects.create_user(
            username='cauth_legacy_vol',
            email='cauth_legacy_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        self.event = Event.objects.create(
            title='Open Bay Cleanup',
            location='Bayfront',
            start_date=self.today,
            end_date=self.today + timedelta(days=2),
            status=Event.Status.PUBLISHED,
            organizer=self.owner_org,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Pier Zone',
            zone_lead=self.assigned_lead,
            created_by=self.owner_org,
        )
        self.zone2 = Zone.objects.create(
            event=self.event,
            name='Gate Zone',
            zone_lead=self.zone2_lead,
            created_by=self.owner_org,
        )
        self.other_event = Event.objects.create(
            title='Other Organizer Event',
            location='Uptown',
            start_date=self.today,
            end_date=self.today + timedelta(days=2),
            status=Event.Status.PUBLISHED,
            organizer=self.other_org,
        )
        self.other_zone = Zone.objects.create(
            event=self.other_event,
            name='Uptown Zone',
            zone_lead=self.other_lead,
            created_by=self.other_org,
        )
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Morning Shift',
            start_time=self.now + timedelta(hours=2),
            end_time=self.now + timedelta(hours=5),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.owner_org,
        )
        self.shift_evening = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Evening Shift',
            start_time=self.now + timedelta(hours=6),
            end_time=self.now + timedelta(hours=9),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.owner_org,
        )
        self.zone2_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone2,
            title='Gate Morning Shift',
            start_time=self.now + timedelta(hours=2),
            end_time=self.now + timedelta(hours=5),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.owner_org,
        )

        # Confirmed signups across two different zones of self.event
        self.conf_signup_1 = Signup.objects.create(
            volunteer=self.confirmed_vol,
            shift=self.shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.assigned_lead,
            reviewed_at=self.now,
        )
        self.zone2_conf_signup = Signup.objects.create(
            volunteer=self.zone2_vol,
            shift=self.zone2_shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.zone2_lead,
            reviewed_at=self.now,
        )
        # Pending, rejected, and legacy-EventRegistration-only volunteers
        Signup.objects.create(
            volunteer=self.pending_vol,
            shift=self.shift,
            status=Signup.Status.PENDING,
        )
        Signup.objects.create(
            volunteer=self.rejected_vol,
            shift=self.shift,
            status=Signup.Status.REJECTED,
            rejection_reason='Full',
            reviewed_by=self.assigned_lead,
            reviewed_at=self.now,
        )
        EventRegistration.objects.create(
            event=self.event,
            volunteer=self.legacy_only_vol,
            status=EventRegistration.Status.APPROVED,
            reviewed_by=self.owner_org,
            reviewed_at=self.now,
        )

    def test_event_chat_authorization_cross_zone_sharing_and_lifecycle(self):
        room = chat_services.get_or_create_event_chat_room(event=self.event)

        # Permitted roles: Admin, owning Organizer, both assigned Zone Leads, and confirmed Volunteers across zones
        for actor in (
            self.admin,
            self.owner_org,
            self.assigned_lead,
            self.zone2_lead,
            self.confirmed_vol,
            self.zone2_vol,
        ):
            self.assertTrue(chat_services.can_access_event_chat(actor, self.event), actor.username)
            msg = chat_services.send_chat_message(actor=actor, room=room, body=f'Hi from {actor.username}')
            self.assertEqual(msg.sender_id, actor.id)
            self.assertEqual(msg.sender_role_snapshot, actor.role)

        # Denied roles: other Organizer, unassigned Zone Lead, pending/rejected/legacy-only Volunteers
        for denied in (
            self.other_org,
            self.other_lead,
            self.pending_vol,
            self.rejected_vol,
            self.legacy_only_vol,
        ):
            self.assertFalse(chat_services.can_access_event_chat(denied, self.event), denied.username)
            with self.assertRaises(PermissionDenied):
                chat_services.send_chat_message(actor=denied, room=room, body='Blocked')

        # Lifecycle closure: past end_date or COMPLETED/CANCELLED makes Event Chat read-only while preserving access
        past_end_ts = self.now + timedelta(days=5)
        self.assertFalse(chat_services.is_event_chat_open(self.event, now=past_end_ts))
        with self.assertRaises(ValidationError):
            chat_services.send_chat_message(
                actor=self.confirmed_vol,
                room=room,
                body='After end date',
                now=past_end_ts,
            )

        self.event.status = Event.Status.COMPLETED
        self.event.save()
        room.refresh_from_db()
        self.assertFalse(chat_services.is_chat_room_open(room, now=self.now))
        self.assertTrue(chat_services.can_access_event_chat(self.confirmed_vol, self.event))
        with self.assertRaises(ValidationError):
            chat_services.send_chat_message(actor=self.owner_org, room=room, body='Closed room write')

        self.event.status = Event.Status.CANCELLED
        self.event.save()
        self.assertFalse(chat_services.is_event_chat_open(self.event, now=self.now))
        self.assertTrue(chat_services.can_access_event_chat(self.confirmed_vol, self.event))

    def test_shift_chat_authorization_excludes_admin_organizer_and_other_zone_participants(self):
        room = chat_services.get_or_create_shift_chat_room(shift=self.shift)

        # Assigned Zone Lead + exact Shift CONFIRMED Volunteer allowed
        for actor in (self.assigned_lead, self.confirmed_vol):
            self.assertTrue(chat_services.can_access_shift_chat(actor, self.shift))
            msg = chat_services.send_chat_message(actor=actor, room=room, body=f'Shift ping by {actor.role}')
            self.assertEqual(msg.sender_role_snapshot, actor.role)

        # Denied: ADMIN, ORGANIZER, other event/zone Leads, other shift's Volunteer, pending/rejected Volunteers
        for denied in (
            self.admin,
            self.owner_org,
            self.other_lead,
            self.zone2_lead,
            self.zone2_vol,
            self.pending_vol,
            self.rejected_vol,
        ):
            self.assertFalse(chat_services.can_access_shift_chat(denied, self.shift), denied.username)
            with self.assertRaises(PermissionDenied):
                chat_services.send_chat_message(actor=denied, room=room, body='Unauthorized')

        # Closed when shift.end_time has passed
        after_shift_end = self.shift.end_time + timedelta(minutes=1)
        self.assertFalse(chat_services.is_shift_chat_open(self.shift, now=after_shift_end))
        with self.assertRaises(ValidationError):
            chat_services.send_chat_message(
                actor=self.assigned_lead,
                room=room,
                body='Too late',
                now=after_shift_end,
            )

        # Closed when shift is CANCELLED
        self.shift.status = Shift.Status.CANCELLED
        self.shift.cancellation_reason = 'Weather'
        self.shift.save()
        self.assertFalse(chat_services.is_shift_chat_open(self.shift, now=self.now))
        with self.assertRaises(ValidationError):
            chat_services.send_chat_message(actor=self.confirmed_vol, room=room, body='Cancelled shift')

    def test_multi_shift_retention_last_signup_revocation_and_shift_cancel_cascade(self):
        event_room = chat_services.get_or_create_event_chat_room(event=self.event)
        second_signup = Signup.objects.create(
            volunteer=self.confirmed_vol,
            shift=self.shift_evening,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.assigned_lead,
            reviewed_at=self.now,
        )

        # Cancelling first confirmed shift retains Event Chat access because second_signup is still CONFIRMED
        shift_services.cancel_confirmed_signup(
            actor=self.confirmed_vol,
            signup=self.conf_signup_1,
            reason='Morning conflict',
        )
        self.assertFalse(chat_services.can_access_shift_chat(self.confirmed_vol, self.shift))
        self.assertTrue(chat_services.can_access_shift_chat(self.confirmed_vol, self.shift_evening))
        self.assertTrue(chat_services.can_access_event_chat(self.confirmed_vol, self.event))
        ev_ids, sh_ids = chat_selectors.get_authorized_chat_parent_ids(self.confirmed_vol)
        self.assertEqual(ev_ids, [self.event.id])
        self.assertEqual(sh_ids, [self.shift_evening.id])
        msg = chat_services.send_chat_message(actor=self.confirmed_vol, room=event_room, body='Still in evening shift')
        self.assertGreater(msg.id, 0)

        # Cancelling the last confirmed signup revokes Event Chat access immediately
        shift_services.cancel_confirmed_signup(
            actor=self.confirmed_vol,
            signup=second_signup,
            reason='Cannot attend',
        )
        self.assertFalse(chat_services.can_access_event_chat(self.confirmed_vol, self.event))
        self.assertFalse(chat_services.can_access_shift_chat(self.confirmed_vol, self.shift_evening))
        self.assertEqual(chat_selectors.get_authorized_chat_parent_ids(self.confirmed_vol), ([], []))
        with self.assertRaises(PermissionDenied):
            chat_services.send_chat_message(actor=self.confirmed_vol, room=event_room, body='Revoked')

        # Cancelling a shift via cancel_shift cascades to CONFIRMED signup and revokes zone2_vol's Event Chat access
        self.assertTrue(chat_services.can_access_event_chat(self.zone2_vol, self.event))
        shift_services.cancel_shift(actor=self.owner_org, shift=self.zone2_shift, reason='Gate closed')
        self.assertFalse(chat_services.can_access_event_chat(self.zone2_vol, self.event))
        self.assertFalse(chat_services.can_access_shift_chat(self.zone2_vol, self.zone2_shift))

    def test_message_validation_immutability_and_read_cursor_monotonicity(self):
        event_room = chat_services.get_or_create_event_chat_room(event=self.event)
        other_room = chat_services.get_or_create_event_chat_room(event=self.other_event)

        with self.assertRaises(ValidationError):
            chat_services.send_chat_message(actor=self.confirmed_vol, room=event_room, body='   \t\n ')
        with self.assertRaises(ValidationError):
            chat_services.send_chat_message(actor=self.confirmed_vol, room=event_room, body='a' * 2001)

        m1 = chat_services.send_chat_message(actor=self.confirmed_vol, room=event_room, body='  Hello team  ')
        self.assertEqual(m1.body, 'Hello team')
        m2 = chat_services.send_chat_message(actor=self.owner_org, room=event_room, body='Welcome!')
        other_msg = chat_services.send_chat_message(actor=self.other_org, room=other_room, body='Other room')

        m1.body = 'Tampered'
        with self.assertRaises(ValidationError):
            m1.save()
        with self.assertRaises(ValidationError):
            m1.delete()

        self.assertEqual(chat_services.get_read_cursor(actor=self.confirmed_vol, room=event_room), 0)
        with self.assertRaises(PermissionDenied):
            chat_services.get_read_cursor(actor=self.pending_vol, room=event_room)
        with self.assertRaises(ValidationError):
            chat_services.advance_read_cursor(actor=self.confirmed_vol, room=event_room, message_id=other_msg.id)
        with self.assertRaises(ValidationError):
            chat_services.advance_read_cursor(actor=self.confirmed_vol, room=event_room, message_id=99999999)

        c1 = chat_services.advance_read_cursor(actor=self.confirmed_vol, room=event_room, message_id=m2.id)
        self.assertEqual(c1.last_read_message_id, m2.id)
        c2 = chat_services.advance_read_cursor(actor=self.confirmed_vol, room=event_room, message_id=m1.id)
        self.assertEqual(c2.last_read_message_id, m2.id)

    def test_account_anonymization_and_operational_reset_integration(self):
        event_room = chat_services.get_or_create_event_chat_room(event=self.event)
        msg = chat_services.send_chat_message(actor=self.confirmed_vol, room=event_room, body='On my way')
        chat_services.advance_read_cursor(actor=self.confirmed_vol, room=event_room, message_id=msg.id)

        # Cancel confirmed signup so volunteer has no live shift blocker, then anonymize
        shift_services.cancel_confirmed_signup(
            actor=self.confirmed_vol,
            signup=self.conf_signup_1,
            reason='Stepping down',
        )
        deleted = delete_and_anonymize_user_account(self.confirmed_vol)
        msg.refresh_from_db()
        self.assertEqual(msg.sender_id, deleted.id)
        self.assertEqual(msg.sender.display_username, 'Deleted User')
        self.assertEqual(ChatReadCursor.objects.filter(user_id=deleted.id).count(), 0)
        self.assertFalse(chat_services.can_access_event_chat(deleted, self.event))

        preview = core_services.get_system_reset_preview_counts(actor=self.admin)
        self.assertGreaterEqual(preview['event_registrations'], 1)
        self.assertGreaterEqual(preview['chat_rooms'], 1)
        self.assertGreaterEqual(preview['chat_messages'], 1)

        reset_result = core_services.execute_operational_data_reset(
            actor=self.admin,
            confirmation_phrase=core_services.OPERATIONAL_RESET_PHRASE,
            password='StrongPassword123!',
            confirmed=True,
        )
        self.assertEqual(ChatRoom.objects.count(), 0)
        self.assertEqual(ChatMessage.objects.count(), 0)
        self.assertEqual(ChatReadCursor.objects.count(), 0)
        self.assertEqual(EventRegistration.objects.count(), 0)
        self.assertGreaterEqual(reset_result['deleted_counts']['chat_messages'], 1)


class ChatConcurrencyTests(TransactionTestCase):
    """Verify concurrent room creation serializes cleanly without duplicate rooms."""

    def test_concurrent_event_and_shift_room_creation_returns_single_room(self):
        now = timezone.now().replace(second=0, microsecond=0)
        today = timezone.localdate()
        org = User.objects.create_user(
            username='conc_chat_org',
            email='conc_chat_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
        )
        event = Event.objects.create(
            title='Concurrent Room Event',
            location='Hall C',
            start_date=today,
            end_date=today + timedelta(days=1),
            status=Event.Status.PUBLISHED,
            organizer=org,
        )
        zone = Zone.objects.create(event=event, name='Zone C', created_by=org)
        shift = Shift.objects.create(
            event=event,
            zone=zone,
            title='Concurrent Shift',
            start_time=now + timedelta(hours=1),
            end_time=now + timedelta(hours=3),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=org,
        )

        def run_parallel(fn):
            barrier = threading.Barrier(2)
            results = [None, None]

            def worker(idx):
                from django.db import connections

                connections.close_all()
                try:
                    barrier.wait(timeout=15)
                    results[idx] = ('ok', fn())
                except Exception as exc:  # pragma: no cover
                    results[idx] = ('err', exc)
                finally:
                    connections.close_all()

            threads = [threading.Thread(target=worker, args=(0,)), threading.Thread(target=worker, args=(1,))]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=60)
                self.assertFalse(t.is_alive())
            return results

        ev_res = run_parallel(lambda: chat_services.get_or_create_event_chat_room(event=event))
        self.assertEqual(ev_res[0][0], 'ok')
        self.assertEqual(ev_res[1][0], 'ok')
        self.assertEqual(ev_res[0][1].pk, ev_res[1][1].pk)
        self.assertEqual(ChatRoom.objects.filter(event=event).count(), 1)

        sh_res = run_parallel(lambda: chat_services.get_or_create_shift_chat_room(shift=shift))
        self.assertEqual(sh_res[0][0], 'ok')
        self.assertEqual(sh_res[1][0], 'ok')
        self.assertEqual(sh_res[0][1].pk, sh_res[1][1].pk)
        self.assertEqual(ChatRoom.objects.filter(shift=shift).count(), 1)
