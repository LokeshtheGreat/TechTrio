"""Read-only selectors for Event & Shift Chat views, cursor polling, and unread counts."""
from django.db.models import BigIntegerField, Case, Count, F, Q, Value, When
from django.utils import timezone

from accounts.models import User
from chat.models import ChatMessage, ChatReadCursor, ChatRoom
from core.formatting import format_user_attribution
from core.permissions import has_volunteer_verification_clearance
from events.models import Event, Zone
from shifts.models import Shift, Signup


def serialize_chat_message(message: ChatMessage, *, current_user_id: int) -> dict:
    """Serialize a ChatMessage for JSON API responses without exposing deleted user PII.

    ``sender_name`` uses the shared attribution helper so polling responses and the
    server-rendered room HTML agree: active senders keep their display name, while
    anonymized senders read ``Deleted User (<Role>)``.

    ``sender_handle`` follows the same convention: active senders keep ``@username``,
    anonymized senders reuse the helper instead of the bare ``display_handle`` tombstone,
    and a missing sender keeps both fields on the established ``Deleted User`` fallback.
    """
    sender = message.sender
    created_local = timezone.localtime(message.created_at)
    if sender is None or getattr(sender, 'is_deleted', False):
        sender_handle = format_user_attribution(sender)
    else:
        sender_handle = sender.display_handle
    return {
        'id': message.id,
        'sender_id': message.sender_id,
        'sender_name': format_user_attribution(sender),
        'sender_handle': sender_handle,
        'sender_role': message.sender_role_snapshot,
        'sender_role_label': message.get_sender_role_snapshot_display(),
        'body': message.body,
        'created_at': message.created_at.isoformat(),
        'created_at_display': created_local.strftime('%Y-%m-%d %H:%M'),
        'is_self': message.sender_id == current_user_id,
    }


def get_initial_room_messages(*, room: ChatRoom, limit: int = 50) -> tuple[list[ChatMessage], bool]:
    """Return the latest ``limit`` messages in ascending ID order plus ``has_older`` flag."""
    rows = list(
        ChatMessage.objects.filter(room_id=room.pk)
        .select_related('sender')
        .order_by('-id')[: limit + 1]
    )
    has_older = len(rows) > limit
    if has_older:
        rows = rows[:limit]
    rows.reverse()
    return rows, has_older


def get_messages_after_cursor(
    *,
    room: ChatRoom,
    after_id: int = 0,
    limit: int = 50,
) -> tuple[list[ChatMessage], bool]:
    """Return up to ``limit`` messages strictly after ``after_id`` in ascending ID order."""
    rows = list(
        ChatMessage.objects.filter(room_id=room.pk, id__gt=after_id)
        .select_related('sender')
        .order_by('id')[: limit + 1]
    )
    has_more = len(rows) > limit
    if has_more:
        rows = rows[:limit]
    return rows, has_more


def get_authorized_chat_parent_ids(user) -> tuple[list[int], list[int]]:
    """Return authorized (event_ids, shift_ids) for ``user`` without creating any ChatRooms."""
    if (
        not user
        or not getattr(user, 'is_authenticated', False)
        or not getattr(user, 'is_active', False)
        or getattr(user, 'is_deleted', False)
        or not has_volunteer_verification_clearance(user)
    ):
        return [], []

    role = getattr(user, 'role', None)
    if role == User.Role.ADMIN:
        event_ids = list(
            ChatRoom.objects.filter(
                room_type=ChatRoom.RoomType.EVENT,
                event_id__isnull=False,
            ).values_list('event_id', flat=True)
        )
        return event_ids, []

    if role == User.Role.ORGANIZER:
        event_ids = list(Event.objects.filter(organizer_id=user.id).values_list('id', flat=True))
        return event_ids, []

    if role == User.Role.ZONE_LEAD:
        zone_info = Zone.objects.filter(zone_lead_id=user.id).values('id', 'event_id').first()
        if zone_info is None:
            return [], []
        shift_ids = list(Shift.objects.filter(zone_id=zone_info['id']).values_list('id', flat=True))
        return [zone_info['event_id']], shift_ids

    if role == User.Role.VOLUNTEER:
        confirmed_pairs = list(
            Signup.objects.filter(
                volunteer_id=user.id,
                status=Signup.Status.CONFIRMED,
            ).values_list('shift_id', 'shift__event_id')
        )
        event_ids = list(dict.fromkeys(ev_id for _, ev_id in confirmed_pairs if ev_id))
        shift_ids = [sh_id for sh_id, _ in confirmed_pairs if sh_id]
        return event_ids, shift_ids

    return [], []


