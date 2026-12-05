from django.http import HttpResponse
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse

from accounts.models import User
from core.middleware import AuthenticatedNoCacheMiddleware
from core.permissions import has_role, is_admin, is_volunteer
from shifts.models import Notification


class FoundationalPermissionTests(TestCase):
    def test_role_helpers(self):
        vol = User.objects.create_user(
            username='v1',
            email='v1@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
        )
        self.assertTrue(is_volunteer(vol))
        self.assertFalse(is_admin(vol))
        self.assertTrue(has_role(vol, 'VOLUNTEER', 'ADMIN'))


class RBACAndLayoutTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_rbac',
            email='admin_rbac@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='org_rbac',
            email='org_rbac@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='lead_rbac',
            email='lead_rbac@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer = User.objects.create_user(
            username='vol_rbac',
            email='vol_rbac@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        self.role_urls = {
            User.Role.ADMIN: reverse('core:admin_dashboard'),
            User.Role.ORGANIZER: reverse('core:organizer_dashboard'),
            User.Role.ZONE_LEAD: reverse('core:zone_lead_dashboard'),
            User.Role.VOLUNTEER: reverse('core:volunteer_dashboard'),
        }

    def test_each_role_accesses_own_dashboard_and_is_denied_others(self):
        users = [self.admin, self.organizer, self.zone_lead, self.volunteer]
        for user in users:
            self.client.force_login(user)
            for target_role, url in self.role_urls.items():
                resp = self.client.get(url)
                if user.role == target_role:
                    self.assertEqual(resp.status_code, 200)
                else:
                    self.assertEqual(resp.status_code, 403)
                    self.assertContains(resp, 'Access Denied (403)', status_code=403)

    def test_staff_and_superuser_flags_do_not_bypass_application_role_rbac(self):
        staff_volunteer = User.objects.create_user(
            username='staff_vol',
            email='staff_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(staff_volunteer)
        resp = self.client.get(reverse('core:admin_dashboard'))
        self.assertEqual(resp.status_code, 403)

    def test_public_registration_cannot_create_privileged_users(self):
        resp = self.client.post(
            reverse('accounts:register'),
            {
                'username': 'escalate_reg',
                'email': 'escalate_reg@example.com',
                'first_name': 'Eve',
                'last_name': 'Attempt',
                'password1': 'ValidComplexPass!99',
                'password2': 'ValidComplexPass!99',
                'role': User.Role.ADMIN,
                'is_staff': 'true',
                'is_superuser': 'true',
            },
        )
        self.assertEqual(resp.status_code, 302)
        created = User.objects.get(username='escalate_reg')
        self.assertEqual(created.role, User.Role.VOLUNTEER)
        self.assertFalse(created.is_staff)
        self.assertFalse(created.is_superuser)

    def test_profile_form_cannot_escalate_privileges(self):
        self.client.force_login(self.volunteer)
        resp = self.client.post(
            reverse('accounts:profile'),
            {
                'first_name': 'Updated',
                'last_name': 'Volunteer',
                'email': 'vol_rbac@example.com',
                'phone': '555-9999',
                'skills_bio': 'Logistics',
                'role': User.Role.ADMIN,
                'is_staff': 'true',
                'is_superuser': 'true',
            },
        )
        self.assertRedirects(resp, reverse('accounts:profile'))
        self.volunteer.refresh_from_db()
        self.assertEqual(self.volunteer.role, User.Role.VOLUNTEER)
        self.assertFalse(self.volunteer.is_staff)
        self.assertFalse(self.volunteer.is_superuser)
        self.assertEqual(self.volunteer.first_name, 'Updated')

    def test_layout_renders_and_navigation_is_role_aware(self):
        expectations = [
            (self.admin, 'Admin Governance', ('Organizer Console', 'Zone Lead Operations', 'Volunteer Workspace')),
            (self.organizer, 'Organizer Console', ('Admin Governance', 'Zone Lead Operations', 'Volunteer Workspace')),
            (self.zone_lead, 'Zone Lead Operations', ('Admin Governance', 'Organizer Console', 'Volunteer Workspace')),
            (self.volunteer, 'Volunteer Workspace', ('Admin Governance', 'Organizer Console', 'Zone Lead Operations')),
        ]
        for user, expected_section, forbidden_sections in expectations:
            self.client.force_login(user)
            resp = self.client.get(self.role_urls[user.role])
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'css/app.css')
            self.assertContains(resp, 'js/app.js')
            self.assertContains(resp, expected_section)
            for forbidden in forbidden_sections:
                self.assertNotContains(resp, forbidden)


class CacheControlAndSessionSecurityTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_cache',
            email='admin_cache@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='org_cache',
            email='org_cache@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.volunteer = User.objects.create_user(
            username='vol_cache',
            email='vol_cache@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        self.expected_cache_control = 'no-store, no-cache, must-revalidate, private'

    def _assert_no_store_headers(self, response):
        self.assertEqual(response.headers.get('Cache-Control'), self.expected_cache_control)
        self.assertEqual(response.headers.get('Pragma'), 'no-cache')
        self.assertEqual(response.headers.get('Expires'), '0')

    def test_authenticated_html_and_sensitive_endpoints_have_no_store_headers(self):
        sensitive_urls_by_user = [
            (self.admin, [
                reverse('core:admin_dashboard'),
                reverse('accounts:admin_user_list'),
                reverse('accounts:admin_user_detail', args=[self.volunteer.id]),
                reverse('accounts:admin_user_change_role', args=[self.volunteer.id]),
                reverse('events:admin_zone_lead_list'),
                reverse('accounts:profile'),
            ]),
            (self.organizer, [
                reverse('core:organizer_dashboard'),
                reverse('events:event_list'),
                reverse('events:zone_overview'),
                reverse('shifts:shift_list'),
            ]),
            (self.volunteer, [
                reverse('core:volunteer_dashboard'),
                reverse('accounts:profile'),
            ]),
        ]

        for user, urls in sensitive_urls_by_user:
            self.client.force_login(user)
            for url in urls:
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                self._assert_no_store_headers(resp)
                self.assertContains(resp, 'data-auth-protected="true"')

    def test_public_pages_are_not_forced_into_no_store(self):
        reg_resp = self.client.get(reverse('accounts:register'))
        self.assertEqual(reg_resp.status_code, 200)
        self.assertNotIn('no-store', reg_resp.headers.get('Cache-Control', ''))
        self.assertNotContains(reg_resp, 'data-auth-protected="true"')

        denied_resp = self.client.get(reverse('core:access_denied'))
        self.assertEqual(denied_resp.status_code, 403)
        self.assertNotIn('no-store', denied_resp.headers.get('Cache-Control', ''))
        self.assertNotContains(denied_resp, 'data-auth-protected="true"', status_code=403)

    def test_static_assets_keep_normal_caching_even_when_authenticated(self):
        factory = RequestFactory()
        request = factory.get('/static/css/app.css')
        request.user = self.admin

        def fake_static_view(_req):
            resp = HttpResponse('body { color: #0f172a; }', content_type='text/css')
            resp['Cache-Control'] = 'public, max-age=3600'
            return resp

        middleware = AuthenticatedNoCacheMiddleware(fake_static_view)
        response = middleware(request)
        self.assertEqual(response.headers.get('Cache-Control'), 'public, max-age=3600')
        self.assertIsNone(response.headers.get('Pragma'))
        self.assertIsNone(response.headers.get('Expires'))

    def test_organizer_cannot_access_admin_pages_and_logout_invalidates_session(self):
        # Sign in as Admin and visit Admin user management
        self.client.force_login(self.admin)
        admin_resp = self.client.get(reverse('accounts:admin_user_list'))
        self.assertEqual(admin_resp.status_code, 200)
        self._assert_no_store_headers(admin_resp)

        # Logout via POST clears authenticated session
        logout_resp = self.client.post(reverse('accounts:logout'))
        self.assertRedirects(logout_resp, reverse('accounts:login'))
        after_logout = self.client.get(reverse('accounts:admin_user_list'))
        self.assertEqual(after_logout.status_code, 302)
        self.assertIn(reverse('accounts:login'), after_logout.headers['Location'])

        # Sign in as Organizer in the same client session
        self.client.force_login(self.organizer)
        org_to_admin = self.client.get(reverse('accounts:admin_user_list'))
        self.assertEqual(org_to_admin.status_code, 403)
        self._assert_no_store_headers(org_to_admin)

    def test_csrf_protection_remains_active_on_state_changing_endpoints(self):
        csrf_client = self.client_class(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)

        logout_no_csrf = csrf_client.post(reverse('accounts:logout'))
        self.assertEqual(logout_no_csrf.status_code, 403)

        role_no_csrf = csrf_client.post(
            reverse('accounts:admin_user_change_role', args=[self.volunteer.id]),
            {'role': User.Role.ORGANIZER},
        )
        self.assertEqual(role_no_csrf.status_code, 403)
        self.volunteer.refresh_from_db()
        self.assertEqual(self.volunteer.role, User.Role.VOLUNTEER)


