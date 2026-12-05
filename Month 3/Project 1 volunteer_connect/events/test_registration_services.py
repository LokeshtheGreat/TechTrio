"""Stage A7 redesign tests: decommissioned EventRegistration services & Signup transition hardening."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from chat import services as chat_services
from events import services as event_services
from events.models import Event, EventRegistration, Zone
from shifts import services as shift_services
from shifts.models import Shift, Signup


class SignupParticipationAndTransitionTests(TestCase):
    """Verify EventRegistration workflow removal, legacy isolation, and invalid Signup transition guards."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()
        self.organizer = User.objects.create_user(
            username='st_org',
            email='st_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='st_lead',
            email='st_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='st_vol',
            email='st_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.other_volunteer = User.objects.create_user(
            username='st_vol_other',
            email='st_vol_other@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.event = Event.objects.create(
            title='Harbor Restoration',
            location='Pier 4',
            start_date=self.today,
            end_date=self.today + timedelta(days=3),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Pier Zone',
            zone_lead=self.lead,
            created_by=self.organizer,
        )
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Morning Shift',
            start_time=self.now + timedelta(hours=2),
            end_time=self.now + timedelta(hours=5),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.other_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Afternoon Shift',
            start_time=self.now + timedelta(hours=6),
            end_time=self.now + timedelta(hours=9),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    def test_event_registration_service_entrypoints_removed_and_legacy_rows_do_not_grant_chat(self):
        for removed_name in (
            'submit_event_registration',
            'approve_event_registration',
            'reject_event_registration',
            'cancel_event_registration',
        ):
            self.assertFalse(hasattr(event_services, removed_name))

        # Historical APPROVED EventRegistration alone must NOT grant Event Chat access
        EventRegistration.objects.create(
            event=self.event,
            volunteer=self.volunteer,
            status=EventRegistration.Status.APPROVED,
            reviewed_by=self.organizer,
            reviewed_at=self.now,
        )
        self.assertFalse(chat_services.can_access_event_chat(self.volunteer, self.event))

        # Historical REJECTED EventRegistration does not block Shift Signup participation
        EventRegistration.objects.create(
            event=self.event,
            volunteer=self.other_volunteer,
            status=EventRegistration.Status.REJECTED,
            reviewed_by=self.organizer,
            reviewed_at=self.now,
            rejection_reason='Legacy rejection',
        )
        signup = shift_services.create_signup(actor=self.other_volunteer, shift=self.shift)
        self.assertFalse(chat_services.can_access_event_chat(self.other_volunteer, self.event))
        shift_services.approve_signup(actor=self.lead, signup=signup)
        self.assertTrue(chat_services.can_access_event_chat(self.other_volunteer, self.event))

    def test_invalid_signup_transitions_rejected_by_services_and_model_clean(self):
        # REJECTED -> CONFIRMED blocked in service and model.clean()
        s_rej = shift_services.create_signup(actor=self.volunteer, shift=self.shift)
        shift_services.reject_signup(actor=self.lead, signup=s_rej, rejection_reason='Full team')
        with self.assertRaises(ValidationError):
            shift_services.approve_signup(actor=self.lead, signup=s_rej)
        s_rej.status = Signup.Status.CONFIRMED
        with self.assertRaises(ValidationError):
            s_rej.clean()

        # CANCELLED -> CONFIRMED blocked in service and model.clean()
        s_can = shift_services.create_signup(actor=self.volunteer, shift=self.shift)
        shift_services.withdraw_pending_signup(actor=self.volunteer, signup=s_can)
        with self.assertRaises(ValidationError):
            shift_services.approve_signup(actor=self.lead, signup=s_can)
        s_can.status = Signup.Status.CONFIRMED
        with self.assertRaises(ValidationError):
            s_can.clean()

        # CONFIRMED -> PENDING and CONFIRMED -> REJECTED blocked in service and model.clean()
        s_conf = shift_services.create_signup(actor=self.volunteer, shift=self.shift)
        shift_services.approve_signup(actor=self.lead, signup=s_conf)
        with self.assertRaises(ValidationError):
            shift_services.withdraw_pending_signup(actor=self.volunteer, signup=s_conf)
        with self.assertRaises(ValidationError):
            shift_services.reject_signup(actor=self.lead, signup=s_conf, rejection_reason='Late reject')

        s_conf.status = Signup.Status.PENDING
        with self.assertRaises(ValidationError):
            s_conf.clean()

        s_conf.refresh_from_db()
        s_conf.status = Signup.Status.REJECTED
        s_conf.rejection_reason = 'Invalid direct reject'
        with self.assertRaises(ValidationError):
            s_conf.clean()

        # Changing volunteer or shift on persisted Signup rejected by model.clean()
        s_conf.refresh_from_db()
        s_conf.volunteer = self.other_volunteer
        with self.assertRaises(ValidationError):
            s_conf.clean()

        s_conf.refresh_from_db()
        s_conf.shift = self.other_shift
        with self.assertRaises(ValidationError):
            s_conf.clean()
