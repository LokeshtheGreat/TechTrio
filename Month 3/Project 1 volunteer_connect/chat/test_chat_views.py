"""Stage A7 views tests: Shift-Signup-based Event & Shift Chat views, RBAC, revocation, pagination, CSRF, and unread badges."""
from datetime import timedelta
from unittest import mock

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.deletion_services import delete_and_anonymize_user_account
from accounts.models import User
from chat import selectors as chat_selectors
from chat import services as chat_services
from chat.models import ChatMessage, ChatReadCursor, ChatRoom
from events.models import Event, Zone
from shifts import services as shift_services
from shifts.models import Shift, Signup


class ChatViewsAndApiTests(TestCase):
    """End-to-end view and JSON endpoint tests for Shift-Signup-authorized Event & Shift Chat."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()

        self.admin = User.objects.create_user(
            username='cv_admin',
            email='cv_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.owner_org = User.objects.create_user(
            username='cv_owner_org',
            email='cv_owner_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.other_org = User.objects.create_user(
            username='cv_other_org',
            email='cv_other_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='cv_lead',
            email='cv_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.other_lead = User.objects.create_user(
            username='cv_other_lead',
            email='cv_other_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.confirmed_vol = User.objects.create_user(
            username='cv_conf_vol',
            email='cv_conf_vol@example.com',
            password='StrongPassword123!',
            first_name='Maya',
            last_name='Chen',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.pending_vol = User.objects.create_user(
            username='cv_pend_vol',
            email='cv_pend_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        self.event = Event.objects.create(
            title='Harbor Cleanup',
            location='Pier 1',
            start_date=self.today,
            end_date=self.today + timedelta(days=2),
            status=Event.Status.PUBLISHED,
            organizer=self.owner_org,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Pier Zone',
            zone_lead=self.lead,
            created_by=self.owner_org,
        )
        self.other_event = Event.objects.create(
            title='Other Event',
            location='East Park',
            start_date=self.today,
            end_date=self.today + timedelta(days=2),
            status=Event.Status.PUBLISHED,
            organizer=self.other_org,
        )
        self.other_zone = Zone.objects.create(
            event=self.other_event,
            name='East Zone',
            zone_lead=self.other_lead,
            created_by=self.other_org,
        )
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Dock Check-in',
            start_time=self.now + timedelta(hours=2),
            end_time=self.now + timedelta(hours=5),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.owner_org,
        )
        self.other_shift = Shift.objects.create(
            event=self.other_event,
            zone=self.other_zone,
            title='Other Shift',
            start_time=self.now + timedelta(hours=2),
            end_time=self.now + timedelta(hours=5),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.other_org,
        )

        self.confirmed_signup = Signup.objects.create(
            volunteer=self.confirmed_vol,
            shift=self.shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
            reviewed_at=self.now,
        )
        Signup.objects.create(
            volunteer=self.pending_vol,
            shift=self.shift,
            status=Signup.Status.PENDING,
        )

    def test_event_chat_view_and_navigation_authorization(self):
        event_chat_url = reverse('chat:event_chat', args=[self.event.id])

        # Anonymous user redirected to login
        self.assertRedirects(
            self.client.get(event_chat_url),
            f"{reverse('accounts:login')}?next={event_chat_url}",
            fetch_redirect_response=False,
        )

        # Eligible participants get 200
        for user in (self.admin, self.owner_org, self.lead, self.confirmed_vol):
            self.client.force_login(user)
            resp = self.client.get(event_chat_url)
            self.assertEqual(resp.status_code, 200, user.username)

        self.client.force_login(self.owner_org)
        owner_detail = self.client.get(reverse('events:event_detail', args=[self.event.id]))
        self.assertContains(owner_detail, 'data-testid="event-chat-link"')

        # Non-owning Organizer can view published event read-only, must NOT see Event Chat link and gets 403
        self.client.force_login(self.other_org)
        other_detail = self.client.get(reverse('events:event_detail', args=[self.event.id]))
        self.assertEqual(other_detail.status_code, 200)
        self.assertNotContains(other_detail, 'data-testid="event-chat-link"')
        self.assertEqual(self.client.get(event_chat_url).status_code, 403)

        # Unassigned Zone Lead and pending Volunteer denied
        for denied in (self.other_lead, self.pending_vol):
            self.client.force_login(denied)
            self.assertEqual(self.client.get(event_chat_url).status_code, 403)

    def test_shift_chat_view_and_navigation_excludes_admin_and_organizer(self):
        shift_chat_url = reverse('chat:shift_chat', args=[self.shift.id])

        for user in (self.lead, self.confirmed_vol):
            self.client.force_login(user)
            self.assertEqual(self.client.get(shift_chat_url).status_code, 200)

        self.client.force_login(self.lead)
        zl_detail = self.client.get(reverse('shifts:zone_lead_shift_detail', args=[self.shift.id]))
        self.assertContains(zl_detail, 'data-testid="shift-chat-link"')

        self.client.force_login(self.confirmed_vol)
        vol_detail = self.client.get(reverse('shifts:volunteer_shift_detail', args=[self.shift.id]))
        self.assertContains(vol_detail, 'data-testid="shift-chat-link"')
        self.assertContains(vol_detail, 'data-testid="event-chat-link"')

        # Admin, Organizer, other Zone Lead, and pending Volunteer denied
        for denied in (self.admin, self.owner_org, self.other_lead, self.pending_vol):
            self.client.force_login(denied)
            self.assertEqual(self.client.get(shift_chat_url).status_code, 403, denied.username)

        self.client.force_login(self.pending_vol)
        pend_detail = self.client.get(reverse('shifts:volunteer_shift_detail', args=[self.shift.id]))
        self.assertNotContains(pend_detail, 'data-testid="shift-chat-link"')
        self.assertNotContains(pend_detail, 'data-testid="event-chat-link"')

        # Organizer shift detail never exposes Shift Chat
        self.client.force_login(self.owner_org)
        org_shift_detail = self.client.get(reverse('shifts:shift_detail', args=[self.shift.id]))
        self.assertNotContains(org_shift_detail, 'data-testid="shift-chat-link"')

    def test_cancelling_last_confirmed_signup_revokes_event_and_shift_chat_endpoints(self):
        ev_room = chat_services.get_or_create_event_chat_room(event=self.event)
        sh_room = chat_services.get_or_create_shift_chat_room(shift=self.shift)
        m1 = chat_services.send_chat_message(actor=self.lead, room=ev_room, body='Welcome team')

        self.client.force_login(self.confirmed_vol)
        self.assertEqual(self.client.get(reverse('chat:event_chat', args=[self.event.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse('chat:shift_chat', args=[self.shift.id])).status_code, 200)

        # Cancel last confirmed signup -> every Event Chat & Shift Chat endpoint returns 403
        shift_services.cancel_confirmed_signup(
            actor=self.confirmed_vol,
            signup=self.confirmed_signup,
            reason='No longer available',
        )
        for url in (
            reverse('chat:event_chat', args=[self.event.id]),
            reverse('chat:shift_chat', args=[self.shift.id]),
            reverse('chat:room_messages', args=[ev_room.id]),
            reverse('chat:room_messages', args=[sh_room.id]),
        ):
            self.assertEqual(self.client.get(url).status_code, 403, url)
        self.assertEqual(
            self.client.post(reverse('chat:room_send', args=[ev_room.id]), {'body': 'Blocked'}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('chat:room_read_cursor', args=[ev_room.id]), {'message_id': m1.id}).status_code,
            403,
        )
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.confirmed_vol), 0)

    def test_csrf_post_only_sender_spoofing_and_xss_escaping(self):
        room = chat_services.get_or_create_event_chat_room(event=self.event)
        send_url = reverse('chat:room_send', args=[room.id])
        cursor_url = reverse('chat:room_read_cursor', args=[room.id])

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.confirmed_vol)
        self.assertEqual(csrf_client.post(send_url, {'body': 'No CSRF'}).status_code, 403)
        self.assertEqual(csrf_client.post(cursor_url, {'message_id': 1}).status_code, 403)

        self.client.force_login(self.confirmed_vol)
        self.assertEqual(self.client.get(send_url).status_code, 405)
        self.assertEqual(self.client.get(cursor_url).status_code, 405)

        xss_body = '<script>alert("xss")</script> & hello'
        resp = self.client.post(
            send_url,
            data={
                'body': xss_body,
                'sender': self.admin.id,
                'sender_id': self.admin.id,
                'sender_role_snapshot': User.Role.ADMIN,
                'room_id': 99999,
            },
        )
        self.assertEqual(resp.status_code, 201)
        payload = resp.json()
        self.assertEqual(payload['message']['sender_id'], self.confirmed_vol.id)
        self.assertEqual(payload['message']['sender_role'], User.Role.VOLUNTEER)
        self.assertEqual(payload['message']['body'], xss_body)

        page = self.client.get(reverse('chat:event_chat', args=[self.event.id]))
        html = page.content.decode()
        self.assertNotIn('<script>alert("xss")</script>', html)
        self.assertIn('&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;', html)

    def test_polling_pagination_cursor_updates_and_closed_room_read_only(self):
        room = chat_services.get_or_create_shift_chat_room(shift=self.shift)
        other_room = chat_services.get_or_create_shift_chat_room(shift=self.other_shift)
        msg_url = reverse('chat:room_messages', args=[room.id])
        send_url = reverse('chat:room_send', args=[room.id])
        cursor_url = reverse('chat:room_read_cursor', args=[room.id])

        created_ids = [
            chat_services.send_chat_message(actor=self.lead, room=room, body=f'Msg {i}').id
            for i in range(55)
        ]

        self.assertEqual(self.client.get(msg_url).status_code, 401)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(msg_url).status_code, 403)
        self.assertEqual(self.client.post(send_url, {'body': 'Admin blocked'}).status_code, 403)

        self.client.force_login(self.confirmed_vol)
        p1 = self.client.get(msg_url, {'after_id': 0})
        self.assertEqual(p1.status_code, 200)
        d1 = p1.json()
        self.assertTrue(d1['is_open'])
        self.assertTrue(d1['has_more'])
        self.assertEqual(len(d1['messages']), 50)
        self.assertEqual([m['id'] for m in d1['messages']], created_ids[:50])

        p2 = self.client.get(msg_url, {'after_id': d1['latest_message_id']})
        d2 = p2.json()
        self.assertFalse(d2['has_more'])
        self.assertEqual([m['id'] for m in d2['messages']], created_ids[50:])

        self.assertEqual(self.client.get(msg_url, {'after_id': 'bad'}).status_code, 400)

        other_msg = chat_services.send_chat_message(actor=self.other_lead, room=other_room, body='Other')
        self.assertEqual(self.client.post(cursor_url, {'message_id': other_msg.id}).status_code, 400)

        c_ok = self.client.post(cursor_url, {'message_id': created_ids[-1]})
        self.assertEqual(c_ok.status_code, 200)
        self.assertEqual(c_ok.json()['last_read_message_id'], created_ids[-1])
        c_back = self.client.post(cursor_url, {'message_id': created_ids[0]})
        self.assertEqual(c_back.status_code, 200)
        self.assertEqual(c_back.json()['last_read_message_id'], created_ids[-1])
        self.assertEqual(
            ChatReadCursor.objects.get(room=room, user=self.confirmed_vol).last_read_message_id,
            created_ids[-1],
        )

        # Shift cancelled -> GET page and poll still readable for confirmed_vol while open=False, POST send returns 400
        self.shift.status = Shift.Status.CANCELLED
        self.shift.cancellation_reason = 'Ended early'
        self.shift.save()

        closed_page = self.client.get(reverse('chat:shift_chat', args=[self.shift.id]))
        self.assertEqual(closed_page.status_code, 200)
        self.assertContains(closed_page, 'data-testid="chat-closed-banner"')
        self.assertContains(closed_page, 'data-is-open="false"')

        closed_poll = self.client.get(msg_url, {'after_id': created_ids[49]})
        self.assertEqual(closed_poll.status_code, 200)
        self.assertFalse(closed_poll.json()['is_open'])

        closed_send = self.client.post(send_url, {'body': 'Should fail'})
        self.assertEqual(closed_send.status_code, 400)
        self.assertEqual(ChatMessage.objects.filter(room=room).count(), 55)

    def test_unread_indicators_exclude_self_prevent_n_plus_1_and_clear_on_read(self):
        self.assertEqual(ChatRoom.objects.count(), 0)
        ev_map, sh_map = chat_selectors.get_unread_counts_for_rooms(
            user=self.confirmed_vol,
            event_ids=[self.event.id],
            shift_ids=[self.shift.id],
        )
        self.assertEqual(ev_map, {})
        self.assertEqual(sh_map, {})
        self.assertEqual(ChatRoom.objects.count(), 0)

        ev_room = chat_services.get_or_create_event_chat_room(event=self.event)
        sh_room = chat_services.get_or_create_shift_chat_room(shift=self.shift)

        chat_services.send_chat_message(actor=self.confirmed_vol, room=ev_room, body='Self event msg')
        ev_from_lead = chat_services.send_chat_message(actor=self.lead, room=ev_room, body='Lead event msg')
        chat_services.send_chat_message(actor=self.confirmed_vol, room=sh_room, body='Self shift msg')
        sh_from_lead_1 = chat_services.send_chat_message(actor=self.lead, room=sh_room, body='Lead shift 1')
        sh_from_lead_2 = chat_services.send_chat_message(actor=self.lead, room=sh_room, body='Lead shift 2')

        with self.assertNumQueries(3):
            ev_map, sh_map = chat_selectors.get_unread_counts_for_rooms(
                user=self.confirmed_vol,
                event_ids=[self.event.id, self.other_event.id],
                shift_ids=[self.shift.id, self.other_shift.id],
            )
        self.assertEqual(ev_map, {self.event.id: 1})
        self.assertEqual(sh_map, {self.shift.id: 2})
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.confirmed_vol), 3)

        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.admin), 2)
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.owner_org), 2)
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.other_org), 0)
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.pending_vol), 0)

        self.client.force_login(self.confirmed_vol)
        ev_list = self.client.get(reverse('events:volunteer_event_list'))
        self.assertContains(ev_list, f'data-testid="event-chat-unread-badge-{self.event.id}">1</span>')
        sh_detail = self.client.get(reverse('shifts:volunteer_shift_detail', args=[self.shift.id]))
        self.assertContains(sh_detail, 'data-testid="shift-chat-unread-badge">2</span>')
        self.assertContains(sh_detail, 'data-testid="event-chat-unread-badge">1</span>')

        self.assertEqual(self.client.get(reverse('chat:shift_chat', args=[self.shift.id])).status_code, 200)
        self.assertEqual(
            ChatReadCursor.objects.get(room=sh_room, user=self.confirmed_vol).last_read_message_id,
            sh_from_lead_2.id,
        )
        sh_detail_after = self.client.get(reverse('shifts:volunteer_shift_detail', args=[self.shift.id]))
        self.assertNotContains(sh_detail_after, 'data-testid="shift-chat-unread-badge"')
        self.assertContains(sh_detail_after, 'data-testid="event-chat-unread-badge">1</span>')

        self.assertEqual(self.client.get(reverse('chat:event_chat', args=[self.event.id])).status_code, 200)
        self.assertEqual(
            ChatReadCursor.objects.get(room=ev_room, user=self.confirmed_vol).last_read_message_id,
            ev_from_lead.id,
        )
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.confirmed_vol), 0)

        # Account deletion preserves lead's historical messages safely under Deleted User
        self.event.status = Event.Status.COMPLETED
        self.event.save()
        self.zone.zone_lead = self.lead
        self.zone.save()
        self.shift.status = Shift.Status.CANCELLED
        self.shift.cancellation_reason = 'Done'
        self.shift.save()
        delete_and_anonymize_user_account(self.lead)
        closed_shift_chat = self.client.get(reverse('chat:shift_chat', args=[self.shift.id]))
        self.assertContains(closed_shift_chat, 'Deleted User')
        self.assertNotIn('cv_lead', closed_shift_chat.content.decode())
        self.assertGreater(sh_from_lead_1.id, 0)

    def test_deleted_sender_attribution_matches_initial_render_and_polling(self):
        """Anonymized senders read 'Deleted User (Volunteer)' identically in HTML and JSON."""
        departing = User.objects.create_user(
            username='cv_departing',
            email='cv_departing@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        departing_signup = Signup.objects.create(
            volunteer=departing,
            shift=self.shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
            reviewed_at=self.now,
        )

        room = chat_services.get_or_create_event_chat_room(event=self.event)
        active_msg = chat_services.send_chat_message(
            actor=self.confirmed_vol,
            room=room,
            body='Loading pallets',
        )
        departing_msg = chat_services.send_chat_message(
            actor=departing,
            room=room,
            body='Second trailer arriving',
        )

        # A volunteer may only be anonymized once no active operational obligation remains.
        shift_services.cancel_confirmed_signup(
            actor=departing,
            signup=departing_signup,
            reason='Moving away',
        )
        deleted = delete_and_anonymize_user_account(departing)
        self.assertTrue(deleted.is_deleted)

        self.client.force_login(self.owner_org)
        page = self.client.get(reverse('chat:event_chat', args=[self.event.id]))
        html = page.content.decode()
        self.assertContains(page, 'Deleted User (Volunteer)')
        # Active senders keep their existing display name.
        self.assertContains(page, 'Maya Chen')
        self.assertNotIn('cv_departing', html)
        self.assertNotIn('cv_departing@example.com', html)

        api = self.client.get(reverse('chat:room_messages', args=[room.id]), {'after_id': 0})
        self.assertEqual(api.status_code, 200)
        by_id = {row['id']: row for row in api.json()['messages']}
        self.assertEqual(by_id[departing_msg.id]['sender_name'], 'Deleted User (Volunteer)')
        self.assertEqual(by_id[active_msg.id]['sender_name'], 'Maya Chen')
        # The handle follows the same convention: role-qualified when anonymized, '@username' otherwise.
        self.assertEqual(by_id[departing_msg.id]['sender_handle'], 'Deleted User (Volunteer)')
        self.assertEqual(by_id[active_msg.id]['sender_handle'], '@cv_conf_vol')
        self.assertEqual(by_id[departing_msg.id]['sender_role_label'], 'Volunteer')
        # Both rendering paths must emit the identical attribution string, and the role
        # badge for the anonymized sender stays intact.
        self.assertIn(
            f'<strong class="chat-message-sender">{by_id[departing_msg.id]["sender_name"]}</strong>',
            html,
        )
        self.assertIn('badge badge-secondary">Volunteer</span>', html)


class ChatSenderAttributionSerializerTests(TestCase):
    """Verify serialize_chat_message attributes active, anonymized, and missing senders."""

    def setUp(self):
        self.organizer = User.objects.create_user(
            username='ser_org',
            email='ser_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='ser_active',
            email='ser_active@example.com',
            password='StrongPassword123!',
            first_name='Ser',
            last_name='Active',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='ser_lead',
            email='ser_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        today = timezone.localdate()
        self.event = Event.objects.create(
            title='Serializer Event',
            location='Main Hall',
            start_date=today,
            end_date=today + timedelta(days=1),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.room = chat_services.get_or_create_event_chat_room(event=self.event)

    def _message(self, *, sender, role, body):
        return ChatMessage.objects.create(
            room=self.room,
            sender=sender,
            sender_role_snapshot=role,
            body=body,
        )

    def test_active_sender_keeps_display_name_and_handle(self):
        message = self._message(
            sender=self.volunteer,
            role=User.Role.VOLUNTEER,
            body='Active message',
        )
        data = chat_selectors.serialize_chat_message(message, current_user_id=self.organizer.id)
        self.assertEqual(data['sender_name'], 'Ser Active')
        self.assertEqual(data['sender_handle'], '@ser_active')
        self.assertEqual(data['sender_role_label'], 'Volunteer')

    def test_anonymized_senders_are_role_qualified_in_name_and_handle(self):
        volunteer_msg = self._message(
            sender=self.volunteer,
            role=User.Role.VOLUNTEER,
            body='Volunteer message',
        )
        lead_msg = self._message(
            sender=self.lead,
            role=User.Role.ZONE_LEAD,
            body='Zone lead message',
        )
        delete_and_anonymize_user_account(self.volunteer)
        delete_and_anonymize_user_account(self.lead)

        # Re-fetch the way the API does, so the sender relation reflects the anonymized row
        # rather than the pre-deletion instance held in memory.
        volunteer_msg = ChatMessage.objects.select_related('sender').get(pk=volunteer_msg.pk)
        lead_msg = ChatMessage.objects.select_related('sender').get(pk=lead_msg.pk)

        volunteer_data = chat_selectors.serialize_chat_message(
            volunteer_msg, current_user_id=self.organizer.id
        )
        lead_data = chat_selectors.serialize_chat_message(
            lead_msg, current_user_id=self.organizer.id
        )
        self.assertEqual(volunteer_data['sender_name'], 'Deleted User (Volunteer)')
        self.assertEqual(volunteer_data['sender_handle'], 'Deleted User (Volunteer)')
        self.assertEqual(lead_data['sender_name'], 'Deleted User (Zone Lead)')
        self.assertEqual(lead_data['sender_handle'], 'Deleted User (Zone Lead)')
        # Neither payload may leak the former handle or a bare tombstone.
        self.assertNotIn('ser_active', volunteer_data['sender_handle'])
        self.assertNotIn('ser_lead', lead_data['sender_handle'])

    def test_missing_sender_keeps_established_safe_fallback(self):
        message = mock.Mock()
        message.id = 1
        message.sender = None
        message.sender_id = None
        message.created_at = timezone.now()
        message.sender_role_snapshot = User.Role.VOLUNTEER
        message.get_sender_role_snapshot_display.return_value = 'Volunteer'
        message.body = 'Orphaned message'

        data = chat_selectors.serialize_chat_message(message, current_user_id=self.organizer.id)
        self.assertEqual(data['sender_name'], 'Deleted User')
        self.assertEqual(data['sender_handle'], 'Deleted User')
