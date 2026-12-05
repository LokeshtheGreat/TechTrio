"""Volunteer discovery -> signup -> Zone Lead approval -> task assignment workflow.

Covers the real application chain end to end through the HTTP views:

    published event + published future shift  ->  volunteer dashboard / Find Shifts
    -> volunteer signup request (PENDING)     ->  Zone Lead approval (CONFIRMED)
    -> Zone Lead task form offers that volunteer as primary assignee and collaborator

Unavailable shifts (started, draft, cancelled, unpublished event) stay hidden, and
signups for shifts that are no longer open are rejected.
"""
from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from events.models import Event, Zone
from shifts.models import Shift, ShiftTask, ShiftTaskCollaborator, Signup

__all__ = ['VolunteerDiscoveryAndApprovalWorkflowTests']


class VolunteerDiscoveryAndApprovalWorkflowTests(TestCase):
    password = 'Str0ngPass!2026'

    def setUp(self):
        self.organizer = User.objects.create_user(
            username='vdw_org',
            email='vdw_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead_a = User.objects.create_user(
            username='vdw_lead_a',
            email='vdw_lead_a@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead_b = User.objects.create_user(
            username='vdw_lead_b',
            email='vdw_lead_b@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer = User.objects.create_user(
            username='vdw_vol_apply',
            email='vdw_vol_apply@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.other_volunteer = User.objects.create_user(
            username='vdw_vol_pending',
            email='vdw_vol_pending@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        today = timezone.localdate()
        self.event = Event.objects.create(
            title='Discovery Expo',
            location='Harbor Grounds',
            start_date=today,
            end_date=today + timedelta(days=20),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.completed_event = Event.objects.create(
            title='Wrapped Logistics',
            location='Old Depot',
            start_date=today - timedelta(days=10),
            end_date=today - timedelta(days=5),
            status=Event.Status.COMPLETED,
            organizer=self.organizer,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='North Gate',
            zone_lead=self.lead_a,
            created_by=self.organizer,
        )
        self.other_zone = Zone.objects.create(
            event=self.event,
            name='South Gate',
            zone_lead=self.lead_b,
            created_by=self.organizer,
        )
        # A Zone Lead can only hold one zone, and this zone exists solely to prove
        # that a PUBLISHED shift on a COMPLETED event stays out of discovery.
        self.completed_zone = Zone.objects.create(
            event=self.completed_event,
            name='Old Gate',
            created_by=self.organizer,
        )

        now = timezone.now()
        self.future_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Future Gate Check-In',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=4),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.ongoing_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Already Running Water Station',
            start_time=now - timedelta(minutes=30),
            end_time=now + timedelta(minutes=30),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.draft_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Draft Staging Plan',
            start_time=now + timedelta(days=3),
            end_time=now + timedelta(days=3, hours=2),
            capacity=5,
            status=Shift.Status.DRAFT,
            created_by=self.organizer,
        )
        self.completed_event_shift = Shift.objects.create(
            event=self.completed_event,
            zone=self.completed_zone,
            title='Completed Event Gate',
            start_time=now + timedelta(days=4),
            end_time=now + timedelta(days=4, hours=2),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    # --- helpers ---------------------------------------------------------

    def _apply(self, shift=None):
        self.client.force_login(self.volunteer)
        return self.client.post(
            reverse('shifts:volunteer_signup_create', args=[(shift or self.future_shift).id])
        )

    def _collaborator_pattern(self, user):
        return r'name="collaborators"\s+value="%d"' % user.id

    # --- discovery -------------------------------------------------------

    def test_dashboard_lists_available_published_shift(self):
        self.client.force_login(self.volunteer)

        response = self.client.get(reverse('core:volunteer_dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Available Shifts')
        self.assertContains(response, self.future_shift.title)
        self.assertContains(response, self.event.title)
        self.assertContains(response, 'Apply')
        self.assertEqual(
            [shift.id for shift in response.context['available_shifts']],
            [self.future_shift.id],
        )

    def test_dashboard_hides_unavailable_and_ineligible_shifts(self):
        self.client.force_login(self.volunteer)

        response = self.client.get(reverse('core:volunteer_dashboard'))

        for hidden in (
            self.ongoing_shift,
            self.draft_shift,
            self.completed_event_shift,
        ):
            self.assertNotContains(response, hidden.title)

    def test_find_shifts_matches_the_dashboard_discovery_set(self):
        self.client.force_login(self.volunteer)

        response = self.client.get(reverse('shifts:volunteer_shift_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.future_shift.title)
        for hidden in (
            self.ongoing_shift,
            self.draft_shift,
            self.completed_event_shift,
        ):
            self.assertNotContains(response, hidden.title)

    # --- signup -> approval -> task assignment ---------------------------

    def test_signup_then_zone_lead_approval_offers_volunteer_in_task_assignment(self):
        response = self._apply()
        self.assertEqual(response.status_code, 302)
        signup = Signup.objects.get(volunteer=self.volunteer, shift=self.future_shift)
        self.assertEqual(signup.status, Signup.Status.PENDING)

        self.client.force_login(self.lead_a)
        queue_page = self.client.get(reverse('shifts:zone_lead_request_list'))
        self.assertEqual(queue_page.status_code, 200)
        self.assertContains(queue_page, self.volunteer.username)

        approve = self.client.post(
            reverse('shifts:zone_lead_signup_approve', args=[signup.id])
        )
        self.assertEqual(approve.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CONFIRMED)

        # A second confirmed volunteer exercises the collaborator list next to the
        # volunteer who came through the signup -> approval workflow.
        collaborator = User.objects.create_user(
            username='vdw_vol_collaborator',
            email='vdw_vol_collaborator@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        Signup.objects.create(
            volunteer=collaborator,
            shift=self.future_shift,
            status=Signup.Status.CONFIRMED,
        )

        task_form = self.client.get(
            reverse('shifts:zone_lead_task_create', args=[self.future_shift.id])
        )
        self.assertEqual(task_form.status_code, 200)
        html = task_form.content.decode()
        # Primary dropdown option and collaborator checkboxes include both volunteers.
        self.assertIn(f'<option value="{self.volunteer.id}"', html)
        self.assertRegex(html, self._collaborator_pattern(self.volunteer))
        self.assertRegex(html, self._collaborator_pattern(collaborator))

        created = self.client.post(
            reverse('shifts:zone_lead_task_create', args=[self.future_shift.id]),
            {
                'title': 'Set Up Registration Desk',
                'description': 'Banners and badges.',
                'is_required': 'on',
                'primary_assignee': str(self.volunteer.id),
                'collaborators': [str(collaborator.id)],
            },
        )
        self.assertEqual(created.status_code, 302)
        task = ShiftTask.objects.get(shift=self.future_shift)
        self.assertEqual(task.primary_assignee, self.volunteer)
        self.assertTrue(
            ShiftTaskCollaborator.objects.filter(
                task=task, volunteer=collaborator
            ).exists()
        )

    def test_pending_volunteer_is_not_offered_in_task_assignment(self):
        Signup.objects.create(
            volunteer=self.other_volunteer,
            shift=self.future_shift,
            status=Signup.Status.PENDING,
        )
        self.client.force_login(self.lead_a)

        response = self.client.get(
            reverse('shifts:zone_lead_task_create', args=[self.future_shift.id])
        )

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertNotIn(self.other_volunteer.username, html)
        self.assertNotRegex(html, self._collaborator_pattern(self.other_volunteer))

    def test_signup_is_rejected_once_the_shift_has_started(self):
        response = self._apply(shift=self.ongoing_shift)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            Signup.objects.filter(
                volunteer=self.volunteer, shift=self.ongoing_shift
            ).exists()
        )

    def test_other_zone_lead_cannot_approve_or_assign_for_this_shift(self):
        signup = Signup.objects.create(
            volunteer=self.volunteer,
            shift=self.future_shift,
            status=Signup.Status.PENDING,
        )
        self.client.force_login(self.lead_b)

        self.assertEqual(
            self.client.post(
                reverse('shifts:zone_lead_signup_approve', args=[signup.id])
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(
                reverse('shifts:zone_lead_task_create', args=[self.future_shift.id])
            ).status_code,
            403,
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.PENDING)
