"""Stage A7.1 tests: EventRegistration schema, constraints, reviewer rules, and historical protection."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from events.models import Event, EventRegistration


class EventRegistrationSchemaTests(TestCase):
    """Verify EventRegistration fields, partial uniqueness, reviewer rules, and FK behavior."""

    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_user(
            username='er_admin',
            email='er_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='er_org',
            email='er_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
        )
        self.other_organizer = User.objects.create_user(
            username='er_other_org',
            email='er_other_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
        )
        self.volunteer = User.objects.create_user(
            username='er_vol',
            email='er_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
        )
        self.event = Event.objects.create(
            title='Annual River Cleanup',
            location='Riverfront',
            start_date=self.today + timedelta(days=3),
            end_date=self.today + timedelta(days=4),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )

    def test_duplicate_active_registrations_blocked_while_historical_reapply_allowed(self):
        reg1 = EventRegistration.objects.create(
            event=self.event,
            volunteer=self.volunteer,
            status=EventRegistration.Status.PENDING,
        )

        # Duplicate PENDING blocked by unique_active_event_registration
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EventRegistration.objects.create(
                    event=self.event,
                    volunteer=self.volunteer,
                    status=EventRegistration.Status.PENDING,
                )

        # Duplicate APPROVED while PENDING exists also blocked
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EventRegistration.objects.create(
                    event=self.event,
                    volunteer=self.volunteer,
                    status=EventRegistration.Status.APPROVED,
                    reviewed_by=self.organizer,
                    reviewed_at=timezone.now(),
                )

        # Transition reg1 to REJECTED (with optional empty rejection_reason) -> new registration allowed
        reg1.status = EventRegistration.Status.REJECTED
        reg1.reviewed_by = self.organizer
        reg1.reviewed_at = timezone.now()
        reg1.save()

        reg2 = EventRegistration.objects.create(
            event=self.event,
            volunteer=self.volunteer,
            status=EventRegistration.Status.APPROVED,
            reviewed_by=self.admin,
            reviewed_at=timezone.now(),
        )

        # Second active registration alongside APPROVED is blocked
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EventRegistration.objects.create(
                    event=self.event,
                    volunteer=self.volunteer,
                    status=EventRegistration.Status.PENDING,
                )

        # Cancel reg2 -> new PENDING allowed again
        reg2.status = EventRegistration.Status.CANCELLED
        reg2.save()
        reg3 = EventRegistration.objects.create(
            event=self.event,
            volunteer=self.volunteer,
            status=EventRegistration.Status.PENDING,
        )
        self.assertEqual(EventRegistration.objects.filter(event=self.event, volunteer=self.volunteer).count(), 3)
        self.assertEqual(reg3.status, EventRegistration.Status.PENDING)

    def test_role_validation_and_historical_fk_protection(self):
        # Only VOLUNTEER can register
        with self.assertRaises(ValidationError):
            EventRegistration.objects.create(
                event=self.event,
                volunteer=self.organizer,
                status=EventRegistration.Status.PENDING,
            )

        # Other organizer cannot be recorded as reviewer
        with self.assertRaises(ValidationError):
            EventRegistration.objects.create(
                event=self.event,
                volunteer=self.volunteer,
                status=EventRegistration.Status.APPROVED,
                reviewed_by=self.other_organizer,
                reviewed_at=timezone.now(),
            )

        reg = EventRegistration.objects.create(
            event=self.event,
            volunteer=self.volunteer,
            status=EventRegistration.Status.APPROVED,
            reviewed_by=self.organizer,
            reviewed_at=timezone.now(),
        )

        # PROTECT prevents hard-deleting event or volunteer with registration history
        with self.assertRaises(ProtectedError):
            self.event.delete()
        with self.assertRaises(ProtectedError):
            self.volunteer.delete()

        # Deleting a reviewer without PROTECT children sets reviewed_by to NULL cleanly
        reviewer = User.objects.create_user(
            username='er_temp_admin',
            email='er_temp_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
        )
        reg.reviewed_by = reviewer
        reg.save()
        reviewer.delete()
        reg.refresh_from_db()
        self.assertIsNone(reg.reviewed_by)
