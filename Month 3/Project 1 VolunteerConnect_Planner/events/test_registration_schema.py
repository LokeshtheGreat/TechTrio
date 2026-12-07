"""Stage A7.1 archive tests: historical EventRegistration preservation and read-only Admin enforcement."""
from datetime import timedelta

from django.contrib.admin.sites import AdminSite
from django.db.models.deletion import ProtectedError
from django.test import RequestFactory, TestCase
from django.utils import timezone

from accounts.models import User
from events.admin import EventRegistrationAdmin
from events.models import Event, EventRegistration


class EventRegistrationArchiveTests(TestCase):
    """Verify legacy EventRegistration schema remains intact as a read-only historical archive."""

    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_user(
            username='er_admin',
            email='er_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_staff=True,
        )
        self.organizer = User.objects.create_user(
            username='er_org',
            email='er_org@example.com',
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

    def test_historical_event_registration_preserved_and_admin_is_read_only(self):
        reg = EventRegistration.objects.create(
            event=self.event,
            volunteer=self.volunteer,
            status=EventRegistration.Status.APPROVED,
            reviewed_by=self.organizer,
            reviewed_at=timezone.now(),
        )
        with self.assertRaises(ProtectedError):
            self.event.delete()
        with self.assertRaises(ProtectedError):
            self.volunteer.delete()

        admin_view = EventRegistrationAdmin(EventRegistration, AdminSite())
        req = RequestFactory().get('/admin/events/eventregistration/')
        req.user = self.admin
        self.assertFalse(admin_view.has_add_permission(req))
        self.assertFalse(admin_view.has_change_permission(req, reg))
        self.assertFalse(admin_view.has_delete_permission(req, reg))
        self.assertEqual(admin_view.safe_volunteer(reg), self.volunteer.display_username)
        self.assertEqual(admin_view.safe_reviewed_by(reg), self.organizer.display_username)
