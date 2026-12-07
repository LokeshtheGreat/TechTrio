from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts import services as account_services
from accounts.models import User
from audit.models import AuditLog
from audit.presentation import format_audit_state_json, sanitize_audit_payload
from events import services as event_services
from events.models import Announcement, Event, Zone
from shifts import services as shift_services
from shifts.models import Shift


class AuditLogImmutabilityTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin1',
            email='admin1@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
        )

    def test_audit_log_is_append_only(self):
        entry = AuditLog.objects.create(
            actor=self.admin,
            action='EVENT_CREATED',
            entity_type='Event',
            entity_id='1',
            new_state={'title': 'Demo'},
            result=AuditLog.Result.SUCCESS,
        )
        entry.details = 'Tampered'
        with self.assertRaises(ValidationError):
            entry.save()

        with self.assertRaises(ValidationError):
            entry.delete()

        with self.assertRaises(ValidationError):
            AuditLog.objects.filter(pk=entry.pk).update(details='Bulk tampered')

        with self.assertRaises(ValidationError):
            AuditLog.objects.filter(pk=entry.pk).delete()


class M3AuditLoggingTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_aud',
            email='admin_aud@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='org_aud',
            email='org_aud@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead = User.objects.create_user(
            username='lead_aud',
            email='lead_aud@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )

    def test_successful_event_zone_and_shift_changes_create_audit_logs(self):
        self.client.force_login(self.organizer)
        self.client.post(
            reverse('events:event_create'),
            {
                'title': 'Audited Event',
                'location': 'Main Plaza',
                'start_date': '2026-12-10',
                'end_date': '2026-12-11',
                'status': Event.Status.DRAFT,
            },
        )
        event = Event.objects.get(title='Audited Event')
        ev_log = AuditLog.objects.filter(entity_type='Event', entity_id=str(event.id), action='EVENT_CREATED').first()
        self.assertIsNotNone(ev_log)
        self.assertEqual(ev_log.actor, self.organizer)
        self.assertEqual(ev_log.result, AuditLog.Result.SUCCESS)
        self.assertIsNone(ev_log.previous_state)
        self.assertEqual(ev_log.new_state['title'], 'Audited Event')

        self.client.post(
            reverse('events:zone_create', args=[event.id]),
            {'name': 'Zone Alpha', 'description': 'Main'},
        )
        zone = Zone.objects.get(event=event, name='Zone Alpha')
        self.assertTrue(
            AuditLog.objects.filter(entity_type='Zone', entity_id=str(zone.id), action='ZONE_CREATED').exists()
        )

        self.client.force_login(self.admin)
        self.client.post(reverse('events:zone_assign_lead', args=[zone.id]), {'zone_lead': self.lead.id})
        lead_log = AuditLog.objects.filter(entity_type='Zone', entity_id=str(zone.id), action='ZONE_LEAD_ASSIGNED').first()
        self.assertIsNotNone(lead_log)
        self.assertIsNone(lead_log.previous_state['zone_lead_id'])
        self.assertEqual(lead_log.new_state['zone_lead_id'], self.lead.id)

        self.client.force_login(self.organizer)
        # Render the create form first so the POST carries its single-use token.
        form_resp = self.client.get(reverse('shifts:shift_create', args=[event.id]))
        self.assertEqual(form_resp.status_code, 200)
        self.client.post(
            reverse('shifts:shift_create', args=[event.id]),
            {
                'submission_token': form_resp.context['submission_token'],
                'zone': zone.id,
                'title': 'Audited Shift',
                'start_time': '2026-12-10T09:00',
                'end_time': '2026-12-10T11:00',
                'capacity': 5,
                'status': Shift.Status.DRAFT,
            },
        )
        shift = Shift.objects.get(title='Audited Shift')
        self.client.post(reverse('shifts:shift_publish', args=[shift.id]))
        self.client.post(
            reverse('shifts:shift_cancel', args=[shift.id]),
            {'cancellation_reason': 'Power outage'},
        )
        cancel_log = AuditLog.objects.filter(entity_type='Shift', entity_id=str(shift.id), action='SHIFT_CANCELLED').first()
        self.assertIsNotNone(cancel_log)
        self.assertEqual(cancel_log.previous_state['status'], Shift.Status.PUBLISHED)
        self.assertEqual(cancel_log.new_state['status'], Shift.Status.CANCELLED)
        self.assertEqual(cancel_log.reason, 'Power outage')

    def test_failed_operations_do_not_create_misleading_success_logs(self):
        self.client.force_login(self.organizer)
        initial_count = AuditLog.objects.count()
        self.client.post(
            reverse('events:event_create'),
            {
                'title': 'Bad Event',
                'location': 'Hall',
                'start_date': '2026-12-12',
                'end_date': '2026-12-10',
                'status': Event.Status.DRAFT,
            },
        )
        self.assertEqual(AuditLog.objects.count(), initial_count)