class SystemDataResetTests(TestCase):
    """Verify Admin-only System Data Reset authorization, confirmations, counts, and preservation."""

    def setUp(self):
        from datetime import date, timedelta
        from django.contrib.admin.models import ADDITION, LogEntry
        from django.contrib.auth.models import Group
        from django.contrib.contenttypes.models import ContentType
        from django.utils import timezone

        from accounts.services import change_user_role
        from audit.models import AuditLog
        from audit.services import SYSTEM_RESET_ENTITY_TYPE, record_audit_log
        from events.models import Announcement, Event
        from events.services import assign_zone_lead, create_event, create_zone
        from shifts.models import (
            Attendance,
            Shift,
            ShiftCompletionReport,
            Signup,
        )
        from shifts.services import (
            approve_signup,
            approve_task_submission,
            create_shift,
            create_shift_task,
            create_signup,
            publish_shift,
            record_attendance,
            submit_shift_completion_report,
            submit_task_completion,
        )

        self.password = 'Str0ngAdminPass!2026'
        self.admin = User.objects.create_user(
            username='primary_admin',
            email='primary_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.other_admin = User.objects.create_user(
            username='secondary_admin',
            email='secondary_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='org_reset',
            email='org_reset@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='lead_reset',
            email='lead_reset@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer_1 = User.objects.create_user(
            username='vol1_reset',
            email='vol1_reset@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.volunteer_2 = User.objects.create_user(
            username='vol2_reset',
            email='vol2_reset@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.promoted_user = User.objects.create_user(
            username='promoted_vol',
            email='promoted_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        # Create User governance audit log (USER_ROLE_CHANGED)
        change_user_role(
            actor=self.admin,
            target_user=self.promoted_user,
            new_role=User.Role.ORGANIZER,
        )
        change_user_role(
            actor=self.admin,
            target_user=self.promoted_user,
            new_role=User.Role.VOLUNTEER,
        )

        # Group membership + Django admin LogEntry attached to non-retained user
        self.group = Group.objects.create(name='TestOpsGroup')
        self.volunteer_1.groups.add(self.group)
        user_ct = ContentType.objects.get_for_model(User)
        LogEntry.objects.log_actions(
            user_id=self.other_admin.pk,
            queryset=[self.volunteer_1],
            action_flag=ADDITION,
            change_message='Created test user',
        )
        self.assertTrue(LogEntry.objects.filter(content_type=user_ct, user=self.other_admin).exists())

        # Historical SystemReset AuditLog authored by secondary_admin (to verify preservation)
        self.historical_reset_log = record_audit_log(
            actor=self.other_admin,
            action='SYSTEM_OPERATIONAL_RESET',
            entity_type=SYSTEM_RESET_ENTITY_TYPE,
            entity_id=self.other_admin.pk,
            new_state={'operation': 'OPERATIONAL_DATA_RESET', 'historical': True},
            reason='Historical reset seed',
        )

        today = date.today() + timedelta(days=5)
        self.event = create_event(
            actor=self.organizer,
            data={
                'title': 'Reset Test Festival',
                'description': 'Full operational dataset',
                'location': 'Central Grounds',
                'start_date': today,
                'end_date': today + timedelta(days=1),
                'status': Event.Status.PUBLISHED,
            },
        )
        self.zone = create_zone(
            actor=self.organizer,
            event=self.event,
            data={'name': 'North Gate', 'description': 'Entry zone'},
        )
        assign_zone_lead(actor=self.admin, zone=self.zone, zone_lead=self.zone_lead)
        self.zone.refresh_from_db()

        # Both event-scoped and platform-wide announcements
        Announcement.objects.create(
            title='Event Announcement',
            message='Gate opens early',
            event=self.event,
            created_by=self.organizer,
        )
        Announcement.objects.create(
            title='Global Platform Notice',
            message='System notice with event=None',
            event=None,
            created_by=self.admin,
        )

        now = timezone.now()
        self.shift = create_shift(
            actor=self.organizer,
            event=self.event,
            data={
                'zone': self.zone,
                'title': 'Morning Setup Shift',
                'description': 'Setup tents',
                'start_time': now - timedelta(hours=3),
                'end_time': now - timedelta(hours=1),
                'capacity': 5,
                'status': Shift.Status.DRAFT,
            },
        )
        publish_shift(actor=self.organizer, shift=self.shift)

        self.signup_confirmed = Signup.objects.create(
            volunteer=self.volunteer_1,
            shift=self.shift,
            status=Signup.Status.CONFIRMED,
            notes='Ready',
            reviewed_by=self.zone_lead,
            reviewed_at=now - timedelta(hours=4),
        )
        self.signup_confirmed_2 = Signup.objects.create(
            volunteer=self.volunteer_2,
            shift=self.shift,
            status=Signup.Status.CONFIRMED,
            notes='Ready too',
            reviewed_by=self.zone_lead,
            reviewed_at=now - timedelta(hours=4),
        )

        # Create a second shift with PENDING signup -> Notification stays active
        self.shift_future = create_shift(
            actor=self.organizer,
            event=self.event,
            data={
                'zone': self.zone,
                'title': 'Future Shift',
                'description': 'Afternoon',
                'start_time': now + timedelta(days=1, hours=2),
                'end_time': now + timedelta(days=1, hours=4),
                'capacity': 5,
                'status': Shift.Status.PUBLISHED,
            },
        )
        self.signup_pending = create_signup(actor=self.volunteer_1, shift=self.shift_future, notes='Pending req')

        record_attendance(
            actor=self.zone_lead,
            signup=self.signup_confirmed,
            status=Attendance.Status.PRESENT,
            remarks='Checked in on time',
        )

        self.task = create_shift_task(
            actor=self.zone_lead,
            shift=self.shift,
            data={
                'title': 'Verify Sound Rig',
                'description': 'Check microphones',
                'is_required': True,
                'primary_assignee': self.volunteer_1,
                'collaborators': [self.volunteer_2],
            },
        )
        submission = submit_task_completion(
            actor=self.volunteer_1,
            task=self.task,
            completion_notes='All mics tested',
        )
        approve_task_submission(
            actor=self.zone_lead,
            task=self.task,
            submission=submission,
            remarks='Looks good',
        )

        # Completion report with revision + review (exercises mutual PROTECT break)
        self.report = submit_shift_completion_report(
            actor=self.zone_lead,
            shift=self.shift,
            outcome=ShiftCompletionReport.Outcome.COMPLETED,
            summary_remarks='Everything finished cleanly.',
        )
        self.assertIsNotNone(self.report.current_revision_id)

        from shifts.services import review_shift_completion_report
        review_shift_completion_report(
            actor=self.organizer,
            report=self.report,
            decision='ACKNOWLEDGED',
            review_notes='Approved by organizer',
        )
        self.audit_cls = AuditLog

    def _assert_all_operational_tables_empty(self):
        from events.models import Announcement, Event, Zone
        from shifts.models import (
            Attendance,
            Notification,
            Shift,
            ShiftCompletionReport,
            ShiftCompletionReportReview,
            ShiftCompletionReportRevision,
            ShiftTask,
            ShiftTaskCollaborator,
            Signup,
            TaskSubmission,
        )

        for model in (
            Event,
            Zone,
            Announcement,
            Shift,
            Signup,
            Attendance,
            Notification,
            ShiftTask,
            ShiftTaskCollaborator,
            TaskSubmission,
            ShiftCompletionReport,
            ShiftCompletionReportRevision,
            ShiftCompletionReportReview,
        ):
            self.assertEqual(model.objects.count(), 0, f'Expected 0 remaining rows in {model.__name__}')

    def test_authorization_and_get_endpoints_cannot_execute_resets(self):
        from core.services import COMPLETE_RESET_PHRASE, OPERATIONAL_RESET_PHRASE
        from events.models import Event

        urls = [
            reverse('core:admin_data_reset'),
            reverse('core:admin_operational_reset'),
            reverse('core:admin_complete_reset'),
        ]
        # Anonymous redirected to login
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302)
            self.assertIn(reverse('accounts:login'), resp.headers['Location'])

        # Non-admin roles (and staff+superuser with VOLUNTEER role) denied 403 on GET and POST
        staff_vol = User.objects.create_user(
            username='staff_vol_reset',
            email='staff_vol_reset@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_staff=True,
            is_superuser=True,
        )
        for non_admin in (self.organizer, self.zone_lead, self.volunteer_1, staff_vol):
            self.client.force_login(non_admin)
            for url in urls:
                self.assertEqual(self.client.get(url).status_code, 403)
                self.assertEqual(
                    self.client.post(
                        url,
                        {
                            'confirmation_phrase': COMPLETE_RESET_PHRASE,
                            'password': self.password,
                            'confirm_irreversible': 'on',
                        },
                    ).status_code,
                    403,
                )

        # Admin GET renders confirmation & overview pages without deleting data
        self.client.force_login(self.admin)
        overview = self.client.get(reverse('core:admin_data_reset'))
        self.assertEqual(overview.status_code, 200)
        self.assertContains(overview, 'Reset Operational Data')
        self.assertContains(overview, 'Complete System Reset')

        get_op = self.client.get(reverse('core:admin_operational_reset'))
        self.assertEqual(get_op.status_code, 200)
        self.assertContains(get_op, OPERATIONAL_RESET_PHRASE)

        get_comp = self.client.get(reverse('core:admin_complete_reset'))
        self.assertEqual(get_comp.status_code, 200)
        self.assertContains(get_comp, COMPLETE_RESET_PHRASE)

        self.assertEqual(Event.objects.count(), 1)

        # CSRF check active on reset POST endpoints
        csrf_client = self.client_class(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        self.assertEqual(
            csrf_client.post(
                reverse('core:admin_operational_reset'),
                {
                    'confirmation_phrase': OPERATIONAL_RESET_PHRASE,
                    'password': self.password,
                    'confirm_irreversible': 'on',
                },
            ).status_code,
            403,
        )

    def test_confirmation_validation_and_duplicate_submission_protection(self):
        from core.services import COMPLETE_RESET_PHRASE, OPERATIONAL_RESET_PHRASE
        from events.models import Event

        self.client.force_login(self.admin)
        wrong_password = 'DefinitelyWrongPassword!999'
        wrong_phrase = 'WRONG PHRASE ATTEMPT'

        # Invalid phrase (with valid token)
        tok_phrase = self.client.get(reverse('core:admin_operational_reset')).context['submission_token']
        resp_phrase = self.client.post(
            reverse('core:admin_operational_reset'),
            {
                'confirmation_phrase': wrong_phrase,
                'password': self.password,
                'confirm_irreversible': 'on',
                'submission_token': tok_phrase,
            },
        )
        self.assertEqual(resp_phrase.status_code, 200)
        self.assertEqual(Event.objects.count(), 1)

        # Incorrect password (with valid token)
        tok_pw = self.client.get(reverse('core:admin_complete_reset')).context['submission_token']
        resp_pw = self.client.post(
            reverse('core:admin_complete_reset'),
            {
                'confirmation_phrase': COMPLETE_RESET_PHRASE,
                'password': wrong_password,
                'confirm_irreversible': 'on',
                'submission_token': tok_pw,
            },
        )
        self.assertEqual(resp_pw.status_code, 200)
        self.assertEqual(Event.objects.count(), 1)

        # Missing irreversible checkbox (with valid token)
        tok_chk = self.client.get(reverse('core:admin_operational_reset')).context['submission_token']
        resp_chk = self.client.post(
            reverse('core:admin_operational_reset'),
            {
                'confirmation_phrase': OPERATIONAL_RESET_PHRASE,
                'password': self.password,
                'submission_token': tok_chk,
            },
        )
        self.assertEqual(resp_chk.status_code, 200)
        self.assertEqual(Event.objects.count(), 1)

        # Verify failed logs exist and NEVER recorded password or raw phrase
        failures = list(
            self.audit_cls.objects.filter(
                entity_type='SystemReset',
                result=self.audit_cls.Result.FAILURE,
            )
        )
        self.assertGreaterEqual(len(failures), 2)
        for f_log in failures:
            serialized = f'{f_log.reason} {f_log.details} {f_log.previous_state} {f_log.new_state}'
            self.assertNotIn(wrong_password, serialized)
            self.assertNotIn(self.password, serialized)
            self.assertNotIn(wrong_phrase, serialized)

        # Duplicate browser submission token check
        get_resp = self.client.get(reverse('core:admin_operational_reset'))
        token = get_resp.context['submission_token']
        first_post = self.client.post(
            reverse('core:admin_operational_reset'),
            {
                'confirmation_phrase': OPERATIONAL_RESET_PHRASE,
                'password': self.password,
                'confirm_irreversible': 'on',
                'submission_token': token,
            },
        )
        self.assertRedirects(first_post, reverse('core:admin_data_reset'))
        self._assert_all_operational_tables_empty()

        # Replaying the exact same single-use submission_token is rejected (400),
        # does not re-run a SUCCESS reset, and records a FAILURE audit log.
        success_before_dup = self.audit_cls.objects.filter(
            action='SYSTEM_OPERATIONAL_RESET',
            result=self.audit_cls.Result.SUCCESS,
        ).count()
        failure_before_dup = self.audit_cls.objects.filter(
            action='SYSTEM_OPERATIONAL_RESET',
            result=self.audit_cls.Result.FAILURE,
        ).count()
        second_post = self.client.post(
            reverse('core:admin_operational_reset'),
            {
                'confirmation_phrase': OPERATIONAL_RESET_PHRASE,
                'password': self.password,
                'confirm_irreversible': 'on',
                'submission_token': token,
            },
        )
        self.assertEqual(second_post.status_code, 400)
        self.assertEqual(
            self.audit_cls.objects.filter(
                action='SYSTEM_OPERATIONAL_RESET',
                result=self.audit_cls.Result.SUCCESS,
            ).count(),
            success_before_dup,
        )
        self.assertEqual(
            self.audit_cls.objects.filter(
                action='SYSTEM_OPERATIONAL_RESET',
                result=self.audit_cls.Result.FAILURE,
            ).count(),
            failure_before_dup + 1,
        )

    def test_submission_token_strict_enforcement_and_binding(self):
        import time

        from core.services import COMPLETE_RESET_PHRASE, OPERATIONAL_RESET_PHRASE
        from core.views import RESET_TOKEN_SESSION_KEY
        from events.models import Event

        self.client.force_login(self.admin)

        # 1. Missing token rejected on both operational and complete reset POSTs
        for url, phrase in (
            (reverse('core:admin_operational_reset'), OPERATIONAL_RESET_PHRASE),
            (reverse('core:admin_complete_reset'), COMPLETE_RESET_PHRASE),
        ):
            resp = self.client.post(
                url,
                {
                    'confirmation_phrase': phrase,
                    'password': self.password,
                    'confirm_irreversible': 'on',
                },
            )
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(Event.objects.count(), 1)
            self.assertEqual(User.objects.count(), 7)

        # 2. Malformed and unknown/forged tokens rejected
        for bad_token in ('', '   ', 'bad token!', 'short', 'ForgedUnknownToken_1234567890'):
            resp = self.client.post(
                reverse('core:admin_operational_reset'),
                {
                    'confirmation_phrase': OPERATIONAL_RESET_PHRASE,
                    'password': self.password,
                    'confirm_irreversible': 'on',
                    'submission_token': bad_token,
                },
            )
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(Event.objects.count(), 1)

        # 3. Cross-operation token reuse rejected (operational token used on complete, and vice versa)
        op_token = self.client.get(reverse('core:admin_operational_reset')).context['submission_token']
        cross_op_resp = self.client.post(
            reverse('core:admin_complete_reset'),
            {
                'confirmation_phrase': COMPLETE_RESET_PHRASE,
                'password': self.password,
                'confirm_irreversible': 'on',
                'submission_token': op_token,
            },
        )
        self.assertEqual(cross_op_resp.status_code, 400)
        self.assertEqual(Event.objects.count(), 1)
        self.assertEqual(User.objects.count(), 7)

        comp_token = self.client.get(reverse('core:admin_complete_reset')).context['submission_token']
        cross_op_resp_2 = self.client.post(
            reverse('core:admin_operational_reset'),
            {
                'confirmation_phrase': OPERATIONAL_RESET_PHRASE,
                'password': self.password,
                'confirm_irreversible': 'on',
                'submission_token': comp_token,
            },
        )
        self.assertEqual(cross_op_resp_2.status_code, 400)
        self.assertEqual(Event.objects.count(), 1)

        # 4. Expired token rejected
        exp_token = self.client.get(reverse('core:admin_operational_reset')).context['submission_token']
        sess = self.client.session
        sess[RESET_TOKEN_SESSION_KEY][exp_token]['expires_at'] = time.time() - 10
        sess.save()
        exp_resp = self.client.post(
            reverse('core:admin_operational_reset'),
            {
                'confirmation_phrase': OPERATIONAL_RESET_PHRASE,
                'password': self.password,
                'confirm_irreversible': 'on',
                'submission_token': exp_token,
            },
        )
        self.assertEqual(exp_resp.status_code, 400)
        self.assertEqual(Event.objects.count(), 1)

        # 5. Cross-user token reuse rejected (token belonging to other_admin cannot be used by primary_admin)
        foreign_token = 'ForeignAdminBoundToken_1234567890'
        sess = self.client.session
        store = dict(sess.get(RESET_TOKEN_SESSION_KEY, {}))
        store[foreign_token] = {
            'user_id': self.other_admin.pk,
            'mode': 'operational',
            'expires_at': time.time() + 600,
        }
        sess[RESET_TOKEN_SESSION_KEY] = store
        sess.save()

        cross_user_resp = self.client.post(
            reverse('core:admin_operational_reset'),
            {
                'confirmation_phrase': OPERATIONAL_RESET_PHRASE,
                'password': self.password,
                'confirm_irreversible': 'on',
                'submission_token': foreign_token,
            },
        )
        self.assertEqual(cross_user_resp.status_code, 403)
        self.assertEqual(Event.objects.count(), 1)

        # Also verify other_admin's own browser session cannot reuse primary_admin's token
        other_client = self.client_class()
        other_client.force_login(self.other_admin)
        valid_primary_token = self.client.get(reverse('core:admin_operational_reset')).context['submission_token']
        other_resp = other_client.post(
            reverse('core:admin_operational_reset'),
            {
                'confirmation_phrase': OPERATIONAL_RESET_PHRASE,
                'password': self.password,
                'confirm_irreversible': 'on',
                'submission_token': valid_primary_token,
            },
        )
        self.assertEqual(other_resp.status_code, 400)
        self.assertEqual(Event.objects.count(), 1)

    def test_operational_data_reset_deletes_operational_data_preserves_users_and_audit(self):
        from core.services import OPERATIONAL_RESET_PHRASE
        from events.models import Event
        from events.services import create_event

        initial_users = {
            u.pk: (u.username, u.role, u.password, u.is_active)
            for u in User.objects.all()
        }
        user_gov_logs_before = self.audit_cls.objects.filter(entity_type='User').count()
        self.assertGreaterEqual(user_gov_logs_before, 2)

        self.client.force_login(self.admin)
        token = self.client.get(reverse('core:admin_operational_reset')).context['submission_token']
        resp = self.client.post(
            reverse('core:admin_operational_reset'),
            {
                'confirmation_phrase': OPERATIONAL_RESET_PHRASE,
                'password': self.password,
                'confirm_irreversible': 'on',
                'submission_token': token,
            },
        )
        self.assertRedirects(resp, reverse('core:admin_data_reset'))

        # All operational records removed
        self._assert_all_operational_tables_empty()
        self.assertEqual(
            self.audit_cls.objects.filter(
                entity_type__in=('Event', 'Zone', 'Announcement', 'Shift', 'Signup', 'Attendance', 'ShiftTask', 'ShiftCompletionReport')
            ).count(),
            0,
        )

        # All users, roles, password hashes preserved
        self.assertEqual(User.objects.count(), len(initial_users))
        for pk, (uname, role, pw_hash, active) in initial_users.items():
            refreshed = User.objects.get(pk=pk)
            self.assertEqual((refreshed.username, refreshed.role, refreshed.password, refreshed.is_active), (uname, role, pw_hash, active))

        # User governance AuditLogs and SystemReset logs preserved
        self.assertEqual(self.audit_cls.objects.filter(entity_type='User').count(), user_gov_logs_before)
        self.assertTrue(self.audit_cls.objects.filter(pk=self.historical_reset_log.pk).exists())

        reset_log = self.audit_cls.objects.filter(
            entity_type='SystemReset',
            action='SYSTEM_OPERATIONAL_RESET',
            result=self.audit_cls.Result.SUCCESS,
        ).order_by('-id').first()
        self.assertIsNotNone(reset_log)
        self.assertEqual(reset_log.actor, self.admin)
        self.assertEqual(reset_log.actor_username_snapshot, self.admin.username)
        self.assertEqual(reset_log.new_state['deleted_counts']['events'], 1)
        self.assertEqual(reset_log.new_state['deleted_counts']['announcements'], 2)
        self.assertEqual(reset_log.new_state['deleted_counts']['completion_reports'], 1)
        self.assertEqual(reset_log.new_state['deleted_counts']['completion_report_revisions'], 1)
        self.assertEqual(reset_log.new_state['deleted_counts']['completion_report_reviews'], 1)
        self.assertNotIn(self.password, str(reset_log.new_state))

        # All original users can log in and see empty-state dashboards
        dashboard_urls = [
            (self.admin, reverse('core:admin_dashboard')),
            (self.organizer, reverse('core:organizer_dashboard')),
            (self.zone_lead, reverse('core:zone_lead_dashboard')),
            (self.volunteer_1, reverse('core:volunteer_dashboard')),
        ]
        for account, dash_url in dashboard_urls:
            c = self.client_class()
            self.assertTrue(c.login(username=account.username, password=self.password))
            dash_resp = c.get(dash_url)
            self.assertEqual(dash_resp.status_code, 200)

        # New operational Event can still be created after reset
        from datetime import date, timedelta
        new_event = create_event(
            actor=self.organizer,
            data={
                'title': 'Post Reset Event',
                'location': 'Hall B',
                'start_date': date.today() + timedelta(days=2),
                'end_date': date.today() + timedelta(days=3),
                'status': Event.Status.DRAFT,
            },
        )
        self.assertEqual(Event.objects.filter(pk=new_event.pk).count(), 1)

    def test_complete_system_reset_preserves_only_initiating_admin_and_session(self):
        from django.contrib.admin.models import LogEntry
        from django.core.exceptions import ValidationError

        from core.services import COMPLETE_RESET_PHRASE

        original_admin_hash = self.admin.password
        self.client.force_login(self.admin)
        token = self.client.get(reverse('core:admin_complete_reset')).context['submission_token']

        resp = self.client.post(
            reverse('core:admin_complete_reset'),
            {
                'confirmation_phrase': COMPLETE_RESET_PHRASE,
                'password': self.password,
                'confirm_irreversible': 'on',
                'submission_token': token,
            },
        )
        self.assertRedirects(resp, reverse('core:admin_data_reset'))

        # All operational tables empty
        self._assert_all_operational_tables_empty()

        # Non-reset AuditLogs deleted; SystemReset logs preserved
        self.assertEqual(self.audit_cls.objects.exclude(entity_type='SystemReset').count(), 0)
        hist = self.audit_cls.objects.get(pk=self.historical_reset_log.pk)
        self.assertIsNone(hist.actor)
        self.assertEqual(hist.actor_username_snapshot, self.other_admin.username)

        complete_log = self.audit_cls.objects.get(
            entity_type='SystemReset',
            action='SYSTEM_COMPLETE_RESET',
            result=self.audit_cls.Result.SUCCESS,
        )
        self.assertEqual(complete_log.actor, self.admin)
        self.assertEqual(complete_log.new_state['preserved_admin_id'], self.admin.pk)
        self.assertEqual(complete_log.new_state['deleted_counts']['users'], 6)
        self.assertEqual(complete_log.new_state['deleted_counts']['events'], 1)
        self.assertEqual(complete_log.new_state['deleted_counts']['announcements'], 2)

        # Exactly 1 user account remains: the initiating Admin with identical credentials
        self.assertEqual(User.objects.count(), 1)
        remaining = User.objects.get()
        self.assertEqual(remaining.pk, self.admin.pk)
        self.assertEqual(remaining.role, User.Role.ADMIN)
        self.assertTrue(remaining.is_active)
        self.assertEqual(remaining.password, original_admin_hash)

        # No orphaned M2M links or admin LogEntry rows for deleted users
        self.assertEqual(User.groups.through.objects.count(), 0)
        self.assertEqual(LogEntry.objects.count(), 0)

        # Current Admin session remains authenticated (not forced to re-login)
        dash_resp = self.client.get(reverse('core:admin_dashboard'))
        self.assertEqual(dash_resp.status_code, 200)

        # Admin fresh login still works
        fresh_client = self.client_class()
        self.assertTrue(fresh_client.login(username=self.admin.username, password=self.password))

        # AuditLog immutability protections remain intact after reset
        with self.assertRaises(ValidationError):
            complete_log.delete()
        with self.assertRaises(ValidationError):
            self.audit_cls.objects.filter(pk=complete_log.pk).update(details='Tampered')
        with self.assertRaises(ValidationError):
            self.audit_cls.objects.filter(pk=complete_log.pk).delete()

        # Public registration still works and assigns VOLUNTEER only
        reg_client = self.client_class()
        reg_resp = reg_client.post(
            reverse('accounts:register'),
            {
                'username': 'new_post_reset_vol',
                'email': 'new_post_reset_vol@example.com',
                'first_name': 'Fresh',
                'last_name': 'Volunteer',
                'password1': 'ValidComplexPass!99',
                'password2': 'ValidComplexPass!99',
                'role': User.Role.ADMIN,
            },
        )
        self.assertEqual(reg_resp.status_code, 302)
        new_vol = User.objects.get(username='new_post_reset_vol')
        self.assertEqual(new_vol.role, User.Role.VOLUNTEER)
        self.assertFalse(new_vol.is_staff)


class SystemResetPostgresTransactionAndLockTests(TransactionTestCase):
    """PostgreSQL TransactionTestCase verifying atomic rollback and system-wide maintenance lock."""

    def setUp(self):
        from datetime import date, timedelta
        from django.utils import timezone

        from events.models import Announcement, Event
        from events.services import assign_zone_lead, create_event, create_zone
        from shifts.models import Shift
        from shifts.services import approve_signup, create_shift, create_signup, publish_shift

        self.password = 'PgTxPass!2026'
        self.admin = User.objects.create_user(
            username='pg_admin',
            email='pg_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='pg_org',
            email='pg_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='pg_lead',
            email='pg_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer = User.objects.create_user(
            username='pg_vol',
            email='pg_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        today = date.today() + timedelta(days=4)
        self.event = create_event(
            actor=self.organizer,
            data={
                'title': 'PG Tx Event',
                'location': 'Main Stadium',
                'start_date': today,
                'end_date': today + timedelta(days=1),
                'status': Event.Status.PUBLISHED,
            },
        )
        self.zone = create_zone(
            actor=self.organizer,
            event=self.event,
            data={'name': 'Zone PG', 'description': 'Main zone'},
        )
        assign_zone_lead(actor=self.admin, zone=self.zone, zone_lead=self.zone_lead)
        self.zone.refresh_from_db()
        Announcement.objects.create(
            title='PG Global Notice',
            message='Keep intact on rollback',
            event=None,
            created_by=self.admin,
        )
        now = timezone.now()
        self.shift = create_shift(
            actor=self.organizer,
            event=self.event,
            data={
                'zone': self.zone,
                'title': 'PG Shift',
                'start_time': now + timedelta(days=1),
                'end_time': now + timedelta(days=1, hours=2),
                'capacity': 5,
                'status': Shift.Status.DRAFT,
            },
        )
        publish_shift(actor=self.organizer, shift=self.shift)
        self.signup = create_signup(actor=self.volunteer, shift=self.shift, notes='PG signup')
        approve_signup(actor=self.zone_lead, signup=self.signup)

    def test_transaction_rollback_restores_all_data_and_releases_lock_on_failure(self):
        from datetime import date, timedelta
        from unittest.mock import patch

        from audit.models import AuditLog
        from core.services import (
            COMPLETE_RESET_PHRASE,
            OPERATIONAL_RESET_PHRASE,
            execute_complete_system_reset,
            execute_operational_data_reset,
        )
        from events.models import Announcement, Event, Zone
        from events.services import create_event
        from shifts.models import Notification, Shift, Signup

        counts_before = (
            User.objects.count(),
            Event.objects.count(),
            Zone.objects.count(),
            Shift.objects.count(),
            Signup.objects.count(),
            Notification.objects.count(),
            Announcement.objects.count(),
            AuditLog.objects.count(),
        )

        # Simulate unexpected failure AFTER all deletions executed inside atomic reset
        with patch('core.services._post_delete_checkpoint', side_effect=RuntimeError('Simulated DB crash')):
            with self.assertRaises(RuntimeError):
                execute_operational_data_reset(
                    actor=self.admin,
                    confirmation_phrase=OPERATIONAL_RESET_PHRASE,
                    password=self.password,
                    confirmed=True,
                )

        self.assertEqual(
            (
                User.objects.count(),
                Event.objects.count(),
                Zone.objects.count(),
                Shift.objects.count(),
                Signup.objects.count(),
                Notification.objects.count(),
                Announcement.objects.count(),
                AuditLog.objects.count(),
            ),
            counts_before,
        )

        # Same rollback guarantee for Complete System Reset
        with patch('core.services._post_delete_checkpoint', side_effect=RuntimeError('Simulated complete reset crash')):
            with self.assertRaises(RuntimeError):
                execute_complete_system_reset(
                    actor=self.admin,
                    confirmation_phrase=COMPLETE_RESET_PHRASE,
                    password=self.password,
                    confirmed=True,
                )

        self.assertEqual(
            (
                User.objects.count(),
                Event.objects.count(),
                Zone.objects.count(),
                Shift.objects.count(),
                Signup.objects.count(),
                Notification.objects.count(),
                Announcement.objects.count(),
                AuditLog.objects.count(),
            ),
            counts_before,
        )

        # Maintenance lock MUST have been released cleanly after rollback
        new_event = create_event(
            actor=self.organizer,
            data={
                'title': 'After Rollback Event',
                'location': 'Annex',
                'start_date': date.today() + timedelta(days=5),
                'end_date': date.today() + timedelta(days=6),
                'status': Event.Status.DRAFT,
            },
        )
        self.assertTrue(Event.objects.filter(pk=new_event.pk).exists())

    def test_maintenance_lock_blocks_concurrent_operational_writes_until_reset_commits(self):
        import threading
        from datetime import date, timedelta
        from unittest.mock import patch

        from django.db import connections

        from core.services import OPERATIONAL_RESET_PHRASE, execute_operational_data_reset
        from events.models import Event
        from events.services import create_event

        lock_held = threading.Event()
        release_reset = threading.Event()
        reset_errors = []
        writer_errors = []
        created_event_holder = []

        def paused_checkpoint():
            lock_held.set()
            release_reset.wait(timeout=15)

        def run_reset():
            try:
                with patch('core.services._maintenance_lock_checkpoint', side_effect=paused_checkpoint):
                    execute_operational_data_reset(
                        actor=self.admin,
                        confirmation_phrase=OPERATIONAL_RESET_PHRASE,
                        password=self.password,
                        confirmed=True,
                    )
            except Exception as exc:  # pragma: no cover - surfaced by test assertion
                reset_errors.append(exc)
            finally:
                connections.close_all()

        def run_concurrent_write():
            try:
                ev = create_event(
                    actor=self.organizer,
                    data={
                        'title': 'Concurrent Post-Lock Event',
                        'location': 'North Hall',
                        'start_date': date.today() + timedelta(days=7),
                        'end_date': date.today() + timedelta(days=8),
                        'status': Event.Status.DRAFT,
                    },
                )
                created_event_holder.append(ev.pk)
            except Exception as exc:  # pragma: no cover - surfaced by test assertion
                writer_errors.append(exc)
            finally:
                connections.close_all()

        t_reset = threading.Thread(target=run_reset)
        t_reset.start()
        self.assertTrue(lock_held.wait(timeout=10), 'Reset failed to acquire maintenance lock in time.')

        t_writer = threading.Thread(target=run_concurrent_write)
        t_writer.start()
        # Writer must block while reset holds the exclusive maintenance lock
        t_writer.join(timeout=0.5)
        self.assertTrue(t_writer.is_alive(), 'Operational write proceeded while reset held exclusive maintenance lock!')
        self.assertEqual(len(created_event_holder), 0)

        # Allow reset to finish and commit; writer must then unblock and succeed cleanly
        release_reset.set()
        t_reset.join(timeout=15)
        t_writer.join(timeout=15)

        self.assertEqual(reset_errors, [])
        self.assertEqual(writer_errors, [])
        self.assertFalse(t_reset.is_alive())
        self.assertFalse(t_writer.is_alive())
        self.assertEqual(len(created_event_holder), 1)
        # Old event was deleted by reset; ONLY the new post-reset event remains
        self.assertFalse(Event.objects.filter(pk=self.event.pk).exists())
        self.assertTrue(Event.objects.filter(pk=created_event_holder[0]).exists())

    def test_maintenance_lock_also_coordinates_failed_audit_and_registration_writes(self):
        import threading
        from unittest.mock import patch

        from django.db import connections

        from audit.models import AuditLog
        from audit.services import record_failed_audit_log
        from core.services import COMPLETE_RESET_PHRASE, execute_complete_system_reset

        lock_held = threading.Event()
        release_reset = threading.Event()
        reset_errors = []
        reg_errors = []

        def paused_checkpoint():
            lock_held.set()
            release_reset.wait(timeout=15)

        def run_complete_reset():
            try:
                with patch('core.services._maintenance_lock_checkpoint', side_effect=paused_checkpoint):
                    execute_complete_system_reset(
                        actor=self.admin,
                        confirmation_phrase=COMPLETE_RESET_PHRASE,
                        password=self.password,
                        confirmed=True,
                    )
            except Exception as exc:  # pragma: no cover
                reset_errors.append(exc)
            finally:
                connections.close_all()

        def run_concurrent_failed_audit_and_reg():
            try:
                record_failed_audit_log(
                    actor=None,
                    action='TASK_REJECTED',
                    entity_type='ShiftTask',
                    entity_id='999999',
                    reason='Concurrent failure log attempt',
                )
                c = self.client_class()
                c.post(
                    reverse('accounts:register'),
                    {
                        'username': 'concurrent_reg_vol',
                        'email': 'concurrent_reg_vol@example.com',
                        'first_name': 'Conc',
                        'last_name': 'Vol',
                        'password1': 'ValidComplexPass!99',
                        'password2': 'ValidComplexPass!99',
                    },
                )
            except Exception as exc:  # pragma: no cover
                reg_errors.append(exc)
            finally:
                connections.close_all()

        t_reset = threading.Thread(target=run_complete_reset)
        t_reset.start()
        self.assertTrue(lock_held.wait(timeout=10))

        t_other = threading.Thread(target=run_concurrent_failed_audit_and_reg)
        t_other.start()
        t_other.join(timeout=0.5)
        self.assertTrue(t_other.is_alive(), 'Concurrent failure audit / registration bypassed maintenance lock!')

        release_reset.set()
        t_reset.join(timeout=15)
        t_other.join(timeout=15)

        self.assertEqual(reset_errors, [])
        self.assertEqual(reg_errors, [])
        self.assertTrue(
            AuditLog.objects.filter(entity_type='SystemReset', action='SYSTEM_COMPLETE_RESET').exists()
        )
        # Concurrent post-reset registration ran AFTER reset committed cleanly with default VOLUNTEER role
        self.assertTrue(User.objects.filter(username='concurrent_reg_vol', role=User.Role.VOLUNTEER).exists())


class QASeedAndSafetyCommandTests(TestCase):
    """Verify QA safety guards, idempotent seeding, scenario relationships, listing, and cleanup."""

    def test_qa_commands_refuse_non_qa_or_dev_prod_databases(self):
        import os
        from unittest.mock import patch

        from django.core.management import call_command
        from django.core.management.base import CommandError
        from django.db import connection

        from core.qa_safety import assert_qa_database_safe

        # 1. Missing or non-QA VOLUNTEERCONNECT_ENV refused
        for bad_env in ('', 'DEV', 'PRODUCTION'):
            with patch.dict(os.environ, {'VOLUNTEERCONNECT_ENV': bad_env}, clear=False):
                for cmd in ('seed_qa_data', 'list_qa_scenarios'):
                    with self.assertRaises(CommandError):
                        call_command(cmd)
                with self.assertRaises(CommandError):
                    call_command('cleanup_qa_data', confirm='CLEANUP QA DATA')

        # 2. Mismatched QA_DB_NAME refused
        with patch.dict(
            os.environ,
            {'VOLUNTEERCONNECT_ENV': 'QA', 'QA_DB_NAME': 'different_qa_db'},
            clear=False,
        ):
            with self.assertRaises(CommandError):
                call_command('seed_qa_data')

        # 3. Non-PostgreSQL vendor refused
        with patch.dict(
            os.environ,
            {'VOLUNTEERCONNECT_ENV': 'QA', 'QA_DB_NAME': connection.settings_dict['NAME']},
            clear=False,
        ):
            with patch.object(connection, 'vendor', 'sqlite'):
                with self.assertRaises(CommandError):
                    assert_qa_database_safe()

        # 4. Matching dev/prod DATABASE_URL target refused
        db_cfg = connection.settings_dict
        matching_uri = f"postgresql://u:p@{db_cfg.get('HOST') or 'localhost'}:{db_cfg.get('PORT') or 5432}/{db_cfg['NAME']}"
        with patch.dict(
            os.environ,
            {
                'VOLUNTEERCONNECT_ENV': 'QA',
                'QA_DB_NAME': db_cfg['NAME'],
                'DATABASE_URL': matching_uri,
            },
            clear=False,
        ):
            with self.assertRaises(CommandError):
                assert_qa_database_safe()

        # 5. Reserved non-QA name (defaultdb / volunteerconnect) refused even if QA_DB_NAME matches
        with patch.dict(
            os.environ,
            {'VOLUNTEERCONNECT_ENV': 'QA', 'QA_DB_NAME': 'defaultdb'},
            clear=False,
        ):
            with patch.dict(connection.settings_dict, {'NAME': 'defaultdb'}):
                with self.assertRaises(CommandError):
                    assert_qa_database_safe()

        self.assertEqual(User.objects.filter(username__startswith='qa_').count(), 0)

    def test_seed_qa_data_is_idempotent_valid_lists_scenarios_and_cleans_up_safely(self):
        import io
        import os
        from datetime import date, timedelta
        from unittest.mock import patch

        from django.core.management import call_command
        from django.core.management.base import CommandError
        from django.db import connection

        from audit.models import AuditLog
        from core.qa_catalog import QA_ACCOUNTS, QA_SCENARIOS, get_qa_default_password
        from events.models import Announcement, Event, Zone
        from shifts.models import (
            Attendance,
            Notification,
            Shift,
            ShiftCompletionReport,
            ShiftCompletionReportReview,
            ShiftCompletionReportRevision,
            ShiftTask,
            ShiftTaskCollaborator,
            Signup,
            TaskSubmission,
        )

        # Create non-QA records that must NEVER be altered or deleted by QA commands
        non_qa_admin = User.objects.create_user(
            username='prod_style_admin',
            email='prod_admin@example.com',
            password='ProdAdminPass!2026',
            role=User.Role.ADMIN,
        )
        non_qa_org = User.objects.create_user(
            username='prod_style_org',
            email='prod_org@example.com',
            password='ProdAdminPass!2026',
            role=User.Role.ORGANIZER,
        )
        non_qa_event = Event.objects.create(
            title='Non-QA Existing Event',
            location='Downtown',
            start_date=date.today() + timedelta(days=30),
            end_date=date.today() + timedelta(days=31),
            status=Event.Status.PUBLISHED,
            organizer=non_qa_org,
        )

        qa_env = {
            'VOLUNTEERCONNECT_ENV': 'QA',
            'QA_DB_NAME': connection.settings_dict['NAME'],
            'DATABASE_URL': 'postgresql://u:p@dev-host.invalid:5432/volunteerconnect_dev',
            'PGDATABASE': 'volunteerconnect_dev',
        }
        tracked_models = (
            User,
            Event,
            Zone,
            Shift,
            Signup,
            Attendance,
            Notification,
            Announcement,
            ShiftTask,
            ShiftTaskCollaborator,
            TaskSubmission,
            ShiftCompletionReport,
            ShiftCompletionReportRevision,
            ShiftCompletionReportReview,
            AuditLog,
        )

        with patch.dict(os.environ, qa_env, clear=False):
            out_seed_1 = io.StringIO()
            call_command('seed_qa_data', stdout=out_seed_1)
            self.assertIn('QA-A..QA-N', out_seed_1.getvalue())

            first_run_counts = {m.__name__: m.objects.count() for m in tracked_models}

            # Verify synthetic accounts & hashed passwords (and prod admin untouched)
            qa_pw = get_qa_default_password()
            for spec in QA_ACCOUNTS:
                u = User.objects.get(username=spec.username)
                self.assertEqual(u.role, spec.role)
                self.assertTrue(u.check_password(qa_pw))
                self.assertNotEqual(u.password, qa_pw)
            non_qa_admin.refresh_from_db()
            self.assertTrue(non_qa_admin.check_password('ProdAdminPass!2026'))

            # Verify key scenario states exist with valid relationships
            self.assertEqual(
                Signup.objects.filter(
                    shift__title='[QA-D] Rejected Signup With Prior History Shift',
                    volunteer__username='qa_vol_alex',
                ).count(),
                2,
            )
            self.assertTrue(
                Signup.objects.filter(
                    shift__title='[QA-E] Withdrawn Signup History Shift',
                    cancellation_type=Signup.CancellationType.VOLUNTEER_WITHDRAWN,
                ).exists()
            )
            self.assertTrue(
                Signup.objects.filter(
                    shift__title='[QA-E] Withdrawn Signup History Shift',
                    cancellation_type=Signup.CancellationType.ZONE_LEAD_CANCELLED,
                ).exists()
            )
            self.assertTrue(
                Signup.objects.filter(
                    shift__title='[QA-CANCELLED] Cancelled Weather Shift',
                    cancellation_type=Signup.CancellationType.SHIFT_CANCELLED,
                ).exists()
            )
            self.assertEqual(ShiftTask.objects.filter(shift__title='[QA-K] Task Workflow Shift').count(), 4)
            self.assertEqual(
                ShiftCompletionReport.objects.filter(
                    outcome__in=(
                        ShiftCompletionReport.Outcome.COMPLETED,
                        ShiftCompletionReport.Outcome.PARTIALLY_COMPLETED,
                        ShiftCompletionReport.Outcome.NOT_COMPLETED,
                    )
                ).count(),
                3,
            )
            self.assertTrue(Notification.objects.filter(recipient__username='qa_lead_north', is_read=False).exists())
            self.assertTrue(Notification.objects.filter(recipient__username='qa_lead_north', is_read=True).exists())

            # Re-run seed_qa_data -> MUST be 100% idempotent (zero new rows)
            call_command('seed_qa_data', stdout=io.StringIO())
            second_run_counts = {m.__name__: m.objects.count() for m in tracked_models}
            self.assertEqual(second_run_counts, first_run_counts)

            # list_qa_scenarios prints all scenarios and never leaks password
            out_list = io.StringIO()
            call_command('list_qa_scenarios', stdout=out_list)
            listed = out_list.getvalue()
            for sc in QA_SCENARIOS:
                self.assertIn(sc.code, listed)
                self.assertIn(sc.shift_title, listed)
            self.assertNotIn(qa_pw, listed)
            self.assertNotIn('ProdAdminPass!2026', listed)

            # Cleanup requires explicit confirmation phrase and leaves non-QA records intact
            with self.assertRaises(CommandError):
                call_command('cleanup_qa_data', confirm='WRONG')

            call_command('cleanup_qa_data', confirm='CLEANUP QA DATA', stdout=io.StringIO())
            self.assertEqual(User.objects.filter(username__startswith='qa_').count(), 0)
            self.assertEqual(Event.objects.filter(title__startswith='QA ').count(), 0)
            self.assertTrue(Event.objects.filter(pk=non_qa_event.pk).exists())
            self.assertTrue(User.objects.filter(pk=non_qa_admin.pk).exists())


class OrganizerDashboardMetricsTests(TestCase):
    """Phase 4 tests verifying accurate, strictly scoped, efficient Organizer dashboard metrics."""

    def setUp(self):
        from datetime import date, timedelta
        from django.utils import timezone
        from events.models import Event, Zone
        from shifts.models import Shift, ShiftCompletionReport, Signup

        self.Event = Event
        self.Zone = Zone
        self.Shift = Shift
        self.ShiftCompletionReport = ShiftCompletionReport
        self.Signup = Signup
        self.timedelta = timedelta
        self.date = date
        self.timezone = timezone

        self.password = 'Str0ngPass!2026'
        self.org1 = User.objects.create_user(
            username='org1_dash',
            email='org1_dash@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='org2_dash',
            email='org2_dash@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org_empty = User.objects.create_user(
            username='org_empty_dash',
            email='org_empty_dash@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.vol1 = User.objects.create_user(
            username='vol1_dash',
            email='vol1_dash@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        self.vol2 = User.objects.create_user(
            username='vol2_dash',
            email='vol2_dash@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        self.lead = User.objects.create_user(
            username='lead_dash',
            email='lead_dash@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )

    def test_dashboard_metrics_match_db_and_exclude_other_organizers(self):
        now = self.timezone.now()
        pub_event = self.Event.objects.create(
            title='Org1 Published Expo',
            location='Hall A',
            start_date=self.date(2026, 12, 1),
            end_date=self.date(2026, 12, 5),
            status=self.Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        draft_event = self.Event.objects.create(
            title='Org1 Draft Event',
            location='Hall B',
            start_date=self.date(2026, 12, 10),
            end_date=self.date(2026, 12, 11),
            status=self.Event.Status.DRAFT,
            organizer=self.org1,
        )
        zone1 = self.Zone.objects.create(event=pub_event, name='Z1', zone_lead=self.lead, created_by=self.org1)
        zone_draft = self.Zone.objects.create(event=draft_event, name='ZDraft', created_by=self.org1)

        # 1 upcoming published shift, 1 active published shift, 1 ended reported-COMPLETED shift,
        # 1 ended PARTIALLY_COMPLETED shift, 1 cancelled shift, 1 draft shift
        upcoming = self.Shift.objects.create(
            event=pub_event,
            zone=zone1,
            title='Upcoming Shift',
            start_time=now + self.timedelta(hours=4),
            end_time=now + self.timedelta(hours=8),
            capacity=5,
            status=self.Shift.Status.PUBLISHED,
            created_by=self.org1,
        )
        active = self.Shift.objects.create(
            event=pub_event,
            zone=zone1,
            title='Active Shift',
            start_time=now - self.timedelta(hours=1),
            end_time=now + self.timedelta(hours=2),
            capacity=5,
            status=self.Shift.Status.PUBLISHED,
            created_by=self.org1,
        )
        completed_shift = self.Shift.objects.create(
            event=pub_event,
            zone=zone1,
            title='Completed Reported Shift',
            start_time=now - self.timedelta(days=2),
            end_time=now - self.timedelta(days=2) + self.timedelta(hours=3),
            capacity=5,
            status=self.Shift.Status.PUBLISHED,
            created_by=self.org1,
        )
        partial_shift = self.Shift.objects.create(
            event=pub_event,
            zone=zone1,
            title='Partial Shift',
            start_time=now - self.timedelta(days=1),
            end_time=now - self.timedelta(days=1) + self.timedelta(hours=3),
            capacity=5,
            status=self.Shift.Status.PUBLISHED,
            created_by=self.org1,
        )
        self.Shift.objects.create(
            event=pub_event,
            zone=zone1,
            title='Cancelled Upcoming Shift',
            start_time=now + self.timedelta(days=2),
            end_time=now + self.timedelta(days=2, hours=3),
            capacity=4,
            status=self.Shift.Status.CANCELLED,
            cancellation_reason='Weather hold',
            created_by=self.org1,
        )
        self.Shift.objects.create(
            event=draft_event,
            zone=zone_draft,
            title='Draft Shift',
            start_time=now + self.timedelta(days=3),
            end_time=now + self.timedelta(days=3, hours=3),
            capacity=4,
            status=self.Shift.Status.DRAFT,
            created_by=self.org1,
        )

        self.ShiftCompletionReport.objects.create(
            shift=completed_shift,
            outcome=self.ShiftCompletionReport.Outcome.COMPLETED,
            submitted_by=self.lead,
        )
        self.ShiftCompletionReport.objects.create(
            shift=partial_shift,
            outcome=self.ShiftCompletionReport.Outcome.PARTIALLY_COMPLETED,
            submitted_by=self.lead,
        )

        # Signups for org1: 2 CONFIRMED, 1 PENDING, 1 REJECTED (excluded), 1 CANCELLED (excluded)
        self.Signup.objects.create(
            volunteer=self.vol1,
            shift=upcoming,
            status=self.Signup.Status.CONFIRMED,
        )
        self.Signup.objects.create(
            volunteer=self.vol2,
            shift=active,
            status=self.Signup.Status.CONFIRMED,
        )
        self.Signup.objects.create(
            volunteer=self.vol2,
            shift=upcoming,
            status=self.Signup.Status.PENDING,
        )
        self.Signup.objects.create(
            volunteer=self.vol1,
            shift=completed_shift,
            status=self.Signup.Status.REJECTED,
            reviewed_by=self.lead,
            reviewed_at=now,
            rejection_reason='Full',
        )
        self.Signup.objects.create(
            volunteer=self.vol2,
            shift=completed_shift,
            status=self.Signup.Status.CANCELLED,
            cancelled_by=self.vol2,
            cancelled_at=now,
            cancellation_reason='Withdrawn',
            cancellation_type=self.Signup.CancellationType.VOLUNTEER_WITHDRAWN,
        )

        # Noise from org2 that MUST NEVER bleed into org1's dashboard metrics
        org2_ev = self.Event.objects.create(
            title='Org2 Isolated Expo',
            location='Hall Z',
            start_date=self.date(2026, 12, 1),
            end_date=self.date(2026, 12, 5),
            status=self.Event.Status.PUBLISHED,
            organizer=self.org2,
        )
        org2_z = self.Zone.objects.create(event=org2_ev, name='Z2', created_by=self.org2)
        org2_shift = self.Shift.objects.create(
            event=org2_ev,
            zone=org2_z,
            title='Org2 Upcoming',
            start_time=now + self.timedelta(hours=5),
            end_time=now + self.timedelta(hours=8),
            capacity=10,
            status=self.Shift.Status.PUBLISHED,
            created_by=self.org2,
        )
        self.ShiftCompletionReport.objects.create(
            shift=org2_shift,
            outcome=self.ShiftCompletionReport.Outcome.COMPLETED,
            submitted_by=self.lead,
        )
        self.Signup.objects.create(
            volunteer=self.vol1,
            shift=org2_shift,
            status=self.Signup.Status.PENDING,
        )

        self.client.force_login(self.org1)
        # Warm up session registration once, then verify O(1) query boundedness:
        # (django_session + user + ActiveSessionMiddleware check + 3 aggregate queries = 6 queries)
        self.client.get(reverse('core:organizer_dashboard'))
        with self.assertNumQueries(6):
            resp = self.client.get(reverse('core:organizer_dashboard'))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['total_events_count'], 2)
        self.assertEqual(resp.context['published_events_count'], 1)
        self.assertEqual(resp.context['upcoming_shifts_count'], 1)
        self.assertEqual(resp.context['active_shifts_count'], 1)
        self.assertEqual(resp.context['completed_shifts_count'], 1)
        self.assertEqual(resp.context['confirmed_signups_count'], 2)
        self.assertEqual(resp.context['pending_signups_count'], 1)
        self.assertContains(resp, 'data-testid="organizer-metrics-grid"')

    def test_dashboard_zero_state_for_organizer_with_no_events(self):
        self.client.force_login(self.org_empty)
        resp = self.client.get(reverse('core:organizer_dashboard'))
        self.assertEqual(resp.status_code, 200)
        for key in (
            'total_events_count',
            'published_events_count',
            'upcoming_shifts_count',
            'active_shifts_count',
            'completed_shifts_count',
            'confirmed_signups_count',
            'pending_signups_count',
        ):
            self.assertEqual(resp.context[key], 0)
        self.assertContains(resp, 'No owned events yet.')

    def test_completed_shifts_metric_ignores_revisions_and_excludes_rework_requested(self):
        from shifts import selectors as shift_selectors, services as shift_services
        from shifts.models import ShiftCompletionReportReview, ShiftCompletionReportRevision

        now = self.timezone.now()
        event = self.Event.objects.create(
            title='Revision Audit Event',
            location='Main Plaza',
            start_date=self.date(2026, 12, 1),
            end_date=self.date(2026, 12, 5),
            status=self.Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        zone = self.Zone.objects.create(
            event=event,
            name='Zone Rev',
            zone_lead=self.lead,
            created_by=self.org1,
        )
        shift = self.Shift.objects.create(
            event=event,
            zone=zone,
            title='Multi-Revision Shift',
            start_time=now - self.timedelta(days=2),
            end_time=now - self.timedelta(days=2) + self.timedelta(hours=3),
            capacity=5,
            status=self.Shift.Status.PUBLISHED,
            created_by=self.org1,
        )

        # Second organizer's completed shift must remain isolated
        org2_ev = self.Event.objects.create(
            title='Org2 Isolated Revision Event',
            location='Other Pier',
            start_date=self.date(2026, 12, 1),
            end_date=self.date(2026, 12, 5),
            status=self.Event.Status.PUBLISHED,
            organizer=self.org2,
        )
        org2_z = self.Zone.objects.create(event=org2_ev, name='Org2 Z', created_by=self.org2)
        org2_shift = self.Shift.objects.create(
            event=org2_ev,
            zone=org2_z,
            title='Org2 Completed',
            start_time=now - self.timedelta(days=2),
            end_time=now - self.timedelta(days=2) + self.timedelta(hours=2),
            capacity=3,
            status=self.Shift.Status.PUBLISHED,
            created_by=self.org2,
        )
        self.ShiftCompletionReport.objects.create(
            shift=org2_shift,
            outcome=self.ShiftCompletionReport.Outcome.COMPLETED,
            review_status=self.ShiftCompletionReport.ReviewStatus.ACKNOWLEDGED,
            submitted_by=self.lead,
        )

        # v1: COMPLETED (PENDING_REVIEW) -> counts as 1
        report = shift_services.submit_shift_completion_report(
            actor=self.lead,
            shift=shift,
            outcome=self.ShiftCompletionReport.Outcome.COMPLETED,
        )
        self.assertEqual(shift_selectors.get_organizer_dashboard_metrics(self.org1)['completed_shifts_count'], 1)

        # Rework requested while wrapper still says COMPLETED -> excluded (counts as 0)
        shift_services.review_shift_completion_report(
            actor=self.org1,
            report=report,
            decision=ShiftCompletionReportReview.Decision.REVISION_REQUESTED,
            review_notes='Attach final checklist notes',
        )
        report.refresh_from_db()
        self.assertEqual(report.outcome, self.ShiftCompletionReport.Outcome.COMPLETED)
        self.assertEqual(report.review_status, self.ShiftCompletionReport.ReviewStatus.REVISION_REQUESTED)
        self.assertEqual(shift_selectors.get_organizer_dashboard_metrics(self.org1)['completed_shifts_count'], 0)

        # v2: PARTIALLY_COMPLETED -> still excluded (counts as 0)
        report = shift_services.submit_shift_completion_report(
            actor=self.lead,
            shift=shift,
            outcome=self.ShiftCompletionReport.Outcome.PARTIALLY_COMPLETED,
            summary_remarks='Pending final sweep',
        )
        self.assertEqual(shift_selectors.get_organizer_dashboard_metrics(self.org1)['completed_shifts_count'], 0)

        # Rework requested again -> v3 COMPLETED -> acknowledged -> counts as EXACTLY 1
        shift_services.review_shift_completion_report(
            actor=self.org1,
            report=report,
            decision=ShiftCompletionReportReview.Decision.REVISION_REQUESTED,
            review_notes='Final sweep done, resubmit',
        )
        report = shift_services.submit_shift_completion_report(
            actor=self.lead,
            shift=shift,
            outcome=self.ShiftCompletionReport.Outcome.COMPLETED,
        )
        shift_services.review_shift_completion_report(
            actor=self.org1,
            report=report,
            decision=ShiftCompletionReportReview.Decision.ACKNOWLEDGED,
        )
        self.assertEqual(shift_selectors.get_organizer_dashboard_metrics(self.org1)['completed_shifts_count'], 1)

        # Historical revisions & review records must remain preserved
        self.assertEqual(ShiftCompletionReportRevision.objects.filter(report=report).count(), 3)
        self.assertEqual(ShiftCompletionReportReview.objects.filter(revision__report=report).count(), 3)

    def test_upcoming_and_active_metrics_exclude_unpublished_and_cancelled_events(self):
        from shifts import selectors as shift_selectors

        now = self.timezone.now()
        pub_event = self.Event.objects.create(
            title='Live Published Event',
            location='Main Gate',
            start_date=self.date(2026, 12, 1),
            end_date=self.date(2026, 12, 10),
            status=self.Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        draft_event = self.Event.objects.create(
            title='Unpublished Draft Event',
            location='Annex',
            start_date=self.date(2026, 12, 1),
            end_date=self.date(2026, 12, 10),
            status=self.Event.Status.DRAFT,
            organizer=self.org1,
        )
        cancelled_event = self.Event.objects.create(
            title='Cancelled Event',
            location='Pier 2',
            start_date=self.date(2026, 12, 1),
            end_date=self.date(2026, 12, 10),
            status=self.Event.Status.CANCELLED,
            organizer=self.org1,
        )
        completed_event = self.Event.objects.create(
            title='Completed Past Event',
            location='Pier 3',
            start_date=self.date(2026, 11, 1),
            end_date=self.date(2026, 11, 5),
            status=self.Event.Status.COMPLETED,
            organizer=self.org1,
        )

        z_pub = self.Zone.objects.create(event=pub_event, name='ZPub', created_by=self.org1)
        z_draft = self.Zone.objects.create(event=draft_event, name='ZDraft', created_by=self.org1)
        z_cancel = self.Zone.objects.create(event=cancelled_event, name='ZCancel', created_by=self.org1)
        z_comp = self.Zone.objects.create(event=completed_event, name='ZComp', created_by=self.org1)

        # Only these 2 should count (1 upcoming, 1 active)
        self.Shift.objects.create(
            event=pub_event,
            zone=z_pub,
            title='Valid Upcoming',
            start_time=now + self.timedelta(hours=5),
            end_time=now + self.timedelta(hours=8),
            capacity=4,
            status=self.Shift.Status.PUBLISHED,
            created_by=self.org1,
        )
        self.Shift.objects.create(
            event=pub_event,
            zone=z_pub,
            title='Valid Active',
            start_time=now - self.timedelta(hours=1),
            end_time=now + self.timedelta(hours=2),
            capacity=4,
            status=self.Shift.Status.PUBLISHED,
            created_by=self.org1,
        )
        # Non-published shifts in published event -> must be excluded
        self.Shift.objects.create(
            event=pub_event,
            zone=z_pub,
            title='Draft Shift In Pub Event',
            start_time=now + self.timedelta(hours=5),
            end_time=now + self.timedelta(hours=8),
            capacity=4,
            status=self.Shift.Status.DRAFT,
            created_by=self.org1,
        )
        self.Shift.objects.create(
            event=pub_event,
            zone=z_pub,
            title='Cancelled Active Shift',
            start_time=now - self.timedelta(hours=1),
            end_time=now + self.timedelta(hours=2),
            capacity=4,
            status=self.Shift.Status.CANCELLED,
            cancellation_reason='No longer needed',
            created_by=self.org1,
        )

        # PUBLISHED shifts under DRAFT / CANCELLED / COMPLETED events -> ALL excluded
        for bad_ev, bad_zone, label in (
            (draft_event, z_draft, 'DraftEvent'),
            (cancelled_event, z_cancel, 'CancelledEvent'),
            (completed_event, z_comp, 'CompletedEvent'),
        ):
            self.Shift.objects.create(
                event=bad_ev,
                zone=bad_zone,
                title=f'{label} Upcoming Leak',
                start_time=now + self.timedelta(hours=4),
                end_time=now + self.timedelta(hours=7),
                capacity=4,
                status=self.Shift.Status.PUBLISHED,
                created_by=self.org1,
            )
            self.Shift.objects.create(
                event=bad_ev,
                zone=bad_zone,
                title=f'{label} Active Leak',
                start_time=now - self.timedelta(hours=1),
                end_time=now + self.timedelta(hours=2),
                capacity=4,
                status=self.Shift.Status.PUBLISHED,
                created_by=self.org1,
            )

        metrics = shift_selectors.get_organizer_dashboard_metrics(self.org1, now=now)
        self.assertEqual(metrics['upcoming_shifts_count'], 1)
        self.assertEqual(metrics['active_shifts_count'], 1)


class UnifiedNotificationsNavigationTests(TestCase):
    """Verify the consolidated Notifications section, shared tabs, and centre isolation."""

    ANNOUNCEMENT_URLS = {
        'ADMIN': 'events:admin_announcement_list',
        'ORGANIZER': 'events:organizer_announcement_list',
        'ZONE_LEAD': 'events:zone_lead_announcements',
        'VOLUNTEER': 'events:volunteer_announcements',
    }

    def setUp(self):
        password = 'Str0ngPass!2026'
        self.users = {}
        for role in self.ANNOUNCEMENT_URLS:
            self.users[role] = User.objects.create_user(
                username=f'nav_{role.lower()}',
                email=f'nav_{role.lower()}@example.com',
                password=password,
                role=role,
                is_email_verified=True,
            )
        self.notification = Notification.objects.create(
            recipient=self.users['VOLUNTEER'],
            notification_type=Notification.Type.SECURITY_ALERT,
            title='Account security check',
            message='A security check was logged.',
        )

    def test_sidebar_consolidates_notifications_without_announcement_entries(self):
        for role, user in self.users.items():
            self.client.force_login(user)
            resp = self.client.get(reverse('core:notification_centre'))
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'My Notifications')
            self.assertContains(resp, reverse(self.ANNOUNCEMENT_URLS[role]), count=1)
            self.assertNotContains(resp, reverse('shifts:zone_lead_notifications'))

    def test_zone_lead_sidebar_keeps_pending_requests_without_separate_notification_entries(self):
        self.client.force_login(self.users['ZONE_LEAD'])
        resp = self.client.get(reverse('core:notification_centre'))
        self.assertEqual(resp.status_code, 200)

        # Zone Lead retains the dedicated pending signup request queue entry
        self.assertContains(resp, reverse('shifts:zone_lead_request_list'), count=1)
        # Consolidated Notifications entry (shared badge element) is retained
        self.assertContains(resp, reverse('core:notification_centre'))
        self.assertContains(resp, 'data-global-notif-badge')
        # Legacy notification inbox routes are not reintroduced as sidebar entries
        self.assertNotContains(resp, reverse('shifts:zone_lead_notifications'))
        self.assertNotContains(resp, reverse('shifts:zone_lead_notifications_read_all'))
        # No separate Announcements entry: only the shared tab links to the list
        self.assertContains(resp, reverse('events:zone_lead_announcements'), count=1)

    def test_tabs_present_on_notification_and_announcement_pages(self):
        for role, user in self.users.items():
            self.client.force_login(user)
            for url_name in ('core:notification_centre', self.ANNOUNCEMENT_URLS[role]):
                resp = self.client.get(reverse(url_name))
                self.assertEqual(resp.status_code, 200, f'{role} {url_name}')
                self.assertContains(resp, 'data-notification-section-tabs')
                self.assertContains(resp, 'My Notifications')

    def test_open_and_mark_read_are_recipient_scoped(self):
        self.client.force_login(self.users['ORGANIZER'])
        self.assertEqual(
            self.client.get(reverse('core:notification_open', args=[self.notification.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('core:notification_mark_read', args=[self.notification.id])).status_code,
            403,
        )
        self.notification.refresh_from_db()
        self.assertFalse(self.notification.is_read)

    def test_mark_all_read_only_affects_the_current_recipient(self):
        other_notification = Notification.objects.create(
            recipient=self.users['ORGANIZER'],
            notification_type=Notification.Type.SECURITY_ALERT,
            title='Organizer alert',
            message='Separate recipient.',
        )
        self.client.force_login(self.users['VOLUNTEER'])
        self.client.post(reverse('core:notification_mark_all_read'))
        self.notification.refresh_from_db()
        other_notification.refresh_from_db()
        self.assertTrue(self.notification.is_read)
        self.assertFalse(other_notification.is_read)

    def test_live_summary_returns_recipient_count_and_centre_fragment(self):
        self.client.force_login(self.users['VOLUNTEER'])
        resp = self.client.get(reverse('core:live_notifications_summary'), {'view': 'centre'})
        self.assertEqual(resp.status_code, 200)
        self.assertIn('no-store', resp['Cache-Control'])
        payload = resp.json()
        self.assertEqual(payload['unread_count'], 1)
        self.assertIn('Account security check', payload['html'])

    def _create_unread_notification(self, user, title='Unread alert'):
        return Notification.objects.create(
            recipient=user,
            notification_type=Notification.Type.SECURITY_ALERT,
            title=title,
            message='Requires attention.',
        )

    def test_unverified_volunteer_has_no_bulk_mark_read_action(self):
        unverified = User.objects.create_user(
            username='nav_unverified_vol',
            email='nav_unverified_vol@example.com',
            password='Str0ngPass!2026',
            role=User.Role.VOLUNTEER,
        )
        notification = self._create_unread_notification(unverified)

        self.client.force_login(unverified)
        centre = self.client.get(reverse('core:notification_centre'))
        self.assertEqual(centre.status_code, 200)
        # No bulk-read control is rendered, and the reason is explained instead.
        self.assertNotContains(centre, 'data-mark-all-btn')
        self.assertContains(centre, 'data-mark-all-requires-verification')
        self.assertContains(centre, 'Verify your email to mark all notifications as read.')

        # The live poll must not reintroduce the control either.
        live = self.client.get(reverse('core:live_notifications_summary'), {'view': 'centre'})
        self.assertEqual(live.status_code, 200)
        self.assertNotIn('data-mark-all-btn', live.json()['html'])

        # Direct POST remains rejected by the existing backend verification policy.
        self.assertEqual(self.client.post(reverse('core:notification_mark_all_read')).status_code, 403)
        notification.refresh_from_db()
        self.assertFalse(notification.is_read)

    def test_bulk_mark_read_stays_available_for_verified_and_non_volunteer_roles(self):
        for role, user in self.users.items():
            if role != 'VOLUNTEER':
                self._create_unread_notification(user, title=f'{role} alert')
            self.client.force_login(user)
            centre = self.client.get(reverse('core:notification_centre'))
            self.assertEqual(centre.status_code, 200, role)
            self.assertContains(centre, 'data-mark-all-btn', msg_prefix=role)
            self.assertNotContains(centre, 'data-mark-all-btn disabled', msg_prefix=role)
            self.assertNotContains(centre, 'data-mark-all-requires-verification', msg_prefix=role)

        # Verified Volunteer can still bulk mark read; other recipients are untouched.
        self.client.force_login(self.users['VOLUNTEER'])
        self.assertEqual(self.client.post(reverse('core:notification_mark_all_read')).status_code, 302)
        self.notification.refresh_from_db()
        self.assertTrue(self.notification.is_read)
        # Another recipient's notification is left untouched by the bulk action.
        self.assertTrue(
            Notification.objects.filter(recipient=self.users['ORGANIZER'], is_read=False).exists()
        )

    def test_single_mark_read_unchanged_for_verified_volunteer(self):
        second = self._create_unread_notification(self.users['VOLUNTEER'], title='Second alert')
        self.client.force_login(self.users['VOLUNTEER'])
        response = self.client.post(
            reverse('core:notification_mark_read', args=[self.notification.id]),
        )
        self.assertEqual(response.status_code, 302)
        self.notification.refresh_from_db()
        second.refresh_from_db()
        self.assertTrue(self.notification.is_read)
        self.assertFalse(second.is_read)
