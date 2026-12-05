"""Stage A7 redesign tests: Published Events discovery, removed registration URLs (404), and schedule Event Chat."""
from datetime import timedelta

from django.test import TestCase
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from accounts.models import User
from chat import services as chat_services
from events.models import Event, EventRegistration, Zone
from shifts import services as shift_services
from shifts.models import Shift, Signup


class EventDiscoveryAndRemovedRegistrationViewTests(TestCase):
    """Verify removed registration endpoints return 404 and Volunteer Events reflects confirmed shift participation."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()
        self.owner_org = User.objects.create_user(
            username='edv_owner_org',
            email='edv_owner_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='edv_lead',
            email='edv_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.vol1 = User.objects.create_user(
            username='edv_vol1',
            email='edv_vol1@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.unverified_vol = User.objects.create_user(
            username='edv_unver_vol',
            email='edv_unver_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )

        self.pub_event = Event.objects.create(
            title='Public River Drive',
            location='Waterfront',
            start_date=self.today,
            end_date=self.today + timedelta(days=3),
            status=Event.Status.PUBLISHED,
            organizer=self.owner_org,
        )
        self.draft_event = Event.objects.create(
            title='Secret Draft Drive',
            location='Warehouse',
            start_date=self.today + timedelta(days=2),
            end_date=self.today + timedelta(days=4),
            status=Event.Status.DRAFT,
            organizer=self.owner_org,
        )
        self.zone = Zone.objects.create(
            event=self.pub_event,
            name='Pier Zone',
            zone_lead=self.lead,
            created_by=self.owner_org,
        )
        self.shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.zone,
            title='River Morning Shift',
            start_time=self.now + timedelta(hours=2),
            end_time=self.now + timedelta(hours=5),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.owner_org,
        )

    def test_removed_registration_routes_return_404_and_organizer_detail_hides_card(self):
        legacy_reg = EventRegistration.objects.create(
            event=self.pub_event,
            volunteer=self.vol1,
            status=EventRegistration.Status.PENDING,
        )

        self.client.force_login(self.vol1)
        for path in (
            f'/volunteer/events/{self.pub_event.id}/register/',
            f'/volunteer/event-registrations/{legacy_reg.id}/cancel/',
        ):
            self.assertEqual(self.client.post(path).status_code, 404, path)

        self.client.force_login(self.owner_org)
        for path in (
            f'/organizer/event-registrations/{legacy_reg.id}/approve/',
            f'/organizer/event-registrations/{legacy_reg.id}/reject/',
        ):
            self.assertEqual(self.client.post(path).status_code, 404, path)

        detail_resp = self.client.get(reverse('events:event_detail', args=[self.pub_event.id]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertNotContains(detail_resp, 'data-testid="event-registrations-card"')
        self.assertNotContains(detail_resp, 'Approve event registration')

    def test_volunteer_published_events_reflects_shift_signups_and_schedule_exposes_closed_event_chat(self):
        # Unverified volunteer denied
        self.client.force_login(self.unverified_vol)
        self.assertEqual(self.client.get(reverse('events:volunteer_event_list')).status_code, 403)

        # Legacy APPROVED EventRegistration does not unlock Event Chat on /volunteer/events/
        EventRegistration.objects.create(
            event=self.pub_event,
            volunteer=self.vol1,
            status=EventRegistration.Status.APPROVED,
            reviewed_by=self.owner_org,
            reviewed_at=self.now,
        )

        self.client.force_login(self.vol1)
        resp_initial = self.client.get(reverse('events:volunteer_event_list'))
        self.assertEqual(resp_initial.status_code, 200)
        self.assertContains(resp_initial, 'Public River Drive')
        self.assertNotContains(resp_initial, 'Secret Draft Drive')
        self.assertContains(resp_initial, f'data-testid="browse-event-shifts-link-{self.pub_event.id}"')
        self.assertNotContains(resp_initial, f'data-testid="volunteer-event-chat-link-{self.pub_event.id}"')
        self.assertNotContains(resp_initial, 'Register for Event')

        # Pending shift signup shows 1 Pending and still hides Event Chat
        signup = shift_services.create_signup(actor=self.vol1, shift=self.shift)
        resp_pending = self.client.get(reverse('events:volunteer_event_list'))
        self.assertContains(resp_pending, f'data-testid="event-pending-count-{self.pub_event.id}"')
        self.assertNotContains(resp_pending, f'data-testid="volunteer-event-chat-link-{self.pub_event.id}"')

        # Once Zone Lead approves signup -> CONFIRMED count appears & Event Chat unlocks
        shift_services.approve_signup(actor=self.lead, signup=signup)
        resp_confirmed = self.client.get(reverse('events:volunteer_event_list'))
        self.assertContains(resp_confirmed, f'data-testid="event-confirmed-count-{self.pub_event.id}"')
        self.assertContains(resp_confirmed, f'data-testid="volunteer-event-chat-link-{self.pub_event.id}"')

        # After event is COMPLETED -> Volunteer reaches read-only Event Chat from My Schedule
        room = chat_services.get_or_create_event_chat_room(event=self.pub_event)
        chat_services.send_chat_message(actor=self.owner_org, room=room, body='Thanks everyone!')
        self.pub_event.status = Event.Status.COMPLETED
        self.pub_event.save()

        schedule_resp = self.client.get(reverse('shifts:volunteer_schedule'))
        self.assertEqual(schedule_resp.status_code, 200)
        self.assertContains(schedule_resp, f'data-testid="schedule-event-chat-link-{self.pub_event.id}"')
        closed_chat = self.client.get(reverse('chat:event_chat', args=[self.pub_event.id]))
        self.assertEqual(closed_chat.status_code, 200)
        self.assertContains(closed_chat, 'data-testid="chat-closed-banner"')
        self.assertContains(closed_chat, 'Thanks everyone!')

    def test_legacy_registration_route_names_and_views_are_removed(self):
        from events import views as event_views

        for route_name, view_name in (
            ('volunteer_event_register', 'volunteer_event_register_view'),
            ('volunteer_event_registration_cancel', 'volunteer_event_registration_cancel_view'),
            ('event_registration_approve', 'event_registration_approve_view'),
            ('event_registration_reject', 'event_registration_reject_view'),
        ):
            with self.assertRaises(NoReverseMatch):
                reverse(f'events:{route_name}')
            self.assertFalse(hasattr(event_views, view_name), view_name)

        # The retained Published Events discovery page still resolves and renders.
        self.client.force_login(self.vol1)
        self.assertEqual(self.client.get(reverse('events:volunteer_event_list')).status_code, 200)

    def test_shift_signup_remains_the_sole_participation_path(self):
        self.client.force_login(self.vol1)
        signup_resp = self.client.post(
            reverse('shifts:volunteer_signup_create', args=[self.shift.id])
        )
        self.assertRedirects(signup_resp, reverse('shifts:volunteer_schedule'))
        signup = Signup.objects.get(volunteer=self.vol1, shift=self.shift)
        self.assertEqual(signup.status, Signup.Status.PENDING)

        second_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.zone,
            title='River Afternoon Shift',
            start_time=self.now + timedelta(hours=6),
            end_time=self.now + timedelta(hours=8),
            capacity=2,
            status=Shift.Status.PUBLISHED,
            created_by=self.owner_org,
        )
        self.client.post(reverse('shifts:volunteer_signup_create', args=[second_shift.id]))
        withdrawable = Signup.objects.get(volunteer=self.vol1, shift=second_shift)
        withdraw_resp = self.client.post(
            reverse('shifts:volunteer_signup_withdraw', args=[withdrawable.id])
        )
        self.assertRedirects(withdraw_resp, reverse('shifts:volunteer_schedule'))
        withdrawable.refresh_from_db()
        self.assertNotEqual(withdrawable.status, Signup.Status.PENDING)

        # Zone Lead approval of the remaining pending request still confirms participation.
        self.client.force_login(self.lead)
        approve_resp = self.client.post(
            reverse('shifts:zone_lead_signup_approve', args=[signup.id])
        )
        self.assertRedirects(
            approve_resp,
            reverse('shifts:zone_lead_signup_detail', args=[signup.id]),
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CONFIRMED)


class OrganizerEventDetailRenderingTests(TestCase):
    """Regression: Organizer Event detail renders for authorized users and stays restricted for others.

    The EventRegistration management card no longer exists on the Event detail page, so the
    view must not query the deleted registration-management selector.
    """

    def setUp(self):
        self.today = timezone.localdate()
        self.owner = User.objects.create_user(
            username='oed_owner_org',
            email='oed_owner_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.other_organizer = User.objects.create_user(
            username='oed_other_org',
            email='oed_other_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.admin = User.objects.create_user(
            username='oed_admin',
            email='oed_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_staff=True,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='oed_vol',
            email='oed_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='oed_lead',
            email='oed_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.published_event = Event.objects.create(
            title='Coastal Cleanup Detail',
            location='Beachfront',
            start_date=self.today,
            end_date=self.today + timedelta(days=2),
            status=Event.Status.PUBLISHED,
            organizer=self.owner,
        )
        self.draft_event = Event.objects.create(
            title='Draft Detail Event',
            location='Warehouse',
            start_date=self.today,
            end_date=self.today + timedelta(days=1),
            status=Event.Status.DRAFT,
            organizer=self.owner,
        )
        EventRegistration.objects.create(
            event=self.published_event,
            volunteer=self.volunteer,
            status=EventRegistration.Status.PENDING,
        )

    def test_event_detail_renders_for_owning_organizer_and_admin(self):
        self.client.force_login(self.owner)
        owner_resp = self.client.get(reverse('events:event_detail', args=[self.published_event.id]))
        self.assertEqual(owner_resp.status_code, 200)
        self.assertContains(owner_resp, 'Coastal Cleanup Detail')
        self.assertNotContains(owner_resp, 'data-testid="event-registrations-card"')
        self.assertNotContains(owner_resp, 'Approve event registration')

        self.client.force_login(self.admin)
        admin_resp = self.client.get(reverse('events:event_detail', args=[self.draft_event.id]))
        self.assertEqual(admin_resp.status_code, 200)
        self.assertContains(admin_resp, 'Draft Detail Event')

    def test_event_detail_restricted_for_unauthorized_users(self):
        detail_url = reverse('events:event_detail', args=[self.published_event.id])
        draft_url = reverse('events:event_detail', args=[self.draft_event.id])

        self.client.force_login(self.other_organizer)
        self.assertEqual(self.client.get(draft_url).status_code, 403)
        # Published events stay readable for other Organizers, without management controls.
        read_only_resp = self.client.get(detail_url)
        self.assertEqual(read_only_resp.status_code, 200)
        self.assertContains(read_only_resp, 'Read-Only View')
        self.assertNotContains(read_only_resp, 'data-testid="event-registrations-card"')

        self.client.force_login(self.volunteer)
        self.assertEqual(self.client.get(detail_url).status_code, 403)

        self.client.force_login(self.lead)
        self.assertEqual(self.client.get(detail_url).status_code, 403)

        self.client.logout()
        self.assertEqual(self.client.get(detail_url).status_code, 302)
