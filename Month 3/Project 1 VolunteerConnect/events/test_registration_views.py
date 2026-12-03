"""Stage A7.4 tests: Event Registration UI views, ownership boundaries, CSRF, and chat unlock."""
from datetime import timedelta

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from events.models import Event, EventRegistration


class EventRegistrationViewsTests(TestCase):
    """Verify Volunteer discovery/register/cancel and Admin/owning-Organizer approve/reject workflows."""

    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_user(
            username='erv_admin',
            email='erv_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.owner_org = User.objects.create_user(
            username='erv_owner_org',
            email='erv_owner_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.other_org = User.objects.create_user(
            username='erv_other_org',
            email='erv_other_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='erv_lead',
            email='erv_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.vol1 = User.objects.create_user(
            username='erv_vol1',
            email='erv_vol1@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol2 = User.objects.create_user(
            username='erv_vol2',
            email='erv_vol2@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.unverified_vol = User.objects.create_user(
            username='erv_unver_vol',
            email='erv_unver_vol@example.com',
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
        self.other_event = Event.objects.create(
            title='Other Org Drive',
            location='Uptown',
            start_date=self.today,
            end_date=self.today + timedelta(days=2),
            status=Event.Status.PUBLISHED,
            organizer=self.other_org,
        )

    def test_volunteer_register_cancel_and_csrf_enforced(self):
        # Unverified volunteer denied
        self.client.force_login(self.unverified_vol)
        self.assertEqual(self.client.get(reverse('events:volunteer_event_list')).status_code, 403)

        # Volunteer sees published events only (never DRAFT)
        self.client.force_login(self.vol1)
        list_resp = self.client.get(reverse('events:volunteer_event_list'))
        self.assertEqual(list_resp.status_code, 200)
        self.assertContains(list_resp, 'Public River Drive')
        self.assertNotContains(list_resp, 'Secret Draft Drive')

        # CSRF enforced on volunteer registration POST
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.vol1)
        self.assertEqual(
            csrf_client.post(reverse('events:volunteer_event_register', args=[self.pub_event.id])).status_code,
            403,
        )

        # Volunteer submits registration
        reg_resp = self.client.post(
            reverse('events:volunteer_event_register', args=[self.pub_event.id]),
            follow=True,
        )
        self.assertEqual(reg_resp.status_code, 200)
        reg = EventRegistration.objects.get(event=self.pub_event, volunteer=self.vol1)
        self.assertEqual(reg.status, EventRegistration.Status.PENDING)
        self.assertContains(reg_resp, f'data-testid="event-reg-status-{self.pub_event.id}"')

        # Another volunteer cannot cancel vol1's registration
        self.client.force_login(self.vol2)
        self.assertEqual(
            self.client.post(reverse('events:volunteer_event_registration_cancel', args=[reg.id])).status_code,
            403,
        )

        # vol1 cancels own registration cleanly
        self.client.force_login(self.vol1)
        cancel_resp = self.client.post(
            reverse('events:volunteer_event_registration_cancel', args=[reg.id]),
            follow=True,
        )
        self.assertEqual(cancel_resp.status_code, 200)
        reg.refresh_from_db()
        self.assertEqual(reg.status, EventRegistration.Status.CANCELLED)

    def test_organizer_approval_rejection_ownership_isolation_and_event_chat_unlock(self):
        # vol1 registers for pub_event; vol2 registers for pub_event and other_event
        self.client.force_login(self.vol1)
        self.client.post(reverse('events:volunteer_event_register', args=[self.pub_event.id]))
        self.client.force_login(self.vol2)
        self.client.post(reverse('events:volunteer_event_register', args=[self.pub_event.id]))
        self.client.post(reverse('events:volunteer_event_register', args=[self.other_event.id]))

        reg_v1 = EventRegistration.objects.get(event=self.pub_event, volunteer=self.vol1)
        reg_v2 = EventRegistration.objects.get(event=self.pub_event, volunteer=self.vol2)
        other_reg = EventRegistration.objects.get(event=self.other_event, volunteer=self.vol2)

        # Non-owning Organizer viewing pub_event sees read-only details, NOT registrations or approve/reject controls
        self.client.force_login(self.other_org)
        ro_detail = self.client.get(reverse('events:event_detail', args=[self.pub_event.id]))
        self.assertEqual(ro_detail.status_code, 200)
        self.assertNotContains(ro_detail, 'data-testid="event-registrations-card"')
        self.assertEqual(
            self.client.post(reverse('events:event_registration_approve', args=[reg_v1.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse('events:event_registration_reject', args=[reg_v1.id]),
                {'rejection_reason': 'Unauthorized'},
            ).status_code,
            403,
        )

        # Owning Organizer sees only pub_event's registrations (never other_event's)
        self.client.force_login(self.owner_org)
        owner_detail = self.client.get(reverse('events:event_detail', args=[self.pub_event.id]))
        self.assertContains(owner_detail, 'data-testid="event-registrations-card"')
        self.assertContains(owner_detail, f'data-testid="event-registration-row-{reg_v1.id}"')
        self.assertNotContains(owner_detail, f'data-testid="event-registration-row-{other_reg.id}"')

        # Approve vol1 and reject vol2 with reason
        self.client.post(reverse('events:event_registration_approve', args=[reg_v1.id]))
        self.client.post(
            reverse('events:event_registration_reject', args=[reg_v2.id]),
            {'rejection_reason': 'Shift team full'},
        )
        reg_v1.refresh_from_db()
        reg_v2.refresh_from_db()
        self.assertEqual(reg_v1.status, EventRegistration.Status.APPROVED)
        self.assertEqual(reg_v2.status, EventRegistration.Status.REJECTED)
        self.assertEqual(reg_v2.rejection_reason, 'Shift team full')

        # Approved vol1 now sees Event Chat link even with zero Shift Signups and can enter Event Chat
        self.client.force_login(self.vol1)
        v1_events = self.client.get(reverse('events:volunteer_event_list'))
        self.assertContains(v1_events, f'data-testid="volunteer-event-chat-link-{self.pub_event.id}"')
        self.assertEqual(
            self.client.get(reverse('chat:event_chat', args=[self.pub_event.id])).status_code,
            200,
        )

        # Rejected vol2 sees rejection reason and cannot access Event Chat
        self.client.force_login(self.vol2)
        v2_events = self.client.get(reverse('events:volunteer_event_list'))
        self.assertContains(v2_events, 'Shift team full')
        self.assertNotContains(v2_events, f'data-testid="volunteer-event-chat-link-{self.pub_event.id}"')
        self.assertEqual(
            self.client.get(reverse('chat:event_chat', args=[self.pub_event.id])).status_code,
            403,
        )

        # Admin can also approve other_event registration
        self.client.force_login(self.admin)
        self.client.post(reverse('events:event_registration_approve', args=[other_reg.id]))
        other_reg.refresh_from_db()
        self.assertEqual(other_reg.status, EventRegistration.Status.APPROVED)
