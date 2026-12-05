"""Tests for the redesigned Admin Governance Command Centre dashboard."""
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AccountDeletionRequest, User
from audit.services import record_audit_log
from events.models import Announcement, Event, Zone
from shifts.models import Shift, Signup


class AdminDashboardTests(TestCase):
    """Verify Admin Command Centre metrics, exclusions, queues, audit sanitization, and URLs."""

    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()

        self.admin = User.objects.create_user(
            username='dash_admin',
            email='dash_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
            is_email_verified=True,
            is_two_factor_enabled=True,
        )
        self.organizer = User.objects.create_user(
            username='dash_org',
            email='dash_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.zone_lead = User.objects.create_user(
            username='dash_lead',
            email='dash_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.vol_verified = User.objects.create_user(
            username='dash_vol_ok',
            email='dash_vol_ok@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_unverified = User.objects.create_user(
            username='dash_vol_unver',
            email='dash_vol_unver@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )
        self.vol_deleted = User.objects.create_user(
            username='deleted_user_999',
            email='deleted+999@anonymized.invalid',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_active=False,
            is_deleted=True,
        )
        self.vol_inactive = User.objects.create_user(
            username='dash_vol_inactive',
            email='dash_vol_inactive@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_active=False,
            is_deleted=False,
        )

    def test_empty_queues_and_deleted_account_exclusions(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('core:admin_dashboard'))
        self.assertEqual(resp.status_code, 200)

        # Command header & always-visible shortcuts
        self.assertContains(resp, 'Admin Governance Command Centre')
        self.assertContains(resp, 'Role: Admin')
        self.assertContains(resp, reverse('events:admin_announcement_list'))
        self.assertContains(resp, reverse('audit:admin_audit_log_list'))
        self.assertContains(resp, 'data-testid="view-full-audit-btn"')

        # Deleted & inactive accounts excluded from active-user & role metrics
        self.assertEqual(resp.context['active_users_count'], 5)
        self.assertEqual(resp.context['inactive_users_count'], 1)
        self.assertEqual(resp.context['deleted_users_count'], 1)
        self.assertEqual(resp.context['volunteer_count'], 2)
        self.assertEqual(resp.context['unverified_volunteers_count'], 1)
        self.assertEqual(resp.context['two_factor_enabled_count'], 1)

        # Meaningful empty states rendered cleanly with zero broken CSS or emojis
        self.assertContains(resp, 'data-testid="empty-deletion-queue"')
        self.assertContains(resp, 'data-testid="empty-unassigned-signup-queue"')
        self.assertContains(resp, 'data-testid="empty-governance-activity"')
        for removed_class in ('card-body', 'metric-label', 'metric-value', 'activity-feed'):
            self.assertNotContains(resp, removed_class)

    def test_priority_queues_zone_distinction_and_sanitized_governance_activity(self):
        pub_event = Event.objects.create(
            title='Harbor Cleanup',
            location='Pier 4',
            start_date=self.today + timedelta(days=1),
            end_date=self.today + timedelta(days=2),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        draft_event = Event.objects.create(
            title='Upcoming Winter Fair',
            location='Main Hall',
            start_date=self.today + timedelta(days=10),
            end_date=self.today + timedelta(days=11),
            status=Event.Status.DRAFT,
            organizer=self.organizer,
        )
        unassigned_pub_zone = Zone.objects.create(
            event=pub_event,
            name='South Pier Zone',
            zone_lead=None,
            created_by=self.organizer,
        )
        Zone.objects.create(
            event=draft_event,
            name='Draft Ticket Booth',
            zone_lead=None,
            created_by=self.organizer,
        )
        shift = Shift.objects.create(
            event=pub_event,
            zone=unassigned_pub_zone,
            title='Dawn Crate Loading',
            start_time=self.now + timedelta(hours=3),
            end_time=self.now + timedelta(hours=6),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        Announcement.objects.create(
            title='Safety Brief',
            message='Wear high-vis vests.',
            event=pub_event,
            created_by=self.organizer,
            is_active=True,
        )

        # Create 6 pending signups in unassigned published zone -> queue capped at 5
        for idx in range(6):
            vol = User.objects.create_user(
                username=f'q_vol_{idx}',
                email=f'q_vol_{idx}@example.com',
                password=self.password,
                role=User.Role.VOLUNTEER,
                is_email_verified=True,
            )
            Signup.objects.create(
                volunteer=vol,
                shift=shift,
                status=Signup.Status.PENDING,
            )

        del_req = AccountDeletionRequest.objects.create(
            requester=self.vol_unverified,
            status=AccountDeletionRequest.Status.PENDING,
            reason='No longer participating',
        )

        # Audit entries covering Shift.title, Zone.name, and Deleted User masking
        record_audit_log(
            actor=self.organizer,
            action='SHIFT_CREATED',
            entity_type='Shift',
            entity_id=shift.id,
        )
        record_audit_log(
            actor=self.organizer,
            action='ZONE_CREATED',
            entity_type='Zone',
            entity_id=unassigned_pub_zone.id,
        )
        record_audit_log(
            actor=self.vol_deleted,
            action='USER_ACCOUNT_DELETE_BLOCKED',
            entity_type='User',
            entity_id=self.vol_deleted.id,
            reason='Blocked test for deleted+999@anonymized.invalid',
            result='FAILURE',
        )

        self.client.force_login(self.admin)
        resp = self.client.get(reverse('core:admin_dashboard'))
        self.assertEqual(resp.status_code, 200)

        # Distinguish draft vs published zones lacking a Zone Lead
        self.assertEqual(resp.context['published_unassigned_zones_count'], 1)
        self.assertEqual(resp.context['draft_unassigned_zones_count'], 1)
        self.assertEqual(resp.context['total_unassigned_zones_count'], 2)
        self.assertEqual(resp.context['pending_deletion_requests_count'], 1)
        self.assertEqual(resp.context['unassigned_pending_count'], 6)

        # Queues bounded cleanly to max 5 rows and link to Admin review pages
        self.assertEqual(len(resp.context['unassigned_signup_queue']), 5)
        self.assertEqual(len(resp.context['pending_deletion_queue']), 1)
        self.assertContains(
            resp,
            reverse('accounts:admin_deletion_request_detail', args=[del_req.id]),
        )
        self.assertContains(
            resp,
            reverse('shifts:admin_signup_detail', args=[resp.context['unassigned_signup_queue'][0].id]),
        )

        # Shift.title and Zone.name resolved properly, actor rendered, and deleted user scrubbed
        self.assertContains(resp, 'Dawn Crate Loading')
        self.assertContains(resp, 'South Pier Zone (Harbor Cleanup)')
        self.assertContains(resp, 'dash_org')
        self.assertContains(resp, 'Deleted User')
        self.assertNotContains(resp, 'deleted_user_999')
        self.assertNotContains(resp, 'deleted+999@anonymized.invalid')
        self.assertContains(resp, 'data-testid="view-full-audit-btn"')

    def test_non_admin_roles_forbidden(self):
        for non_admin in (self.organizer, self.zone_lead, self.vol_verified):
            self.client.force_login(non_admin)
            self.assertEqual(self.client.get(reverse('core:admin_dashboard')).status_code, 403)
