"""Stage A7.3 tests: Event & Shift Chat views, RBAC, pagination, CSRF, spoofing, XSS, and polling APIs."""
from datetime import timedelta

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.deletion_services import delete_and_anonymize_user_account
from accounts.models import User
from chat import selectors as chat_selectors
from chat import services as chat_services
from chat.models import ChatMessage, ChatReadCursor, ChatRoom
from events.models import Event, EventRegistration, Zone
from shifts.models import Shift, Signup


class ChatViewsAndApiTests(TestCase):
    """End-to-end view and JSON endpoint tests for Stage A7.3 Event & Shift Chat."""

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
        self.approved_vol = User.objects.create_user(
            username='cv_app_vol',
            email='cv_app_vol@example.com',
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
            start_time=self.now + timedelta(hours=1),
            end_time=self.now + timedelta(hours=4),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.owner_org,
        )
        self.other_shift = Shift.objects.create(
            event=self.other_event,
            zone=self.other_zone,
            title='Other Shift',
            start_time=self.now + timedelta(hours=1),
            end_time=self.now + timedelta(hours=4),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.other_org,
        )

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
            volunteer=self.approved_vol,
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

        # Eligible participants get 200 and detail link where appropriate
        for user in (self.admin, self.owner_org, self.lead, self.approved_vol):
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

        # Unassigned Zone Lead and unapproved Volunteer denied
        for denied in (self.other_lead, self.pending_vol):
            self.client.force_login(denied)
            self.assertEqual(self.client.get(event_chat_url).status_code, 403)

    def test_shift_chat_view_and_navigation_excludes_admin_and_organizer(self):
        shift_chat_url = reverse('chat:shift_chat', args=[self.shift.id])

        for user in (self.lead, self.approved_vol):
            self.client.force_login(user)
            self.assertEqual(self.client.get(shift_chat_url).status_code, 200)

        self.client.force_login(self.lead)
        zl_detail = self.client.get(reverse('shifts:zone_lead_shift_detail', args=[self.shift.id]))
        self.assertContains(zl_detail, 'data-testid="shift-chat-link"')

        self.client.force_login(self.approved_vol)
        vol_detail = self.client.get(reverse('shifts:volunteer_shift_detail', args=[self.shift.id]))
        self.assertContains(vol_detail, 'data-testid="shift-chat-link"')
        self.assertContains(vol_detail, 'data-testid="event-chat-link"')

        # Admin, Organizer, other Zone Lead, and pending Volunteer denied; pending vol sees no chat links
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

    def test_csrf_post_only_sender_spoofing_and_xss_escaping(self):
        room = chat_services.get_or_create_event_chat_room(event=self.event)
        send_url = reverse('chat:room_send', args=[room.id])
        cursor_url = reverse('chat:room_read_cursor', args=[room.id])

        # CSRF enforced on send and cursor POST endpoints
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.approved_vol)
        self.assertEqual(csrf_client.post(send_url, {'body': 'No CSRF'}).status_code, 403)
        self.assertEqual(csrf_client.post(cursor_url, {'message_id': 1}).status_code, 403)

        # GET not allowed on send/cursor endpoints
        self.client.force_login(self.approved_vol)
        self.assertEqual(self.client.get(send_url).status_code, 405)
        self.assertEqual(self.client.get(cursor_url).status_code, 405)

        # Client-supplied sender/role/room fields are ignored; XSS payload is escaped in HTML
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
        self.assertEqual(payload['message']['sender_id'], self.approved_vol.id)
        self.assertEqual(payload['message']['sender_role'], User.Role.VOLUNTEER)
        self.assertEqual(payload['message']['body'], xss_body)

        # Server-rendered room escapes HTML/script tags safely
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

        # Seed 55 messages
        created_ids = [
            chat_services.send_chat_message(actor=self.lead, room=room, body=f'Msg {i}').id
            for i in range(55)
        ]

        # Unauthenticated API returns 401; unauthorized user returns 403
        self.assertEqual(self.client.get(msg_url).status_code, 401)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(msg_url).status_code, 403)
        self.assertEqual(self.client.post(send_url, {'body': 'Admin blocked'}).status_code, 403)

        # Confirmed volunteer polls after_id=0 -> gets first 50 in ascending order + has_more=True
        self.client.force_login(self.approved_vol)
        p1 = self.client.get(msg_url, {'after_id': 0})
        self.assertEqual(p1.status_code, 200)
        d1 = p1.json()
        self.assertTrue(d1['is_open'])
        self.assertTrue(d1['has_more'])
        self.assertEqual(len(d1['messages']), 50)
        self.assertEqual([m['id'] for m in d1['messages']], created_ids[:50])

        # Next incremental poll gets remaining 5
        p2 = self.client.get(msg_url, {'after_id': d1['latest_message_id']})
        d2 = p2.json()
        self.assertFalse(d2['has_more'])
        self.assertEqual([m['id'] for m in d2['messages']], created_ids[50:])

        # Invalid after_id rejected
        self.assertEqual(self.client.get(msg_url, {'after_id': 'bad'}).status_code, 400)

        # Cursor advancement works monotonically and rejects cross-room message
        other_msg = chat_services.send_chat_message(actor=self.other_lead, room=other_room, body='Other')
        self.assertEqual(self.client.post(cursor_url, {'message_id': other_msg.id}).status_code, 400)

        c_ok = self.client.post(cursor_url, {'message_id': created_ids[-1]})
        self.assertEqual(c_ok.status_code, 200)
        self.assertEqual(c_ok.json()['last_read_message_id'], created_ids[-1])
        c_back = self.client.post(cursor_url, {'message_id': created_ids[0]})
        self.assertEqual(c_back.status_code, 200)
        self.assertEqual(c_back.json()['last_read_message_id'], created_ids[-1])
        self.assertEqual(
            ChatReadCursor.objects.get(room=room, user=self.approved_vol).last_read_message_id,
            created_ids[-1],
        )

        # Close shift -> GET page and poll still readable (is_open=False), POST send returns 400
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
        # Before any ChatRoom is created, unread helper returns empty dicts without creating rooms
        self.assertEqual(ChatRoom.objects.count(), 0)
        ev_map, sh_map = chat_selectors.get_unread_counts_for_rooms(
            user=self.approved_vol,
            event_ids=[self.event.id],
            shift_ids=[self.shift.id],
        )
        self.assertEqual(ev_map, {})
        self.assertEqual(sh_map, {})
        self.assertEqual(ChatRoom.objects.count(), 0)

        ev_room = chat_services.get_or_create_event_chat_room(event=self.event)
        sh_room = chat_services.get_or_create_shift_chat_room(shift=self.shift)

        # Create messages from approved_vol (self) + lead (other) in both rooms
        chat_services.send_chat_message(actor=self.approved_vol, room=ev_room, body='Self event msg')
        ev_from_lead = chat_services.send_chat_message(actor=self.lead, room=ev_room, body='Lead event msg')
        chat_services.send_chat_message(actor=self.approved_vol, room=sh_room, body='Self shift msg')
        sh_from_lead_1 = chat_services.send_chat_message(actor=self.lead, room=sh_room, body='Lead shift 1')
        sh_from_lead_2 = chat_services.send_chat_message(actor=self.lead, room=sh_room, body='Lead shift 2')

        # Unread count excludes approved_vol's own messages (1 in event, 2 in shift)
        with self.assertNumQueries(3):
            ev_map, sh_map = chat_selectors.get_unread_counts_for_rooms(
                user=self.approved_vol,
                event_ids=[self.event.id, self.other_event.id],
                shift_ids=[self.shift.id, self.other_shift.id],
            )
        self.assertEqual(ev_map, {self.event.id: 1})
        self.assertEqual(sh_map, {self.shift.id: 2})
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.approved_vol), 3)

        # Admin & Organizer see both Event Chat messages (2) and NEVER Shift Chat unread counts
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.admin), 2)
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.owner_org), 2)
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.other_org), 0)
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.pending_vol), 0)

        # Badges render on Volunteer Event list and Shift detail
        self.client.force_login(self.approved_vol)
        ev_list = self.client.get(reverse('events:volunteer_event_list'))
        self.assertContains(ev_list, f'data-testid="event-chat-unread-badge-{self.event.id}">1</span>')
        sh_detail = self.client.get(reverse('shifts:volunteer_shift_detail', args=[self.shift.id]))
        self.assertContains(sh_detail, 'data-testid="shift-chat-unread-badge">2</span>')
        self.assertContains(sh_detail, 'data-testid="event-chat-unread-badge">1</span>')

        # Reading shift chat advances cursor and clears shift unread badge while event badge stays 1
        self.assertEqual(self.client.get(reverse('chat:shift_chat', args=[self.shift.id])).status_code, 200)
        self.assertEqual(
            ChatReadCursor.objects.get(room=sh_room, user=self.approved_vol).last_read_message_id,
            sh_from_lead_2.id,
        )
        sh_detail_after = self.client.get(reverse('shifts:volunteer_shift_detail', args=[self.shift.id]))
        self.assertNotContains(sh_detail_after, 'data-testid="shift-chat-unread-badge"')
        self.assertContains(sh_detail_after, 'data-testid="event-chat-unread-badge">1</span>')

        # Reading event chat clears remaining unread count
        self.assertEqual(self.client.get(reverse('chat:event_chat', args=[self.event.id])).status_code, 200)
        self.assertEqual(
            ChatReadCursor.objects.get(room=ev_room, user=self.approved_vol).last_read_message_id,
            ev_from_lead.id,
        )
        self.assertEqual(chat_selectors.get_total_unread_chat_count(self.approved_vol), 0)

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