def get_unread_counts_for_rooms(
    *,
    user,
    event_ids: list[int] | None = None,
    shift_ids: list[int] | None = None,
) -> tuple[dict[int, int], dict[int, int]]:
    """Compute unread message counts in O(1) queries for already-authorized event/shift IDs.

    Excludes ``user``'s own messages and never creates missing ChatRoom rows.
    """
    if (
        not user
        or not getattr(user, 'is_authenticated', False)
        or not getattr(user, 'is_active', False)
        or getattr(user, 'is_deleted', False)
    ):
        return {}, {}

    ev_ids = [int(eid) for eid in (event_ids or []) if eid]
    sh_ids = [int(sid) for sid in (shift_ids or []) if sid]
    if not ev_ids and not sh_ids:
        return {}, {}

    room_filter = Q()
    if ev_ids:
        room_filter |= Q(room_type=ChatRoom.RoomType.EVENT, event_id__in=ev_ids)
    if sh_ids:
        room_filter |= Q(room_type=ChatRoom.RoomType.SHIFT, shift_id__in=sh_ids)

    rooms = list(
        ChatRoom.objects.filter(room_filter).values('id', 'room_type', 'event_id', 'shift_id')
    )
    if not rooms:
        return {}, {}

    room_ids = [r['id'] for r in rooms]
    cursors = dict(
        ChatReadCursor.objects.filter(user_id=user.id, room_id__in=room_ids).values_list(
            'room_id',
            'last_read_message_id',
        )
    )

    if cursors:
        threshold_expr = Case(
            *[When(room_id=rid, then=Value(cid)) for rid, cid in cursors.items()],
            default=Value(0),
            output_field=BigIntegerField(),
        )
    else:
        threshold_expr = Value(0, output_field=BigIntegerField())

    counts_by_room = {
        row['room_id']: row['unread']
        for row in (
            ChatMessage.objects.filter(room_id__in=room_ids)
            .exclude(sender_id=user.id)
            .annotate(cursor_threshold=threshold_expr)
            .filter(id__gt=F('cursor_threshold'))
            .values('room_id')
            .annotate(unread=Count('id'))
        )
    }

    event_unread: dict[int, int] = {}
    shift_unread: dict[int, int] = {}
    for room in rooms:
        cnt = counts_by_room.get(room['id'], 0)
        if cnt <= 0:
            continue
        if room['room_type'] == ChatRoom.RoomType.EVENT and room['event_id']:
            event_unread[room['event_id']] = cnt
        elif room['room_type'] == ChatRoom.RoomType.SHIFT and room['shift_id']:
            shift_unread[room['shift_id']] = cnt

    return event_unread, shift_unread


def get_total_unread_chat_count(user) -> int:
    """Return total unread messages across all chat rooms ``user`` is authorized to access."""
    event_ids, shift_ids = get_authorized_chat_parent_ids(user)
    if not event_ids and not shift_ids:
        return 0
    event_unread, shift_unread = get_unread_counts_for_rooms(
        user=user,
        event_ids=event_ids,
        shift_ids=shift_ids,
    )
    return sum(event_unread.values()) + sum(shift_unread.values())
