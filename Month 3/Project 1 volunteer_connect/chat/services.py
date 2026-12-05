"""Transactional authorization, lifecycle, room, message, and read-cursor services for Event & Shift Chat.

Canonical locking order:
    SystemMaintenanceAdvisoryLock -> Event -> Zone -> User -> Shift -> ChatRoom -> ChatMessage / ChatReadCursor.
"""
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.models import User
from chat.models import ChatMessage, ChatReadCursor, ChatRoom
from core.locks import maintenance_write_transaction
from core.permissions import has_volunteer_verification_clearance
from events.models import Event, Zone
from shifts.models import Shift, Signup


def _is_eligible_chat_actor(user) -> bool:
    """Return True if user is authenticated, active, non-deleted, and verified (if Volunteer)."""
    return bool(
        user
        and getattr(user, 'is_authenticated', False)
        and getattr(user, 'is_active', False)
        and not getattr(user, 'is_deleted', False)
        and getattr(user, 'role', None) in User.Role.values
        and has_volunteer_verification_clearance(user)
    )


def can_access_event_chat(user, event: Event) -> bool:
    """Return True if ``user`` is authorized to read (and if open, post in) ``event`` chat."""
    if event is None or not _is_eligible_chat_actor(user):
        return False

    role = user.role
    if role == User.Role.ADMIN:
        return True
    if role == User.Role.ORGANIZER:
        return event.organizer_id == user.id
    if role == User.Role.ZONE_LEAD:
        return Zone.objects.filter(event_id=event.id, zone_lead_id=user.id).exists()
    if role == User.Role.VOLUNTEER:
        return Signup.objects.filter(
            shift__event_id=event.id,
            volunteer_id=user.id,
            status=Signup.Status.CONFIRMED,
        ).exists()
    return False


def assert_event_chat_access(user, event: Event) -> None:
    """Raise PermissionDenied if ``user`` cannot access ``event`` chat."""
    if not can_access_event_chat(user, event):
        raise PermissionDenied('You do not have permission to access this Event Chat.')


def can_access_shift_chat(user, shift: Shift) -> bool:
    """Return True strictly for the shift's assigned Zone Lead or CONFIRMED Volunteers.

    Explicitly excludes ADMIN and ORGANIZER by default.
    """
    if shift is None or not _is_eligible_chat_actor(user):
        return False

    role = user.role
    if role in (User.Role.ADMIN, User.Role.ORGANIZER):
        return False
    if role == User.Role.ZONE_LEAD:
        return shift.zone.zone_lead_id == user.id
    if role == User.Role.VOLUNTEER:
        return Signup.objects.filter(
            shift_id=shift.id,
            volunteer_id=user.id,
            status=Signup.Status.CONFIRMED,
        ).exists()
    return False


def assert_shift_chat_access(user, shift: Shift) -> None:
    """Raise PermissionDenied if ``user`` cannot access ``shift`` chat."""
    if not can_access_shift_chat(user, shift):
        raise PermissionDenied('You do not have permission to access this Shift Chat.')


def can_access_chat_room(user, room: ChatRoom) -> bool:
    """Dispatch authorization check for either an EVENT or SHIFT ChatRoom."""
    if room is None:
        return False
    if room.room_type == ChatRoom.RoomType.EVENT and room.event_id is not None:
        return can_access_event_chat(user, room.event)
    if room.room_type == ChatRoom.RoomType.SHIFT and room.shift_id is not None:
        return can_access_shift_chat(user, room.shift)
    return False


def assert_chat_room_access(user, room: ChatRoom) -> None:
    """Raise PermissionDenied if ``user`` is not an authorized participant of ``room``."""
    if not can_access_chat_room(user, room):
        raise PermissionDenied('You do not have permission to access this chat room.')


def is_event_chat_open(event: Event, *, now: datetime | None = None) -> bool:
    """Event Chat accepts new messages only while PUBLISHED and on or before ``event.end_date``."""
    if event is None or event.status != Event.Status.PUBLISHED:
        return False
    current_date = timezone.localdate(now) if now is not None else timezone.localdate()
    return current_date <= event.end_date


