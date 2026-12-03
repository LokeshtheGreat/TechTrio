"""Stage A7.2 tests: Chat authorization, lifecycle closure, message/cursor services, concurrency & integration."""
from datetime import timedelta
import threading

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from accounts.deletion_services import delete_and_anonymize_user_account
from accounts.models import User
from chat import services as chat_services
from chat.models import ChatMessage, ChatReadCursor, ChatRoom
from core import services as core_services
from events import services as event_services
from events.models import Event, EventRegistration, Zone
from shifts.models import Shift, Signup


class ChatAuthorizationAndLifecycleTests(TestCase):
    """Verify Event Chat & Shift Chat RBAC, closure enforcement, message integrity, and cursors."""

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
        self.other_lead = User.objects.create_user(
            username='cauth_other_lead',
            email='cauth_other_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.approved_vol = User.objects.create_user(
            username='cauth_app_vol',
            email='cauth_app_vol@example.com',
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
            start_time=self.now + timedelta(hours=1),
            end_time=self.now + timedelta(hours=4),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.owner_org,
        )

        # Approved event registration WITHOUT any confirmed shift signup grants Event Chat access
        EventRegistration.objects.create(
            event=self.event,
            volunteer=self.approved_vol,
            status=EventRegistration.Status.APPROVED,
            reviewed_by=self.owner_org,
            reviewed_at=self.now,
        )
        EventRegistration.objects.create(
            event=self.event,
            volunteer=self.pending_vol,
            status=EventRegistration.Status.PENDING,
        )
        Signup.objects.create(
            volunteer=self.pending_vol,
            shift=self.shift,
            status=Signup.Status.PENDING,
        )

    def test_event_chat_authorization_and_lifecycle(self):
        room = chat_services.get_or_create_event_chat_room(event=self.event)

        # Permitted roles: Admin, owning Organizer, event Zone Lead, approved Volunteer (without shift signup)
        for actor in (self.admin, self.owner_org, self.assigned_lead, self.approved_vol):
            self.assertTrue(chat_services.can_access_event_chat(actor, self.event))
            msg = chat_services.send_chat_message(actor=actor, room=room, body=f'Hi from {actor.role}')
            self.assertEqual(msg.sender_id, actor.id)
            self.assertEqual(msg.sender_role_snapshot, actor.role)

        # Denied roles: other Organizer, unassigned Zone Lead, pending Volunteer
        for denied in (self.other_org, self.other_lead, self.pending_vol):
            self.assertFalse(chat_services.can_access_event_chat(denied, self.event))
            with self.assertRaises(PermissionDenied):
                chat_services.send_chat_message(actor=denied, room=room, body='Blocked')

        # Lifecycle closure: past end_date or COMPLETED/CANCELLED/DRAFT makes Event Chat read-only
        past_end_ts = self.now + timedelta(days=5)
        self.assertFalse(chat_services.is_event_chat_open(self.event, now=past_end_ts))
        with self.assertRaises(ValidationError):
            chat_services.send_chat_message(
                actor=self.approved_vol,
                room=room,
                body='After end date',
                now=past_end_ts,
            )

        self.event.status = Event.Status.COMPLETED
        self.event.save()
        room.refresh_from_db()
        self.assertFalse(chat_services.is_chat_room_open(room, now=self.now))
        self.assertTrue(chat_services.can_access_event_chat(self.approved_vol, self.event))
        with self.assertRaises(ValidationError):
            chat_services.send_chat_message(actor=self.owner_org, room=room, body='Closed room write')

    def test_shift_chat_authorization_excludes_admin_and_organizer_and_enforces_closure(self):
        room = chat_services.get_or_create_shift_chat_room(shift=self.shift)

        # Confirmed volunteer + assigned Zone Lead allowed
        Signup.objects.create(
            volunteer=self.approved_vol,
            shift=self.shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.assigned_lead,
            reviewed_at=self.now,
        )
        for actor in (self.assigned_lead, self.approved_vol):
            self.assertTrue(chat_services.can_access_shift_chat(actor, self.shift))
            msg = chat_services.send_chat_message(actor=actor, room=room, body=f'Shift ping by {actor.role}')
            self.assertEqual(msg.sender_role_snapshot, actor.role)

        # Explicitly denied: ADMIN, ORGANIZER, unassigned Zone Lead, PENDING/REJECTED/CANCELLED volunteer
        for denied in (self.admin, self.owner_org, self.other_lead, self.pending_vol):
            self.assertFalse(chat_services.can_access_shift_chat(denied, self.shift))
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
            chat_services.send_chat_message(actor=self.approved_vol, room=room, body='Cancelled shift')

    def test_message_validation_immutability_and_read_cursor_monotonicity(self):
        event_room = chat_services.get_or_create_event_chat_room(event=self.event)
        other_room = chat_services.get_or_create_event_chat_room(event=self.other_event)

        with self.assertRaises(ValidationError):
            chat_services.send_chat_message(actor=self.approved_vol, room=event_room, body='   \t\n ')
        with self.assertRaises(ValidationError):
            chat_services.send_chat_message(actor=self.approved_vol, room=event_room, body='a' * 2001)

        m1 = chat_services.send_chat_message(actor=self.approved_vol, room=event_room, body='  Hello team  ')
        self.assertEqual(m1.body, 'Hello team')
        m2 = chat_services.send_chat_message(actor=self.owner_org, room=event_room, body='Welcome!')
        other_msg = chat_services.send_chat_message(actor=self.other_org, room=other_room, body='Other room')

        # Edits and deletions forbidden
        m1.body = 'Tampered'
        with self.assertRaises(ValidationError):
            m1.save()
        with self.assertRaises(ValidationError):
            m1.delete()

        # Cursor checks: starts at 0, advances monotonically, rejects cross-room / missing IDs & unauthorized users
        self.assertEqual(chat_services.get_read_cursor(actor=self.approved_vol, room=event_room), 0)
        with self.assertRaises(PermissionDenied):
            chat_services.get_read_cursor(actor=self.pending_vol, room=event_room)
        with self.assertRaises(ValidationError):
            chat_services.advance_read_cursor(actor=self.approved_vol, room=event_room, message_id=other_msg.id)
        with self.assertRaises(ValidationError):
            chat_services.advance_read_cursor(actor=self.approved_vol, room=event_room, message_id=99999999)

        c1 = chat_services.advance_read_cursor(actor=self.approved_vol, room=event_room, message_id=m2.id)
        self.assertEqual(c1.last_read_message_id, m2.id)
        c2 = chat_services.advance_read_cursor(actor=self.approved_vol, room=event_room, message_id=m1.id)
        self.assertEqual(c2.last_read_message_id, m2.id)

    def test_account_anonymization_and_operational_reset_integration(self):
        event_room = chat_services.get_or_create_event_chat_room(event=self.event)
        msg = chat_services.send_chat_message(actor=self.approved_vol, room=event_room, body='On my way')
        chat_services.advance_read_cursor(actor=self.approved_vol, room=event_room, message_id=msg.id)
        EventRegistration.objects.filter(volunteer=self.approved_vol).update(status=EventRegistration.Status.APPROVED)

        # Anonymize volunteer -> messages & rooms preserved with Deleted User display; ChatReadCursor purged
        deleted = delete_and_anonymize_user_account(self.approved_vol)
        msg.refresh_from_db()
        self.assertEqual(msg.sender_id, deleted.id)
        self.assertEqual(msg.sender.display_username, 'Deleted User')
        self.assertEqual(ChatReadCursor.objects.filter(user_id=deleted.id).count(), 0)
        self.assertFalse(chat_services.can_access_event_chat(deleted, self.event))

        # Operational reset cleans EventRegistration, ChatReadCursor, ChatMessage, and ChatRoom safely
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
