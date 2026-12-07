"""Focused tests for Issue #9: Prevent Repeat Applications After Rejection."""
from datetime import date, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from events.models import Event, Zone
from shifts.models import (
    Notification,
    Shift,
    ShiftApplicationRestriction,
    ShiftRestrictionAcknowledgement,
    Signup,
)
from shifts import services as shift_services


class Issue9ApplicationRestrictionTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_i9', email='admin_i9@example.com',
            password=self.password, role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='org_i9', email='org_i9@example.com',
            password=self.password, role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='lead_i9', email='lead_i9@example.com',
            password=self.password, role=User.Role.ZONE_LEAD,
        )
        self.vol1 = User.objects.create_user(
            username='vol1_i9', email='vol1_i9@example.com',
            password=self.password, role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.pub_event = Event.objects.create(
            title='Published Event', location='City Hall',
            start_date=date(2026, 12, 10), end_date=date(2026, 12, 12),
            status=Event.Status.PUBLISHED, organizer=self.organizer,
        )
        self.pub_zone = Zone.objects.create(
            event=self.pub_event, name='Main Zone',
            zone_lead=self.zone_lead, created_by=self.organizer,
        )
        self.future_start = timezone.now() + timedelta(days=5)
        self.future_end = self.future_start + timedelta(hours=3)
        self.shift = Shift.objects.create(
            event=self.pub_event, zone=self.pub_zone, title='Morning Shift',
            start_time=self.future_start, end_time=self.future_end,
            capacity=2, status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    def _make_pending_signup(self, volunteer):
        return shift_services.create_signup(actor=volunteer, shift=self.shift)

    def test_normal_rejection_does_not_create_restriction_and_allows_reapplication(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Not enough experience',
            decline_future_applications=False,
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.REJECTED)
        self.assertFalse(
            ShiftApplicationRestriction.objects.filter(
                volunteer=self.vol1, shift=self.shift, active=True
            ).exists()
        )
        # Reapplication allowed
        new_signup = shift_services.create_signup(actor=self.vol1, shift=self.shift)
        self.assertEqual(new_signup.status, Signup.Status.PENDING)

    def test_permanent_rejection_creates_restriction_and_blocks_reapplication(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='No-show history',
            decline_future_applications=True,
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.REJECTED)
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        self.assertEqual(restriction.signup_id, signup.id)
        self.assertEqual(restriction.decision_maker, self.zone_lead)
        self.assertEqual(restriction.rejection_reason, 'No-show history')
        # Reapplication blocked
        with self.assertRaises(ValidationError):
            shift_services.create_signup(actor=self.vol1, shift=self.shift)

    def test_permanent_rejection_keeps_original_signup_rejected_after_reversal(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Repeated no-shows',
            decline_future_applications=True,
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        shift_services.reverse_application_restriction(
            actor=self.zone_lead, restriction=restriction,
            reversal_reason='Appeal granted',
        )
        restriction.refresh_from_db()
        self.assertFalse(restriction.active)
        self.assertEqual(restriction.removed_by, self.zone_lead)
        self.assertEqual(restriction.reversal_reason, 'Appeal granted')
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.REJECTED)
        self.assertEqual(signup.rejection_reason, 'Repeated no-shows')
        # Reapplication now allowed
        new_signup = shift_services.create_signup(actor=self.vol1, shift=self.shift)
        self.assertEqual(new_signup.status, Signup.Status.PENDING)

    def test_admin_can_reverse_cross_shift(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Reason',
            decline_future_applications=True,
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        # Admin reverses (cross-shift allowed)
        shift_services.reverse_application_restriction(
            actor=self.admin, restriction=restriction,
        )
        restriction.refresh_from_db()
        self.assertFalse(restriction.active)
        self.assertEqual(restriction.removed_by, self.admin)

    def test_zone_lead_cannot_reverse_other_zone(self):
        other_lead = User.objects.create_user(
            username='other_lead_i9', email='other_lead_i9@example.com',
            password=self.password, role=User.Role.ZONE_LEAD,
        )
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Reason',
            decline_future_applications=True,
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        with self.assertRaises(PermissionDenied):
            shift_services.reverse_application_restriction(
                actor=other_lead, restriction=restriction,
            )

    def test_volunteer_cannot_reverse(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Reason',
            decline_future_applications=True,
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        with self.assertRaises(PermissionDenied):
            shift_services.reverse_application_restriction(
                actor=self.vol1, restriction=restriction,
            )

    def test_acknowledgement_by_required_recipient(self):
        # Admin permanent rejection -> zone lead required to ack
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.admin, signup=signup,
            rejection_reason='Admin override reason',
            override_reason='Emergency override',
            decline_future_applications=True,
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        required = shift_services.get_required_restriction_ack_recipient(restriction=restriction)
        self.assertEqual(required, self.zone_lead)
        ack = ShiftRestrictionAcknowledgement.objects.get(
            restriction=restriction, recipient=self.zone_lead
        )
        self.assertFalse(ack.acknowledged)
        # Zone lead acknowledges
        result = shift_services.acknowledge_application_restriction(
            actor=self.zone_lead, restriction=restriction,
        )
        self.assertTrue(result.acknowledged)
        ack.refresh_from_db()
        self.assertTrue(ack.acknowledged)
        self.assertEqual(ack.acknowledged_by, self.zone_lead)
        # Non-required cannot ack
        with self.assertRaises(PermissionDenied):
            shift_services.acknowledge_application_restriction(
                actor=self.admin, restriction=restriction,
            )

    def test_zone_lead_permanent_rejection_requires_admin_ack(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Reason',
            decline_future_applications=True,
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        required = shift_services.get_required_restriction_ack_recipient(restriction=restriction)
        self.assertEqual(required, self.admin)

    def test_duplicate_active_restriction_prevented(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Reason',
            decline_future_applications=True,
        )
        # Creating a second active restriction for same pair should fail at DB level
        with self.assertRaises(Exception):
            ShiftApplicationRestriction.objects.create(
                volunteer=self.vol1, shift=self.shift,
                signup=signup, decision_maker=self.zone_lead,
                rejection_reason='Another', active=True,
            )

    def test_notifications_created_on_permanent_rejection(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Reason',
            decline_future_applications=True,
        )
        # Organizer notified (SHIFT_APPLICATION_RESTRICTED)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.organizer,
                notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTED,
            ).exists()
        )
        # Admin required ack (SHIFT_APPLICATION_RESTRICTION_ACKNOWLEDGEMENT_REQUIRED)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.admin,
                notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_ACKNOWLEDGEMENT_REQUIRED,
            ).exists()
        )

    def test_reversal_notifications_created(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Reason', decline_future_applications=True,
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        shift_services.reverse_application_restriction(
            actor=self.zone_lead, restriction=restriction,
        )
        # Zone Lead reversal notifies Admin and Organizer, not the acting Zone Lead
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.admin,
                notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.organizer,
                notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
            ).exists()
        )
        self.assertFalse(
            Notification.objects.filter(
                recipient=self.zone_lead,
                notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
            ).exists()
        )

    def test_admin_reversal_notifies_zone_lead_and_organizer_not_admin(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.admin, signup=signup,
            rejection_reason='Admin override reason',
            override_reason='Emergency override',
            decline_future_applications=True,
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        shift_services.reverse_application_restriction(
            actor=self.admin, restriction=restriction,
        )
        # Admin reversal notifies Zone Lead and Organizer, not the acting Admin
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.zone_lead,
                notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.organizer,
                notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
            ).exists()
        )
        self.assertFalse(
            Notification.objects.filter(
                recipient=self.admin,
                notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
            ).exists()
        )

    def test_reversal_excludes_inactive_deleted_recipients(self):
        # Make admin inactive so Zone Lead reversal has no active admin recipient
        self.admin.is_active = False
        self.admin.save()
        try:
            signup = self._make_pending_signup(self.vol1)
            shift_services.reject_signup(
                actor=self.zone_lead, signup=signup,
                rejection_reason='Reason', decline_future_applications=True,
            )
            restriction = ShiftApplicationRestriction.objects.get(
                volunteer=self.vol1, shift=self.shift, active=True
            )
            shift_services.reverse_application_restriction(
                actor=self.zone_lead, restriction=restriction,
            )
            # No active admin available → no admin notification
            self.assertFalse(
                Notification.objects.filter(
                    recipient=self.admin,
                    notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
                ).exists()
            )
            # Organizer still notified
            self.assertTrue(
                Notification.objects.filter(
                    recipient=self.organizer,
                    notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
                ).exists()
            )
        finally:
            self.admin.is_active = True
            self.admin.save()

    def test_reversal_no_duplicate_recipients(self):
        # Make organizer same as zone lead to test dedup
        self.pub_event.organizer = self.zone_lead
        self.pub_event.save()
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.admin, signup=signup,
            rejection_reason='Reason',
            override_reason='Emergency override',
            decline_future_applications=True,
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        shift_services.reverse_application_restriction(
            actor=self.admin, restriction=restriction,
        )
        # zone_lead == organizer, so only one notification for that user
        count = Notification.objects.filter(
            recipient=self.zone_lead,
            notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
        ).count()
        self.assertEqual(count, 1)
        # Restore
        self.pub_event.organizer = self.organizer
        self.pub_event.save()

    def test_admin_reversal_excludes_inactive_zone_lead(self):
        # Make zone lead inactive so Admin reversal has no active zone lead recipient
        self.zone_lead.is_active = False
        self.zone_lead.save()
        try:
            signup = self._make_pending_signup(self.vol1)
            shift_services.reject_signup(
                actor=self.admin, signup=signup,
                rejection_reason='Reason',
                override_reason='Emergency override',
                decline_future_applications=True,
            )
            restriction = ShiftApplicationRestriction.objects.get(
                volunteer=self.vol1, shift=self.shift, active=True
            )
            shift_services.reverse_application_restriction(
                actor=self.admin, restriction=restriction,
            )
            # Inactive zone lead → no zone lead notification
            self.assertFalse(
                Notification.objects.filter(
                    recipient=self.zone_lead,
                    notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
                ).exists()
            )
            # Organizer still notified
            self.assertTrue(
                Notification.objects.filter(
                    recipient=self.organizer,
                    notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
                ).exists()
            )
        finally:
            self.zone_lead.is_active = True
            self.zone_lead.save()

    def test_reversal_no_acknowledgement_created(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Reason', decline_future_applications=True,
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        ack_count_before = ShiftRestrictionAcknowledgement.objects.count()
        shift_services.reverse_application_restriction(
            actor=self.zone_lead, restriction=restriction,
        )
        ack_count_after = ShiftRestrictionAcknowledgement.objects.count()
        self.assertEqual(ack_count_before, ack_count_after)

    def test_audit_record_created_for_restriction(self):
        signup = self._make_pending_signup(self.vol1)
        shift_services.reject_signup(
            actor=self.zone_lead, signup=signup,
            rejection_reason='Reason',
            decline_future_applications=True,
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action='SHIFT_APPLICATION_RESTRICTION_CREATED',
                entity_type='ShiftApplicationRestriction',
                result='SUCCESS',
            ).exists()
        )
        restriction = ShiftApplicationRestriction.objects.get(
            volunteer=self.vol1, shift=self.shift, active=True
        )
        shift_services.reverse_application_restriction(
            actor=self.zone_lead, restriction=restriction,
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action='SHIFT_APPLICATION_RESTRICTION_REMOVED',
                entity_type='ShiftApplicationRestriction',
                result='SUCCESS',
            ).exists()
        )
