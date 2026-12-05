"""Chat room, immutable message, and read-cursor models for Event & Shift Chat."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from django.db import models
from django.db.models import Q

from accounts.models import User


class ChatRoom(models.Model):
    """Shared chat room strictly bound 1:1 to either a single Event or a single Shift."""

    class RoomType(models.TextChoices):
        EVENT = 'EVENT', 'Event Chat'
        SHIFT = 'SHIFT', 'Shift Chat'

    room_type = models.CharField(
        max_length=10,
        choices=RoomType.choices,
    )
    event = models.OneToOneField(
        'events.Event',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='chat_room',
    )
    shift = models.OneToOneField(
        'shifts.Shift',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='chat_room',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(room_type='EVENT', event__isnull=False, shift__isnull=True)
                    | Q(room_type='SHIFT', shift__isnull=False, event__isnull=True)
                ),
                name='chat_room_exactly_one_parent_for_type',
            ),
        ]
        indexes = [
            models.Index(fields=['room_type', 'created_at'], name='chat_room_type_created_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if self.room_type not in self.RoomType.values:
            raise ValidationError({'room_type': 'Invalid chat room type.'})

        if self.room_type == self.RoomType.EVENT:
            if self.event_id is None or self.shift_id is not None:
                raise ValidationError(
                    'EVENT chat rooms must reference an event and must not reference a shift.'
                )
        elif self.room_type == self.RoomType.SHIFT:
            if self.shift_id is None or self.event_id is not None:
                raise ValidationError(
                    'SHIFT chat rooms must reference a shift and must not reference an event.'
                )

        if self.pk and not self._state.adding:
            original = ChatRoom.objects.filter(pk=self.pk).values('room_type', 'event_id', 'shift_id').first()
            if original is not None and (
                original['room_type'] != self.room_type
                or original['event_id'] != self.event_id
                or original['shift_id'] != self.shift_id
            ):
                raise ValidationError('Chat room type and parent cannot be modified.')

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        if self.room_type == self.RoomType.EVENT and self.event_id:
            return f'Event Chat: {self.event.title}'
        if self.room_type == self.RoomType.SHIFT and self.shift_id:
            return f'Shift Chat: {self.shift.title}'
        return f'ChatRoom #{self.pk}'


class ChatMessage(models.Model):
    """Append-only chat message preserving sender history even after account anonymization."""

    MAX_BODY_LENGTH = 2000

    room = models.ForeignKey(
        ChatRoom,
        on_delete=models.PROTECT,
        related_name='messages',
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='chat_messages',
    )
    sender_role_snapshot = models.CharField(
        max_length=20,
        choices=User.Role.choices,
    )
    body = models.TextField(
        max_length=MAX_BODY_LENGTH,
        validators=[MaxLengthValidator(MAX_BODY_LENGTH)],
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']
        constraints = [
            models.CheckConstraint(
                condition=~Q(body=''),
                name='chat_message_body_non_empty',
            ),
        ]
        indexes = [
            models.Index(fields=['room', 'id'], name='chat_msg_room_cursor_idx'),
            models.Index(fields=['sender', 'created_at'], name='chat_msg_sender_created_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if self.pk and not self._state.adding:
            raise ValidationError('Chat messages cannot be edited in v1.')

        if self.sender_id:
            if self._state.adding and (not self.sender.is_active or getattr(self.sender, 'is_deleted', False)):
                raise ValidationError({'sender': 'Inactive or deleted accounts cannot send chat messages.'})
            if not self.sender_role_snapshot:
                self.sender_role_snapshot = self.sender.role

        if self.sender_role_snapshot not in User.Role.values:
            raise ValidationError({'sender_role_snapshot': 'Invalid sender role snapshot.'})

        if not isinstance(self.body, str) or not self.body.strip():
            raise ValidationError({'body': 'Message body cannot be empty.'})
        if len(self.body) > self.MAX_BODY_LENGTH:
            raise ValidationError({'body': f'Message body cannot exceed {self.MAX_BODY_LENGTH} characters.'})

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Chat messages cannot be deleted in v1.')

    def __str__(self) -> str:
        sender_label = self.sender.display_username if self.sender_id else 'Deleted User'
        return f'[{self.room_id}] {sender_label}: {self.body[:40]}'


class ChatReadCursor(models.Model):
    """Per-user disposable read tracking cursor for unread chat indicators."""

    room = models.ForeignKey(
        ChatRoom,
        on_delete=models.CASCADE,
        related_name='read_cursors',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='chat_read_cursors',
    )
    last_read_message_id = models.PositiveBigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['room', 'user'],
                name='unique_chat_read_cursor_per_room_user',
            ),
        ]
        indexes = [
            models.Index(fields=['user', 'room'], name='chat_cursor_user_room_idx'),
        ]

    def __str__(self) -> str:
        user_label = self.user.display_username if self.user_id else 'Deleted User'
        return f'{user_label} @ room={self.room_id} (msg={self.last_read_message_id})'
