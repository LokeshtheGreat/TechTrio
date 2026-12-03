"""Stage A7.1 tests: ChatRoom, ChatMessage, and ChatReadCursor schema, constraints, and FK protection."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from chat.models import ChatMessage, ChatReadCursor, ChatRoom
from events.models import Event, Zone
from shifts.models import Shift


class ChatSchemaTests(TestCase):
    """Verify A7.1 chat models, parent XOR/uniqueness checks, immutability, cursors, and PROTECT rules."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()
        self.organizer = User.objects.create_user(
            username='chat_org',
            email='chat_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
        )
        self.lead = User.objects.create_user(
            username='chat_lead',
            email='chat_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer = User.objects.create_user(
            username='chat_vol',
            email='chat_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
        )
        self.event = Event.objects.create(
            title='Community Park Build',
            location='Central Park',
            start_date=self.today + timedelta(days=1),
            end_date=self.today + timedelta(days=2),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Playgrounds',
            zone_lead=self.lead,
            created_by=self.organizer,
        )
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Morning Bench Assembly',
            start_time=self.now + timedelta(days=1, hours=2),
            end_time=self.now + timedelta(days=1, hours=5),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    def test_valid_and_invalid_room_parent_combinations(self):
        # Missing parent
        with self.assertRaises(ValidationError):
            ChatRoom.objects.create(room_type=ChatRoom.RoomType.EVENT)
        with self.assertRaises(ValidationError):
            ChatRoom.objects.create(room_type=ChatRoom.RoomType.SHIFT)

        # Both parents populated
        with self.assertRaises(ValidationError):
            ChatRoom.objects.create(
                room_type=ChatRoom.RoomType.EVENT,
                event=self.event,
                shift=self.shift,
            )

        # Mismatched room_type vs parent
        with self.assertRaises(ValidationError):
            ChatRoom.objects.create(
                room_type=ChatRoom.RoomType.EVENT,
                shift=self.shift,
            )
        with self.assertRaises(ValidationError):
            ChatRoom.objects.create(
                room_type=ChatRoom.RoomType.SHIFT,
                event=self.event,
            )

        # DB CheckConstraint also rejects invalid combinations bypassing clean()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ChatRoom.objects.bulk_create([
                    ChatRoom(room_type=ChatRoom.RoomType.EVENT, event=self.event, shift=self.shift)
                ])
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ChatRoom.objects.bulk_create([
                    ChatRoom(room_type=ChatRoom.RoomType.SHIFT, event=self.event)
                ])

        event_room = ChatRoom.objects.create(room_type=ChatRoom.RoomType.EVENT, event=self.event)
        shift_room = ChatRoom.objects.create(room_type=ChatRoom.RoomType.SHIFT, shift=self.shift)
        self.assertEqual(event_room.event_id, self.event.id)
        self.assertEqual(shift_room.shift_id, self.shift.id)

        # Reparenting an existing room is forbidden
        event_room.shift = self.shift
        with self.assertRaises(ValidationError):
            event_room.save()

    def test_one_room_per_event_and_per_shift_constraints(self):
        ChatRoom.objects.create(room_type=ChatRoom.RoomType.EVENT, event=self.event)
        ChatRoom.objects.create(room_type=ChatRoom.RoomType.SHIFT, shift=self.shift)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ChatRoom.objects.create(room_type=ChatRoom.RoomType.EVENT, event=self.event)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ChatRoom.objects.create(room_type=ChatRoom.RoomType.SHIFT, shift=self.shift)

    def test_chat_message_validation_and_v1_immutability(self):
        room = ChatRoom.objects.create(room_type=ChatRoom.RoomType.EVENT, event=self.event)

        # Empty or whitespace-only body rejected
        with self.assertRaises(ValidationError):
            ChatMessage.objects.create(room=room, sender=self.volunteer, body='')
        with self.assertRaises(ValidationError):
            ChatMessage.objects.create(room=room, sender=self.volunteer, body='   \n\t ')

        # DB constraint rejects empty string bypassing clean()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ChatMessage.objects.bulk_create([
                    ChatMessage(
                        room=room,
                        sender=self.volunteer,
                        sender_role_snapshot=User.Role.VOLUNTEER,
                        body='',
                    )
                ])

        # Over 2000 characters rejected; exactly 2000 accepted
        with self.assertRaises(ValidationError):
            ChatMessage.objects.create(room=room, sender=self.volunteer, body='x' * 2001)

        msg = ChatMessage.objects.create(room=room, sender=self.volunteer, body='x' * 2000)
        self.assertEqual(msg.sender_role_snapshot, User.Role.VOLUNTEER)
        self.assertEqual(len(msg.body), 2000)

        # Deleted or inactive senders cannot create new messages
        deleted_user = User.objects.create_user(
            username='deleted_sender',
            email='deleted_sender@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_active=False,
            is_deleted=True,
            deleted_at=self.now,
        )
        with self.assertRaises(ValidationError):
            ChatMessage.objects.create(room=room, sender=deleted_user, body='Should fail')

        # Editing or deleting a saved message is blocked in v1
        msg.body = 'Edited'
        with self.assertRaises(ValidationError):
            msg.save()
        with self.assertRaises(ValidationError):
            msg.delete()

    def test_read_cursor_uniqueness_and_disposable_cascade(self):
        room = ChatRoom.objects.create(room_type=ChatRoom.RoomType.SHIFT, shift=self.shift)
        msg = ChatMessage.objects.create(room=room, sender=self.lead, body='Shift briefing ready')

        cursor = ChatReadCursor.objects.create(room=room, user=self.volunteer, last_read_message_id=msg.id)
        self.assertEqual(cursor.last_read_message_id, msg.id)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ChatReadCursor.objects.create(room=room, user=self.volunteer, last_read_message_id=msg.id)

        # Cursor is disposable: deleting a user without PROTECT records cascades their read cursor
        temp_vol = User.objects.create_user(
            username='temp_cursor_vol',
            email='temp_cursor_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
        )
        ChatReadCursor.objects.create(room=room, user=temp_vol, last_read_message_id=msg.id)
        temp_vol.delete()
        self.assertEqual(ChatReadCursor.objects.filter(room=room).count(), 1)

    def test_historical_fk_protection_on_rooms_and_messages(self):
        event_room = ChatRoom.objects.create(room_type=ChatRoom.RoomType.EVENT, event=self.event)
        shift_room = ChatRoom.objects.create(room_type=ChatRoom.RoomType.SHIFT, shift=self.shift)
        ChatMessage.objects.create(room=event_room, sender=self.volunteer, body='Event message')
        ChatMessage.objects.create(room=shift_room, sender=self.lead, body='Shift message')

        with self.assertRaises(ProtectedError):
            self.event.delete()
        with self.assertRaises(ProtectedError):
            self.shift.delete()
        with self.assertRaises(ProtectedError):
            event_room.delete()
        with self.assertRaises(ProtectedError):
            self.volunteer.delete()
        with self.assertRaises(ProtectedError):
            self.lead.delete()
