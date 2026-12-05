"""Zone Lead assignment release and reassignment across the Event lifecycle.

A Zone Lead holds at most one Active assignment (``Zone.zone_lead`` is unique). An
assignment stops being active when its Event reaches a terminal status: completing an
Event releases its Zone Leads so the same people become eligible for another Event.
The Zone row, its Shifts, and its AuditLog history are preserved so accountability
records survive the release.
"""
from datetime import date

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from audit import selectors as audit_selectors
from audit.models import AuditLog
from events import services as event_services
from events.models import Event, Zone


class ZoneLeadReassignmentTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.organizer = User.objects.create_user(
            username='zr_org',
            email='zr_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.other_organizer = User.objects.create_user(
            username='zr_org2',
            email='zr_org2@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead = User.objects.create_user(
            username='zr_lead',
            email='zr_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.other_lead = User.objects.create_user(
            username='zr_lead2',
            email='zr_lead2@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.client.force_login(self.organizer)

    # --- helpers ---------------------------------------------------------

    def _make_event(
        self,
        *,
        title,
        status=Event.Status.PUBLISHED,
        start=date(2026, 3, 1),
        end=date(2026, 3, 2),
        organizer=None,
    ):
        return Event.objects.create(
            title=title,
            location='Harbor Hall',
            start_date=start,
            end_date=end,
            status=status,
            organizer=organizer or self.organizer,
        )

    def _make_zone(self, *, event, name='Main Gate', zone_lead=None):
        return Zone.objects.create(
            event=event,
            name=name,
            zone_lead=zone_lead,
            created_by=event.organizer,
        )

    def _assign(self, zone, lead):
        return self.client.post(
            reverse('events:zone_assign_lead', args=[zone.id]),
            {'zone_lead': lead.id, 'reason': 'Initial assignment'},
        )

    def _release_audit_entries(self, zone):
        return AuditLog.objects.filter(
            entity_type='Zone',
            entity_id=str(zone.id),
            action='ZONE_LEAD_REMOVED',
        )

    # --- the reported scenario -------------------------------------------

    def test_completing_event_releases_zone_lead_for_reassignment(self):
        old_event = self._make_event(
            title='Event Alpha',
            status=Event.Status.PUBLISHED,
            start=date(2026, 3, 1),
            end=date(2026, 3, 2),
        )
        old_zone = self._make_zone(event=old_event, name='Main Gate')

        assign_resp = self._assign(old_zone, self.lead)
        self.assertRedirects(
            assign_resp,
            reverse('events:zone_detail', args=[old_event.id, old_zone.id]),
        )
        old_zone.refresh_from_db()
        self.assertEqual(old_zone.zone_lead, self.lead)

        complete_resp = self.client.post(
            reverse('events:event_complete', args=[old_event.id])
        )
        self.assertRedirects(
            complete_resp,
            reverse('events:event_detail', args=[old_event.id]),
        )
        old_event.refresh_from_db()
        old_zone.refresh_from_db()
        self.assertEqual(old_event.status, Event.Status.COMPLETED)
        self.assertIsNone(old_zone.zone_lead)
        self.assertFalse(Zone.objects.filter(zone_lead=self.lead).exists())

        # The Organizer interface offers the released Zone Lead again.
        new_event = self._make_event(
            title='Event Alpha',
            status=Event.Status.PUBLISHED,
            start=date(2026, 4, 10),
            end=date(2026, 4, 12),
        )
        new_zone = self._make_zone(event=new_event, name='Main Gate')
        form_page = self.client.get(
            reverse('events:zone_assign_lead', args=[new_zone.id])
        )
        self.assertEqual(form_page.status_code, 200)
        self.assertIn(self.lead, form_page.context['form'].fields['zone_lead'].queryset)

        reassign_resp = self._assign(new_zone, self.lead)
        self.assertRedirects(
            reassign_resp,
            reverse('events:zone_detail', args=[new_event.id, new_zone.id]),
        )
        new_zone.refresh_from_db()
        self.assertEqual(new_zone.zone_lead, self.lead)

        # Each event keeps its own identity, timings, and zone data.
        new_event.refresh_from_db()
        old_event.refresh_from_db()
        self.assertEqual((new_event.start_date, new_event.end_date), (date(2026, 4, 10), date(2026, 4, 12)))
        self.assertEqual((old_event.start_date, old_event.end_date), (date(2026, 3, 1), date(2026, 3, 2)))
        self.assertEqual(old_zone.event_id, old_event.id)
        self.assertEqual(new_zone.event_id, new_event.id)

    def test_completed_event_keeps_historical_assignment_record(self):
        old_event = self._make_event(title='Archive Event')
        old_zone = self._make_zone(event=old_event)
        self._assign(old_zone, self.lead)
        self.client.post(reverse('events:event_complete', args=[old_event.id]))

        # The Zone itself survives, so its event, shifts, and audit trail stay queryable.
        self.assertTrue(Zone.objects.filter(pk=old_zone.pk, event=old_event).exists())

        release_entry = self._release_audit_entries(old_zone).get()
        self.assertEqual(release_entry.actor, self.organizer)
        self.assertEqual(release_entry.previous_state['zone_lead_id'], self.lead.id)
        self.assertEqual(release_entry.previous_state['zone_lead_username'], self.lead.username)
        self.assertIsNone(release_entry.new_state['zone_lead_id'])
        self.assertIn('completed', release_entry.reason.lower())

        # Event-scoped accountability history still reports who led the zone.
        entries = audit_selectors.get_event_bounded_audit_entries(
            event=old_event, limit=20
        )
        actions = {entry.action for entry in entries}
        self.assertIn('ZONE_LEAD_ASSIGNED', actions)
        self.assertIn('ZONE_LEAD_REMOVED', actions)
        self.assertTrue(
            any(
                entry.entity_type == 'Zone'
                and entry.entity_id == str(old_zone.id)
                and (entry.previous_state or {}).get('zone_lead_username') == self.lead.username
                for entry in entries
            )
        )

    def test_conflicting_active_assignments_remain_blocked(self):
        first_event = self._make_event(title='Active One')
        first_zone = self._make_zone(event=first_event, name='Zone One')
        second_event = self._make_event(title='Active Two')
        second_zone = self._make_zone(event=second_event, name='Zone Two')
        self._assign(first_zone, self.lead)

        form_page = self.client.get(
            reverse('events:zone_assign_lead', args=[second_zone.id])
        )
        self.assertNotIn(
            self.lead, form_page.context['form'].fields['zone_lead'].queryset
        )

        initial_releases = AuditLog.objects.filter(action='ZONE_LEAD_REMOVED').count()
        conflict_resp = self._assign(second_zone, self.lead)
        self.assertEqual(conflict_resp.status_code, 200)

        first_zone.refresh_from_db()
        second_zone.refresh_from_db()
        self.assertEqual(first_zone.zone_lead, self.lead)
        self.assertIsNone(second_zone.zone_lead)
        self.assertEqual(
            AuditLog.objects.filter(action='ZONE_LEAD_REMOVED').count(),
            initial_releases,
        )
        self.assertEqual(
            Zone.objects.filter(zone_lead=self.lead).count(),
            1,
        )

    def test_completing_one_event_leaves_other_active_assignments_untouched(self):
        completed_event = self._make_event(title='Finished One')
        completed_zone = self._make_zone(event=completed_event, name='North Gate')
        active_event = self._make_event(title='Still Active')
        active_zone = self._make_zone(event=active_event, name='South Gate')
        self._assign(completed_zone, self.lead)
        self._assign(active_zone, self.other_lead)

        self.client.post(reverse('events:event_complete', args=[completed_event.id]))

        completed_zone.refresh_from_db()
        active_zone.refresh_from_db()
        active_event.refresh_from_db()
        self.assertIsNone(completed_zone.zone_lead)
        self.assertEqual(active_zone.zone_lead, self.other_lead)
        self.assertEqual(active_event.status, Event.Status.PUBLISHED)
        self.assertFalse(self._release_audit_entries(active_zone).exists())

    def test_failed_completion_does_not_release_assignment(self):
        draft_event = self._make_event(title='Draft Only', status=Event.Status.DRAFT)
        draft_zone = self._make_zone(event=draft_event)
        draft_zone.zone_lead = self.lead
        draft_zone.save()

        # Service level: the invalid transition raises before any write happens.
        with self.assertRaises(ValidationError):
            event_services.update_event_status(
                actor=self.organizer,
                event=draft_event,
                new_status=Event.Status.COMPLETED,
            )
        draft_event.refresh_from_db()
        draft_zone.refresh_from_db()
        self.assertEqual(draft_event.status, Event.Status.DRAFT)
        self.assertEqual(draft_zone.zone_lead, self.lead)
        self.assertFalse(self._release_audit_entries(draft_zone).exists())

        # View level: the Organizer sees the rejection and nothing is released.
        response = self.client.post(
            reverse('events:event_complete', args=[draft_event.id]),
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Invalid event status transition')
        draft_event.refresh_from_db()
        draft_zone.refresh_from_db()
        self.assertEqual(draft_event.status, Event.Status.DRAFT)
        self.assertEqual(draft_zone.zone_lead, self.lead)
        self.assertFalse(self._release_audit_entries(draft_zone).exists())

    def test_stale_assignment_from_finished_event_is_released_on_reassignment(self):
        # Simulates assignments left on a finished event before completion released
        # them: the historical assignment must not block the Organizer interface.
        legacy_event = self._make_event(
            title='Legacy Event Alpha',
            status=Event.Status.COMPLETED,
            start=date(2025, 11, 1),
            end=date(2025, 11, 2),
        )
        legacy_zone = self._make_zone(event=legacy_event, zone_lead=self.lead)
        new_event = self._make_event(
            title='Legacy Event Alpha',
            start=date(2026, 5, 4),
            end=date(2026, 5, 5),
        )
        new_zone = self._make_zone(event=new_event)

        form_page = self.client.get(
            reverse('events:zone_assign_lead', args=[new_zone.id])
        )
        self.assertIn(self.lead, form_page.context['form'].fields['zone_lead'].queryset)

        response = self._assign(new_zone, self.lead)
        self.assertRedirects(
            response,
            reverse('events:zone_detail', args=[new_event.id, new_zone.id]),
        )

        new_zone.refresh_from_db()
        legacy_zone.refresh_from_db()
        legacy_event.refresh_from_db()
        self.assertEqual(new_zone.zone_lead, self.lead)
        self.assertIsNone(legacy_zone.zone_lead)
        self.assertEqual(legacy_event.status, Event.Status.COMPLETED)

        release_entry = self._release_audit_entries(legacy_zone).get()
        self.assertEqual(release_entry.previous_state['zone_lead_id'], self.lead.id)
        self.assertIn('reassigned', release_entry.reason.lower())

    def test_cancelled_event_assignment_is_released_only_when_reused(self):
        cancelled_event = self._make_event(title='Cancelled Event')
        cancelled_zone = self._make_zone(event=cancelled_event)
        self._assign(cancelled_zone, self.lead)

        self.client.post(reverse('events:event_cancel', args=[cancelled_event.id]))
        cancelled_event.refresh_from_db()
        cancelled_zone.refresh_from_db()
        self.assertEqual(cancelled_event.status, Event.Status.CANCELLED)
        self.assertEqual(cancelled_zone.zone_lead, self.lead)

        new_event = self._make_event(title='Reuse Event')
        new_zone = self._make_zone(event=new_event)
        self._assign(new_zone, self.lead)

        new_zone.refresh_from_db()
        cancelled_zone.refresh_from_db()
        self.assertEqual(new_zone.zone_lead, self.lead)
        self.assertIsNone(cancelled_zone.zone_lead)
