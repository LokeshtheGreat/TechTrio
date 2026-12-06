from datetime import date

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from audit.models import AuditLog
from events.models import Announcement, Event, Zone
from events.selectors import (
    get_allowed_event_status_choices,
    get_filtered_events_context,
    get_visible_events_queryset,
)


class EventAndZoneModelTests(TestCase):
    def setUp(self):
        self.organizer = User.objects.create_user(
            username='org1',
            email='org1@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='lead1',
            email='lead1@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer = User.objects.create_user(
            username='vol1',
            email='vol1@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
        )

    def test_event_end_date_cannot_precede_start_date(self):
        event = Event(
            title='Invalid Event',
            location='Hall A',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 9),
            organizer=self.organizer,
        )
        with self.assertRaises(ValidationError):
            event.full_clean()

    def test_zone_lead_must_have_zone_lead_role(self):
        event = Event.objects.create(
            title='Valid Event',
            location='Hall A',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            organizer=self.organizer,
        )
        zone = Zone(
            event=event,
            name='Registration',
            zone_lead=self.volunteer,
            created_by=self.organizer,
        )
        with self.assertRaises(ValidationError):
            zone.save()

    def test_zone_lead_one_to_one_prevents_multiple_zones(self):
        event = Event.objects.create(
            title='City Drive',
            location='Plaza',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 12),
            organizer=self.organizer,
        )
        Zone.objects.create(
            event=event,
            name='Zone A',
            zone_lead=self.zone_lead,
            created_by=self.organizer,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Zone.objects.create(
                    event=event,
                    name='Zone B',
                    zone_lead=self.zone_lead,
                    created_by=self.organizer,
                )


class EventManagementViewTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_ev',
            email='admin_ev@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.org1 = User.objects.create_user(
            username='org1_ev',
            email='org1_ev@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='org2_ev',
            email='org2_ev@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.volunteer = User.objects.create_user(
            username='vol_ev',
            email='vol_ev@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        self.zone_lead = User.objects.create_user(
            username='lead_ev',
            email='lead_ev@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )

    def test_authorized_event_creation_edit_and_status_update(self):
        self.client.force_login(self.org1)
        resp = self.client.post(
            reverse('events:event_create'),
            {
                'title': 'Community Clean-Up',
                'description': 'Park cleanup',
                'location': 'Central Park',
                'start_date': '2026-12-10',
                'end_date': '2026-12-11',
                'status': Event.Status.DRAFT,
            },
        )
        event = Event.objects.get(title='Community Clean-Up')
        self.assertRedirects(resp, reverse('events:event_detail', args=[event.id]))
        self.assertEqual(event.organizer, self.org1)

        edit_resp = self.client.post(
            reverse('events:event_edit', args=[event.id]),
            {
                'title': 'Community Clean-Up Updated',
                'description': 'Updated desc',
                'location': 'Central Park North',
                'start_date': '2026-12-10',
                'end_date': '2026-12-12',
                'status': Event.Status.PUBLISHED,
            },
        )
        self.assertRedirects(edit_resp, reverse('events:event_detail', args=[event.id]))
        event.refresh_from_db()
        self.assertEqual(event.title, 'Community Clean-Up Updated')
        self.assertEqual(event.status, Event.Status.PUBLISHED)

        complete_resp = self.client.post(reverse('events:event_complete', args=[event.id]))
        self.assertRedirects(complete_resp, reverse('events:event_detail', args=[event.id]))
        event.refresh_from_db()
        self.assertEqual(event.status, Event.Status.COMPLETED)

    def test_event_date_validation_blocks_invalid_dates(self):
        self.client.force_login(self.org1)
        resp = self.client.post(
            reverse('events:event_create'),
            {
                'title': 'Bad Dates Event',
                'description': '',
                'location': 'Hall B',
                'start_date': '2026-12-15',
                'end_date': '2026-12-14',
                'status': Event.Status.DRAFT,
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Event.objects.filter(title='Bad Dates Event').exists())
        self.assertFalse(AuditLog.objects.filter(action='EVENT_CREATED').exists())

    def test_unauthorized_roles_and_cross_organizer_access_denied(self):
        event = Event.objects.create(
            title='Org1 Private Event',
            location='Hall 1',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            organizer=self.org1,
        )

        for user in (self.volunteer, self.zone_lead):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('events:event_list')).status_code, 403)
            self.assertEqual(self.client.get(reverse('events:event_create')).status_code, 403)
            self.assertEqual(self.client.get(reverse('events:event_detail', args=[event.id])).status_code, 403)

        self.client.force_login(self.org2)
        list_resp = self.client.get(reverse('events:event_list'))
        self.assertEqual(list_resp.status_code, 200)
        self.assertNotContains(list_resp, 'Org1 Private Event')
        self.assertEqual(self.client.get(reverse('events:event_detail', args=[event.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('events:event_edit', args=[event.id])).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('events:event_cancel', args=[event.id])).status_code,
            403,
        )


class ZoneManagementViewTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_z',
            email='admin_z@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.org1 = User.objects.create_user(
            username='org1_z',
            email='org1_z@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='org2_z',
            email='org2_z@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead1 = User.objects.create_user(
            username='lead1_z',
            email='lead1_z@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead2 = User.objects.create_user(
            username='lead2_z',
            email='lead2_z@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.inactive_lead = User.objects.create_user(
            username='lead_inactive',
            email='lead_inactive@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
            is_active=False,
        )
        self.volunteer = User.objects.create_user(
            username='vol_z',
            email='vol_z@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        self.event1 = Event.objects.create(
            title='Event One',
            location='North Wing',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            organizer=self.org1,
        )
        self.event2 = Event.objects.create(
            title='Event Two',
            location='South Wing',
            start_date=date(2026, 12, 12),
            end_date=date(2026, 12, 13),
            organizer=self.org2,
        )

    def test_zone_creation_duplicate_name_and_cross_event_ownership(self):
        self.client.force_login(self.org1)
        resp = self.client.post(
            reverse('events:zone_create', args=[self.event1.id]),
            {'name': 'Check-In', 'description': 'Front desk'},
        )
        zone = Zone.objects.get(event=self.event1, name='Check-In')
        self.assertRedirects(resp, reverse('events:zone_detail', args=[self.event1.id, zone.id]))

        # Duplicate zone name inside same event is rejected
        dup_resp = self.client.post(
            reverse('events:zone_create', args=[self.event1.id]),
            {'name': 'check-in', 'description': 'Duplicate'},
        )
        self.assertEqual(dup_resp.status_code, 200)
        self.assertEqual(Zone.objects.filter(event=self.event1).count(), 1)

        # Cross-event ownership enforcement: org1 cannot access org2's event zones
        self.assertEqual(self.client.get(reverse('events:zone_list', args=[self.event2.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('events:zone_create', args=[self.event2.id])).status_code, 403)

        # Same zone name IS permitted in another event owned by org2
        self.client.force_login(self.org2)
        resp2 = self.client.post(
            reverse('events:zone_create', args=[self.event2.id]),
            {'name': 'Check-In', 'description': 'South wing desk'},
        )
        self.assertEqual(resp2.status_code, 302)
        self.assertTrue(Zone.objects.filter(event=self.event2, name='Check-In').exists())

    def test_admin_zone_lead_assignment_rules(self):
        zone1 = Zone.objects.create(event=self.event1, name='Gate A', created_by=self.org1)
        zone2 = Zone.objects.create(event=self.event2, name='Gate B', created_by=self.org2)

        # Non-owning Organizer cannot assign zone leads to another Organizer's zone
        self.client.force_login(self.org1)
        self.assertEqual(
            self.client.post(reverse('events:zone_assign_lead', args=[zone2.id]), {'zone_lead': self.lead1.id}).status_code,
            403,
        )

        # Admin assigns lead1 to zone1
        self.client.force_login(self.admin)
        resp = self.client.post(
            reverse('events:zone_assign_lead', args=[zone1.id]),
            {'zone_lead': self.lead1.id},
        )
        self.assertRedirects(resp, reverse('events:zone_detail', args=[self.event1.id, zone1.id]))
        zone1.refresh_from_db()
        self.assertEqual(zone1.zone_lead, self.lead1)

        # Assigning lead1 to zone2 fails (1:1 constraint)
        bad_dup = self.client.post(
            reverse('events:zone_assign_lead', args=[zone2.id]),
            {'zone_lead': self.lead1.id},
        )
        self.assertEqual(bad_dup.status_code, 200)
        zone2.refresh_from_db()
        self.assertIsNone(zone2.zone_lead)

        # Assigning non-ZONE_LEAD or inactive user is rejected
        for bad_user in (self.volunteer, self.inactive_lead):
            bad_resp = self.client.post(
                reverse('events:zone_assign_lead', args=[zone2.id]),
                {'zone_lead': bad_user.id},
            )
            self.assertEqual(bad_resp.status_code, 200)
            zone2.refresh_from_db()
            self.assertIsNone(zone2.zone_lead)

        # Admin can change lead1 -> lead2, and then remove assignment
        self.client.post(reverse('events:zone_assign_lead', args=[zone1.id]), {'zone_lead': self.lead2.id})
        zone1.refresh_from_db()
        self.assertEqual(zone1.zone_lead, self.lead2)

        self.client.post(reverse('events:zone_assign_lead', args=[zone1.id]), {'zone_lead': ''})
        zone1.refresh_from_db()
        self.assertIsNone(zone1.zone_lead)


class M33OwnershipVisibilityAndAssignmentTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_m33',
            email='admin_m33@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.org1 = User.objects.create_user(
            username='org1_m33',
            email='org1_m33@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='org2_m33',
            email='org2_m33@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.inactive_org = User.objects.create_user(
            username='inactive_org_m33',
            email='inactive_org_m33@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
            is_active=False,
        )
        self.lead1 = User.objects.create_user(
            username='lead1_m33',
            email='lead1_m33@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead2 = User.objects.create_user(
            username='lead2_m33',
            email='lead2_m33@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.inactive_lead = User.objects.create_user(
            username='inactive_lead_m33',
            email='inactive_lead_m33@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
            is_active=False,
        )
        self.volunteer = User.objects.create_user(
            username='vol_m33',
            email='vol_m33@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )

    def test_admin_event_creation_requires_active_organizer_and_supports_reassignment(self):
        self.client.force_login(self.admin)

        # Missing organizer does NOT fall back to Admin
        missing_resp = self.client.post(
            reverse('events:event_create'),
            {
                'title': 'No Owner Event',
                'location': 'Hall 1',
                'start_date': '2026-12-10',
                'end_date': '2026-12-11',
                'status': Event.Status.DRAFT,
            },
        )
        self.assertEqual(missing_resp.status_code, 200)
        self.assertFalse(Event.objects.filter(title='No Owner Event').exists())

        # Inactive organizer or non-ORGANIZER (admin, lead, volunteer) rejected
        for bad_user in (self.inactive_org, self.admin, self.lead1, self.volunteer):
            bad_resp = self.client.post(
                reverse('events:event_create'),
                {
                    'title': 'Invalid Owner Event',
                    'location': 'Hall 1',
                    'start_date': '2026-12-10',
                    'end_date': '2026-12-11',
                    'status': Event.Status.DRAFT,
                    'organizer': bad_user.id,
                },
            )
            self.assertEqual(bad_resp.status_code, 200)
            self.assertFalse(Event.objects.filter(title='Invalid Owner Event').exists())

        # Valid active ORGANIZER succeeds and creates audit entry
        ok_resp = self.client.post(
            reverse('events:event_create'),
            {
                'title': 'Admin Assigned Event',
                'description': 'Assigned to org1',
                'location': 'Civic Center',
                'start_date': '2026-12-10',
                'end_date': '2026-12-11',
                'status': Event.Status.PUBLISHED,
                'organizer': self.org1.id,
            },
        )
        event = Event.objects.get(title='Admin Assigned Event')
        self.assertRedirects(ok_resp, reverse('events:event_detail', args=[event.id]))
        self.assertEqual(event.organizer, self.org1)

        create_log = AuditLog.objects.get(entity_type='Event', entity_id=str(event.id), action='EVENT_CREATED')
        self.assertEqual(create_log.new_state['organizer_id'], self.org1.id)

        # Admin reassigns Organizer from org1 -> org2
        reassign_resp = self.client.post(
            reverse('events:event_edit', args=[event.id]),
            {
                'title': 'Admin Assigned Event',
                'description': 'Reassigned to org2',
                'location': 'Civic Center',
                'start_date': '2026-12-10',
                'end_date': '2026-12-11',
                'status': Event.Status.PUBLISHED,
                'organizer': self.org2.id,
            },
        )
        self.assertRedirects(reassign_resp, reverse('events:event_detail', args=[event.id]))
        event.refresh_from_db()
        self.assertEqual(event.organizer, self.org2)

        reassign_log = AuditLog.objects.get(
            entity_type='Event',
            entity_id=str(event.id),
            action='EVENT_ORGANIZER_REASSIGNED',
        )
        self.assertEqual(reassign_log.previous_state['organizer_id'], self.org1.id)
        self.assertEqual(reassign_log.new_state['organizer_id'], self.org2.id)

    def test_organizer_auto_owns_created_event_and_cannot_spoof_owner(self):
        self.client.force_login(self.org1)
        resp = self.client.post(
            reverse('events:event_create'),
            {
                'title': 'Org1 Owned Event',
                'description': 'Self owned',
                'location': 'Park',
                'start_date': '2026-12-10',
                'end_date': '2026-12-11',
                'status': Event.Status.PUBLISHED,
                'organizer': self.org2.id,
            },
        )
        event = Event.objects.get(title='Org1 Owned Event')
        self.assertRedirects(resp, reverse('events:event_detail', args=[event.id]))
        self.assertEqual(event.organizer, self.org1)

        # Cannot reassign organizer via edit POST payload
        self.client.post(
            reverse('events:event_edit', args=[event.id]),
            {
                'title': 'Org1 Owned Event',
                'description': 'Attempt spoof',
                'location': 'Park',
                'start_date': '2026-12-10',
                'end_date': '2026-12-11',
                'status': Event.Status.PUBLISHED,
                'organizer': self.org2.id,
            },
        )
        event.refresh_from_db()
        self.assertEqual(event.organizer, self.org1)

    def test_my_events_and_available_events_separation_and_empty_states(self):
        org1_active = Event.objects.create(
            title='Org1 Active Event',
            location='Loc 1',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            status=Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        org2_active = Event.objects.create(
            title='Org2 Active Event',
            location='Loc 2',
            start_date=date(2026, 12, 12),
            end_date=date(2026, 12, 13),
            status=Event.Status.PUBLISHED,
            organizer=self.org2,
        )
        org2_draft = Event.objects.create(
            title='Org2 Draft Event',
            location='Loc 3',
            start_date=date(2026, 12, 14),
            end_date=date(2026, 12, 15),
            status=Event.Status.DRAFT,
            organizer=self.org2,
        )
        org2_cancelled = Event.objects.create(
            title='Org2 Cancelled Event',
            location='Loc 4',
            start_date=date(2026, 12, 16),
            end_date=date(2026, 12, 17),
            status=Event.Status.CANCELLED,
            organizer=self.org2,
        )

        self.client.force_login(self.org1)
        resp = self.client.get(reverse('events:event_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertIn(org1_active, list(resp.context['my_events']))
        self.assertNotIn(org1_active, list(resp.context['available_events']))
        self.assertIn(org2_active, list(resp.context['available_events']))
        self.assertNotIn(org2_draft, list(resp.context['available_events']))
        self.assertNotIn(org2_cancelled, list(resp.context['available_events']))
        self.assertContains(resp, 'My Events')
        self.assertContains(resp, 'Available Events')
        self.assertContains(resp, 'Org1 Active Event')
        self.assertContains(resp, 'Org2 Active Event')
        self.assertNotContains(resp, 'Org2 Draft Event')
        self.assertNotContains(resp, 'Org2 Cancelled Event')

        # Admin sees all events regardless of status or organizer
        self.client.force_login(self.admin)
        admin_resp = self.client.get(reverse('events:event_list'))
        self.assertEqual(admin_resp.status_code, 200)
        for ev in (org1_active, org2_active, org2_draft, org2_cancelled):
            self.assertContains(admin_resp, ev.title)

        # Empty states when organizer has no events and filters exclude available
        org3 = User.objects.create_user(
            username='org3_empty',
            email='org3_empty@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.client.force_login(org3)
        empty_resp = self.client.get(reverse('events:event_list'), {'q': 'NonExistentMatch'})
        self.assertContains(empty_resp, 'No events assigned to you yet. Create an event to get started.')
        self.assertContains(empty_resp, 'No other active events are currently available.')

    def test_cross_organizer_read_only_active_vs_forbidden_inactive_and_zone_controls(self):
        org2_active = Event.objects.create(
            title='Org2 Public Summit',
            location='Auditorium',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            status=Event.Status.PUBLISHED,
            organizer=self.org2,
        )
        org2_zone = Zone.objects.create(
            event=org2_active,
            name='Main Lobby',
            zone_lead=self.lead1,
            created_by=self.org2,
        )
        org2_draft = Event.objects.create(
            title='Org2 Hidden Draft',
            location='Backroom',
            start_date=date(2026, 12, 15),
            end_date=date(2026, 12, 16),
            status=Event.Status.DRAFT,
            organizer=self.org2,
        )
        org2_draft_zone = Zone.objects.create(
            event=org2_draft,
            name='Secret Zone',
            created_by=self.org2,
        )

        self.client.force_login(self.org1)

        # Viewing another organizer's PUBLISHED event and its zones succeeds in read-only mode
        detail_resp = self.client.get(reverse('events:event_detail', args=[org2_active.id]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, 'Read-Only View')
        self.assertContains(detail_resp, 'Main Lobby')
        self.assertContains(detail_resp, self.lead1.username)
        self.assertNotContains(detail_resp, 'Edit Event')
        self.assertNotContains(detail_resp, '+ Add Zone')

        zlist_resp = self.client.get(reverse('events:zone_list', args=[org2_active.id]))
        self.assertEqual(zlist_resp.status_code, 200)
        self.assertNotContains(zlist_resp, '+ Create Zone')

        zdetail_resp = self.client.get(reverse('events:zone_detail', args=[org2_active.id, org2_zone.id]))
        self.assertEqual(zdetail_resp.status_code, 200)
        self.assertContains(zdetail_resp, 'Read-Only View')
        self.assertNotContains(zdetail_resp, 'Edit Zone')
        self.assertNotContains(zdetail_resp, 'Assign / Change Zone Lead')

        # Modifying another organizer's active event or zones is blocked with 403
        self.assertEqual(self.client.get(reverse('events:event_edit', args=[org2_active.id])).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('events:event_cancel', args=[org2_active.id])).status_code,
            403,
        )
        self.assertEqual(self.client.get(reverse('events:zone_create', args=[org2_active.id])).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('events:zone_edit', args=[org2_active.id, org2_zone.id]), {'name': 'Hijacked'}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('events:zone_assign_lead', args=[org2_zone.id]), {'zone_lead': self.lead2.id}).status_code,
            403,
        )

        # Viewing another organizer's INACTIVE event or its zones is blocked with 403
        self.assertEqual(self.client.get(reverse('events:event_detail', args=[org2_draft.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('events:zone_list', args=[org2_draft.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('events:zone_detail', args=[org2_draft.id, org2_draft_zone.id])).status_code, 403)

    def test_event_owning_organizer_can_assign_reassign_and_unassign_zone_lead_with_audit(self):
        org1_event = Event.objects.create(
            title='Org1 Gala',
            location='Main Hall',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            status=Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        zone_a = Zone.objects.create(event=org1_event, name='Entrance A', created_by=self.org1)
        zone_b = Zone.objects.create(event=org1_event, name='Entrance B', created_by=self.org1)

        self.client.force_login(self.org1)

        # Assign lead1 -> zone_a
        resp1 = self.client.post(
            reverse('events:zone_assign_lead', args=[zone_a.id]),
            {'zone_lead': self.lead1.id, 'reason': 'Primary gate supervisor'},
        )
        self.assertRedirects(resp1, reverse('events:zone_detail', args=[org1_event.id, zone_a.id]))
        zone_a.refresh_from_db()
        self.assertEqual(zone_a.zone_lead, self.lead1)

        log_assign = AuditLog.objects.get(entity_type='Zone', entity_id=str(zone_a.id), action='ZONE_LEAD_ASSIGNED')
        self.assertEqual(log_assign.actor, self.org1)
        self.assertEqual(log_assign.new_state['zone_lead_id'], self.lead1.id)
        self.assertEqual(log_assign.reason, 'Primary gate supervisor')

        # OneToOne constraint blocks assigning lead1 to zone_b simultaneously
        initial_audit_count = AuditLog.objects.count()
        dup_resp = self.client.post(
            reverse('events:zone_assign_lead', args=[zone_b.id]),
            {'zone_lead': self.lead1.id},
        )
        self.assertEqual(dup_resp.status_code, 200)
        zone_b.refresh_from_db()
        self.assertIsNone(zone_b.zone_lead)
        self.assertEqual(AuditLog.objects.count(), initial_audit_count)

        # Inactive or non-ZONE_LEAD rejected without audit entry
        for bad_user in (self.inactive_lead, self.volunteer):
            bad_resp = self.client.post(
                reverse('events:zone_assign_lead', args=[zone_b.id]),
                {'zone_lead': bad_user.id},
            )
            self.assertEqual(bad_resp.status_code, 200)
            zone_b.refresh_from_db()
            self.assertIsNone(zone_b.zone_lead)
        self.assertEqual(AuditLog.objects.count(), initial_audit_count)

        # Reassign zone_a lead1 -> lead2
        self.client.post(
            reverse('events:zone_assign_lead', args=[zone_a.id]),
            {'zone_lead': self.lead2.id, 'reason': 'Shift handover'},
        )
        zone_a.refresh_from_db()
        self.assertEqual(zone_a.zone_lead, self.lead2)
        log_change = AuditLog.objects.get(entity_type='Zone', entity_id=str(zone_a.id), action='ZONE_LEAD_CHANGED')
        self.assertEqual(log_change.previous_state['zone_lead_id'], self.lead1.id)
        self.assertEqual(log_change.new_state['zone_lead_id'], self.lead2.id)

        # Unassign zone_a
        self.client.post(
            reverse('events:zone_assign_lead', args=[zone_a.id]),
            {'zone_lead': '', 'reason': 'Reallocation'},
        )
        zone_a.refresh_from_db()
        self.assertIsNone(zone_a.zone_lead)
        log_remove = AuditLog.objects.get(entity_type='Zone', entity_id=str(zone_a.id), action='ZONE_LEAD_REMOVED')
        self.assertEqual(log_remove.previous_state['zone_lead_id'], self.lead2.id)
        self.assertIsNone(log_remove.new_state['zone_lead_id'])

    def test_admin_retains_permanent_management_authority_regardless_of_organizer(self):
        # 1. Event created by org1 (DRAFT)
        org_event = Event.objects.create(
            title='Org Created Event',
            location='Hall O',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            status=Event.Status.DRAFT,
            organizer=self.org1,
        )
        # 2. Event created directly by Admin and assigned to org2
        self.client.force_login(self.admin)
        self.client.post(
            reverse('events:event_create'),
            {
                'title': 'Admin Created For Org2',
                'location': 'Hall A',
                'start_date': '2026-12-12',
                'end_date': '2026-12-13',
                'status': Event.Status.DRAFT,
                'organizer': self.org2.id,
            },
        )
        admin_event = Event.objects.get(title='Admin Created For Org2')

        # Admin retains full backend management over both events (view, edit, publish, zone CRUD, zone lead, shift, reassign, cancel)
        for ev in (org_event, admin_event):
            detail_resp = self.client.get(reverse('events:event_detail', args=[ev.id]))
            self.assertEqual(detail_resp.status_code, 200)
            self.assertTrue(detail_resp.context['can_manage'])

            # Publish via Admin lifecycle action
            pub_resp = self.client.post(reverse('events:event_publish', args=[ev.id]))
            self.assertRedirects(pub_resp, reverse('events:event_detail', args=[ev.id]))
            ev.refresh_from_db()
            self.assertEqual(ev.status, Event.Status.PUBLISHED)

            # Create & edit Zone via Admin
            z_resp = self.client.post(
                reverse('events:zone_create', args=[ev.id]),
                {'name': f'Admin Zone {ev.id}', 'description': 'Managed by Admin'},
            )
            zone = Zone.objects.get(event=ev, name=f'Admin Zone {ev.id}')
            self.assertRedirects(z_resp, reverse('events:zone_detail', args=[ev.id, zone.id]))

            self.client.post(
                reverse('events:zone_edit', args=[ev.id, zone.id]),
                {'name': f'Admin Zone {ev.id} Edited', 'description': 'Updated'},
            )
            zone.refresh_from_db()
            self.assertEqual(zone.name, f'Admin Zone {ev.id} Edited')

            # Assign & unassign Zone Lead via Admin
            self.client.post(
                reverse('events:zone_assign_lead', args=[zone.id]),
                {'zone_lead': self.lead1.id},
            )
            zone.refresh_from_db()
            self.assertEqual(zone.zone_lead, self.lead1)
            self.client.post(
                reverse('events:zone_assign_lead', args=[zone.id]),
                {'zone_lead': ''},
            )

            # Create & publish Shift via Admin. Each rendered form issues its own
            # single-use token, so a fresh one is fetched for every event.
            form_resp = self.client.get(reverse('shifts:shift_create', args=[ev.id]))
            self.assertEqual(form_resp.status_code, 200)
            self.client.post(
                reverse('shifts:shift_create', args=[ev.id]),
                {
                    'submission_token': form_resp.context['submission_token'],
                    'zone': zone.id,
                    'title': f'Admin Shift {ev.id}',
                    'start_time': '2026-12-12T09:00',
                    'end_time': '2026-12-12T12:00',
                    'capacity': 5,
                    'status': 'PUBLISHED',
                },
            )
            self.assertTrue(ev.shifts.filter(title=f'Admin Shift {ev.id}').exists())

        # Reassign org_event from org1 -> org2, verify org2 can manage AND Admin STILL retains full authority
        self.client.post(
            reverse('events:event_edit', args=[org_event.id]),
            {
                'title': 'Org Created Event Reassigned',
                'location': 'Hall O',
                'start_date': '2026-12-10',
                'end_date': '2026-12-11',
                'status': Event.Status.PUBLISHED,
                'organizer': self.org2.id,
            },
        )
        org_event.refresh_from_db()
        self.assertEqual(org_event.organizer, self.org2)

        # Admin can still cancel the reassigned event
        cancel_resp = self.client.post(reverse('events:event_cancel', args=[org_event.id]))
        self.assertRedirects(cancel_resp, reverse('events:event_detail', args=[org_event.id]))
        org_event.refresh_from_db()
        self.assertEqual(org_event.status, Event.Status.CANCELLED)

        # New owner org2 can manage; former owner org1 receives 403 on write/inactive read
        self.client.force_login(self.org2)
        self.assertEqual(self.client.get(reverse('events:event_edit', args=[org_event.id])).status_code, 200)
        self.client.force_login(self.org1)
        self.assertEqual(self.client.get(reverse('events:event_detail', args=[org_event.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('events:event_edit', args=[org_event.id])).status_code, 403)


class RoleBasedFilteringAndLivePollingTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_poll',
            email='admin_poll@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.org1 = User.objects.create_user(
            username='org1_poll',
            email='org1_poll@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='org2_poll',
            email='org2_poll@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='lead_poll',
            email='lead_poll@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer = User.objects.create_user(
            username='vol_poll',
            email='vol_poll@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )

        self.org1_draft = Event.objects.create(
            title='Org1 Draft Relief',
            location='North Center',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            status=Event.Status.DRAFT,
            organizer=self.org1,
        )
        self.org1_pub = Event.objects.create(
            title='Org1 Published Food Drive',
            location='Downtown Plaza',
            start_date=date(2026, 12, 12),
            end_date=date(2026, 12, 13),
            status=Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        self.org2_draft = Event.objects.create(
            title='Org2 Secret Draft',
            location='West Hall',
            start_date=date(2026, 12, 14),
            end_date=date(2026, 12, 15),
            status=Event.Status.DRAFT,
            organizer=self.org2,
        )
        self.org2_pub = Event.objects.create(
            title='Org2 Public Summit',
            location='East Arena',
            start_date=date(2026, 12, 16),
            end_date=date(2026, 12, 17),
            status=Event.Status.PUBLISHED,
            organizer=self.org2,
        )

        self.zone_org1 = Zone.objects.create(
            event=self.org1_draft,
            name='Org1 Draft Zone',
            created_by=self.org1,
        )
        self.zone_org2_draft = Zone.objects.create(
            event=self.org2_draft,
            name='Org2 Secret Zone',
            created_by=self.org2,
        )
        self.zone_org2_pub = Zone.objects.create(
            event=self.org2_pub,
            name='Org2 Public Zone',
            created_by=self.org2,
        )

    def test_role_based_status_choices_and_server_filter_enforcement(self):
        # Admin has DRAFT in filter choices and can filter DRAFT events
        admin_codes = {code for code, _ in get_allowed_event_status_choices(self.admin)}
        self.assertIn(Event.Status.DRAFT, admin_codes)

        self.client.force_login(self.admin)
        admin_resp = self.client.get(reverse('events:event_list'), {'status': Event.Status.DRAFT})
        self.assertEqual(admin_resp.status_code, 200)
        self.assertContains(admin_resp, '<option value="DRAFT" selected>', html=False)
        self.assertContains(admin_resp, 'Org1 Draft Relief')
        self.assertContains(admin_resp, 'Org2 Secret Draft')
        self.assertNotContains(admin_resp, 'Org2 Public Summit')

        # Organizer does NOT have DRAFT option, sees own DRAFT when unfiltered,
        # and cannot retrieve other organizers' DRAFT events via ?status=DRAFT
        org_codes = {code for code, _ in get_allowed_event_status_choices(self.org1)}
        self.assertNotIn(Event.Status.DRAFT, org_codes)

        self.client.force_login(self.org1)
        unfiltered = self.client.get(reverse('events:event_list'))
        self.assertEqual(unfiltered.status_code, 200)
        self.assertNotContains(unfiltered, 'value="DRAFT"')
        self.assertIn(self.org1_draft, list(unfiltered.context['my_events']))
        self.assertNotIn(self.org2_draft, list(unfiltered.context['available_events']))

        tampered = self.client.get(reverse('events:event_list'), {'status': Event.Status.DRAFT})
        self.assertEqual(tampered.status_code, 200)
        self.assertEqual(tampered.context['status_filter'], '')
        self.assertNotContains(tampered, 'Org2 Secret Draft')
        self.assertIn(self.org1_draft, list(tampered.context['my_events']))

        # Zone Lead and Volunteer do not have DRAFT option and cannot retrieve unpublished events
        for user in (self.zone_lead, self.volunteer):
            codes = {code for code, _ in get_allowed_event_status_choices(user)}
            self.assertNotIn(Event.Status.DRAFT, codes)
            visible = list(get_visible_events_queryset(user))
            self.assertNotIn(self.org1_draft, visible)
            self.assertNotIn(self.org2_draft, visible)
            ctx = get_filtered_events_context(user, {'status': Event.Status.DRAFT})
            self.assertEqual(ctx['status_filter'], '')

    def test_search_and_multiple_filters_work_together_on_events_and_zones(self):
        self.client.force_login(self.org1)
        # Search + status filter on Events
        ev_resp = self.client.get(
            reverse('events:event_list'),
            {'q': 'Food', 'status': Event.Status.PUBLISHED},
        )
        self.assertEqual(ev_resp.status_code, 200)
        self.assertContains(ev_resp, 'Org1 Published Food Drive')
        self.assertNotContains(ev_resp, 'Org1 Draft Relief')
        self.assertNotContains(ev_resp, 'Org2 Public Summit')

        # Zone overview search + event + status filters (with DRAFT tampered ignored)
        z_resp = self.client.get(
            reverse('events:zone_overview'),
            {'q': 'Public', 'event': str(self.org2_pub.id), 'status': Event.Status.PUBLISHED},
        )
        self.assertEqual(z_resp.status_code, 200)
        self.assertContains(z_resp, 'Org2 Public Zone')
        self.assertNotContains(z_resp, 'Org1 Draft Zone')
        self.assertNotContains(z_resp, 'Org2 Secret Zone')

        z_tamper = self.client.get(
            reverse('events:zone_overview'),
            {'event': str(self.org2_draft.id), 'status': Event.Status.DRAFT},
        )
        self.assertEqual(z_tamper.status_code, 200)
        self.assertEqual(z_tamper.context['status_filter'], '')
        self.assertNotContains(z_tamper, 'Org2 Secret Zone')

    def test_automatic_filtering_hooks_and_url_state_preservation(self):
        self.client.force_login(self.org1)
        resp = self.client.get(
            reverse('events:event_list'),
            {'q': 'Summit', 'status': Event.Status.PUBLISHED},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-live-filter-form')
        self.assertContains(resp, 'data-live-endpoint="/api/live/events/"')
        self.assertContains(resp, 'data-live-poll-url="/api/live/events/"')
        self.assertContains(resp, 'data-poll-interval="5000"')
        self.assertContains(resp, 'data-filter-submit')
        self.assertContains(resp, 'value="Summit"')
        self.assertContains(resp, 'id="live-status-pill"')

        with open('static/js/app.js', encoding='utf-8') as f:
            js_src = f.read()
        self.assertIn('400', js_src)
        self.assertIn('history.pushState', js_src)
        self.assertIn('popstate', js_src)
        self.assertIn('visibilitychange', js_src)

    def test_polling_endpoints_authorization_and_cache_headers(self):
        endpoints = [
            reverse('events:live_event_list'),
            reverse('events:live_zone_overview'),
            reverse('events:live_event_zones', args=[self.org2_pub.id]),
        ]

        # Anonymous redirects to login
        for url in endpoints:
            anon_resp = self.client.get(url)
            self.assertEqual(anon_resp.status_code, 302)

        # Volunteer and Zone Lead denied (403)
        for user in (self.volunteer, self.zone_lead):
            self.client.force_login(user)
            for url in endpoints:
                self.assertEqual(self.client.get(url).status_code, 403)

        # Organizer cannot poll zones of another organizer's DRAFT event
        self.client.force_login(self.org1)
        forbidden_poll = self.client.get(
            reverse('events:live_event_zones', args=[self.org2_draft.id])
        )
        self.assertEqual(forbidden_poll.status_code, 403)

        # Authorized Organizer receives scoped JSON with no-store headers
        ok_resp = self.client.get(reverse('events:live_event_list'))
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(
            ok_resp.headers.get('Cache-Control'),
            'no-store, no-cache, must-revalidate, private',
        )
        self.assertEqual(ok_resp.headers.get('Pragma'), 'no-cache')
        self.assertEqual(ok_resp.headers.get('Expires'), '0')

    def test_polling_reflects_event_publication_ownership_and_zone_updates(self):
        self.client.force_login(self.org1)

        # Before org2_draft is published, org1 does NOT see it in polling response
        data_before = self.client.get(reverse('events:live_event_list')).json()
        avail_ids_before = [ev['id'] for ev in data_before['available_events']]
        my_ids_before = [ev['id'] for ev in data_before['my_events']]
        self.assertIn(self.org1_draft.id, my_ids_before)
        self.assertIn(self.org2_pub.id, avail_ids_before)
        self.assertNotIn(self.org2_draft.id, avail_ids_before)

        # org2 publishes org2_draft -> org1's next poll immediately reflects it in Available Events
        self.org2_draft.status = Event.Status.PUBLISHED
        self.org2_draft.save()

        data_after_pub = self.client.get(reverse('events:live_event_list')).json()
        avail_ids_after = [ev['id'] for ev in data_after_pub['available_events']]
        self.assertIn(self.org2_draft.id, avail_ids_after)

        # Ownership change: org2_pub reassigned to org1 -> moves from Available Events to My Events
        self.org2_pub.organizer = self.org1
        self.org2_pub.save()

        data_after_owner = self.client.get(reverse('events:live_event_list')).json()
        self.assertIn(self.org2_pub.id, [ev['id'] for ev in data_after_owner['my_events']])
        self.assertNotIn(self.org2_pub.id, [ev['id'] for ev in data_after_owner['available_events']])

        # Cancellation of org2_draft removes it from org1's Available Events
        self.org2_draft.status = Event.Status.CANCELLED
        self.org2_draft.save()

        data_after_cancel = self.client.get(reverse('events:live_event_list')).json()
        self.assertNotIn(self.org2_draft.id, [ev['id'] for ev in data_after_cancel['available_events']])

        # Zone creation & Zone Lead assignment reflected in zone polling (and secret zone excluded)
        new_zone = Zone.objects.create(
            event=self.org2_pub,
            name='Newly Added Zone',
            zone_lead=self.zone_lead,
            created_by=self.org1,
        )
        zone_poll = self.client.get(reverse('events:live_zone_overview')).json()
        zone_map = {z['id']: z for z in zone_poll['zones']}
        self.assertIn(new_zone.id, zone_map)
        self.assertEqual(zone_map[new_zone.id]['zone_lead'], self.zone_lead.username)
        self.assertNotIn(self.zone_org2_draft.id, zone_map)


def _section_tab_markup(html: str, label: str) -> str:
    """Return the markup of the shared section-tab anchor labelled ``label``."""
    end = html.index(f'{label}</a>')
    return html[html.rindex('<a', 0, end):end]


class Phase2AnnouncementsTests(TestCase):
    """Phase 2 tests covering /announcements/, Admin/Organizer management, RBAC, and AuditLog."""

    def setUp(self):
        self.password = 'Phase2Pass!2026'
        self.admin = User.objects.create_user(
            username='p2_admin',
            email='p2_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.org1 = User.objects.create_user(
            username='p2_org1',
            email='p2_org1@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='p2_org2',
            email='p2_org2@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='p2_lead',
            email='p2_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer = User.objects.create_user(
            username='p2_vol',
            email='p2_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        self.org1_pub = Event.objects.create(
            title='Org1 Published Gala',
            location='Hall A',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            status=Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        self.org1_draft = Event.objects.create(
            title='Org1 Draft Event',
            location='Hall D',
            start_date=date(2026, 12, 12),
            end_date=date(2026, 12, 13),
            status=Event.Status.DRAFT,
            organizer=self.org1,
        )
        self.org2_pub = Event.objects.create(
            title='Org2 Published Expo',
            location='Hall B',
            start_date=date(2026, 12, 14),
            end_date=date(2026, 12, 15),
            status=Event.Status.PUBLISHED,
            organizer=self.org2,
        )
        self.org2_cancelled = Event.objects.create(
            title='Org2 Cancelled Event',
            location='Hall C',
            start_date=date(2026, 12, 16),
            end_date=date(2026, 12, 17),
            status=Event.Status.CANCELLED,
            organizer=self.org2,
        )

    def test_volunteer_announcements_route_access_and_role_isolation(self):
        # Anonymous users redirect to login
        anon = self.client.get(reverse('events:volunteer_announcements'))
        self.assertEqual(anon.status_code, 302)

        # Volunteer accesses /announcements/ cleanly
        self.client.force_login(self.volunteer)
        vol_resp = self.client.get(reverse('events:volunteer_announcements'))
        self.assertEqual(vol_resp.status_code, 200)
        self.assertContains(vol_resp, 'No active announcements right now.')

        # Admin, Organizer, and Zone Lead receive 403 on Volunteer-only /announcements/
        for user in (self.admin, self.org1, self.zone_lead):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('events:volunteer_announcements')).status_code, 403)

    def test_admin_platform_and_event_announcement_creation_filtering_and_audit(self):
        self.client.force_login(self.admin)

        # Admin creates a platform-wide announcement
        resp_plat = self.client.post(
            reverse('events:admin_announcement_create'),
            {
                'title': 'Platform Maintenance Window',
                'event': '',
                'priority': Announcement.Priority.URGENT,
                'message': 'Scheduled maintenance at midnight UTC.',
            },
        )
        self.assertRedirects(resp_plat, reverse('events:admin_announcement_list'))
        plat = Announcement.objects.get(title='Platform Maintenance Window')
        self.assertIsNone(plat.event)
        self.assertEqual(plat.priority, Announcement.Priority.URGENT)
        self.assertTrue(plat.is_active)

        # Admin creates an event-specific announcement
        resp_ev = self.client.post(
            reverse('events:admin_announcement_create'),
            {
                'title': 'Expo Parking Update',
                'event': self.org2_pub.id,
                'priority': Announcement.Priority.IMPORTANT,
                'message': 'Use Lot C for morning check-in.',
            },
        )
        self.assertRedirects(resp_ev, reverse('events:admin_announcement_list'))
        ev_ann = Announcement.objects.get(title='Expo Parking Update')
        self.assertEqual(ev_ann.event_id, self.org2_pub.id)

        # Audit logs recorded for both creations with actor snapshots & new_state
        plat_log = AuditLog.objects.get(
            entity_type='Announcement',
            entity_id=str(plat.id),
            action='ANNOUNCEMENT_CREATED',
        )
        self.assertEqual(plat_log.actor, self.admin)
        self.assertEqual(plat_log.actor_username_snapshot, self.admin.username)
        self.assertEqual(plat_log.result, AuditLog.Result.SUCCESS)
        self.assertIsNone(plat_log.previous_state)
        self.assertEqual(plat_log.new_state['scope'], 'PLATFORM')
        self.assertIsNone(plat_log.new_state['event_id'])

        ev_log = AuditLog.objects.get(
            entity_type='Announcement',
            entity_id=str(ev_ann.id),
            action='ANNOUNCEMENT_CREATED',
        )
        self.assertEqual(ev_log.new_state['event_id'], self.org2_pub.id)
        self.assertEqual(ev_log.new_state['event_title'], self.org2_pub.title)

        # Admin scope/event/status filtering
        plat_list = self.client.get(reverse('events:admin_announcement_list'), {'scope': 'platform'})
        self.assertContains(plat_list, 'Platform Maintenance Window')
        self.assertNotContains(plat_list, 'Expo Parking Update')

        ev_list = self.client.get(
            reverse('events:admin_announcement_list'),
            {'scope': 'event', 'event': self.org2_pub.id, 'status': 'active'},
        )
        self.assertContains(ev_list, 'Expo Parking Update')
        self.assertNotContains(ev_list, 'Platform Maintenance Window')

    def test_organizer_create_edit_deactivate_owned_and_cross_organizer_blocked(self):
        self.client.force_login(self.org1)

        # Organizer cannot access Admin announcement routes (403)
        for admin_url in (
            reverse('events:admin_announcement_list'),
            reverse('events:admin_announcement_create'),
        ):
            self.assertEqual(self.client.get(admin_url).status_code, 403)

        # Organizer creates announcement for owned PUBLISHED event
        resp = self.client.post(
            reverse('events:organizer_announcement_create'),
            {
                'title': 'Org1 Gate Briefing',
                'event': self.org1_pub.id,
                'priority': Announcement.Priority.IMPORTANT,
                'message': 'Bring reflective vests to Hall A.',
            },
        )
        self.assertRedirects(resp, reverse('events:organizer_announcement_list'))
        ann1 = Announcement.objects.get(title='Org1 Gate Briefing')
        self.assertEqual(ann1.event_id, self.org1_pub.id)
        self.assertEqual(ann1.created_by_id, self.org1.id)

        # Organizer cannot create platform-wide or another Organizer's event or DRAFT event announcement
        before_count = Announcement.objects.count()
        before_audits = AuditLog.objects.count()
        for bad_event in ('', str(self.org2_pub.id), str(self.org1_draft.id)):
            bad_resp = self.client.post(
                reverse('events:organizer_announcement_create'),
                {
                    'title': 'Unauthorized Broadcast',
                    'event': bad_event,
                    'priority': Announcement.Priority.NORMAL,
                    'message': 'Should fail',
                },
            )
            self.assertEqual(bad_resp.status_code, 200)
            self.assertTrue(bad_resp.context['form'].errors)
        self.assertEqual(Announcement.objects.count(), before_count)
        self.assertEqual(AuditLog.objects.count(), before_audits)

        # Organizer 2 creates an announcement on their owned event + Admin creates platform notice
        org2_client = self.client_class()
        org2_client.force_login(self.org2)
        org2_client.post(
            reverse('events:organizer_announcement_create'),
            {
                'title': 'Org2 Expo Brief',
                'event': self.org2_pub.id,
                'priority': Announcement.Priority.NORMAL,
                'message': 'Hall B opens at 8 AM.',
            },
        )
        ann2 = Announcement.objects.get(title='Org2 Expo Brief')
        plat = Announcement.objects.create(
            title='Admin Notice',
            message='Platform alert',
            event=None,
            created_by=self.admin,
        )

        # Other users' inactive and draft-event announcements stay hidden from Organizer 1
        Announcement.objects.create(
            title='Org2 Inactive Notice',
            message='Inactive other-organizer announcement.',
            event=self.org2_pub,
            created_by=self.org2,
            is_active=False,
        )
        org2_draft = Event.objects.create(
            title='Org2 Draft Expo',
            location='South Hall',
            start_date=self.org2_pub.start_date,
            end_date=self.org2_pub.end_date,
            status=Event.Status.DRAFT,
            organizer=self.org2,
        )
        Announcement.objects.create(
            title='Org2 Draft Event Notice',
            message='Announcement on a draft event.',
            event=org2_draft,
            created_by=self.org2,
            is_active=True,
        )

        # Organizer 1 sees all visible announcements but only own management actions
        self.client.force_login(self.org1)
        org1_list = self.client.get(reverse('events:organizer_announcement_list'))
        self.assertContains(org1_list, 'Org1 Gate Briefing')
        self.assertContains(org1_list, 'Org2 Expo Brief')
        self.assertContains(org1_list, 'Admin Notice')
        self.assertNotContains(org1_list, 'Org2 Inactive Notice')
        self.assertNotContains(org1_list, 'Org2 Draft Event Notice')
        self.assertContains(org1_list, reverse('events:organizer_announcement_edit', args=[ann1.id]))
        self.assertNotContains(org1_list, reverse('events:organizer_announcement_edit', args=[ann2.id]))
        self.assertNotContains(org1_list, reverse('events:organizer_announcement_edit', args=[plat.id]))
        self.assertNotContains(org1_list, reverse('events:organizer_announcement_deactivate', args=[ann2.id]))
        self.assertNotContains(org1_list, reverse('events:organizer_announcement_deactivate', args=[plat.id]))

        # Organizer 1 blocked (403) from editing/deactivating Org2's or Platform announcements
        for forbidden_url in (
            reverse('events:organizer_announcement_edit', args=[ann2.id]),
            reverse('events:organizer_announcement_edit', args=[plat.id]),
        ):
            self.assertEqual(self.client.get(forbidden_url).status_code, 403)
        for forbidden_post in (
            reverse('events:organizer_announcement_deactivate', args=[ann2.id]),
            reverse('events:organizer_announcement_deactivate', args=[plat.id]),
            reverse('events:admin_announcement_deactivate', args=[ann1.id]),
        ):
            self.assertEqual(self.client.post(forbidden_post).status_code, 403)

        # Organizer 1 edits own announcement -> audited with previous_state and new_state
        edit_resp = self.client.post(
            reverse('events:organizer_announcement_edit', args=[ann1.id]),
            {
                'title': 'Org1 Gate Briefing Revised',
                'event': self.org1_pub.id,
                'priority': Announcement.Priority.URGENT,
                'message': 'Arrive 20 minutes early at Hall A.',
            },
        )
        self.assertRedirects(edit_resp, reverse('events:organizer_announcement_list'))
        ann1.refresh_from_db()
        self.assertEqual(ann1.title, 'Org1 Gate Briefing Revised')
        upd_log = AuditLog.objects.get(
            entity_type='Announcement',
            entity_id=str(ann1.id),
            action='ANNOUNCEMENT_UPDATED',
        )
        self.assertEqual(upd_log.previous_state['title'], 'Org1 Gate Briefing')
        self.assertEqual(upd_log.new_state['title'], 'Org1 Gate Briefing Revised')
        self.assertEqual(upd_log.new_state['priority'], Announcement.Priority.URGENT)

        # Organizer 1 deactivates own announcement -> audited
        deact_resp = self.client.post(reverse('events:organizer_announcement_deactivate', args=[ann1.id]))
        self.assertRedirects(deact_resp, reverse('events:organizer_announcement_list'))
        ann1.refresh_from_db()
        self.assertFalse(ann1.is_active)
        deact_log = AuditLog.objects.get(
            entity_type='Announcement',
            entity_id=str(ann1.id),
            action='ANNOUNCEMENT_DEACTIVATED',
        )
        self.assertTrue(deact_log.previous_state['is_active'])
        self.assertFalse(deact_log.new_state['is_active'])

    def test_organizer_sees_only_active_published_event_announcements_from_others(self):
        visible = Announcement.objects.create(
            title='Org2 Public Expo Notice',
            message='Other organizer announcement on a published event.',
            event=self.org2_pub,
            created_by=self.org2,
        )
        inactive = Announcement.objects.create(
            title='Org2 Inactive Expo Notice',
            message='Other organizer inactive announcement.',
            event=self.org2_pub,
            created_by=self.org2,
            is_active=False,
        )
        org2_draft = Event.objects.create(
            title='Org2 Unpublished Expo',
            location='Hall E',
            start_date=self.org2_pub.start_date,
            end_date=self.org2_pub.end_date,
            status=Event.Status.DRAFT,
            organizer=self.org2,
        )
        unpublished = Announcement.objects.create(
            title='Org2 Unpublished Event Notice',
            message='Other organizer announcement on an unpublished event.',
            event=org2_draft,
            created_by=self.org2,
        )

        self.client.force_login(self.org1)
        listing = self.client.get(reverse('events:organizer_announcement_list'))
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, visible.title)
        self.assertNotContains(listing, inactive.title)
        self.assertNotContains(listing, unpublished.title)

        # Read-only for another user's announcement: no manage controls, no manage access
        self.assertNotContains(listing, reverse('events:organizer_announcement_edit', args=[visible.id]))
        self.assertNotContains(listing, reverse('events:organizer_announcement_deactivate', args=[visible.id]))
        self.assertEqual(
            self.client.get(reverse('events:organizer_announcement_edit', args=[visible.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('events:organizer_announcement_deactivate', args=[visible.id])).status_code,
            403,
        )

    def test_announcement_form_renders_shared_navigation_with_announcements_active(self):
        admin_ann = Announcement.objects.create(
            title='Admin Navigation Notice',
            message='Shared navigation coverage.',
            event=None,
            created_by=self.admin,
        )
        org_ann = Announcement.objects.create(
            title='Organizer Navigation Notice',
            message='Shared navigation coverage.',
            event=self.org1_pub,
            created_by=self.org1,
        )
        notification_centre_url = reverse('core:notification_centre')

        cases = (
            (
                self.admin,
                reverse('events:admin_announcement_list'),
                (
                    reverse('events:admin_announcement_create'),
                    reverse('events:admin_announcement_edit', args=[admin_ann.id]),
                ),
            ),
            (
                self.org1,
                reverse('events:organizer_announcement_list'),
                (
                    reverse('events:organizer_announcement_create'),
                    reverse('events:organizer_announcement_edit', args=[org_ann.id]),
                ),
            ),
        )
        for user, list_url, form_urls in cases:
            self.client.force_login(user)
            for form_url in form_urls:
                resp = self.client.get(form_url)
                self.assertEqual(resp.status_code, 200, form_url)
                html = resp.content.decode()
                self.assertIn('data-notification-section-tabs', html)
                self.assertIn(f'href="{notification_centre_url}"', html)

                announcements_tab = _section_tab_markup(html, 'Announcements')
                self.assertIn(f'href="{list_url}"', announcements_tab)
                self.assertIn('aria-current="page"', announcements_tab)

                notifications_tab = _section_tab_markup(html, 'My Notifications')
                self.assertNotIn('aria-current="page"', notifications_tab)

                # The header notification pill stays active on announcement forms,
                # matching the sidebar and the shared Announcements tab.
                self.assertIn('notif-header-pill is-active', html)

            # Existing list-page navigation is unaffected: same tabs, own list active
            list_resp = self.client.get(list_url)
            self.assertEqual(list_resp.status_code, 200)
            list_tab = _section_tab_markup(list_resp.content.decode(), 'Announcements')
            self.assertIn(f'href="{list_url}"', list_tab)
            self.assertIn('aria-current="page"', list_tab)

    def test_event_detail_has_no_direct_announcement_creation_shortcut(self):
        # Notifications -> Announcements is the only creation entry point.
        for user in (self.org1, self.admin):
            self.client.force_login(user)
            detail = self.client.get(reverse('events:event_detail', args=[self.org1_pub.id]))
            self.assertEqual(detail.status_code, 200, user.username)
            self.assertNotContains(detail, '+ Announcement', msg_prefix=user.username)
            self.assertNotContains(
                detail,
                reverse('events:organizer_announcement_create'),
                msg_prefix=user.username,
            )

        # Organizer can still create through the Announcements section.
        self.client.force_login(self.org1)
        announcements = self.client.get(reverse('events:organizer_announcement_list'))
        self.assertContains(announcements, reverse('events:organizer_announcement_create'))

        created = self.client.post(
            reverse('events:organizer_announcement_create'),
            {
                'title': 'Single Entry Point Briefing',
                'event': self.org1_pub.id,
                'priority': Announcement.Priority.NORMAL,
                'message': 'Published through the Notifications workflow.',
            },
        )
        self.assertRedirects(created, reverse('events:organizer_announcement_list'))
        self.assertTrue(
            Announcement.objects.filter(
                title='Single Entry Point Briefing',
                event=self.org1_pub,
                created_by=self.org1,
            ).exists()
        )

    def test_volunteer_and_zone_lead_cannot_access_management_endpoints(self):
        ann = Announcement.objects.create(
            title='Managed Notice',
            message='Visible to org1',
            event=self.org1_pub,
            created_by=self.org1,
        )
        protected_gets = [
            reverse('events:organizer_announcement_list'),
            reverse('events:organizer_announcement_create'),
            reverse('events:organizer_announcement_edit', args=[ann.id]),
            reverse('events:admin_announcement_list'),
            reverse('events:admin_announcement_create'),
            reverse('events:admin_announcement_edit', args=[ann.id]),
        ]
        protected_posts = [
            reverse('events:organizer_announcement_create'),
            reverse('events:organizer_announcement_edit', args=[ann.id]),
            reverse('events:organizer_announcement_deactivate', args=[ann.id]),
            reverse('events:admin_announcement_create'),
            reverse('events:admin_announcement_edit', args=[ann.id]),
            reverse('events:admin_announcement_deactivate', args=[ann.id]),
        ]
        for user in (self.volunteer, self.zone_lead):
            self.client.force_login(user)
            for url in protected_gets:
                self.assertEqual(self.client.get(url).status_code, 403)
            for url in protected_posts:
                self.assertEqual(self.client.post(url, {'title': 'Hack', 'message': 'X'}).status_code, 403)

        self.assertEqual(AuditLog.objects.filter(entity_type='Announcement').count(), 0)

    def test_volunteer_feed_visibility_deactivation_ordering_and_pagination(self):
        plat_active = Announcement.objects.create(
            title='Active Platform Alert',
            message='All volunteers check IDs.',
            event=None,
            priority=Announcement.Priority.IMPORTANT,
            created_by=self.admin,
            is_active=True,
        )
        pub_active = Announcement.objects.create(
            title='Active Published Event Alert',
            message='Hall A briefing at 9 AM.',
            event=self.org1_pub,
            priority=Announcement.Priority.NORMAL,
            created_by=self.org1,
            is_active=True,
        )
        Announcement.objects.create(
            title='Inactive Platform Alert',
            message='Old notice',
            event=None,
            created_by=self.admin,
            is_active=False,
        )
        Announcement.objects.create(
            title='Draft Event Hidden Alert',
            message='Secret draft brief',
            event=self.org1_draft,
            created_by=self.org1,
            is_active=True,
        )
        Announcement.objects.create(
            title='Cancelled Event Hidden Alert',
            message='Old cancelled brief',
            event=self.org2_cancelled,
            created_by=self.org2,
            is_active=True,
        )

        self.client.force_login(self.volunteer)
        feed = self.client.get(reverse('events:volunteer_announcements'))
        self.assertEqual(feed.status_code, 200)
        self.assertContains(feed, plat_active.title)
        self.assertContains(feed, pub_active.title)
        self.assertNotContains(feed, 'Inactive Platform Alert')
        self.assertNotContains(feed, 'Draft Event Hidden Alert')
        self.assertNotContains(feed, 'Cancelled Event Hidden Alert')
        # Newest first: pub_active was created after plat_active
        html = feed.content.decode('utf-8')
        self.assertLess(html.index(pub_active.title), html.index(plat_active.title))

        # Deactivating removes it from both /announcements/ and Volunteer Dashboard
        admin_client = self.client_class()
        admin_client.force_login(self.admin)
        admin_client.post(reverse('events:admin_announcement_deactivate', args=[pub_active.id]))

        self.client.force_login(self.volunteer)
        feed_after = self.client.get(reverse('events:volunteer_announcements'))
        self.assertNotContains(feed_after, pub_active.title)
        self.assertContains(feed_after, plat_active.title)
        dash_after = self.client.get(reverse('core:volunteer_dashboard'))
        self.assertNotContains(dash_after, pub_active.title)

        # Pagination: create 10 more active announcements (total 11 active) -> 2 pages
        for idx in range(10):
            Announcement.objects.create(
                title=f'Paginated Notice {idx:02d}',
                message='Paged content',
                event=self.org1_pub,
                created_by=self.org1,
                is_active=True,
            )
        page1 = self.client.get(reverse('events:volunteer_announcements'))
        self.assertContains(page1, 'Page 1 of 2')
        page2 = self.client.get(reverse('events:volunteer_announcements'), {'page': 2})
        self.assertContains(page2, 'Page 2 of 2')
        self.assertContains(page2, plat_active.title)

    def test_invalid_announcement_data_rejected_without_audit_log(self):
        before_count = Announcement.objects.count()
        before_audits = AuditLog.objects.count()

        self.client.force_login(self.admin)
        # Blank title & message
        bad1 = self.client.post(
            reverse('events:admin_announcement_create'),
            {'title': '   ', 'event': '', 'priority': Announcement.Priority.NORMAL, 'message': '   '},
        )
        self.assertEqual(bad1.status_code, 200)
        self.assertIn('title', bad1.context['form'].errors)
        self.assertIn('message', bad1.context['form'].errors)

        # Publishing against Draft event blocked
        bad2 = self.client.post(
            reverse('events:admin_announcement_create'),
            {
                'title': 'Draft Target',
                'event': self.org1_draft.id,
                'priority': Announcement.Priority.NORMAL,
                'message': 'Should reject unpublished event',
            },
        )
        self.assertEqual(bad2.status_code, 200)
        self.assertTrue(bad2.context['form'].errors)

        # Repeated deactivation fails cleanly without creating a second audit entry
        ann = Announcement.objects.create(
            title='Already Inactive',
            message='Done',
            event=None,
            created_by=self.admin,
            is_active=False,
        )
        self.client.post(reverse('events:admin_announcement_deactivate', args=[ann.id]))

        self.assertEqual(Announcement.objects.count(), before_count + 1)
        self.assertEqual(AuditLog.objects.count(), before_audits)

