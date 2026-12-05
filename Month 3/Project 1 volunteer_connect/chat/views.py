"""Views and JSON endpoints for Event Chat and Shift Chat."""
from core.session_policy import background_poll, json_endpoint
import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from chat import selectors, services
from chat.models import ChatRoom
from events.models import Event
from shifts.models import Shift


def _parse_json_or_post_payload(request) -> dict:
    content_type = (request.META.get('CONTENT_TYPE') or '').lower()
    if 'application/json' in content_type:
        try:
            raw = request.body.decode('utf-8') if request.body else '{}'
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
    return request.POST


def _require_authenticated_api_user(request):
    user = getattr(request, 'user', None)
    if (
        not user
        or not getattr(user, 'is_authenticated', False)
        or not getattr(user, 'is_active', False)
        or getattr(user, 'is_deleted', False)
    ):
        return JsonResponse({'error': 'Authentication required.'}, status=401)
    return None


@login_required
def event_chat_view(request, event_id: int):
    """Render the Event Chat room for authorized Event participants."""
    event = get_object_or_404(Event.objects.select_related('organizer'), pk=event_id)
    services.assert_event_chat_access(request.user, event)

    room = services.get_or_create_event_chat_room(event=event)
    messages_list, has_older = selectors.get_initial_room_messages(room=room, limit=50)
    latest_message_id = messages_list[-1].id if messages_list else 0
    cursor_id = services.get_read_cursor(actor=request.user, room=room)
    if latest_message_id > cursor_id:
        cursor = services.advance_read_cursor(
            actor=request.user,
            room=room,
            message_id=latest_message_id,
        )
        cursor_id = cursor.last_read_message_id

    if request.user.role in ('ADMIN', 'ORGANIZER'):
        back_url = reverse('events:event_detail', args=[event.id])
        back_label = 'Back to Event'
    elif request.user.role == 'ZONE_LEAD':
        back_url = reverse('core:zone_lead_dashboard')
        back_label = 'Back to Dashboard'
    else:
        back_url = reverse('events:volunteer_event_list')
        back_label = 'Back to Events'

    return render(
        request,
        'chat/room.html',
        {
            'page_title': f'Event Chat: {event.title}',
            'room': room,
            'room_title': f'Event Chat: {event.title}',
            'room_subtitle': f'{event.location} · {event.start_date} to {event.end_date}',
            'room_scope_label': 'Event Chat',
            'is_open': services.is_event_chat_open(event),
            'closed_reason': (
                f'This Event Chat is closed ({event.get_status_display()}, ended {event.end_date}) '
                'and is read-only.'
            ),
            'messages_list': messages_list,
            'has_older': has_older,
            'latest_message_id': latest_message_id,
            'cursor_id': cursor_id,
            'back_url': back_url,
            'back_label': back_label,
        },
    )


@login_required
def shift_chat_view(request, shift_id: int):
    """Render the Shift Chat room strictly for assigned Zone Lead and CONFIRMED Volunteers."""
    shift = get_object_or_404(
        Shift.objects.select_related('event', 'zone', 'zone__zone_lead'),
        pk=shift_id,
    )
    services.assert_shift_chat_access(request.user, shift)

    room = services.get_or_create_shift_chat_room(shift=shift)
    messages_list, has_older = selectors.get_initial_room_messages(room=room, limit=50)
    latest_message_id = messages_list[-1].id if messages_list else 0
    cursor_id = services.get_read_cursor(actor=request.user, room=room)
    if latest_message_id > cursor_id:
        cursor = services.advance_read_cursor(
            actor=request.user,
            room=room,
            message_id=latest_message_id,
        )
        cursor_id = cursor.last_read_message_id

    if request.user.role == 'ZONE_LEAD':
        back_url = reverse('shifts:zone_lead_shift_detail', args=[shift.id])
        back_label = 'Back to Shift Overview'
    else:
        back_url = reverse('shifts:volunteer_shift_detail', args=[shift.id])
        back_label = 'Back to Shift'

    return render(
        request,
        'chat/room.html',
        {
            'page_title': f'Shift Chat: {shift.title}',
            'room': room,
            'room_title': f'Shift Chat: {shift.title}',
            'room_subtitle': f'{shift.event.title} · {shift.zone.name}',
            'room_scope_label': 'Shift Chat',
            'is_open': services.is_shift_chat_open(shift),
            'closed_reason': 'This Shift Chat is closed and read-only. Historical messages remain visible.',
            'messages_list': messages_list,
            'has_older': has_older,
            'latest_message_id': latest_message_id,
            'cursor_id': cursor_id,
            'back_url': back_url,
            'back_label': back_label,
        },
    )


