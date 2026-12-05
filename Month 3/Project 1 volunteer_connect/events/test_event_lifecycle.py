"""Event lifecycle restrictions: ordinary creation/editing vs explicit lifecycle actions.

Ordinary event creation and editing may only use DRAFT and PUBLISHED. COMPLETED and
CANCELLED are terminal stages reached exclusively through the authorized Publish,
Complete, and Cancel lifecycle actions, which route through
``events.services.update_event_status``.
"""
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from events import services as event_services
from events.models import Event, Zone
from shifts.models import Attendance, Shift, Signup


class EventLifecycleRestrictionTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='lc_admin',
            email='lc_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.django_admin = User.objects.create_superuser(
            username='lc_dj_admin',
            email='lc_dj_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.org1 = User.objects.create_user(
            username='lc_org1',
            email='lc_org1@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='lc_org2',
            email='lc_org2@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.volunteer = User.objects.create_user(
            username='lc_vol',
            email='lc_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        self.zone_lead = User.objects.create_user(
            username='lc_lead',
            email='lc_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )

    # --- helpers -------------------------------------------------------

    def _make_event(self, *, status=Event.Status.DRAFT, title='Lifecycle Event', organizer=None):
        return Event.objects.create(
            title=title,
            description='Lifecycle test event',
            location='Main Hall',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 12),
            status=status,
            organizer=organizer or self.org1,
        )

    def _create_payload(self, status_value):
        return {
            'title': f'Lifecycle {status_value} Event',
            'description': 'Created through the ordinary event form',
            'location': 'Hall A',
            'start_date': '2026-12-10',
            'end_date': '2026-12-11',
            'status': status_value,
        }

    def _event_payload(self, event, status_value, description='Lifecycle test event'):
        return {
            'title': event.title,
            'description': description,
            'location': event.location,
            'start_date': event.start_date.isoformat(),
            'end_date': event.end_date.isoformat(),
            'status': status_value,
        }

    def _add_recorded_attendance(self, event):
        zone = Zone.objects.create(event=event, name='Zone A', created_by=self.org1)
        start = timezone.now() + timedelta(days=3)
        shift = Shift.objects.create(
            event=event,
            zone=zone,
            title='Morning Shift',
            description='',
            start_time=start,
            end_time=start + timedelta(hours=2),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.org1,
        )
        signup = Signup.objects.create(
            volunteer=self.volunteer,
            shift=shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.org1,
        )
        Attendance.objects.create(
            signup=signup,
            status=Attendance.Status.PRESENT,
            recorded_by=self.org1,
        )
        return shift, signup

    # --- creation ------------------------------------------------------

    def test_create_event_as_draft_succeeds(self):
        self.client.force_login(self.org1)
        resp = self.client.post(reverse('events:event_create'), self._create_payload(Event.Status.DRAFT))

        event = Event.objects.get(title=f'Lifecycle {Event.Status.DRAFT} Event')
        self.assertRedirects(resp, reverse('events:event_detail', args=[event.id]))
        self.assertEqual(event.status, Event.Status.DRAFT)
        self.assertEqual(event.organizer, self.org1)
        self.assertTrue(
            AuditLog.objects.filter(
                action='EVENT_CREATED',
                entity_type='Event',
                entity_id=str(event.id),
            ).exists()
        )

    def test_create_event_as_published_succeeds(self):
        self.client.force_login(self.org1)
        resp = self.client.post(
            reverse('events:event_create'),
            self._create_payload(Event.Status.PUBLISHED),
        )

        event = Event.objects.get(title=f'Lifecycle {Event.Status.PUBLISHED} Event')
        self.assertRedirects(resp, reverse('events:event_detail', args=[event.id]))
        self.assertEqual(event.status, Event.Status.PUBLISHED)

    def test_creation_rejects_completed_status(self):
        self.client.force_login(self.org1)
        resp = self.client.post(
            reverse('events:event_create'),
            self._create_payload(Event.Status.COMPLETED),
        )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Choose Draft or Published')
        self.assertFalse(Event.objects.filter(title=f'Lifecycle {Event.Status.COMPLETED} Event').exists())
        self.assertFalse(AuditLog.objects.filter(action='EVENT_CREATED').exists())

    def test_creation_rejects_cancelled_status(self):
        self.client.force_login(self.org1)
        resp = self.client.post(
            reverse('events:event_create'),
            self._create_payload(Event.Status.CANCELLED),
        )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Choose Draft or Published')
        self.assertFalse(Event.objects.filter(title=f'Lifecycle {Event.Status.CANCELLED} Event').exists())

    def test_service_rejects_terminal_creation_status(self):
        for terminal in Event.TERMINAL_STATUSES:
            with self.assertRaises(ValidationError) as ctx:
                event_services.create_event(
                    actor=self.org1,
                    data={
                        'title': f'Service {terminal}',
                        'description': '',
                        'location': 'Hall B',
                        'start_date': date(2026, 12, 10),
                        'end_date': date(2026, 12, 11),
                        'status': terminal,
                    },
                )
            self.assertIn('status', ctx.exception.message_dict)

        self.assertEqual(Event.objects.count(), 0)

    # --- ordinary editing ---------------------------------------------

    def test_ordinary_edit_cannot_set_completed_status(self):
        event = self._make_event(status=Event.Status.PUBLISHED, title='Edit Guard Published')
        self.client.force_login(self.org1)

        resp = self.client.post(
            reverse('events:event_edit', args=[event.id]),
            self._event_payload(event, Event.Status.COMPLETED),
        )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Choose Draft or Published')
        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.PUBLISHED)

    def test_ordinary_edit_cannot_set_cancelled_status(self):
        event = self._make_event(status=Event.Status.DRAFT, title='Edit Guard Draft')
        self.client.force_login(self.org1)

        resp = self.client.post(
            reverse('events:event_edit', args=[event.id]),
            self._event_payload(event, Event.Status.CANCELLED),
        )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Choose Draft or Published')
        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.DRAFT)

    def test_service_update_event_rejects_terminal_status(self):
        event = self._make_event(status=Event.Status.PUBLISHED, title='Service Edit Guard')

        for terminal in Event.TERMINAL_STATUSES:
            with self.assertRaises(ValidationError) as ctx:
                event_services.update_event(
                    actor=self.org1,
                    event=event,
                    data=self._event_payload(event, terminal),
                )
            self.assertIn('status', ctx.exception.message_dict)

        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.PUBLISHED)

    def test_edit_page_of_terminal_event_hides_status_field(self):
        event = self._make_event(status=Event.Status.COMPLETED, title='Completed Archive Edit')
        self.client.force_login(self.org1)

        resp = self.client.get(reverse('events:event_edit', args=[event.id]))

        self.assertEqual(resp.status_code, 200)
        form = resp.context['form']
        self.assertNotIn('status', form.fields)
        self.assertTrue(form.status_locked)
        self.assertContains(resp, 'cannot be changed through')
        self.assertNotContains(resp, 'Completed</option>')

    def test_editing_terminal_event_preserves_status(self):
        event = self._make_event(status=Event.Status.COMPLETED, title='Completed Preserved Edit')
        self.client.force_login(self.org1)

        resp = self.client.post(
            reverse('events:event_edit', args=[event.id]),
            self._event_payload(
                event,
                Event.Status.CANCELLED,
                description='Post-event archive summary',
            ),
        )

        self.assertRedirects(resp, reverse('events:event_detail', args=[event.id]))
        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.COMPLETED)
        self.assertEqual(event.description, 'Post-event archive summary')

    # --- explicit lifecycle actions -----------------------------------

    def test_organizer_lifecycle_publish_complete_cancel(self):
        self.client.force_login(self.org1)
        draft = self._make_event(status=Event.Status.DRAFT, title='Lifecycle Publish Me')
        published = self._make_event(status=Event.Status.PUBLISHED, title='Lifecycle Cancel Me')

        publish_resp = self.client.post(reverse('events:event_publish', args=[draft.id]))
        self.assertRedirects(publish_resp, reverse('events:event_detail', args=[draft.id]))
        draft.refresh_from_db()
        self.assertEqual(draft.status, Event.Status.PUBLISHED)
        self.assertTrue(
            AuditLog.objects.filter(
                action='EVENT_STATUS_CHANGED',
                entity_type='Event',
                entity_id=str(draft.id),
            ).exists()
        )

        complete_resp = self.client.post(reverse('events:event_complete', args=[draft.id]))
        self.assertRedirects(complete_resp, reverse('events:event_detail', args=[draft.id]))
        draft.refresh_from_db()
        self.assertEqual(draft.status, Event.Status.COMPLETED)

        cancel_resp = self.client.post(reverse('events:event_cancel', args=[published.id]))
        self.assertRedirects(cancel_resp, reverse('events:event_detail', args=[published.id]))
        published.refresh_from_db()
        self.assertEqual(published.status, Event.Status.CANCELLED)

    def test_lifecycle_actions_reject_get_requests(self):
        event = self._make_event(status=Event.Status.DRAFT, title='Lifecycle GET Guard')
        self.client.force_login(self.org1)

        self.assertEqual(
            self.client.get(reverse('events:event_publish', args=[event.id])).status_code,
            405,
        )
        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.DRAFT)

    def test_admin_can_complete_and_cancel_any_event(self):
        self.client.force_login(self.admin)
        complete_target = self._make_event(
            status=Event.Status.PUBLISHED,
            title='Admin Completes',
            organizer=self.org1,
        )
        cancel_target = self._make_event(
            status=Event.Status.PUBLISHED,
            title='Admin Cancels',
            organizer=self.org1,
        )

        self.client.post(reverse('events:event_complete', args=[complete_target.id]))
        self.client.post(reverse('events:event_cancel', args=[cancel_target.id]))

        complete_target.refresh_from_db()
        cancel_target.refresh_from_db()
        self.assertEqual(complete_target.status, Event.Status.COMPLETED)
        self.assertEqual(cancel_target.status, Event.Status.CANCELLED)

    def test_cross_organizer_lifecycle_actions_denied(self):
        event = self._make_event(status=Event.Status.PUBLISHED, title='Org1 Lifecycle Private')
        self.client.force_login(self.org2)

        self.assertEqual(
            self.client.post(reverse('events:event_complete', args=[event.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('events:event_cancel', args=[event.id])).status_code,
            403,
        )

        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.PUBLISHED)

    def test_volunteer_and_zone_lead_lifecycle_actions_denied(self):
        event = self._make_event(status=Event.Status.PUBLISHED, title='Lifecycle Role Denied')

        for user in (self.volunteer, self.zone_lead):
            self.client.force_login(user)
            self.assertEqual(
                self.client.post(reverse('events:event_publish', args=[event.id])).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(reverse('events:event_complete', args=[event.id])).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(reverse('events:event_cancel', args=[event.id])).status_code,
                403,
            )

        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.PUBLISHED)

    # --- historical integrity -----------------------------------------

    def test_completed_event_with_attendance_cannot_be_cancelled_via_lifecycle(self):
        event = self._make_event(status=Event.Status.COMPLETED, title='Historical Attendance Event')
        shift, signup = self._add_recorded_attendance(event)
        self.client.force_login(self.org1)

        resp = self.client.post(
            reverse('events:event_cancel', args=[event.id]),
            follow=True,
        )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            'Completed events with recorded volunteer attendance cannot be cancelled.',
        )
        event.refresh_from_db()
        shift.refresh_from_db()
        signup.refresh_from_db()
        self.assertEqual(event.status, Event.Status.COMPLETED)
        self.assertEqual(shift.status, Shift.Status.PUBLISHED)
        self.assertEqual(signup.status, Signup.Status.CONFIRMED)

    def test_completed_event_without_attendance_cannot_be_cancelled(self):
        event = self._make_event(status=Event.Status.COMPLETED, title='Historical Empty Event')
        self.client.force_login(self.org1)

        resp = self.client.post(
            reverse('events:event_cancel', args=[event.id]),
            follow=True,
        )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            'Invalid event status transition from Completed to Cancelled.',
        )
        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.COMPLETED)

    # --- status definitions preserved ---------------------------------

    def test_status_values_and_selectable_choices_unchanged(self):
        self.assertEqual(
            set(Event.Status.values),
            {'DRAFT', 'PUBLISHED', 'COMPLETED', 'CANCELLED'},
        )
        self.assertEqual(
            tuple(value for value, _label in Event.LIFECYCLE_SELECTABLE_STATUS_CHOICES),
            (Event.Status.DRAFT, Event.Status.PUBLISHED),
        )
        self.assertEqual(
            set(Event.TERMINAL_STATUSES),
            {Event.Status.COMPLETED, Event.Status.CANCELLED},
        )

    # --- strict transition map (services) -----------------------------

    PERMITTED_TRANSITIONS = (
        (Event.Status.DRAFT, Event.Status.PUBLISHED),
        (Event.Status.DRAFT, Event.Status.CANCELLED),
        (Event.Status.PUBLISHED, Event.Status.COMPLETED),
        (Event.Status.PUBLISHED, Event.Status.CANCELLED),
    )

    PROHIBITED_TRANSITIONS = (
        (Event.Status.COMPLETED, Event.Status.PUBLISHED),
        (Event.Status.COMPLETED, Event.Status.CANCELLED),
        (Event.Status.CANCELLED, Event.Status.PUBLISHED),
        (Event.Status.CANCELLED, Event.Status.COMPLETED),
        (Event.Status.COMPLETED, Event.Status.DRAFT),
        (Event.Status.CANCELLED, Event.Status.DRAFT),
        (Event.Status.PUBLISHED, Event.Status.DRAFT),
        (Event.Status.DRAFT, Event.Status.COMPLETED),
    )

    def test_transition_map_matches_documented_rules(self):
        self.assertEqual(
            {
                status: set(targets)
                for status, targets in Event.ALLOWED_STATUS_TRANSITIONS.items()
            },
            {
                Event.Status.DRAFT: {
                    Event.Status.PUBLISHED,
                    Event.Status.CANCELLED,
                },
                Event.Status.PUBLISHED: {
                    Event.Status.COMPLETED,
                    Event.Status.CANCELLED,
                },
                Event.Status.COMPLETED: set(),
                Event.Status.CANCELLED: set(),
            },
        )

    def test_all_permitted_lifecycle_transitions_succeed(self):
        for index, (source, target) in enumerate(self.PERMITTED_TRANSITIONS):
            event = self._make_event(
                status=source,
                title=f'Permitted {index} {source} to {target}',
            )

            updated = event_services.update_event_status(
                actor=self.org1,
                event=event,
                new_status=target,
            )

            self.assertEqual(updated.status, target)
            self.assertTrue(
                AuditLog.objects.filter(
                    action='EVENT_STATUS_CHANGED',
                    entity_type='Event',
                    entity_id=str(event.id),
                ).exists()
            )

    def test_all_prohibited_lifecycle_transitions_are_rejected(self):
        for index, (source, target) in enumerate(self.PROHIBITED_TRANSITIONS):
            event = self._make_event(
                status=source,
                title=f'Prohibited {index} {source} to {target}',
            )

            with self.assertRaises(ValidationError) as ctx:
                event_services.update_event_status(
                    actor=self.org1,
                    event=event,
                    new_status=target,
                )

            self.assertIn('status', ctx.exception.message_dict)
            event.refresh_from_db()
            self.assertEqual(event.status, source)

    def test_lifecycle_endpoint_rejects_invalid_transition(self):
        event = self._make_event(status=Event.Status.DRAFT, title='Endpoint Invalid')
        self.client.force_login(self.org1)

        resp = self.client.post(
            reverse('events:event_complete', args=[event.id]),
            follow=True,
        )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            'Invalid event status transition from Draft to Completed.',
        )
        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.DRAFT)

    # --- rendered pages ----------------------------------------------

    def test_organizer_events_page_renders_with_resolved_lifecycle_urls(self):
        draft = self._make_event(status=Event.Status.DRAFT, title='List Page Draft')
        published = self._make_event(status=Event.Status.PUBLISHED, title='List Page Published')
        completed = self._make_event(status=Event.Status.COMPLETED, title='List Page Completed')

        self.client.force_login(self.org1)
        resp = self.client.get(reverse('events:event_list'))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'List Page Draft')
        self.assertContains(resp, reverse('events:event_publish', args=[draft.id]))
        self.assertContains(resp, reverse('events:event_cancel', args=[published.id]))
        self.assertNotContains(resp, reverse('events:event_publish', args=[published.id]))
        self.assertNotContains(resp, reverse('events:event_cancel', args=[completed.id]))

        detail_resp = self.client.get(reverse('events:event_detail', args=[draft.id]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, reverse('events:event_publish', args=[draft.id]))

    def test_detail_lifecycle_flags_follow_the_transition_map(self):
        published = self._make_event(status=Event.Status.PUBLISHED, title='Flags Published')
        completed = self._make_event(status=Event.Status.COMPLETED, title='Flags Completed')
        self.client.force_login(self.org1)

        pub_context = self.client.get(
            reverse('events:event_detail', args=[published.id])
        ).context
        self.assertFalse(pub_context['can_publish'])
        self.assertTrue(pub_context['can_complete'])
        self.assertTrue(pub_context['can_cancel'])

        terminal_context = self.client.get(
            reverse('events:event_detail', args=[completed.id])
        ).context
        self.assertFalse(terminal_context['can_publish'])
        self.assertFalse(terminal_context['can_complete'])
        self.assertFalse(terminal_context['can_cancel'])

    def test_ordinary_event_form_exposes_only_draft_and_published(self):
        from events.forms import EventForm

        form = EventForm()
        self.assertEqual(
            tuple(value for value, _label in form.fields['status'].choices),
            tuple(value for value, _label in Event.LIFECYCLE_SELECTABLE_STATUS_CHOICES),
        )
        self.assertFalse(form.status_locked)

        terminal_form = EventForm(instance=self._make_event(status=Event.Status.CANCELLED))
        self.assertNotIn('status', terminal_form.fields)
        self.assertTrue(terminal_form.status_locked)

    # --- Django Admin restrictions ------------------------------------

    def _admin_event_payload(self, event, *, status_value):
        return {
            'title': event.title,
            'description': event.description,
            'location': event.location,
            'start_date': event.start_date.isoformat(),
            'end_date': event.end_date.isoformat(),
            'status': status_value,
            'organizer': str(event.organizer_id),
        }

    def test_admin_creation_rejects_terminal_status(self):
        self.client.force_login(self.django_admin)

        for terminal in Event.TERMINAL_STATUSES:
            resp = self.client.post(
                reverse('admin:events_event_add'),
                {
                    'title': f'Admin {terminal} Event',
                    'description': '',
                    'location': 'Hall A',
                    'start_date': '2026-12-10',
                    'end_date': '2026-12-11',
                    'status': terminal,
                    'organizer': str(self.org1.id),
                },
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'Choose Draft or Published')

        self.assertFalse(Event.objects.filter(title__startswith='Admin ').exists())

    def test_admin_creation_as_draft_and_published_succeeds(self):
        self.client.force_login(self.django_admin)

        for allowed in Event.LIFECYCLE_SELECTABLE_STATUSES:
            resp = self.client.post(
                reverse('admin:events_event_add'),
                {
                    'title': f'Admin {allowed} Event',
                    'description': '',
                    'location': 'Hall A',
                    'start_date': '2026-12-10',
                    'end_date': '2026-12-11',
                    'status': allowed,
                    'organizer': str(self.org1.id),
                },
            )
            self.assertEqual(resp.status_code, 302)
            self.assertTrue(
                Event.objects.filter(
                    title=f'Admin {allowed} Event',
                    status=allowed,
                ).exists()
            )

    def test_admin_edit_cannot_set_terminal_status(self):
        for source in Event.LIFECYCLE_SELECTABLE_STATUSES:
            event = self._make_event(
                status=source,
                title=f'Admin Edit Guard {source}',
            )
            self.client.force_login(self.django_admin)

            for terminal in Event.TERMINAL_STATUSES:
                resp = self.client.post(
                    reverse('admin:events_event_change', args=[event.id]),
                    self._admin_event_payload(event, status_value=terminal),
                )

                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, 'Choose Draft or Published')
                event.refresh_from_db()
                self.assertEqual(event.status, source)

    def test_admin_terminal_events_remain_viewable(self):
        completed = self._make_event(
            status=Event.Status.COMPLETED,
            title='Admin View Completed',
        )
        cancelled = self._make_event(
            status=Event.Status.CANCELLED,
            title='Admin View Cancelled',
        )
        self.client.force_login(self.django_admin)

        for event, label in ((completed, 'Completed'), (cancelled, 'Cancelled')):
            change_resp = self.client.get(
                reverse('admin:events_event_change', args=[event.id])
            )
            self.assertEqual(change_resp.status_code, 200)
            self.assertContains(change_resp, label)
            self.assertNotContains(change_resp, '<option value="PUBLISHED">')

        changelist = self.client.get(reverse('admin:events_event_changelist'))
        self.assertEqual(changelist.status_code, 200)
        self.assertContains(changelist, 'Admin View Completed')
        self.assertContains(changelist, 'Admin View Cancelled')

    def test_admin_crafted_terminal_post_is_blocked(self):
        event = self._make_event(
            status=Event.Status.COMPLETED,
            title='Admin Crafted Guard',
        )
        self._add_recorded_attendance(event)
        self.client.force_login(self.django_admin)

        resp = self.client.post(
            reverse('admin:events_event_change', args=[event.id]),
            self._admin_event_payload(event, status_value=Event.Status.CANCELLED),
        )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            'Completed events with recorded volunteer attendance cannot be cancelled.',
        )
        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.COMPLETED)

    def test_admin_can_still_edit_non_status_fields_of_terminal_event(self):
        event = self._make_event(
            status=Event.Status.COMPLETED,
            title='Admin Terminal Edit',
        )
        self.client.force_login(self.django_admin)

        payload = self._admin_event_payload(
            event,
            status_value=Event.Status.COMPLETED,
        )
        payload['description'] = 'Archive summary'

        resp = self.client.post(
            reverse('admin:events_event_change', args=[event.id]),
            payload,
        )

        self.assertEqual(resp.status_code, 302)
        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.COMPLETED)
        self.assertEqual(event.description, 'Archive summary')