def is_shift_chat_open(shift: Shift, *, now: datetime | None = None) -> bool:
    """Shift Chat accepts new messages only while PUBLISHED, event active, and before ``shift.end_time``."""
    if shift is None or shift.status != Shift.Status.PUBLISHED:
        return False
    if shift.event.status in (Event.Status.COMPLETED, Event.Status.CANCELLED):
        return False
    current_ts = now or timezone.now()
    return current_ts < shift.end_time


def is_chat_room_open(room: ChatRoom, *, now: datetime | None = None) -> bool:
    """Return True if ``room`` accepts new messages; False when read-only/closed."""
    if room is None:
        return False
    if room.room_type == ChatRoom.RoomType.EVENT and room.event_id is not None:
        return is_event_chat_open(room.event, now=now)
    if room.room_type == ChatRoom.RoomType.SHIFT and room.shift_id is not None:
        return is_shift_chat_open(room.shift, now=now)
    return False


def get_or_create_event_chat_room(*, event: Event) -> ChatRoom:
    """Retrieve or safely create the single EVENT ChatRoom for ``event``."""
    if event is None or event.pk is None:
        raise ValueError('A persisted Event instance is required.')

    existing = ChatRoom.objects.filter(
        room_type=ChatRoom.RoomType.EVENT,
        event_id=event.pk,
    ).first()
    if existing is not None:
        return existing

    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=event.pk)
        existing = ChatRoom.objects.filter(
            room_type=ChatRoom.RoomType.EVENT,
            event_id=locked_event.pk,
        ).first()
        if existing is not None:
            return existing
        return ChatRoom.objects.create(
            room_type=ChatRoom.RoomType.EVENT,
            event=locked_event,
        )


def get_or_create_shift_chat_room(*, shift: Shift) -> ChatRoom:
    """Retrieve or safely create the single SHIFT ChatRoom for ``shift``."""
    if shift is None or shift.pk is None:
        raise ValueError('A persisted Shift instance is required.')

    existing = ChatRoom.objects.filter(
        room_type=ChatRoom.RoomType.SHIFT,
        shift_id=shift.pk,
    ).first()
    if existing is not None:
        return existing

    with maintenance_write_transaction():
        Event.objects.select_for_update().get(pk=shift.event_id)
        locked_shift = Shift.objects.select_for_update(of=('self',)).get(pk=shift.pk)
        existing = ChatRoom.objects.filter(
            room_type=ChatRoom.RoomType.SHIFT,
            shift_id=locked_shift.pk,
        ).first()
        if existing is not None:
            return existing
        return ChatRoom.objects.create(
            room_type=ChatRoom.RoomType.SHIFT,
            shift=locked_shift,
        )


