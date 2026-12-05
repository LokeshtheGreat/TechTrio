"""Zone Lead ShiftTask form: eligible collaborator options and assignment flow.

Collaborator options come from CONFIRMED signups on the task's Shift, restricted to
active, non-deleted Volunteer accounts. Every eligible volunteer is rendered as an
individual checkbox, and existing collaborators stay selected while editing.
"""
from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from events.models import Event, Zone
from shifts import services as shift_services
from shifts.models import Shift, ShiftTask, Signup


class ShiftTaskCollaboratorFormTests(TestCase):
    password = 'Str0ngPass!2026'

    def setUp(self):
        self.organizer = User.objects.create_user(
            username='tcf_org',
            email='tcf_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead_a = User.objects.create_user(
            username='tcf_lead_a',
            email='tcf_lead_a@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead_b = User.objects.create_user(
            username='tcf_lead_b',
            email='tcf_lead_b@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.volunteers = [
            User.objects.create_user(
                username=f'tcf_vol_{index}',
                email=f'tcf_vol_{index}@example.com',
                password=self.password,
                role=User.Role.VOLUNTEER,
                is_email_verified=True,
            )
            for index in range(5)
        ]
        self.pending_vol = User.objects.create_user(
            username='tcf_vol_pending',
            email='tcf_vol_pending@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.rejected_vol = User.objects.create_user(
            username='tcf_vol_rejected',
            email='tcf_vol_rejected@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        self.event = Event.objects.create(
            title='Collaborator Form Expo',
            location='Harbor Grounds',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 12),
            status=Event.Status.PUBLISHED,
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
        now = timezone.now()
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Gate Check-In',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=4),
            capacity=10,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.other_shift = Shift.objects.create(
            event=self.event,
            zone=self.other_zone,
            title='Stage Support',
            start_time=now + timedelta(days=3),
            end_time=now + timedelta(days=3, hours=3),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

        for volunteer in self.volunteers:
            Signup.objects.create(
                volunteer=volunteer,
                shift=self.shift,
                status=Signup.Status.CONFIRMED,
            )
        Signup.objects.create(
            volunteer=self.pending_vol,
            shift=self.shift,
            status=Signup.Status.PENDING,
        )
        Signup.objects.create(
            volunteer=self.rejected_vol,
            shift=self.shift,
            status=Signup.Status.REJECTED,
            rejection_reason='No capacity',
        )

    # --- helpers ---------------------------------------------------------

    def _checkbox_pattern(self, volunteer, *, checked=False):
        pattern = r'name="collaborators"\s+value="%d"' % volunteer.id
        return pattern + r'\s+checked' if checked else pattern

    def _open_create_form(self):
        self.client.force_login(self.lead_a)
        return self.client.get(
            reverse('shifts:zone_lead_task_create', args=[self.shift.id])
        )

    # --- rendering -------------------------------------------------------

    def test_all_confirmed_volunteers_render_as_individual_checkboxes(self):
        response = self._open_create_form()

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertEqual(html.count('name="collaborators"'), len(self.volunteers))
        for volunteer in self.volunteers:
            self.assertRegex(html, self._checkbox_pattern(volunteer))

    def test_pending_and_rejected_signups_are_excluded(self):
        response = self._open_create_form()

        html = response.content.decode()
        self.assertNotRegex(html, self._checkbox_pattern(self.pending_vol))
        self.assertNotRegex(html, self._checkbox_pattern(self.rejected_vol))

    def test_inactive_deleted_and_non_volunteer_accounts_are_excluded(self):
        inactive_vol = User.objects.create_user(
            username='tcf_vol_inactive',
            email='tcf_vol_inactive@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_active=False,
        )
        deleted_vol = User.objects.create_user(
            username='tcf_vol_deleted',
            email='tcf_vol_deleted@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        promoted = User.objects.create_user(
            username='tcf_vol_promoted',
            email='tcf_vol_promoted@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        for user in (inactive_vol, deleted_vol, promoted):
            Signup.objects.create(
                volunteer=user,
                shift=self.shift,
                status=Signup.Status.CONFIRMED,
            )
        User.objects.filter(pk=deleted_vol.pk).update(is_deleted=True)
        User.objects.filter(pk=promoted.pk).update(role=User.Role.ZONE_LEAD)

        response = self._open_create_form()

        html = response.content.decode()
        for user in (inactive_vol, deleted_vol, promoted):
            self.assertNotRegex(html, self._checkbox_pattern(user))
        # Eligible volunteers are unaffected by the ineligible accounts.
        self.assertEqual(html.count('name="collaborators"'), len(self.volunteers))

    def test_primary_assignee_choices_use_the_same_eligibility_rule(self):
        inactive_vol = User.objects.create_user(
            username='tcf_primary_inactive',
            email='tcf_primary_inactive@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_active=False,
        )
        Signup.objects.create(
            volunteer=inactive_vol,
            shift=self.shift,
            status=Signup.Status.CONFIRMED,
        )

        self.client.force_login(self.lead_a)
        response = self.client.get(
            reverse('shifts:zone_lead_task_create', args=[self.shift.id])
        )

        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertIn(self.volunteers[0], form.fields['primary_assignee'].queryset)
        self.assertNotIn(inactive_vol, form.fields['primary_assignee'].queryset)
        self.assertNotIn(self.pending_vol, form.fields['primary_assignee'].queryset)
        self.assertNotIn(self.rejected_vol, form.fields['primary_assignee'].queryset)

    def test_collaborator_field_renders_every_eligible_volunteer_as_a_checkbox(self):
        self.client.force_login(self.lead_a)
        response = self.client.get(
            reverse('shifts:zone_lead_task_create', args=[self.shift.id])
        )

        self.assertEqual(response.status_code, 200)
        field_html = str(response.context['form']['collaborators'])
        # The field itself is a checkbox group: no size-limited select, no hidden options.
        self.assertNotIn('<select', field_html)
        self.assertEqual(field_html.count('type="checkbox"'), len(self.volunteers))
        for volunteer in self.volunteers:
            self.assertIn(f'value="{volunteer.id}"', field_html)

    # --- editing ---------------------------------------------------------

    def test_existing_collaborators_are_preselected_when_editing(self):
        task = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift,
            data={
                'title': 'Banner Setup',
                'is_required': True,
                'primary_assignee': self.volunteers[0],
                'collaborators': [self.volunteers[1], self.volunteers[2]],
            },
        )

        self.client.force_login(self.lead_a)
        response = self.client.get(
            reverse('shifts:zone_lead_task_edit', args=[task.id])
        )

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        for volunteer in (self.volunteers[1], self.volunteers[2]):
            self.assertRegex(html, self._checkbox_pattern(volunteer, checked=True))
        # The primary assignee is offered but never pre-checked as a collaborator.
        self.assertRegex(html, self._checkbox_pattern(self.volunteers[0]))
        self.assertNotRegex(
            html, self._checkbox_pattern(self.volunteers[0], checked=True)
        )

    # --- creation --------------------------------------------------------

    def test_task_can_be_created_with_multiple_eligible_collaborators(self):
        self.client.force_login(self.lead_a)
        response = self.client.post(
            reverse('shifts:zone_lead_task_create', args=[self.shift.id]),
            {
                'title': 'Distribute Vests',
                'description': 'Hand out safety vests at both gates.',
                'is_required': 'on',
                'primary_assignee': self.volunteers[0].id,
                'collaborators': [self.volunteers[1].id, self.volunteers[2].id],
            },
        )

        task = ShiftTask.objects.get(title='Distribute Vests')
        self.assertRedirects(
            response, reverse('shifts:zone_lead_task_detail', args=[task.id])
        )
        self.assertEqual(task.primary_assignee, self.volunteers[0])
        self.assertEqual(
            set(task.collaborators.values_list('id', flat=True)),
            {self.volunteers[1].id, self.volunteers[2].id},
        )

    def test_volunteers_confirmed_through_the_signup_workflow_appear(self):
        workflow_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Workflow Gate',
            start_time=timezone.now() + timedelta(days=5),
            end_time=timezone.now() + timedelta(days=5, hours=3),
            capacity=6,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        confirmed = []
        for volunteer in self.volunteers[:3]:
            signup = shift_services.create_signup(
                actor=volunteer, shift=workflow_shift
            )
            shift_services.approve_signup(actor=self.lead_a, signup=signup)
            confirmed.append(volunteer)

        # Same volunteers also sign up for a second shift in the zone.
        second_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Workflow Second Gate',
            start_time=timezone.now() + timedelta(days=6),
            end_time=timezone.now() + timedelta(days=6, hours=2),
            capacity=6,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        for volunteer in self.volunteers[:2]:
            other_signup = shift_services.create_signup(
                actor=volunteer, shift=second_shift
            )
            shift_services.approve_signup(actor=self.lead_a, signup=other_signup)

        self.client.force_login(self.lead_a)
        response = self.client.get(
            reverse('shifts:zone_lead_task_create', args=[workflow_shift.id])
        )

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertEqual(html.count('name="collaborators"'), len(confirmed))
        for volunteer in confirmed:
            self.assertRegex(html, self._checkbox_pattern(volunteer))

    # --- permissions -----------------------------------------------------

    def test_permissions_remain_enforced(self):
        task = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift,
            data={
                'title': 'Perm Check Task',
                'is_required': True,
                'primary_assignee': self.volunteers[0],
                'collaborators': [self.volunteers[1]],
            },
        )
        create_url = reverse('shifts:zone_lead_task_create', args=[self.shift.id])
        edit_url = reverse('shifts:zone_lead_task_edit', args=[task.id])

        for user in (self.lead_b, self.organizer, self.volunteers[0]):
            self.client.force_login(user)
            self.assertEqual(self.client.get(create_url).status_code, 403)
            self.assertEqual(self.client.get(edit_url).status_code, 403)

        # The owning Zone Lead keeps full access.
        self.client.force_login(self.lead_a)
        self.assertEqual(self.client.get(create_url).status_code, 200)
        self.assertEqual(self.client.get(edit_url).status_code, 200)