@require_GET
@background_poll
def chat_messages_api(request, room_id: int):
    """Return incremental cursor-paginated messages (max 50) for authorized participants."""
    unauth = _require_authenticated_api_user(request)
    if unauth is not None:
        return unauth

    room = get_object_or_404(
        ChatRoom.objects.select_related('event', 'shift', 'shift__zone', 'shift__event'),
        pk=room_id,
    )
    if not services.can_access_chat_room(request.user, room):
        return JsonResponse({'error': 'You do not have permission to access this chat room.'}, status=403)

    raw_after_id = (request.GET.get('after_id') or '0').strip()
    try:
        after_id = int(raw_after_id)
    except ValueError:
        return JsonResponse({'error': 'after_id must be a non-negative integer.'}, status=400)
    if after_id < 0:
        return JsonResponse({'error': 'after_id must be a non-negative integer.'}, status=400)

    rows, has_more = selectors.get_messages_after_cursor(room=room, after_id=after_id, limit=50)
    serialized = [
        selectors.serialize_chat_message(msg, current_user_id=request.user.id)
        for msg in rows
    ]
    latest_id = serialized[-1]['id'] if serialized else after_id
    return JsonResponse({
        'room_id': room.id,
        'is_open': services.is_chat_room_open(room),
        'messages': serialized,
        'has_more': has_more,
        'latest_message_id': latest_id,
        'server_time': timezone.now().isoformat(),
    })


@require_POST
@json_endpoint
def chat_send_message_view(request, room_id: int):
    """Create a new ChatMessage inside ``room`` after backend authz and lifecycle checks."""
    unauth = _require_authenticated_api_user(request)
    if unauth is not None:
        return unauth

    room = get_object_or_404(
        ChatRoom.objects.select_related('event', 'shift', 'shift__zone', 'shift__event'),
        pk=room_id,
    )
    payload = _parse_json_or_post_payload(request)
    raw_body = payload.get('body', '')
    if not isinstance(raw_body, str):
        return JsonResponse({'error': 'Message body must be text.'}, status=400)

    try:
        message = services.send_chat_message(actor=request.user, room=room, body=raw_body)
    except PermissionDenied as exc:
        return JsonResponse({'error': str(exc)}, status=403)
    except ValidationError as exc:
        err_msg = '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
        return JsonResponse({'error': err_msg}, status=400)

    return JsonResponse(
        {
            'message': selectors.serialize_chat_message(message, current_user_id=request.user.id),
            'is_open': True,
        },
        status=201,
    )


@require_POST
@background_poll
def chat_update_read_cursor_view(request, room_id: int):
    """Advance the current user's monotonic read cursor for ``room``."""
    unauth = _require_authenticated_api_user(request)
    if unauth is not None:
        return unauth

    room = get_object_or_404(
        ChatRoom.objects.select_related('event', 'shift', 'shift__zone', 'shift__event'),
        pk=room_id,
    )
    payload = _parse_json_or_post_payload(request)
    raw_message_id = payload.get('message_id')
    try:
        message_id = int(raw_message_id)
    except (TypeError, ValueError):
        return JsonResponse({'error': 'A valid positive integer message_id is required.'}, status=400)

    try:
        cursor = services.advance_read_cursor(actor=request.user, room=room, message_id=message_id)
    except PermissionDenied as exc:
        return JsonResponse({'error': str(exc)}, status=403)
    except ValidationError as exc:
        err_msg = '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc)
        return JsonResponse({'error': err_msg}, status=400)

    return JsonResponse({
        'room_id': room.id,
        'last_read_message_id': cursor.last_read_message_id,
    })