def send_chat_message(
    *,
    actor: User,
    room: ChatRoom,
    body: str,
    now: datetime | None = None,
) -> ChatMessage:
    """Atomically validate membership, lifecycle, and message body before creating a ChatMessage."""
    if room is None or room.pk is None:
        raise ValueError('A persisted ChatRoom instance is required.')
    if not _is_eligible_chat_actor(actor):
        raise PermissionDenied('You do not have permission to send messages in this chat room.')

    cleaned_body = (body or '').strip()
    if not cleaned_body:
        raise ValidationError({'body': 'Message body cannot be empty.'})
    if len(cleaned_body) > ChatMessage.MAX_BODY_LENGTH:
        raise ValidationError(
            {'body': f'Message body cannot exceed {ChatMessage.MAX_BODY_LENGTH} characters.'}
        )

    current_ts = now or timezone.now()

    with maintenance_write_transaction():
        locked_shift = None
        if room.room_type == ChatRoom.RoomType.EVENT:
            locked_event = Event.objects.select_for_update().get(pk=room.event_id)
            locked_actor = User.objects.select_for_update().get(pk=actor.pk)
            locked_room = ChatRoom.objects.select_for_update(of=('self',)).get(pk=room.pk)

            assert_event_chat_access(locked_actor, locked_event)
            if not is_event_chat_open(locked_event, now=current_ts):
                raise ValidationError('This Event Chat room is closed and read-only.')
        elif room.room_type == ChatRoom.RoomType.SHIFT:
            locked_event = Event.objects.select_for_update().get(pk=room.shift.event_id)
            Zone.objects.select_for_update(of=('self',)).get(pk=room.shift.zone_id)
            locked_actor = User.objects.select_for_update().get(pk=actor.pk)
            locked_shift = (
                Shift.objects.select_for_update(of=('self',))
                .select_related('event', 'zone')
                .get(pk=room.shift_id)
            )
            locked_room = ChatRoom.objects.select_for_update(of=('self',)).get(pk=room.pk)

            assert_shift_chat_access(locked_actor, locked_shift)
            if not is_shift_chat_open(locked_shift, now=current_ts):
                raise ValidationError('This Shift Chat room is closed and read-only.')
        else:
            raise ValidationError('Unsupported chat room type.')

        created_message = ChatMessage.objects.create(
            room=locked_room,
            sender=locked_actor,
            sender_role_snapshot=locked_actor.role,
            body=cleaned_body,
        )

        from shifts.notification_services import notify_chat_message_created

        notify_chat_message_created(
            locked_room=locked_room,
            message=created_message,
            locked_event=locked_event,
            locked_shift=locked_shift if room.room_type == ChatRoom.RoomType.SHIFT else None,
            sender=locked_actor,
            now=current_ts,
        )
        return created_message


def get_read_cursor(*, actor: User, room: ChatRoom) -> int:
    """Return the authorized user's last_read_message_id for ``room`` (0 if none)."""
    if room is None or room.pk is None:
        raise ValueError('A persisted ChatRoom instance is required.')
    assert_chat_room_access(actor, room)
    cursor = (
        ChatReadCursor.objects.filter(room_id=room.pk, user_id=actor.pk)
        .values_list('last_read_message_id', flat=True)
        .first()
    )
    return int(cursor or 0)


def advance_read_cursor(*, actor: User, room: ChatRoom, message_id: int) -> ChatReadCursor:
    """Monotonically advance ``actor``'s read cursor to a verified message in ``room``."""
    if room is None or room.pk is None:
        raise ValueError('A persisted ChatRoom instance is required.')
    assert_chat_room_access(actor, room)

    if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id <= 0:
        raise ValidationError({'message_id': 'A valid positive message ID is required.'})

    if not ChatMessage.objects.filter(pk=message_id, room_id=room.pk).exists():
        raise ValidationError({'message_id': 'Message does not exist in this chat room.'})

    with maintenance_write_transaction():
        locked_actor = User.objects.select_for_update().get(pk=actor.pk)
        assert_chat_room_access(locked_actor, room)
        if not ChatMessage.objects.filter(pk=message_id, room_id=room.pk).exists():
            raise ValidationError({'message_id': 'Message does not exist in this chat room.'})

        cursor = (
            ChatReadCursor.objects.select_for_update(of=('self',))
            .filter(room_id=room.pk, user_id=locked_actor.pk)
            .first()
        )
        if cursor is None:
            cursor = ChatReadCursor.objects.create(
                room_id=room.pk,
                user=locked_actor,
                last_read_message_id=message_id,
            )
        elif message_id > cursor.last_read_message_id:
            cursor.last_read_message_id = message_id
            cursor.save(update_fields=['last_read_message_id', 'updated_at'])
        # Reading progress for this room also resolves that room's chat
        # notifications (only the actor's own, only up to the read position).
        from shifts.notification_services import mark_chat_room_notifications_read

        mark_chat_room_notifications_read(
            actor=locked_actor,
            room=room,
            max_message_id=cursor.last_read_message_id,
        )
        return cursor
