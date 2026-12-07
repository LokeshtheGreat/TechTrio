"""Guard tests for session lifetime classification (Issue #2)."""

from django.test import SimpleTestCase
from django.urls import get_resolver, reverse, resolve

from core.session_policy import is_background_view, is_json_view


BACKGROUND_URL_NAMES = [
    'core:live_notifications_summary',
    'chat:room_messages',
    'chat:room_read_cursor',
    'events:live_event_list',
    'events:live_zone_overview',
    'events:live_event_zones',
    'shifts:live_volunteer_shift_list',
    'shifts:live_volunteer_schedule',
    'shifts:live_zone_lead_requests',
    'shifts:live_zone_lead_dashboard',
    'shifts:live_admin_pending_requests',
]

JSON_URL_NAMES = [
    'chat:room_send',
]


class SessionPolicyGuardTests(SimpleTestCase):
    def test_background_endpoints_are_decorated(self):
        for name in BACKGROUND_URL_NAMES:
            url = reverse(name, args=[1] if 'room_' in name or 'zones' in name or 'event_id' in name else [])
            # events:live_event_zones needs event_id
            if name == 'events:live_event_zones':
                url = reverse(name, args=[1])
            if name in ('chat:room_messages', 'chat:room_read_cursor', 'chat:room_send'):
                url = reverse(name, args=[1])
            func = resolve(url).func
            self.assertTrue(is_background_view(func), f'{name} must be a background poll')

    def test_room_send_is_json_but_not_background(self):
        url = reverse('chat:room_send', args=[1])
        func = resolve(url).func
        self.assertTrue(is_json_view(func))
        self.assertFalse(is_background_view(func))