class Phase3AuditExplorerAndScopingTests(TestCase):
    """Phase 3 tests for Admin Platform Audit Explorer, Organizer scoped history, sanitization & RBAC."""

    def setUp(self):
        self.password = 'Phase3Pass!2026'
        self.admin = User.objects.create_user(
            username='p3_admin',
            email='p3_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.org1 = User.objects.create_user(
            username='p3_org1',
            email='p3_org1@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='p3_org2',
            email='p3_org2@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead = User.objects.create_user(
            username='p3_lead',
            email='p3_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer = User.objects.create_user(
            username='p3_vol',
            email='p3_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        today = timezone.now().date()
        self.org1_event = event_services.create_event(
            actor=self.org1,
            data={
                'title': 'Org1 Published Summit',
                'description': 'Owned by org1',
                'location': 'North Hall',
                'start_date': today + timedelta(days=4),
                'end_date': today + timedelta(days=6),
                'status': Event.Status.PUBLISHED,
            },
        )
        self.org2_event = event_services.create_event(
            actor=self.org2,
            data={
                'title': 'Org2 Public Expo',
                'description': 'Published by org2',
                'location': 'South Hall',
                'start_date': today + timedelta(days=4),
                'end_date': today + timedelta(days=6),
                'status': Event.Status.PUBLISHED,
            },
        )
        self.org2_draft = event_services.create_event(
            actor=self.org2,
            data={
                'title': 'Org2 Secret Draft',
                'description': 'Draft owned by org2',
                'location': 'Vault',
                'start_date': today + timedelta(days=5),
                'end_date': today + timedelta(days=6),
                'status': Event.Status.DRAFT,
            },
        )
        self.org1_zone = event_services.create_zone(
            actor=self.org1,
            event=self.org1_event,
            data={'name': 'Org1 Gate', 'description': ''},
        )
        self.org2_zone = event_services.create_zone(
            actor=self.org2,
            event=self.org2_event,
            data={'name': 'Org2 Gate', 'description': ''},
        )
        start = timezone.now() + timedelta(days=5)
        self.org1_shift = shift_services.create_shift(
            actor=self.org1,
            event=self.org1_event,
            data={
                'zone': self.org1_zone,
                'title': 'Org1 Morning Shift',
                'description': '',
                'start_time': start,
                'end_time': start + timedelta(hours=2),
                'capacity': 4,
                'status': Shift.Status.PUBLISHED,
            },
        )
        self.org2_shift = shift_services.create_shift(
            actor=self.org2,
            event=self.org2_event,
            data={
                'zone': self.org2_zone,
                'title': 'Org2 Private Shift',
                'description': '',
                'start_time': start,
                'end_time': start + timedelta(hours=2),
                'capacity': 4,
                'status': Shift.Status.PUBLISHED,
            },
        )
        self.ann = event_services.create_announcement(
            actor=self.org1,
            data={
                'title': 'Org1 Audit Announcement',
                'message': 'Briefing at 9 AM.',
                'event': self.org1_event,
                'priority': Announcement.Priority.NORMAL,
            },
        )
        # Failure audit entry via failed signup approval or direct failure log + role change (contains email)
        self.signup = shift_services.create_signup(actor=self.volunteer, shift=self.org1_shift)
        self.fail_log = AuditLog.objects.create(
            actor=self.admin,
            action='SIGNUP_APPROVED',
            entity_type='Signup',
            entity_id=str(self.signup.id),
            previous_state={'status': 'PENDING', 'api_key': 'super-secret-value'},
            new_state={'attempted_status': 'CONFIRMED', 'password_hash': 'pbkdf2$hidden'},
            reason='Simulated failure audit record',
            result=AuditLog.Result.FAILURE,
        )
        role_target = User.objects.create_user(
            username='p3_role_target',
            email='sensitive_user@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        account_services.change_user_role(
            actor=self.admin,
            target_user=role_target,
            new_role=User.Role.ORGANIZER,
        )

    def test_admin_platform_explorer_filters_pagination_empty_state_and_deleted_refs(self):
        self.client.force_login(self.admin)
        url = reverse('audit:admin_audit_log_list')
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Platform Audit History')
        self.assertContains(resp, 'Event Created')
        self.assertContains(resp, 'Shift Created')
        self.assertContains(resp, 'Announcement Created')
        self.assertContains(resp, 'User Role Changed')

        # Actor, Action, Entity Type, Result, and Date Range filtering
        by_actor = self.client.get(url, {'actor': 'p3_org1'})
        self.assertContains(by_actor, 'Org1 Published Summit')
        self.assertNotContains(by_actor, 'Org2 Secret Draft')

        # Raw action identifiers stay valid filter values; the legacy raw entity code is
        # still accepted as an input and normalised to the opaque filter value.
        by_action_entity = self.client.get(url, {'action': 'SHIFT_CREATED', 'entity_type': 'Shift'})
        self.assertContains(by_action_entity, 'Org1 Morning Shift')
        self.assertNotContains(by_action_entity, 'Org1 Audit Announcement')
        self.assertTrue(all(e.action == 'SHIFT_CREATED' and e.entity_type == 'Shift' for e in by_action_entity.context['audit_entries']))
        self.assertNotEqual(by_action_entity.context['entity_type_filter'], 'Shift')
        self.assertTrue(by_action_entity.context['entity_type_filter'].startswith('ec_'))
        entity_values = [option['value'] for option in by_action_entity.context['entity_type_choices']]
        self.assertTrue(entity_values)
        self.assertTrue(all(value.startswith('ec_') for value in entity_values))
        self.assertNotContains(by_action_entity, 'value="Shift"')

        by_result = self.client.get(url, {'result': AuditLog.Result.FAILURE})
        self.assertContains(by_result, 'Simulated failure audit record')
        self.assertNotContains(by_result, 'Org1 Published Summit')

        today_str = timezone.now().date().isoformat()
        by_date = self.client.get(url, {'date_from': today_str, 'date_to': today_str})
        self.assertContains(by_date, 'Event Created')

        empty_date = self.client.get(url, {'date_from': '2020-01-01', 'date_to': '2020-01-02'})
        self.assertEqual(empty_date.status_code, 200)
        self.assertContains(empty_date, 'No audit records match the current filters.')

        # Pagination preserves active filters across pages (>25 matching entries)
        deleted_actor = User.objects.create_user(
            username='p3_deleted_actor',
            email='del@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        for idx in range(26):
            AuditLog.objects.create(
                actor=deleted_actor,
                action='EVENT_UPDATED',
                entity_type='Event',
                entity_id=str(self.org1_event.id),
                previous_state={'step': idx},
                new_state={'step': idx + 1, 'xss': '<script>alert(1)</script>'},
                result=AuditLog.Result.SUCCESS,
            )
        # Delete the actor user and verify snapshot fallback still renders cleanly
        deleted_actor.delete()

        page1 = self.client.get(url, {'actor': 'p3_deleted_actor', 'result': AuditLog.Result.SUCCESS})
        self.assertEqual(page1.status_code, 200)
        self.assertContains(page1, 'Page 1 of 2')
        self.assertContains(page1, 'p3_deleted_actor')
        self.assertContains(page1, 'actor=p3_deleted_actor')
        self.assertContains(page1, 'result=SUCCESS')
        # Raw XSS script is escaped
        self.assertNotContains(page1, '<script>alert(1)</script>')
        self.assertContains(page1, '&lt;script&gt;alert(1)&lt;/script&gt;')

        page2 = self.client.get(url, {'actor': 'p3_deleted_actor', 'result': AuditLog.Result.SUCCESS, 'page': 2})
        self.assertEqual(page2.status_code, 200)
        self.assertContains(page2, 'Page 2 of 2')

    def test_sensitive_fields_redacted_without_modifying_database_records(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('audit:admin_audit_log_list'))
        self.assertNotContains(resp, 'super-secret-value')
        self.assertNotContains(resp, 'pbkdf2$hidden')
        self.assertNotContains(resp, 'sensitive_user@example.com')
        self.assertContains(resp, '[REDACTED]')
        self.assertContains(resp, 's***@example.com')

        # DB payload remains untouched (append-only)
        self.fail_log.refresh_from_db()
        self.assertEqual(self.fail_log.previous_state['api_key'], 'super-secret-value')

    def test_organizer_event_and_shift_audit_scoping_and_isolation(self):
        self.client.force_login(self.org1)

        # Organizer 1 sees own Event Audit History on event_detail & dedicated /audit/ page
        ev_detail = self.client.get(reverse('events:event_detail', args=[self.org1_event.id]))
        self.assertEqual(ev_detail.status_code, 200)
        self.assertContains(ev_detail, 'Event Audit History')
        self.assertContains(ev_detail, 'Org1 Published Summit')
        self.assertNotContains(ev_detail, 'Org2 Secret Draft')
        self.assertNotContains(ev_detail, 'User Role Changed')

        ev_audit = self.client.get(reverse('audit:organizer_event_audit_logs', args=[self.org1_event.id]))
        self.assertEqual(ev_audit.status_code, 200)
        self.assertContains(ev_audit, 'Org1 Gate')
        self.assertContains(ev_audit, 'Org1 Morning Shift')
        self.assertContains(ev_audit, 'Org1 Audit Announcement')
        self.assertNotContains(ev_audit, 'Org2 Public Expo')
        self.assertNotContains(ev_audit, 'Org2 Private Shift')
        self.assertNotContains(ev_audit, 'User Role Changed')

        # Organizer 1 sees own Shift Audit History on shift_detail
        sh_detail = self.client.get(reverse('shifts:shift_detail', args=[self.org1_shift.id]))
        self.assertEqual(sh_detail.status_code, 200)
        self.assertContains(sh_detail, 'Shift Audit History')
        self.assertContains(sh_detail, 'Volunteer Applied')
        self.assertContains(sh_detail, 'Simulated failure audit record')

        # Published-event read-only view for Org2's PUBLISHED event MUST NOT expose private audit records
        pub_other_detail = self.client.get(reverse('events:event_detail', args=[self.org2_event.id]))
        self.assertEqual(pub_other_detail.status_code, 200)
        self.assertContains(pub_other_detail, 'Read-Only View')
        self.assertNotContains(pub_other_detail, 'Event Audit History')
        self.assertNotContains(pub_other_detail, 'View Full Event Audit')

        # Tampering with URL IDs for another Organizer's event or shift returns 403
        for forbidden_url in (
            reverse('audit:admin_audit_log_list'),
            reverse('audit:organizer_event_audit_logs', args=[self.org2_event.id]),
            reverse('audit:organizer_event_audit_logs', args=[self.org2_draft.id]),
            reverse('shifts:shift_detail', args=[self.org2_shift.id]),
        ):
            self.assertEqual(self.client.get(forbidden_url).status_code, 403)

    def test_anonymous_volunteer_zone_lead_blocked_and_ui_strictly_read_only(self):
        protected_urls = [
            reverse('audit:admin_audit_log_list'),
            reverse('audit:organizer_event_audit_logs', args=[self.org1_event.id]),
        ]
        # Anonymous -> 302 login redirect
        for url in protected_urls:
            self.assertEqual(self.client.get(url).status_code, 302)

        # Volunteer and Zone Lead -> 403
        for user in (self.volunteer, self.lead):
            self.client.force_login(user)
            for url in protected_urls:
                self.assertEqual(self.client.get(url).status_code, 403)

        # Read-only HTTP method & UI verification (POST rejected 405; no edit/delete controls in main content)
        self.client.force_login(self.admin)
        for url in protected_urls:
            self.assertEqual(self.client.post(url, {'action': 'TAMPER'}).status_code, 405)
            page = self.client.get(url)
            main_html = page.content.decode('utf-8').split('<main', 1)[1]
            self.assertNotIn('method="post"', main_html.lower())
            self.assertNotContains(page, '>Edit<')
            self.assertNotContains(page, '>Delete<')

        # Append-only protections remain intact
        with self.assertRaises(ValidationError):
            self.fail_log.delete()
        with self.assertRaises(ValidationError):
            AuditLog.objects.filter(pk=self.fail_log.pk).update(action='TAMPERED')

    def test_shift_audit_history_authorization_and_zone_lead_shift_detail_separation(self):
        # Assign Zone Lead to org1_zone (without modifying Organizer shift ownership)
        event_services.assign_zone_lead(
            actor=self.admin,
            zone=self.org1_zone,
            zone_lead=self.lead,
        )

        # Owning Organizer and Admin can view Organizer shift detail with Shift Audit History
        org_shift_url = reverse('shifts:shift_detail', args=[self.org1_shift.id])
        for allowed_actor in (self.org1, self.admin):
            self.client.force_login(allowed_actor)
            resp = self.client.get(org_shift_url)
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'id="shift-audit-history-card"')
            self.assertContains(resp, 'Volunteer Applied')

        # Zone Lead can still open their assigned /zone-lead/shifts/<id>/ page legitimately,
        # which MUST NOT expose Organizer Shift Audit History or Signup/JSON audit payloads,
        # and Zone Lead MUST receive 403 on Organizer /organizer/shifts/<id>/.
        self.client.force_login(self.lead)
        self.assertEqual(self.client.get(org_shift_url).status_code, 403)
        zl_shift_resp = self.client.get(reverse('shifts:zone_lead_shift_detail', args=[self.org1_shift.id]))
        self.assertEqual(zl_shift_resp.status_code, 200)
        self.assertNotContains(zl_shift_resp, 'id="shift-audit-history-card"')
        self.assertNotContains(zl_shift_resp, 'Full Event Audit')
        self.assertNotContains(zl_shift_resp, 'Volunteer Applied')

        # Volunteer and non-owning Organizer receive 403 on Organizer shift detail (no audit leakage)
        for denied_actor in (self.volunteer, self.org2):
            self.client.force_login(denied_actor)
            self.assertEqual(self.client.get(org_shift_url).status_code, 403)

    def test_free_text_reason_details_snapshots_and_nested_values_masked_without_db_mutation(self):
        secret_entry = AuditLog.objects.create(
            actor=self.admin,
            actor_username_snapshot='secret_actor@example.com',
            action='SHIFT_UPDATED',
            entity_type='Shift',
            entity_id=str(self.org1_shift.id),
            previous_state={
                'notes': 'Contact inner_prev@example.com with api_key=sk-live-98765',
                'nested': ['postgresql://avnadmin:InnerPgPass@db.internal:5432/prod'],
            },
            new_state={
                'summary': 'Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig',
                'csrf_cookie': 'csrftoken=xyz789',
            },
            reason='Override database_url=postgresql://avnadmin:TopSecret99@db.example:20319/prod password=MyPass123',
            details='Hash pbkdf2_sha256$260000$saltvalue$hashdigest sent to leak_user@example.com',
            result=AuditLog.Result.FAILURE,
        )

        # Render in both Admin explorer and Organizer shift/event audit views
        self.client.force_login(self.admin)
        admin_resp = self.client.get(reverse('audit:admin_audit_log_list'))
        self.client.force_login(self.org1)
        org_shift_resp = self.client.get(reverse('shifts:shift_detail', args=[self.org1_shift.id]))

        forbidden_raw_secrets = (
            'TopSecret99',
            'MyPass123',
            'pbkdf2_sha256$260000$saltvalue$hashdigest',
            'eyJhbGciOiJIUzI1NiJ9.payload.sig',
            'sk-live-98765',
            'InnerPgPass',
            'csrftoken=xyz789',
            'secret_actor@example.com',
            'leak_user@example.com',
            'inner_prev@example.com',
        )
        for page_resp in (admin_resp, org_shift_resp):
            self.assertEqual(page_resp.status_code, 200)
            for secret in forbidden_raw_secrets:
                self.assertNotContains(page_resp, secret)
            self.assertContains(page_resp, '[REDACTED_URL]')
            self.assertContains(page_resp, '[REDACTED_HASH]')
            self.assertContains(page_resp, 's***@example.com')
            self.assertContains(page_resp, 'l***@example.com')

        # previous_state/new_state are sanitized by the presentation layer but are not part
        # of any rendered page, so their masking is asserted directly on the sanitizer.
        sanitized_previous = sanitize_audit_payload(secret_entry.previous_state)
        sanitized_new = sanitize_audit_payload(secret_entry.new_state)
        self.assertEqual(
            sanitized_previous['notes'],
            'Contact i***@example.com with api_key=[REDACTED]',
        )
        self.assertEqual(sanitized_previous['nested'], ['[REDACTED_URL]'])
        self.assertEqual(sanitized_new['summary'], '[REDACTED_TOKEN]')
        self.assertEqual(sanitized_new['csrf_cookie'], '[REDACTED]')

        # Formatted snapshots keep the redaction markers and contain no raw secret values.
        formatted_previous = format_audit_state_json(secret_entry.previous_state)
        formatted_new = format_audit_state_json(secret_entry.new_state)
        self.assertIn('i***@example.com', formatted_previous)
        self.assertIn('[REDACTED_URL]', formatted_previous)
        self.assertIn('[REDACTED]', formatted_previous)
        self.assertIn('[REDACTED_TOKEN]', formatted_new)
        for raw_secret in (
            'inner_prev@example.com',
            'sk-live-98765',
            'InnerPgPass',
            'eyJhbGciOiJIUzI1NiJ9.payload.sig',
            'csrftoken=xyz789',
        ):
            self.assertNotIn(raw_secret, formatted_previous + formatted_new)

        # Confirm historical DB record remains completely untouched
        secret_entry.refresh_from_db()
        self.assertIn('TopSecret99', secret_entry.reason)
        self.assertIn('hashdigest', secret_entry.details)
        self.assertEqual(secret_entry.actor_username_snapshot, 'secret_actor@example.com')

