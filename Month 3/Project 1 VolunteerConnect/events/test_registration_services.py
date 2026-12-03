"""Stage A7.2 tests: EventRegistration workflow services, authorization, and status transitions."""
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from events import services as event_services
from events.models import Event, EventRegistration


class EventRegistrationServiceTests(TestCase):
    """Verify submit, approve, reject, cancel, ownership, and status rules for EventRegistration."""

    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_user(
            username='ers_admin',
            email='ers_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.owner_org = User.objects.create_user(
            username='ers_owner_org',
            email='ers_owner_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.other_org = User.objects.create_user(
            username='ers_other_org',
            email='ers_other_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='ers_lead',
            email='ers_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='ers_vol',
            email='ers_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.unverified_vol = User.objects.create_user(
            username='ers_unver_vol',
            email='ers_unver_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=False,
        )
        self.published_event = Event.objects.create(
            title='Harbor Restoration',
            location='Pier 4',
            start_date=self.today,
            end_date=self.today + timedelta(days=3),
            status=Event.Status.PUBLISHED,
            organizer=self.owner_org,
        )
        self.draft_event = Event.objects.create(
            title='Draft Event',
            location='Pier 9',
            start_date=self.today + timedelta(days=2),
            end_date=self.today + timedelta(days=3),
            status=Event.Status.DRAFT,
            organizer=self.owner_org,
        )

    def test_submit_duplicate_prevention_and_ineligible_user_rejection(self):
        # Non-volunteers, unverified, inactive, and deleted users cannot register
        with self.assertRaises(PermissionDenied):
            event_services.submit_event_registration(actor=self.owner_org, event=self.published_event)
        with self.assertRaises(PermissionDenied):
            event_services.submit_event_registration(actor=self.unverified_vol, event=self.published_event)

        deleted_vol = User.objects.create_user(
            username='ers_del_vol',
            email='ers_del_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            is_active=False,
            is_deleted=True,
            deleted_at=timezone.now(),
        )
        with self.assertRaises(PermissionDenied):
            event_services.submit_event_registration(actor=deleted_vol, event=self.published_event)

        # Draft event cannot accept registrations
        with self.assertRaises(ValidationError):
            event_services.submit_event_registration(actor=self.volunteer, event=self.draft_event)

        # Valid submission + duplicate PENDING prevention
        reg = event_services.submit_event_registration(actor=self.volunteer, event=self.published_event)
        self.assertEqual(reg.status, EventRegistration.Status.PENDING)
        with self.assertRaises(ValidationError):
            event_services.submit_event_registration(actor=self.volunteer, event=self.published_event)

        # Approval + duplicate APPROVED prevention
        approved = event_services.approve_event_registration(actor=self.owner_org, registration=reg)
        self.assertEqual(approved.status, EventRegistration.Status.APPROVED)
        self.assertEqual(approved.reviewed_by_id, self.owner_org.id)
        self.assertIsNotNone(approved.reviewed_at)
        with self.assertRaises(ValidationError):
            event_services.submit_event_registration(actor=self.volunteer, event=self.published_event)

    def test_approval_rejection_ownership_and_invalid_transitions(self):
        reg = event_services.submit_event_registration(actor=self.volunteer, event=self.published_event)

        # Other organizer, zone lead, and volunteer cannot approve or reject
        for bad_actor in (self.other_org, self.lead, self.volunteer):
            with self.assertRaises(PermissionDenied):
                event_services.approve_event_registration(actor=bad_actor, registration=reg)
            with self.assertRaises(PermissionDenied):
                event_services.reject_event_registration(actor=bad_actor, registration=reg, rejection_reason='No')

        # Admin can reject
        rejected = event_services.reject_event_registration(
            actor=self.admin,
            registration=reg,
            rejection_reason='Capacity full',
        )
        self.assertEqual(rejected.status, EventRegistration.Status.REJECTED)
        self.assertEqual(rejected.reviewed_by_id, self.admin.id)
        self.assertIsNotNone(rejected.reviewed_at)
        self.assertEqual(rejected.rejection_reason, 'Capacity full')

        # Invalid transitions from REJECTED
        with self.assertRaises(ValidationError):
            event_services.approve_event_registration(actor=self.admin, registration=rejected)
        with self.assertRaises(ValidationError):
            event_services.reject_event_registration(actor=self.admin, registration=rejected)
        with self.assertRaises(ValidationError):
            event_services.cancel_event_registration(actor=self.volunteer, registration=rejected)

        # Reapply after rejection -> approve -> volunteer cancel
        reg2 = event_services.submit_event_registration(actor=self.volunteer, event=self.published_event)
        approved = event_services.approve_event_registration(actor=self.owner_org, registration=reg2)
        cancelled = event_services.cancel_event_registration(actor=self.volunteer, registration=approved)
        self.assertEqual(cancelled.status, EventRegistration.Status.CANCELLED)
        self.assertGreaterEqual(
            AuditLog.objects.filter(entity_type='EventRegistration', entity_id=str(reg2.id)).count(),
            3,
        )
