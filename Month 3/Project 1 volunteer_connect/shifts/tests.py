import threading
from datetime import date, datetime, timedelta, timezone as dt_timezone
from unittest import mock

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from core.models import IdempotentSubmission
from events import services as event_services
from events.models import Announcement, Event, Zone
from shifts import services as shift_services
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
from shifts.services import assert_shift_can_confirm


class ShiftSignupAttendanceModelTests(TestCase):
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
            is_email_verified=True,
        )
        self.event1 = Event.objects.create(
            title='Event 1',
            location='Park',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            organizer=self.organizer,
        )
        self.event2 = Event.objects.create(
            title='Event 2',
            location='Center',
            start_date=date(2026, 12, 12),
            end_date=date(2026, 12, 13),
            organizer=self.organizer,
        )
        self.zone1 = Zone.objects.create(
            event=self.event1,
            name='North Gate',
            zone_lead=self.zone_lead,
            created_by=self.organizer,
        )
        self.zone2 = Zone.objects.create(
            event=self.event2,
            name='Main Hall',
            created_by=self.organizer,
        )

    def test_shift_zone_must_belong_to_shift_event(self):
        shift = Shift(
            event=self.event1,
            zone=self.zone2,
            title='Mismatched Shift',
            start_time=datetime(2026, 12, 10, 9, 0, tzinfo=dt_timezone.utc),
            end_time=datetime(2026, 12, 10, 12, 0, tzinfo=dt_timezone.utc),
            capacity=5,
            created_by=self.organizer,
        )
        with self.assertRaises(ValidationError):
            shift.save()

    def test_shift_end_time_and_capacity_constraints(self):
        bad_time = Shift(
            event=self.event1,
            zone=self.zone1,
            title='Bad Time',
            start_time=datetime(2026, 12, 10, 12, 0, tzinfo=dt_timezone.utc),
            end_time=datetime(2026, 12, 10, 12, 0, tzinfo=dt_timezone.utc),
            capacity=3,
            created_by=self.organizer,
        )
        with self.assertRaises(ValidationError):
            bad_time.save()

        bad_cap = Shift(
            event=self.event1,
            zone=self.zone1,
            title='Zero Cap',
            start_time=datetime(2026, 12, 10, 9, 0, tzinfo=dt_timezone.utc),
            end_time=datetime(2026, 12, 10, 11, 0, tzinfo=dt_timezone.utc),
            capacity=0,
            created_by=self.organizer,
        )
        with self.assertRaises(ValidationError):
            bad_cap.save()

    def test_signup_unique_constraint_and_validation_rules(self):
        shift = Shift.objects.create(
            event=self.event1,
            zone=self.zone1,
            title='Morning Desk',
            start_time=datetime(2026, 12, 10, 9, 0, tzinfo=dt_timezone.utc),
            end_time=datetime(2026, 12, 10, 12, 0, tzinfo=dt_timezone.utc),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        signup = Signup.objects.create(volunteer=self.volunteer, shift=shift)
        self.assertEqual(signup.status, Signup.Status.PENDING)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Signup.objects.create(volunteer=self.volunteer, shift=shift)

        # Volunteer cancellation requires actor & timestamp, reason optional, infers cancellation_type
        signup.status = Signup.Status.CANCELLED
        signup.cancelled_by = self.volunteer
        signup.cancelled_at = timezone.now()
        signup.save()
        self.assertEqual(signup.cancellation_reason, '')
        self.assertEqual(signup.cancellation_type, Signup.CancellationType.VOLUNTEER_CANCELLED)

        # Conditional active unique constraint allows creating a new active attempt after CANCELLED
        second_active = Signup.objects.create(volunteer=self.volunteer, shift=shift, status=Signup.Status.CONFIRMED)
        self.assertNotEqual(second_active.id, signup.id)

        # Two active attempts (CONFIRMED + PENDING) still fail at the DB constraint level
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Signup.objects.create(volunteer=self.volunteer, shift=shift, status=Signup.Status.PENDING)

    def test_attendance_requires_confirmed_signup(self):
        shift = Shift.objects.create(
            event=self.event1,
            zone=self.zone1,
            title='Afternoon Desk',
            start_time=datetime(2026, 12, 10, 13, 0, tzinfo=dt_timezone.utc),
            end_time=datetime(2026, 12, 10, 16, 0, tzinfo=dt_timezone.utc),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        signup = Signup.objects.create(volunteer=self.volunteer, shift=shift)
        attendance = Attendance(
            signup=signup,
            status=Attendance.Status.PRESENT,
            recorded_by=self.zone_lead,
        )
        with self.assertRaises(ValidationError):
            attendance.save()


class ShiftManagementViewTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.org1 = User.objects.create_user(
            username='org1_sh',
            email='org1_sh@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='org2_sh',
            email='org2_sh@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.volunteer = User.objects.create_user(
            username='vol_sh',
            email='vol_sh@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.zone_lead = User.objects.create_user(
            username='lead_sh',
            email='lead_sh@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.event1 = Event.objects.create(
            title='Spring Fair',
            location='Plaza',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 11),
            organizer=self.org1,
        )
        self.event2 = Event.objects.create(
            title='Winter Gala',
            location='Hall',
            start_date=date(2026, 12, 12),
            end_date=date(2026, 12, 13),
            organizer=self.org2,
        )
        self.zone1 = Zone.objects.create(event=self.event1, name='Booth 1', created_by=self.org1)
        self.zone2 = Zone.objects.create(event=self.event2, name='Stage 2', created_by=self.org2)

    def test_authorized_shift_create_edit_publish_and_cancel(self):
        self.client.force_login(self.org1)
        # A real browser renders the create form before submitting it; the form
        # issues a single-use submission token that the POST must carry back.
        form_resp = self.client.get(reverse('shifts:shift_create', args=[self.event1.id]))
        self.assertEqual(form_resp.status_code, 200)
        resp = self.client.post(
            reverse('shifts:shift_create', args=[self.event1.id]),
            {
                'submission_token': form_resp.context['submission_token'],
                'zone': self.zone1.id,
                'title': 'Gate Support',
                'description': 'Check badges',
                'start_time': '2026-12-10T09:00',
                'end_time': '2026-12-10T12:00',
                'capacity': 10,
                'status': Shift.Status.DRAFT,
            },
        )
        shift = Shift.objects.get(title='Gate Support')
        self.assertRedirects(resp, reverse('shifts:shift_detail', args=[shift.id]))
        self.assertEqual(shift.status, Shift.Status.DRAFT)

        edit_resp = self.client.post(
            reverse('shifts:shift_edit', args=[shift.id]),
            {
                'zone': self.zone1.id,
                'title': 'Gate Support Updated',
                'description': 'Check badges and wristbands',
                'start_time': '2026-12-10T09:30',
                'end_time': '2026-12-10T12:30',
                'capacity': 12,
            },
        )
        self.assertRedirects(edit_resp, reverse('shifts:shift_detail', args=[shift.id]))
        shift.refresh_from_db()
        self.assertEqual(shift.capacity, 12)

        pub_resp = self.client.post(reverse('shifts:shift_publish', args=[shift.id]))
        self.assertRedirects(pub_resp, reverse('shifts:shift_detail', args=[shift.id]))
        shift.refresh_from_db()
        self.assertEqual(shift.status, Shift.Status.PUBLISHED)

        # Blank cancellation reason rejected
        bad_cancel = self.client.post(
            reverse('shifts:shift_cancel', args=[shift.id]),
            {'cancellation_reason': '   '},
        )
        self.assertEqual(bad_cancel.status_code, 200)
        shift.refresh_from_db()
        self.assertEqual(shift.status, Shift.Status.PUBLISHED)

        # Valid cancellation reason succeeds and preserves metadata
        ok_cancel = self.client.post(
            reverse('shifts:shift_cancel', args=[shift.id]),
            {'cancellation_reason': 'Weather alert at North Gate'},
        )
        self.assertRedirects(ok_cancel, reverse('shifts:shift_detail', args=[shift.id]))
        shift.refresh_from_db()
        self.assertEqual(shift.status, Shift.Status.CANCELLED)
        self.assertEqual(shift.cancelled_by, self.org1)
        self.assertIsNotNone(shift.cancelled_at)
        self.assertEqual(shift.cancellation_reason, 'Weather alert at North Gate')

    def test_cross_event_zone_invalid_time_and_invalid_capacity_blocked(self):
        self.client.force_login(self.org1)

        # Cross-event zone rejected
        cross_resp = self.client.post(
            reverse('shifts:shift_create', args=[self.event1.id]),
            {
                'zone': self.zone2.id,
                'title': 'Cross Zone Shift',
                'start_time': '2026-12-10T09:00',
                'end_time': '2026-12-10T11:00',
                'capacity': 4,
                'status': Shift.Status.DRAFT,
            },
        )
        self.assertEqual(cross_resp.status_code, 200)
        self.assertFalse(Shift.objects.filter(title='Cross Zone Shift').exists())

        # Invalid time range rejected
        time_resp = self.client.post(
            reverse('shifts:shift_create', args=[self.event1.id]),
            {
                'zone': self.zone1.id,
                'title': 'Bad Time Shift',
                'start_time': '2026-12-10T12:00',
                'end_time': '2026-12-10T11:00',
                'capacity': 4,
                'status': Shift.Status.DRAFT,
            },
        )
        self.assertEqual(time_resp.status_code, 200)
        self.assertFalse(Shift.objects.filter(title='Bad Time Shift').exists())

        # Invalid capacity rejected
        cap_resp = self.client.post(
            reverse('shifts:shift_create', args=[self.event1.id]),
            {
                'zone': self.zone1.id,
                'title': 'Zero Cap Shift',
                'start_time': '2026-12-10T09:00',
                'end_time': '2026-12-10T11:00',
                'capacity': 0,
                'status': Shift.Status.DRAFT,
            },
        )
        self.assertEqual(cap_resp.status_code, 200)
        self.assertFalse(Shift.objects.filter(title='Zero Cap Shift').exists())
        self.assertFalse(AuditLog.objects.filter(action='SHIFT_CREATED').exists())

    def test_unauthorized_roles_and_other_organizer_cannot_manage_shift(self):
        shift = Shift.objects.create(
            event=self.event1,
            zone=self.zone1,
            title='Org1 Shift',
            start_time=datetime(2026, 12, 10, 9, 0, tzinfo=dt_timezone.utc),
            end_time=datetime(2026, 12, 10, 12, 0, tzinfo=dt_timezone.utc),
            capacity=5,
            created_by=self.org1,
        )

        for user in (self.volunteer, self.zone_lead):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('shifts:shift_list')).status_code, 403)
            self.assertEqual(self.client.get(reverse('shifts:shift_detail', args=[shift.id])).status_code, 403)

        self.client.force_login(self.org2)
        self.assertEqual(self.client.get(reverse('shifts:shift_detail', args=[shift.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('shifts:shift_edit', args=[shift.id])).status_code, 403)
        self.assertEqual(self.client.post(reverse('shifts:shift_publish', args=[shift.id])).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse('shifts:shift_cancel', args=[shift.id]),
                {'cancellation_reason': 'Unauthorized cancel'},
            ).status_code,
            403,
        )


class VolunteerShiftDiscoveryAndSignupTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_m4',
            email='admin_m4@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='org_m4',
            email='org_m4@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='lead_m4',
            email='lead_m4@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.vol1 = User.objects.create_user(
            username='vol1_m4',
            email='vol1_m4@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol2 = User.objects.create_user(
            username='vol2_m4',
            email='vol2_m4@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        self.pub_event = Event.objects.create(
            title='Published Relief Event',
            location='City Hall',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 12),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.draft_event = Event.objects.create(
            title='Unpublished Draft Event',
            location='Secret Annex',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 12),
            status=Event.Status.DRAFT,
            organizer=self.organizer,
        )
        self.pub_zone = Zone.objects.create(
            event=self.pub_event,
            name='Main Entrance',
            zone_lead=self.zone_lead,
            created_by=self.organizer,
        )
        self.draft_zone = Zone.objects.create(
            event=self.draft_event,
            name='Draft Zone',
            created_by=self.organizer,
        )

        self.future_start = timezone.now() + timedelta(days=5)
        self.future_end = self.future_start + timedelta(hours=3)

        self.pub_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Morning Greeter',
            description='Welcome guests',
            start_time=self.future_start,
            end_time=self.future_end,
            capacity=2,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.draft_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Hidden Draft Shift',
            start_time=self.future_start,
            end_time=self.future_end,
            capacity=5,
            status=Shift.Status.DRAFT,
            created_by=self.organizer,
        )
        self.unpub_event_shift = Shift.objects.create(
            event=self.draft_event,
            zone=self.draft_zone,
            title='Draft Event Published Shift',
            start_time=self.future_start,
            end_time=self.future_end,
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    def test_discovery_shows_only_published_shifts_under_published_events_and_supports_filters(self):
        self.client.force_login(self.vol1)
        resp = self.client.get(reverse('shifts:volunteer_shift_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Morning Greeter')
        self.assertNotContains(resp, 'Hidden Draft Shift')
        self.assertNotContains(resp, 'Draft Event Published Shift')

        # Search + filters
        filtered = self.client.get(
            reverse('shifts:volunteer_shift_list'),
            {
                'q': 'Greeter',
                'event': str(self.pub_event.id),
                'zone': str(self.pub_zone.id),
                'date': self.future_start.date().isoformat(),
                'available_only': '1',
            },
        )
        self.assertContains(filtered, 'Morning Greeter')

        empty = self.client.get(reverse('shifts:volunteer_shift_list'), {'q': 'NonExistent999'})
        self.assertContains(empty, 'No published shifts match your current criteria.')

        # Direct access to unpublished shifts or shifts in unpublished events is denied (403)
        for hidden_shift in (self.draft_shift, self.unpub_event_shift):
            self.assertEqual(
                self.client.get(reverse('shifts:volunteer_shift_detail', args=[hidden_shift.id])).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(reverse('shifts:volunteer_signup_create', args=[hidden_shift.id])).status_code,
                403,
            )

    def test_find_shift_excludes_started_ended_and_boundary_shifts(self):
        from shifts import selectors as shift_selectors

        now = timezone.now()
        future_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Later Kit Packing',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=2),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        ongoing_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Ongoing Welcome Table',
            start_time=now - timedelta(minutes=30),
            end_time=now + timedelta(minutes=30),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        ended_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Past Food Sorting',
            start_time=now - timedelta(hours=3),
            end_time=now - timedelta(hours=1),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        # end_time equals the frozen evaluation time used below, so this exercises
        # `end_time <= now` exactly instead of slightly in the past.
        boundary_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Boundary Water Station',
            start_time=now - timedelta(hours=1),
            end_time=now,
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

        self.client.force_login(self.vol1)
        # Freeze the selector's clock at the boundary shift's end_time so the
        # comparison is exact (`end_time == now`), not incidentally in the past.
        frozen_now = now
        self.assertEqual(boundary_shift.end_time, frozen_now)
        with mock.patch('shifts.selectors.timezone.now', return_value=frozen_now):
            for params in ({}, {'available_only': '1'}):
                resp = self.client.get(reverse('shifts:volunteer_shift_list'), params)
                self.assertContains(resp, future_shift.title)
                self.assertNotContains(resp, ongoing_shift.title)
                self.assertNotContains(resp, ended_shift.title)
                self.assertNotContains(resp, boundary_shift.title)

            visible_ids = {
                s.id
                for s in shift_selectors.get_discoverable_shifts_context(self.vol1, {})['shifts']
            }
            self.assertIn(future_shift.id, visible_ids)
            self.assertNotIn(ongoing_shift.id, visible_ids)
            self.assertNotIn(ended_shift.id, visible_ids)
            self.assertNotIn(boundary_shift.id, visible_ids)

            live = self.client.get(reverse('shifts:live_volunteer_shift_list'))
            self.assertContains(live, future_shift.title)
            self.assertNotContains(live, ongoing_shift.title)
            self.assertNotContains(live, ended_shift.title)
            self.assertNotContains(live, boundary_shift.title)

    def test_ended_shift_stays_in_schedule_history_and_chat_history(self):
        from chat import services as chat_services

        now = timezone.now()
        ended_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Completed Trail Cleanup',
            start_time=now - timedelta(hours=4),
            end_time=now - timedelta(hours=2),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        confirmed = Signup.objects.create(
            volunteer=self.vol1,
            shift=ended_shift,
            status=Signup.Status.CONFIRMED,
        )

        self.client.force_login(self.vol1)
        discovery = self.client.get(reverse('shifts:volunteer_shift_list'))
        self.assertNotContains(discovery, ended_shift.title)

        schedule = self.client.get(reverse('shifts:volunteer_schedule'))
        self.assertContains(schedule, ended_shift.title)

        detail = self.client.get(reverse('shifts:volunteer_shift_detail', args=[ended_shift.id]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, ended_shift.title)

        confirmed.refresh_from_db()
        self.assertEqual(confirmed.status, Signup.Status.CONFIRMED)
        self.assertFalse(Attendance.objects.filter(signup=confirmed).exists())

        self.assertTrue(chat_services.can_access_event_chat(self.vol1, self.pub_event))
        self.assertTrue(chat_services.can_access_shift_chat(self.vol1, ended_shift))
        self.assertFalse(chat_services.is_shift_chat_open(ended_shift))

    def test_non_volunteer_roles_denied_and_anonymous_redirected(self):
        vol_urls = [
            reverse('shifts:volunteer_shift_list'),
            reverse('shifts:volunteer_shift_detail', args=[self.pub_shift.id]),
            reverse('shifts:volunteer_schedule'),
            reverse('shifts:live_volunteer_shift_list'),
        ]
        for url in vol_urls:
            anon = self.client.get(url)
            self.assertEqual(anon.status_code, 302)
            self.assertIn(reverse('accounts:login'), anon.headers['Location'])

        for role_user in (self.admin, self.organizer, self.zone_lead):
            self.client.force_login(role_user)
            for url in vol_urls:
                self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(
                self.client.post(reverse('shifts:volunteer_signup_create', args=[self.pub_shift.id])).status_code,
                403,
            )

    def test_signup_creation_starts_pending_ignores_tampering_and_blocks_duplicates(self):
        self.client.force_login(self.vol1)
        resp = self.client.post(
            reverse('shifts:volunteer_signup_create', args=[self.pub_shift.id]),
            {'notes': 'Happy to help', 'status': Signup.Status.CONFIRMED},
        )
        self.assertRedirects(resp, reverse('shifts:volunteer_schedule'))

        signup = Signup.objects.get(volunteer=self.vol1, shift=self.pub_shift)
        self.assertEqual(signup.status, Signup.Status.PENDING)
        self.assertEqual(signup.notes, 'Happy to help')

        log = AuditLog.objects.get(entity_type='Signup', entity_id=str(signup.id), action='SIGNUP_CREATED')
        self.assertEqual(log.actor, self.vol1)
        self.assertEqual(log.result, AuditLog.Result.SUCCESS)
        self.assertEqual(log.new_state['status'], Signup.Status.PENDING)

        # Duplicate signup rejected cleanly
        dup_resp = self.client.post(
            reverse('shifts:volunteer_signup_create', args=[self.pub_shift.id]),
            {'notes': 'Second try'},
            follow=True,
        )
        self.assertContains(dup_resp, 'already have a pending signup')
        self.assertEqual(Signup.objects.filter(volunteer=self.vol1, shift=self.pub_shift).count(), 1)

    def test_pending_signups_do_not_consume_capacity_and_full_shifts_reject_requests(self):
        # Set capacity=1 on a shift
        tight_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Single Spot Shift',
            start_time=self.future_start + timedelta(days=1),
            end_time=self.future_end + timedelta(days=1),
            capacity=1,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

        # Two volunteers can both submit PENDING requests while confirmed_count == 0
        self.client.force_login(self.vol1)
        self.client.post(reverse('shifts:volunteer_signup_create', args=[tight_shift.id]))
        self.client.force_login(self.vol2)
        self.client.post(reverse('shifts:volunteer_signup_create', args=[tight_shift.id]))
        self.assertEqual(Signup.objects.filter(shift=tight_shift, status=Signup.Status.PENDING).count(), 2)

        # Confirm vol1 -> capacity (1) is now full
        s1 = Signup.objects.get(volunteer=self.vol1, shift=tight_shift)
        s1.status = Signup.Status.CONFIRMED
        s1.save()

        # Third volunteer cannot submit a request when shift is already full
        vol3 = User.objects.create_user(
            username='vol3_m4',
            email='vol3_m4@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.client.force_login(vol3)
        full_resp = self.client.post(
            reverse('shifts:volunteer_signup_create', args=[tight_shift.id]),
            follow=True,
        )
        self.assertContains(full_resp, 'full capacity')
        self.assertFalse(Signup.objects.filter(volunteer=vol3, shift=tight_shift).exists())

        # Confirmation guard also rejects confirming vol2 when full
        with self.assertRaises(ValidationError):
            assert_shift_can_confirm(locked_shift=tight_shift, locked_volunteer=self.vol2)

        # Organizer cannot reduce shift capacity below confirmed_count (1)
        self.client.force_login(self.organizer)
        tight_shift_two = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Two Spot Shift',
            start_time=self.future_start + timedelta(days=2),
            end_time=self.future_end + timedelta(days=2),
            capacity=2,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        Signup.objects.create(volunteer=self.vol1, shift=tight_shift_two, status=Signup.Status.CONFIRMED)
        Signup.objects.create(volunteer=self.vol2, shift=tight_shift_two, status=Signup.Status.CONFIRMED)

        reduce_resp = self.client.post(
            reverse('shifts:shift_edit', args=[tight_shift_two.id]),
            {
                'zone': self.pub_zone.id,
                'title': 'Two Spot Shift',
                'start_time': timezone.localtime(tight_shift_two.start_time).strftime('%Y-%m-%dT%H:%M'),
                'end_time': timezone.localtime(tight_shift_two.end_time).strftime('%Y-%m-%dT%H:%M'),
                'capacity': 1,
            },
        )
        self.assertEqual(reduce_resp.status_code, 200)
        tight_shift_two.refresh_from_db()
        self.assertEqual(tight_shift_two.capacity, 2)

    def test_confirmed_overlap_blocked_and_adjacent_shifts_allowed(self):
        # Confirm vol1 on self.pub_shift [future_start, future_end)
        Signup.objects.create(volunteer=self.vol1, shift=self.pub_shift, status=Signup.Status.CONFIRMED)

        overlapping_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Overlapping Shift',
            start_time=self.future_start + timedelta(hours=1),
            end_time=self.future_end + timedelta(hours=1),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        adjacent_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Adjacent Shift',
            start_time=self.future_end,
            end_time=self.future_end + timedelta(hours=2),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

        self.client.force_login(self.vol1)
        overlap_resp = self.client.post(
            reverse('shifts:volunteer_signup_create', args=[overlapping_shift.id]),
            follow=True,
        )
        self.assertContains(overlap_resp, 'Schedule conflict')
        self.assertFalse(Signup.objects.filter(volunteer=self.vol1, shift=overlapping_shift).exists())

        with self.assertRaises(ValidationError):
            assert_shift_can_confirm(locked_shift=overlapping_shift, locked_volunteer=self.vol1)

        # Adjacent shift starting exactly at future_end succeeds
        adj_resp = self.client.post(
            reverse('shifts:volunteer_signup_create', args=[adjacent_shift.id]),
        )
        self.assertRedirects(adj_resp, reverse('shifts:volunteer_schedule'))
        self.assertTrue(
            Signup.objects.filter(volunteer=self.vol1, shift=adjacent_shift, status=Signup.Status.PENDING).exists()
        )

    def test_withdraw_pending_and_cancel_confirmed_before_start_and_no_reapply(self):
        self.client.force_login(self.vol1)
        self.client.post(reverse('shifts:volunteer_signup_create', args=[self.pub_shift.id]))
        signup = Signup.objects.get(volunteer=self.vol1, shift=self.pub_shift)

        # vol2 cannot withdraw vol1's signup
        self.client.force_login(self.vol2)
        self.assertEqual(
            self.client.post(reverse('shifts:volunteer_signup_withdraw', args=[signup.id])).status_code,
            403,
        )

        # vol1 withdraws PENDING without supplying a reason
        self.client.force_login(self.vol1)
        w_resp = self.client.post(reverse('shifts:volunteer_signup_withdraw', args=[signup.id]))
        self.assertRedirects(w_resp, reverse('shifts:volunteer_schedule'))
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CANCELLED)
        self.assertEqual(signup.cancelled_by, self.vol1)
        self.assertIsNotNone(signup.cancelled_at)
        self.assertEqual(signup.cancellation_reason, '')
        self.assertTrue(
            AuditLog.objects.filter(entity_type='Signup', entity_id=str(signup.id), action='SIGNUP_WITHDRAWN').exists()
        )

        # Reapplication after withdrawal creates a new PENDING attempt while preserving history
        reapply_resp = self.client.post(
            reverse('shifts:volunteer_signup_create', args=[self.pub_shift.id]),
            {'notes': 'Second attempt after withdrawal'},
        )
        self.assertRedirects(reapply_resp, reverse('shifts:volunteer_schedule'))
        self.assertEqual(Signup.objects.filter(volunteer=self.vol1, shift=self.pub_shift).count(), 2)
        self.assertTrue(
            Signup.objects.filter(
                volunteer=self.vol1,
                shift=self.pub_shift,
                status=Signup.Status.PENDING,
                notes='Second attempt after withdrawal',
            ).exists()
        )

        # CONFIRMED cancellation before start_time succeeds without reason & frees seat
        future_shift2 = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Cancellable Future Shift',
            start_time=self.future_start + timedelta(days=3),
            end_time=self.future_end + timedelta(days=3),
            capacity=1,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        s2 = Signup.objects.create(volunteer=self.vol1, shift=future_shift2, status=Signup.Status.CONFIRMED)
        c_resp = self.client.post(reverse('shifts:volunteer_signup_cancel', args=[s2.id]))
        self.assertRedirects(c_resp, reverse('shifts:volunteer_schedule'))
        s2.refresh_from_db()
        self.assertEqual(s2.status, Signup.Status.CANCELLED)
        self.assertTrue(
            AuditLog.objects.filter(
                entity_type='Signup',
                entity_id=str(s2.id),
                action='SIGNUP_CANCELLED_BY_VOLUNTEER',
            ).exists()
        )

        # Seat is now freed so vol2 can request future_shift2
        self.client.force_login(self.vol2)
        self.assertEqual(
            self.client.post(reverse('shifts:volunteer_signup_create', args=[future_shift2.id])).status_code,
            302,
        )

        # CONFIRMED cancellation at/after shift start_time is blocked
        started_shift = Shift.objects.create(
            event=self.pub_event,
            zone=self.pub_zone,
            title='Already Started Shift',
            start_time=timezone.now() - timedelta(minutes=30),
            end_time=timezone.now() + timedelta(hours=2),
            capacity=2,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        s_started = Signup.objects.create(
            volunteer=self.vol1,
            shift=started_shift,
            status=Signup.Status.CONFIRMED,
        )
        self.client.force_login(self.vol1)
        late_resp = self.client.post(
            reverse('shifts:volunteer_signup_cancel', args=[s_started.id]),
            follow=True,
        )
        self.assertContains(late_resp, 'before the shift start time')
        s_started.refresh_from_db()
        self.assertEqual(s_started.status, Signup.Status.CONFIRMED)

    def test_shift_cancellation_cascades_signups_creates_announcement_and_audits_atomically(self):
        s_pending = Signup.objects.create(volunteer=self.vol1, shift=self.pub_shift, status=Signup.Status.PENDING)
        s_confirmed = Signup.objects.create(volunteer=self.vol2, shift=self.pub_shift, status=Signup.Status.CONFIRMED)
        vol3 = User.objects.create_user(
            username='vol3_casc',
            email='vol3_casc@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        s_rejected = Signup.objects.create(
            volunteer=vol3,
            shift=self.pub_shift,
            status=Signup.Status.REJECTED,
            rejection_reason='Prior mismatch',
        )

        self.client.force_login(self.organizer)
        resp = self.client.post(
            reverse('shifts:shift_cancel', args=[self.pub_shift.id]),
            {'cancellation_reason': 'Venue maintenance closure'},
        )
        self.assertRedirects(resp, reverse('shifts:shift_detail', args=[self.pub_shift.id]))

        self.pub_shift.refresh_from_db()
        s_pending.refresh_from_db()
        s_confirmed.refresh_from_db()
        s_rejected.refresh_from_db()

        self.assertEqual(self.pub_shift.status, Shift.Status.CANCELLED)
        for affected in (s_pending, s_confirmed):
            self.assertEqual(affected.status, Signup.Status.CANCELLED)
            self.assertEqual(affected.cancelled_by, self.organizer)
            self.assertIsNotNone(affected.cancelled_at)
            self.assertEqual(affected.cancellation_reason, 'Venue maintenance closure')

        # Already rejected signup remains untouched
        self.assertEqual(s_rejected.status, Signup.Status.REJECTED)

        # System-generated event Announcement created
        announcement = Announcement.objects.filter(
            event=self.pub_event,
            is_system_generated=True,
        ).first()
        self.assertIsNotNone(announcement)
        self.assertIn('Morning Greeter', announcement.title)
        self.assertIn('Venue maintenance closure', announcement.message)

        # Audit logs created for shift, both cascaded signups, and announcement
        self.assertTrue(
            AuditLog.objects.filter(
                entity_type='Shift',
                entity_id=str(self.pub_shift.id),
                action='SHIFT_CANCELLED',
                reason='Venue maintenance closure',
            ).exists()
        )
        self.assertEqual(
            AuditLog.objects.filter(
                action='SIGNUP_CANCELLED_BY_SHIFT',
                reason='Venue maintenance closure',
            ).count(),
            2,
        )
        self.assertTrue(
            AuditLog.objects.filter(
                entity_type='Announcement',
                entity_id=str(announcement.id),
                action='ANNOUNCEMENT_CREATED',
            ).exists()
        )


class ZoneLeadAndAdminWorkflowTests(TestCase):
    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_m5',
            email='admin_m5@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='org_m5',
            email='org_m5@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead_a = User.objects.create_user(
            username='lead_a_m5',
            email='lead_a_m5@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead_b = User.objects.create_user(
            username='lead_b_m5',
            email='lead_b_m5@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.vol1 = User.objects.create_user(
            username='vol_secret_alpha',
            email='vol_alpha_private@example.com',
            phone='555-0199',
            skills_bio='First aid and crowd marshalling',
            first_name='Alice',
            last_name='Volunteer',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol2 = User.objects.create_user(
            username='vol_secret_beta',
            email='vol_beta_private@example.com',
            phone='555-0299',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        self.event = Event.objects.create(
            title='City Marathon',
            location='Civic Plaza',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 12),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone_a = Zone.objects.create(
            event=self.event,
            name='Zone Alpha',
            zone_lead=self.lead_a,
            created_by=self.organizer,
        )
        self.zone_b = Zone.objects.create(
            event=self.event,
            name='Zone Beta',
            zone_lead=self.lead_b,
            created_by=self.organizer,
        )
        self.zone_unassigned = Zone.objects.create(
            event=self.event,
            name='Zone Gamma Unassigned',
            zone_lead=None,
            created_by=self.organizer,
        )

        self.future_start = timezone.now() + timedelta(days=4)
        self.future_end = self.future_start + timedelta(hours=3)

        self.shift_a = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Water Station A',
            start_time=self.future_start,
            end_time=self.future_end,
            capacity=2,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.shift_b = Shift.objects.create(
            event=self.event,
            zone=self.zone_b,
            title='Finish Line B',
            start_time=self.future_start + timedelta(days=1),
            end_time=self.future_end + timedelta(days=1),
            capacity=2,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.shift_unassigned = Shift.objects.create(
            event=self.event,
            zone=self.zone_unassigned,
            title='Unassigned Zone Shift',
            start_time=self.future_start + timedelta(days=2),
            end_time=self.future_end + timedelta(days=2),
            capacity=2,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    def test_permission_boundaries_and_cross_zone_isolation(self):
        signup_b = shift_services.create_signup(actor=self.vol1, shift=self.shift_b)
        notif_b = Notification.objects.get(recipient=self.lead_b, signup=signup_b)

        # Volunteer & Organizer denied (403) across Admin & Zone Lead M5 endpoints
        for denied_user in (self.vol1, self.organizer):
            self.client.force_login(denied_user)
            for url in (
                reverse('shifts:admin_pending_requests'),
                reverse('shifts:admin_signup_detail', args=[signup_b.id]),
                reverse('shifts:live_admin_pending_requests'),
                reverse('shifts:zone_lead_notifications'),
                reverse('shifts:zone_lead_request_list'),
                reverse('shifts:zone_lead_signup_detail', args=[signup_b.id]),
                reverse('shifts:zone_lead_attendance_list'),
                reverse('shifts:live_zone_lead_requests'),
            ):
                self.assertEqual(self.client.get(url).status_code, 403)

        # Zone Lead A cannot access Zone Lead B's signup detail, review, attendance, or notifications
        self.client.force_login(self.lead_a)
        self.assertEqual(
            self.client.get(reverse('shifts:zone_lead_signup_detail', args=[signup_b.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('shifts:zone_lead_signup_approve', args=[signup_b.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse('shifts:zone_lead_signup_reject', args=[signup_b.id]),
                {'rejection_reason': 'Cross zone'},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse('shifts:zone_lead_attendance_record', args=[signup_b.id]),
                {'status': Attendance.Status.PRESENT},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('shifts:zone_lead_notification_read', args=[notif_b.id])).status_code,
            403,
        )
        # Zone Lead cannot access Admin global pending requests or emergency override endpoints
        self.assertEqual(self.client.get(reverse('shifts:admin_pending_requests')).status_code, 403)
        self.assertEqual(
            self.client.get(reverse('shifts:admin_signup_detail', args=[signup_b.id])).status_code,
            403,
        )

    def test_notification_creation_privacy_unassigned_zone_and_mark_read(self):
        signup_a = shift_services.create_signup(
            actor=self.vol1,
            shift=self.shift_a,
            notes='Private arrival note for volunteer',
        )
        notif = Notification.objects.get(recipient=self.lead_a, signup=signup_a)
        self.assertFalse(notif.is_read)
        self.assertTrue(notif.is_actionable)

        # Strict Notification privacy: no volunteer email, phone, skills_bio, notes, or username persisted
        combined_text = f'{notif.title} {notif.message}'
        for forbidden in (
            self.vol1.email,
            self.vol1.phone,
            self.vol1.skills_bio,
            self.vol1.username,
            'Private arrival note',
        ):
            self.assertNotIn(forbidden, combined_text)
        self.assertIn(self.shift_a.title, combined_text)
        self.assertIn(self.zone_a.name, combined_text)
        self.assertIn(self.event.title, combined_text)

        # Unassigned zone signup creates no Zone Lead notification, but Admin sees it
        signup_unassigned = shift_services.create_signup(actor=self.vol2, shift=self.shift_unassigned)
        self.assertFalse(Notification.objects.filter(signup=signup_unassigned).exists())

        self.client.force_login(self.admin)
        admin_resp = self.client.get(reverse('shifts:admin_pending_requests'), {'lead_status': 'unassigned'})
        self.assertEqual(admin_resp.status_code, 200)
        self.assertContains(admin_resp, self.shift_unassigned.title)
        self.assertContains(admin_resp, 'Unassigned')

        # Legacy inbox route redirects to the unified centre's signup filter
        signup_a2 = shift_services.create_signup(actor=self.vol2, shift=self.shift_a)
        self.client.force_login(self.lead_a)
        inbox_resp = self.client.get(reverse('shifts:zone_lead_notifications'))
        self.assertRedirects(
            inbox_resp,
            f"{reverse('core:notification_centre')}?category=signups",
            fetch_redirect_response=False,
        )
        centre_resp = self.client.get(reverse('core:notification_centre'), {'category': 'signups'})
        self.assertEqual(centre_resp.status_code, 200)
        self.assertContains(centre_resp, self.shift_a.title)
        self.assertContains(centre_resp, 'Mark All Read')

        self.client.post(reverse('shifts:zone_lead_notification_read', args=[notif.id]))
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)
        self.assertIsNotNone(notif.read_at)

        self.client.post(reverse('shifts:zone_lead_notifications_read_all'))
        self.assertEqual(Notification.objects.filter(recipient=self.lead_a, is_read=False).count(), 0)
        self.assertTrue(Notification.objects.filter(recipient=self.lead_a, signup=signup_a2, is_read=True).exists())

    def test_zone_lead_reassignment_reactivation_and_privacy_after_removal(self):
        # One PENDING signup and one withdrawn signup in Zone A
        pending_signup = shift_services.create_signup(actor=self.vol1, shift=self.shift_a)
        withdrawn_signup = shift_services.create_signup(actor=self.vol2, shift=self.shift_a)
        shift_services.withdraw_pending_signup(actor=self.vol2, signup=withdrawn_signup)

        notif_lead_a = Notification.objects.get(recipient=self.lead_a, signup=pending_signup)
        shift_services.mark_notification_read(actor=self.lead_a, notification=notif_lead_a)

        # Reassign Zone A: remove Lead A -> assign free Lead C
        lead_c = User.objects.create_user(
            username='lead_c_m5',
            email='lead_c_m5@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        event_services.assign_zone_lead(
            actor=self.organizer,
            zone=self.zone_a,
            zone_lead=lead_c,
            reason='Shift rotation',
        )

        # Lead A notification is resolved; Lead C gets notification ONLY for PENDING signup (not withdrawn)
        notif_lead_a.refresh_from_db()
        self.assertFalse(notif_lead_a.is_actionable)
        self.assertIsNotNone(notif_lead_a.resolved_at)
        self.assertEqual(Notification.objects.filter(recipient=lead_c, signup=pending_signup, is_actionable=True).count(), 1)
        self.assertFalse(Notification.objects.filter(recipient=lead_c, signup=withdrawn_signup).exists())

        # Lead A's notification history stays privacy-safe without a request-detail link; direct URL gives 403
        self.client.force_login(self.lead_a)
        lead_a_inbox = self.client.get(reverse('shifts:zone_lead_notifications'), follow=True)
        self.assertEqual(lead_a_inbox.status_code, 200)
        self.assertContains(lead_a_inbox, self.shift_a.title)
        self.assertNotContains(lead_a_inbox, self.vol1.email)
        self.assertNotContains(lead_a_inbox, self.vol1.phone)
        self.assertNotContains(lead_a_inbox, self.vol1.username)
        self.assertNotContains(
            lead_a_inbox,
            reverse('shifts:zone_lead_signup_detail', args=[pending_signup.id]),
        )
        self.assertEqual(
            self.client.get(reverse('shifts:zone_lead_signup_detail', args=[pending_signup.id])).status_code,
            403,
        )

        # Reassign Zone A back to Lead A while pending_signup is STILL PENDING -> reactivates existing row
        event_services.assign_zone_lead(
            actor=self.organizer,
            zone=self.zone_a,
            zone_lead=self.lead_a,
            reason='Restored lead',
        )
        self.assertEqual(
            Notification.objects.filter(recipient=self.lead_a, signup=pending_signup).count(),
            1,
        )
        notif_lead_a.refresh_from_db()
        self.assertTrue(notif_lead_a.is_actionable)
        self.assertFalse(notif_lead_a.is_read)
        self.assertIsNone(notif_lead_a.read_at)
        self.assertIsNone(notif_lead_a.resolved_at)
        self.assertEqual(notif_lead_a.resolved_reason, '')
        self.assertEqual(
            Notification.objects.filter(signup=pending_signup, is_actionable=True).count(),
            1,
        )

    def test_notification_sync_on_zone_move_withdrawal_and_shift_cancel(self):
        # 1. Shift zone reassignment resolves old Lead notification and creates new Lead notification
        s1 = shift_services.create_signup(actor=self.vol1, shift=self.shift_a)
        n1 = Notification.objects.get(recipient=self.lead_a, signup=s1)
        self.assertTrue(n1.is_actionable)
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_a,
            data={
                'zone': self.zone_b,
                'title': self.shift_a.title,
                'description': self.shift_a.description,
                'start_time': self.shift_a.start_time,
                'end_time': self.shift_a.end_time,
                'capacity': self.shift_a.capacity,
            },
        )
        n1.refresh_from_db()
        self.assertFalse(n1.is_actionable)
        self.assertTrue(Notification.objects.filter(recipient=self.lead_b, signup=s1, is_actionable=True).exists())

        # 2. Volunteer withdrawal resolves active notification
        shift_services.withdraw_pending_signup(actor=self.vol1, signup=s1)
        notif_b = Notification.objects.get(recipient=self.lead_b, signup=s1)
        self.assertFalse(notif_b.is_actionable)
        self.assertEqual(notif_b.resolved_reason, 'Withdrawn by volunteer')

        # 3. Shift cancellation resolves active notification
        s2 = shift_services.create_signup(actor=self.vol2, shift=self.shift_b)
        notif_b2 = Notification.objects.get(recipient=self.lead_b, signup=s2)
        self.assertTrue(notif_b2.is_actionable)
        shift_services.cancel_shift(actor=self.organizer, shift=self.shift_b, reason='Weather closure')
        notif_b2.refresh_from_db()
        self.assertFalse(notif_b2.is_actionable)
        self.assertEqual(notif_b2.resolved_reason, 'Shift cancelled')

    def test_event_terminal_transition_resolves_pending_signup_notifications(self):
        s1 = shift_services.create_signup(actor=self.vol1, shift=self.shift_a)
        n1 = Notification.objects.get(recipient=self.lead_a, signup=s1)
        self.assertTrue(n1.is_actionable)

        updated = event_services.update_event_status(
            actor=self.organizer,
            event=self.event,
            new_status=Event.Status.CANCELLED,
        )
        self.assertEqual(updated.status, Event.Status.CANCELLED)

        n1.refresh_from_db()
        self.assertFalse(n1.is_actionable)
        self.assertIsNotNone(n1.resolved_at)

    def test_zone_lead_and_admin_override_approve_reject_and_audit(self):
        s_ok = shift_services.create_signup(actor=self.vol1, shift=self.shift_a)
        s_rej = shift_services.create_signup(actor=self.vol2, shift=self.shift_a)

        # Zone Lead reject without reason fails
        self.client.force_login(self.lead_a)
        reject_page = self.client.get(reverse('shifts:zone_lead_signup_detail', args=[s_rej.id]))
        self.assertContains(reject_page, 'data-confirm="Reject ')
        bad_rej = self.client.post(
            reverse('shifts:zone_lead_signup_reject', args=[s_rej.id]),
            {'rejection_reason': '   '},
            follow=True,
        )
        self.assertContains(bad_rej, 'non-empty rejection reason is required')
        s_rej.refresh_from_db()
        self.assertEqual(s_rej.status, Signup.Status.PENDING)

        # Zone Lead approve s_ok
        ok_app = self.client.post(reverse('shifts:zone_lead_signup_approve', args=[s_ok.id]))
        self.assertRedirects(ok_app, reverse('shifts:zone_lead_signup_detail', args=[s_ok.id]))
        s_ok.refresh_from_db()
        self.assertEqual(s_ok.status, Signup.Status.CONFIRMED)
        self.assertEqual(s_ok.reviewed_by, self.lead_a)
        self.assertIsNotNone(s_ok.reviewed_at)
        self.assertFalse(Notification.objects.get(recipient=self.lead_a, signup=s_ok).is_actionable)
        self.assertTrue(AuditLog.objects.filter(action='SIGNUP_APPROVED', entity_id=str(s_ok.id), result='SUCCESS').exists())

        # Zone Lead reject s_rej with reason
        self.client.post(
            reverse('shifts:zone_lead_signup_reject', args=[s_rej.id]),
            {'rejection_reason': 'Missing check-in training'},
        )
        s_rej.refresh_from_db()
        self.assertEqual(s_rej.status, Signup.Status.REJECTED)
        self.assertEqual(s_rej.rejection_reason, 'Missing check-in training')
        self.assertTrue(
            AuditLog.objects.filter(
                action='SIGNUP_REJECTED',
                entity_id=str(s_rej.id),
                reason='Missing check-in training',
                result='SUCCESS',
            ).exists()
        )

        # Admin emergency override approve/reject on unassigned zone (mandatory reason, rules still enforced)
        s_unassigned = shift_services.create_signup(actor=self.vol2, shift=self.shift_unassigned)
        self.client.force_login(self.admin)
        admin_reject_page = self.client.get(
            reverse('shifts:admin_signup_detail', args=[s_unassigned.id])
        )
        self.assertContains(admin_reject_page, 'data-confirm="Emergency-reject ')

        # Missing override reason blocked
        no_reason = self.client.post(
            reverse('shifts:admin_signup_approve', args=[s_unassigned.id]),
            {'override_reason': '  '},
            follow=True,
        )
        self.assertContains(no_reason, 'override reason is required')
        s_unassigned.refresh_from_db()
        self.assertEqual(s_unassigned.status, Signup.Status.PENDING)

        # Valid emergency approve succeeds
        self.client.post(
            reverse('shifts:admin_signup_approve', args=[s_unassigned.id]),
            {'override_reason': 'Zone Lead unavailable before race start'},
        )
        s_unassigned.refresh_from_db()
        self.assertEqual(s_unassigned.status, Signup.Status.CONFIRMED)
        self.assertEqual(s_unassigned.reviewed_by, self.admin)
        self.assertTrue(
            AuditLog.objects.filter(
                action='ADMIN_OVERRIDE_SIGNUP_APPROVED',
                entity_id=str(s_unassigned.id),
                reason='Zone Lead unavailable before race start',
                result='SUCCESS',
            ).exists()
        )

        # Admin cannot bypass overlap rules even with emergency override, and FAILURE log survives rollback
        overlapping_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone_unassigned,
            title='Overlapping Unassigned Shift',
            start_time=self.shift_unassigned.start_time + timedelta(hours=1),
            end_time=self.shift_unassigned.end_time + timedelta(hours=1),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        s_conflict = Signup.objects.create(
            volunteer=self.vol2,
            shift=overlapping_shift,
            status=Signup.Status.PENDING,
        )
        conflict_resp = self.client.post(
            reverse('shifts:admin_signup_approve', args=[s_conflict.id]),
            {'override_reason': 'Urgent cover needed'},
            follow=True,
        )
        self.assertContains(conflict_resp, 'Schedule conflict')
        s_conflict.refresh_from_db()
        self.assertEqual(s_conflict.status, Signup.Status.PENDING)
        self.assertTrue(
            AuditLog.objects.filter(
                action='ADMIN_OVERRIDE_SIGNUP_APPROVED',
                entity_id=str(s_conflict.id),
                result='FAILURE',
            ).exists()
        )

    def test_confirmed_roster_and_attendance_workflows(self):
        s_conf = shift_services.create_signup(actor=self.vol1, shift=self.shift_a)
        s_pend = shift_services.create_signup(actor=self.vol2, shift=self.shift_a)
        shift_services.approve_signup(actor=self.lead_a, signup=s_conf)

        # Roster shows CONFIRMED only (s_conf), not PENDING (s_pend)
        self.client.force_login(self.lead_a)
        roster_resp = self.client.get(reverse('shifts:zone_lead_attendance_list'))
        self.assertEqual(roster_resp.status_code, 200)
        self.assertContains(roster_resp, self.vol1.username)
        self.assertNotContains(roster_resp, self.vol2.username)

        # Attendance cannot be recorded for non-CONFIRMED signup
        bad_att = self.client.post(
            reverse('shifts:zone_lead_attendance_record', args=[s_pend.id]),
            {'status': Attendance.Status.PRESENT},
            follow=True,
        )
        self.assertContains(bad_att, 'CONFIRMED signups')
        self.assertFalse(Attendance.objects.filter(signup=s_pend).exists())

        # Zone Lead records Attendance for CONFIRMED signup; Signup.status stays CONFIRMED
        self.client.post(
            reverse('shifts:zone_lead_attendance_record', args=[s_conf.id]),
            {'status': Attendance.Status.LATE, 'remarks': 'Arrived 10m late'},
        )
        att = Attendance.objects.get(signup=s_conf)
        self.assertEqual(att.status, Attendance.Status.LATE)
        self.assertEqual(att.recorded_by, self.lead_a)
        s_conf.refresh_from_db()
        self.assertEqual(s_conf.status, Signup.Status.CONFIRMED)
        self.assertTrue(
            AuditLog.objects.filter(
                action='ATTENDANCE_RECORDED',
                entity_type='Attendance',
                entity_id=str(att.id),
                result='SUCCESS',
            ).exists()
        )

        # Duplicate Attendance submission rejected cleanly
        dup_att = self.client.post(
            reverse('shifts:zone_lead_attendance_record', args=[s_conf.id]),
            {'status': Attendance.Status.PRESENT},
            follow=True,
        )
        self.assertContains(dup_att, 'already been recorded')
        self.assertEqual(Attendance.objects.filter(signup=s_conf).count(), 1)

        # Admin emergency attendance requires override reason
        s_unassigned = shift_services.create_signup(actor=self.vol2, shift=self.shift_unassigned)
        shift_services.approve_signup(
            actor=self.admin,
            signup=s_unassigned,
            override_reason='Zone Lead unassigned',
        )
        self.client.force_login(self.admin)
        no_ovr = self.client.post(
            reverse('shifts:admin_signup_attendance', args=[s_unassigned.id]),
            {'status': Attendance.Status.PRESENT, 'override_reason': ''},
            follow=True,
        )
        self.assertContains(no_ovr, 'override reason is required')
        self.assertFalse(Attendance.objects.filter(signup=s_unassigned).exists())

        self.client.post(
            reverse('shifts:admin_signup_attendance', args=[s_unassigned.id]),
            {
                'status': Attendance.Status.PRESENT,
                'remarks': 'Verified by coordinator',
                'override_reason': 'On-site Admin check-in',
            },
        )
        admin_att = Attendance.objects.get(signup=s_unassigned)
        self.assertEqual(admin_att.recorded_by, self.admin)
        self.assertTrue(
            AuditLog.objects.filter(
                action='ADMIN_OVERRIDE_ATTENDANCE_RECORDED',
                entity_id=str(admin_att.id),
                reason='On-site Admin check-in',
                result='SUCCESS',
            ).exists()
        )


class PostgresConcurrencyTests(TransactionTestCase):
    """Real PostgreSQL row-locking concurrency tests verifying M5 race protections."""

    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='conc_admin',
            email='conc_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='conc_org',
            email='conc_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead_a = User.objects.create_user(
            username='conc_lead_a',
            email='conc_lead_a@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead_b = User.objects.create_user(
            username='conc_lead_b',
            email='conc_lead_b@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.vol1 = User.objects.create_user(
            username='conc_vol1',
            email='conc_vol1@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol2 = User.objects.create_user(
            username='conc_vol2',
            email='conc_vol2@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.event = Event.objects.create(
            title='Concurrency Summit',
            location='Hall A',
            start_date=date(2026, 12, 15),
            end_date=date(2026, 12, 16),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone_a = Zone.objects.create(
            event=self.event,
            name='Zone North',
            zone_lead=self.lead_a,
            created_by=self.organizer,
        )
        self.zone_b = Zone.objects.create(
            event=self.event,
            name='Zone South',
            zone_lead=self.lead_b,
            created_by=self.organizer,
        )
        self.start_ts = timezone.now() + timedelta(days=6)
        self.end_ts = self.start_ts + timedelta(hours=3)

    def _run_concurrent_tasks(self, tasks):
        barrier = threading.Barrier(len(tasks))
        results = [None] * len(tasks)

        def runner(idx, fn):
            connections.close_all()
            try:
                barrier.wait(timeout=15)
                results[idx] = ('ok', fn())
            except Exception as exc:  # pragma: no cover - inspected below
                results[idx] = ('err', exc)
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=runner, args=(idx, fn))
            for idx, fn in enumerate(tasks)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
            self.assertFalse(t.is_alive(), 'Worker thread timed out / potential deadlock')
        return results

    def test_concurrent_approvals_for_final_seat_postgresql(self):
        tight_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Single Seat Race Shift',
            start_time=self.start_ts,
            end_time=self.end_ts,
            capacity=1,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        s1 = shift_services.create_signup(actor=self.vol1, shift=tight_shift)
        s2 = shift_services.create_signup(actor=self.vol2, shift=tight_shift)

        results = self._run_concurrent_tasks([
            lambda: shift_services.approve_signup(actor=self.lead_a, signup=s1),
            lambda: shift_services.approve_signup(
                actor=self.admin,
                signup=s2,
                override_reason='Concurrent override test',
            ),
        ])

        ok_results = [r for kind, r in results if kind == 'ok']
        err_results = [r for kind, r in results if kind == 'err']
        self.assertEqual(len(ok_results), 1)
        self.assertEqual(len(err_results), 1)
        self.assertIsInstance(err_results[0], ValidationError)

        self.assertEqual(
            Signup.objects.filter(shift=tight_shift, status=Signup.Status.CONFIRMED).count(),
            1,
        )
        self.assertEqual(
            AuditLog.objects.filter(entity_type='Signup', result=AuditLog.Result.SUCCESS, action__in=['SIGNUP_APPROVED', 'ADMIN_OVERRIDE_SIGNUP_APPROVED']).count(),
            1,
        )
        self.assertEqual(
            AuditLog.objects.filter(entity_type='Signup', result=AuditLog.Result.FAILURE, action__in=['SIGNUP_APPROVED', 'ADMIN_OVERRIDE_SIGNUP_APPROVED']).count(),
            1,
        )

    def test_concurrent_approvals_for_overlapping_shifts_same_volunteer_postgresql(self):
        shift_one = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Overlap Shift One',
            start_time=self.start_ts,
            end_time=self.end_ts,
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        shift_two = Shift.objects.create(
            event=self.event,
            zone=self.zone_b,
            title='Overlap Shift Two',
            start_time=self.start_ts + timedelta(hours=1),
            end_time=self.end_ts + timedelta(hours=1),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        s_one = shift_services.create_signup(actor=self.vol1, shift=shift_one)
        s_two = shift_services.create_signup(actor=self.vol1, shift=shift_two)

        results = self._run_concurrent_tasks([
            lambda: shift_services.approve_signup(actor=self.lead_a, signup=s_one),
            lambda: shift_services.approve_signup(actor=self.lead_b, signup=s_two),
        ])

        ok_results = [r for kind, r in results if kind == 'ok']
        err_results = [r for kind, r in results if kind == 'err']
        self.assertEqual(len(ok_results), 1)
        self.assertEqual(len(err_results), 1)
        self.assertIsInstance(err_results[0], ValidationError)
        self.assertEqual(
            Signup.objects.filter(volunteer=self.vol1, status=Signup.Status.CONFIRMED).count(),
            1,
        )
        self.assertEqual(
            AuditLog.objects.filter(action='SIGNUP_APPROVED', result=AuditLog.Result.FAILURE).count(),
            1,
        )

    def test_concurrent_approval_vs_withdrawal_and_shift_cancellation_postgresql(self):
        # Part A: approve vs withdraw
        shift_w = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Approve vs Withdraw Shift',
            start_time=self.start_ts + timedelta(days=1),
            end_time=self.end_ts + timedelta(days=1),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        s_w = shift_services.create_signup(actor=self.vol1, shift=shift_w)

        res_w = self._run_concurrent_tasks([
            lambda: shift_services.approve_signup(
                actor=self.lead_a,
                signup=Signup.objects.select_related('shift__zone').get(pk=s_w.pk),
            ),
            lambda: shift_services.withdraw_pending_signup(
                actor=self.vol1,
                signup=Signup.objects.get(pk=s_w.pk),
                reason='Changed plans',
            ),
        ])
        self.assertEqual(len([k for k, _ in res_w if k == 'ok']), 1)
        self.assertEqual(len([k for k, _ in res_w if k == 'err']), 1)
        self.assertIsInstance([v for k, v in res_w if k == 'err'][0], ValidationError)
        s_w.refresh_from_db()
        self.assertIn(s_w.status, (Signup.Status.CONFIRMED, Signup.Status.CANCELLED))
        self.assertFalse(Notification.objects.filter(signup=s_w, is_actionable=True).exists())

        # Part B: approve vs cancel_shift
        shift_c = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Approve vs Cancel Shift',
            start_time=self.start_ts + timedelta(days=2),
            end_time=self.end_ts + timedelta(days=2),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        s_c = shift_services.create_signup(actor=self.vol2, shift=shift_c)

        res_c = self._run_concurrent_tasks([
            lambda: shift_services.approve_signup(
                actor=self.lead_a,
                signup=Signup.objects.select_related('shift__zone').get(pk=s_c.pk),
            ),
            lambda: shift_services.cancel_shift(
                actor=self.organizer,
                shift=Shift.objects.select_related('event').get(pk=shift_c.pk),
                reason='Power outage',
            ),
        ])
        # cancel_shift always commits; approve either committed before cancel (and got cascaded)
        # or saw CANCELLED and raised ValidationError (never deadlocking)
        for kind, val in res_c:
            if kind == 'err':
                self.assertIsInstance(val, ValidationError)
        shift_c.refresh_from_db()
        s_c.refresh_from_db()
        self.assertEqual(shift_c.status, Shift.Status.CANCELLED)
        self.assertEqual(s_c.status, Signup.Status.CANCELLED)
        self.assertFalse(Notification.objects.filter(signup=s_c, is_actionable=True).exists())

    def test_concurrent_duplicate_attendance_postgresql(self):
        shift_att = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Attendance Race Shift',
            start_time=self.start_ts + timedelta(days=3),
            end_time=self.end_ts + timedelta(days=3),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        s_att = shift_services.create_signup(actor=self.vol1, shift=shift_att)
        shift_services.approve_signup(actor=self.lead_a, signup=s_att)

        results = self._run_concurrent_tasks([
            lambda: shift_services.record_attendance(
                actor=self.lead_a,
                signup=Signup.objects.select_related('shift__zone').get(pk=s_att.pk),
                status=Attendance.Status.PRESENT,
            ),
            lambda: shift_services.record_attendance(
                actor=self.admin,
                signup=Signup.objects.select_related('shift__zone').get(pk=s_att.pk),
                status=Attendance.Status.LATE,
                override_reason='Admin duplicate race test',
            ),
        ])

        ok_results = [r for kind, r in results if kind == 'ok']
        err_results = [r for kind, r in results if kind == 'err']
        self.assertEqual(len(ok_results), 1)
        self.assertEqual(len(err_results), 1)
        self.assertIsInstance(err_results[0], ValidationError)
        self.assertEqual(Attendance.objects.filter(signup=s_att).count(), 1)
        self.assertEqual(
            AuditLog.objects.filter(
                result=AuditLog.Result.FAILURE,
                action__in=['ATTENDANCE_RECORDED', 'ADMIN_OVERRIDE_ATTENDANCE_RECORDED'],
            ).count(),
            1,
        )


class ZoneLeadWorkspaceDashboardTests(TestCase):
    """M5.1 Zone Lead Dashboard, All-Shift Oversight, Grouping, Alerts, Live Polling & Query Efficiency Tests."""

    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_m51',
            email='admin_m51@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='org_m51',
            email='org_m51@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead_a = User.objects.create_user(
            username='lead_a_m51',
            email='lead_a_m51@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead_b = User.objects.create_user(
            username='lead_b_m51',
            email='lead_b_m51@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead_unassigned = User.objects.create_user(
            username='lead_free_m51',
            email='lead_free_m51@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.vol1 = User.objects.create_user(
            username='vol1_m51',
            email='vol1_m51@example.com',
            first_name='Maya',
            last_name='Lin',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol2 = User.objects.create_user(
            username='vol2_m51',
            email='vol2_m51@example.com',
            first_name='Noah',
            last_name='Patel',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        self.event = Event.objects.create(
            title='Harbor Cleanup Expo',
            description='Coastal cleanup and education fair.',
            location='Pier 4 Waterfront',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 12),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone_a = Zone.objects.create(
            event=self.event,
            name='Pier Registration Desk',
            description='Check-in badges, waiver verification, and safety briefings.',
            zone_lead=self.lead_a,
            created_by=self.organizer,
        )
        self.zone_b = Zone.objects.create(
            event=self.event,
            name='Dock B Supply Tent',
            description='Equipment staging.',
            zone_lead=self.lead_b,
            created_by=self.organizer,
        )

        now = timezone.now()
        self.shift_upcoming = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Upcoming Morning Gate',
            description='Greet arriving volunteers.',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=3),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.shift_active = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Active Harbor Tent',
            description='Distribute gloves and vest kits.',
            start_time=now - timedelta(hours=1),
            end_time=now + timedelta(hours=2),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.shift_completed = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Completed Setup Prep',
            description='Early signage placement.',
            start_time=now - timedelta(days=1, hours=3),
            end_time=now - timedelta(days=1),
            capacity=2,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.shift_draft = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Draft Evening Patrol',
            description='Planned evening sweep.',
            start_time=now + timedelta(days=3),
            end_time=now + timedelta(days=3, hours=2),
            capacity=5,
            status=Shift.Status.DRAFT,
            created_by=self.organizer,
        )
        self.shift_cancelled = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Cancelled Pier Boat Ops',
            description='Marine shuttle dock.',
            start_time=now + timedelta(days=4),
            end_time=now + timedelta(days=4, hours=2),
            capacity=2,
            status=Shift.Status.CANCELLED,
            cancelled_by=self.organizer,
            cancelled_at=now - timedelta(hours=2),
            cancellation_reason='High surf advisory',
            created_by=self.organizer,
        )
        self.shift_zone_b = Shift.objects.create(
            event=self.event,
            zone=self.zone_b,
            title='Zone B Forklift Support',
            description='Logistics inside Zone B.',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=3),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    def test_dashboard_assignment_stats_all_shifts_and_phases(self):
        # Unassigned Zone Lead sees clean unassigned state without errors
        self.client.force_login(self.lead_unassigned)
        unassigned_resp = self.client.get(reverse('core:zone_lead_dashboard'))
        self.assertEqual(unassigned_resp.status_code, 200)
        self.assertContains(unassigned_resp, 'No Zone Assigned Yet')

        # Populate requests, confirmed volunteer, and attendance in Zone A
        s_pend = shift_services.create_signup(actor=self.vol1, shift=self.shift_upcoming)
        s_conf = Signup.objects.create(
            volunteer=self.vol2,
            shift=self.shift_completed,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead_a,
            reviewed_at=timezone.now() - timedelta(days=1),
        )
        Attendance.objects.create(
            signup=s_conf,
            status=Attendance.Status.PRESENT,
            recorded_by=self.lead_a,
        )

        self.client.force_login(self.lead_a)
        resp = self.client.get(reverse('core:zone_lead_dashboard'))
        self.assertEqual(resp.status_code, 200)

        # Complete Event & Zone assignment metadata
        self.assertContains(resp, 'Harbor Cleanup Expo')
        self.assertContains(resp, 'Coastal cleanup and education fair.')
        self.assertContains(resp, 'Pier 4 Waterfront')
        self.assertContains(resp, '2026-12-10')
        self.assertContains(resp, 'Pier Registration Desk')
        self.assertContains(resp, 'Check-in badges, waiver verification, and safety briefings.')

        # 4 Zone Statistics verified via context
        self.assertEqual(resp.context['total_shifts_count'], 5)
        self.assertEqual(resp.context['pending_requests_count'], 1)
        self.assertEqual(resp.context['confirmed_roster_count'], 1)
        self.assertEqual(resp.context['attendance_records_count'], 1)

        # All Zone A shifts visible (DRAFT, PUBLISHED, CANCELLED) + temporal phases; Zone B shift excluded
        for title in (
            'Upcoming Morning Gate',
            'Active Harbor Tent',
            'Completed Setup Prep',
            'Draft Evening Patrol',
            'Cancelled Pier Boat Ops',
        ):
            self.assertContains(resp, title)
        self.assertNotContains(resp, 'Zone B Forklift Support')
        self.assertContains(resp, 'Upcoming')
        self.assertContains(resp, 'Active Now')
        self.assertContains(resp, 'Shift Ended')
        self.assertContains(resp, 'Draft')
        self.assertContains(resp, 'Cancelled')
        self.assertContains(resp, 'Zone Lead Operational Workspace')
        self.assertContains(
            resp,
            "Live oversight of your assigned zone's shifts, pending requests, confirmed roster, and alerts.",
        )
        self.assertContains(resp, 'id="live-status-pill"')
        self.assertContains(resp, reverse('shifts:zone_lead_shift_detail', args=[self.shift_draft.id]))
        self.assertContains(resp, 'Shift Updates &amp; Cancellations')
        self.assertNotContains(resp, 'Signup Requests (Grouped by Shift)')
        self.assertNotContains(resp, 'Volunteer Attendance (Grouped by Shift)')
        self.assertNotContains(resp, 'Recent Notifications')
        self.assertNotContains(resp, reverse('shifts:zone_lead_signup_detail', args=[s_pend.id]))
        self.assertNotContains(resp, 'Review queue')
        self.assertNotContains(resp, 'View roster')
        self.assertNotContains(resp, 'class="btn btn-secondary btn-sm">Inbox</a>')
        self.assertNotContains(resp, 'class="btn btn-secondary btn-sm">Requests</a>')
        self.assertNotContains(resp, 'class="btn btn-secondary btn-sm">Roster &amp; Attendance</a>')
        # Sidebar primary navigation remains intact with the unified Notifications entry
        self.assertContains(resp, reverse('core:notification_centre'))
        self.assertNotContains(resp, reverse('shifts:zone_lead_notifications'))
        self.assertContains(resp, reverse('shifts:zone_lead_request_list'))
        self.assertContains(resp, reverse('shifts:zone_lead_attendance_list'))

        # Zone Lead must never see Organizer/Admin Shift modification actions
        self.assertNotContains(resp, reverse('shifts:shift_edit', args=[self.shift_upcoming.id]))
        self.assertNotContains(resp, reverse('shifts:shift_cancel', args=[self.shift_upcoming.id]))

    def test_zone_lead_shift_detail_readonly_and_cross_zone_403(self):
        self.client.force_login(self.lead_a)
        detail_resp = self.client.get(reverse('shifts:zone_lead_shift_detail', args=[self.shift_cancelled.id]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, 'Cancelled Pier Boat Ops')
        self.assertContains(detail_resp, 'High surf advisory')
        self.assertNotContains(detail_resp, reverse('shifts:shift_edit', args=[self.shift_cancelled.id]))

        # Cross-zone access denied (403)
        self.assertEqual(
            self.client.get(reverse('shifts:zone_lead_shift_detail', args=[self.shift_zone_b.id])).status_code,
            403,
        )
        # Zone Lead still denied on Organizer Shift CRUD endpoints (403)
        self.assertEqual(
            self.client.get(reverse('shifts:shift_detail', args=[self.shift_upcoming.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse('shifts:shift_edit', args=[self.shift_upcoming.id])).status_code,
            403,
        )

        # Non-Zone-Lead roles cannot open Zone Lead shift detail or dashboard live API
        for other_user in (self.vol1, self.organizer, self.admin):
            self.client.force_login(other_user)
            self.assertEqual(
                self.client.get(reverse('shifts:zone_lead_shift_detail', args=[self.shift_upcoming.id])).status_code,
                403,
            )
            self.assertEqual(self.client.get(reverse('shifts:live_zone_lead_dashboard')).status_code, 403)

    def test_grouped_requests_grouped_attendance_and_redirects(self):
        shift_two = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Afternoon Info Desk',
            start_time=timezone.now() + timedelta(days=5),
            end_time=timezone.now() + timedelta(days=5, hours=3),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        s_pending_1 = shift_services.create_signup(actor=self.vol1, shift=self.shift_upcoming)
        s_conf_1 = shift_services.create_signup(actor=self.vol2, shift=self.shift_upcoming)
        shift_services.approve_signup(actor=self.lead_a, signup=s_conf_1)

        s_pending_2 = shift_services.create_signup(actor=self.vol2, shift=shift_two)
        s_conf_2 = shift_services.create_signup(actor=self.vol1, shift=shift_two)
        shift_services.approve_signup(actor=self.lead_a, signup=s_conf_2)

        self.client.force_login(self.lead_a)
        # Requests page groups by shift and shows Confirmed vs Pending counts
        req_resp = self.client.get(reverse('shifts:zone_lead_request_list'))
        self.assertEqual(req_resp.status_code, 200)
        self.assertEqual(len(req_resp.context['shift_groups']), 2)
        self.assertContains(req_resp, 'Confirmed: 1 / 4')
        self.assertContains(req_resp, 'Pending: 1')
        self.assertContains(req_resp, reverse('shifts:zone_lead_signup_detail', args=[s_pending_1.id]))
        self.assertContains(req_resp, reverse('shifts:zone_lead_signup_detail', args=[s_pending_2.id]))

        # Attendance inline submission with next=dashboard redirects back to dashboard
        dash_post = self.client.post(
            reverse('shifts:zone_lead_attendance_record', args=[s_conf_1.id]),
            {'status': Attendance.Status.PRESENT, 'remarks': 'Checked in', 'next': 'dashboard'},
        )
        self.assertRedirects(dash_post, reverse('core:zone_lead_dashboard'))
        self.assertEqual(Attendance.objects.get(signup=s_conf_1).status, Attendance.Status.PRESENT)

        # Invalid status with next=dashboard also returns cleanly to dashboard
        bad_post = self.client.post(
            reverse('shifts:zone_lead_attendance_record', args=[s_conf_2.id]),
            {'status': 'INVALID', 'next': 'dashboard'},
        )
        self.assertRedirects(bad_post, reverse('core:zone_lead_dashboard'))

        # Attendance inline submission with next=shift_detail redirects back to zone_lead_shift_detail
        shift_post = self.client.post(
            reverse('shifts:zone_lead_attendance_record', args=[s_conf_2.id]),
            {'status': Attendance.Status.LATE, 'next': 'shift_detail'},
        )
        self.assertRedirects(shift_post, reverse('shifts:zone_lead_shift_detail', args=[shift_two.id]))
        self.assertEqual(Attendance.objects.get(signup=s_conf_2).status, Attendance.Status.LATE)

    def test_shift_update_cancellation_alerts_and_live_polling(self):
        # Update Zone A shift and cancel another Zone A shift; also update Zone B shift (must stay isolated)
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_upcoming,
            data={
                'zone': self.zone_a,
                'title': 'Upcoming Morning Gate',
                'description': 'Updated instructions.',
                'start_time': self.shift_upcoming.start_time,
                'end_time': self.shift_upcoming.end_time,
                'capacity': 6,
            },
        )
        shift_services.cancel_shift(
            actor=self.organizer,
            shift=self.shift_active,
            reason='Equipment delay at waterfront',
        )
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_zone_b,
            data={
                'zone': self.zone_b,
                'title': 'Zone B Secret Update',
                'description': 'Only for Zone B.',
                'start_time': self.shift_zone_b.start_time,
                'end_time': self.shift_zone_b.end_time,
                'capacity': 4,
            },
        )
        shift_services.create_signup(actor=self.vol1, shift=self.shift_upcoming)

        self.client.force_login(self.lead_a)
        poll_resp = self.client.get(reverse('shifts:live_zone_lead_dashboard'))
        self.assertEqual(poll_resp.status_code, 200)
        self.assertEqual(poll_resp.headers['Cache-Control'], 'no-store, no-cache, must-revalidate, private')

        payload = poll_resp.json()
        self.assertEqual(payload['assigned_zone_id'], self.zone_a.id)
        self.assertEqual(payload['total_shifts_count'], 5)
        self.assertEqual(payload['pending_requests_count'], 1)
        # The dashboard no longer computes an unread count: nothing rendered it.
        self.assertNotIn('unread_notifications_count', payload)
        self.assertIn('Shift Cancelled', payload['html'])
        self.assertIn('Shift Updated', payload['html'])
        self.assertIn('Equipment delay at waterfront', payload['html'])
        self.assertNotIn('Zone B Secret Update', payload['html'])

    def test_dashboard_query_efficiency_avoids_n_plus_one(self):
        # Measure baseline query count with existing shifts + signups
        shift_services.create_signup(actor=self.vol1, shift=self.shift_upcoming)
        s_conf = Signup.objects.create(
            volunteer=self.vol2,
            shift=self.shift_completed,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead_a,
            reviewed_at=timezone.now(),
        )
        Attendance.objects.create(signup=s_conf, status=Attendance.Status.PRESENT, recorded_by=self.lead_a)

        from shifts import selectors as shift_selectors

        with CaptureQueriesContext(connection) as baseline_queries:
            shift_selectors.get_zone_lead_dashboard_context(self.lead_a)

        # Add 6 more shifts, pending requests, confirmed signups, and attendance rows in Zone A
        now = timezone.now()
        for idx in range(6):
            extra_shift = Shift.objects.create(
                event=self.event,
                zone=self.zone_a,
                title=f'Extra Shift {idx}',
                start_time=now + timedelta(days=10 + idx),
                end_time=now + timedelta(days=10 + idx, hours=2),
                capacity=5,
                status=Shift.Status.PUBLISHED,
                created_by=self.organizer,
            )
            extra_vol = User.objects.create_user(
                username=f'extra_vol_{idx}',
                email=f'extra_vol_{idx}@example.com',
                password=self.password,
                role=User.Role.VOLUNTEER,
                is_email_verified=True,
            )
            shift_services.create_signup(actor=extra_vol, shift=extra_shift)
            extra_conf = Signup.objects.create(
                volunteer=self.vol1,
                shift=extra_shift,
                status=Signup.Status.CONFIRMED,
                reviewed_by=self.lead_a,
                reviewed_at=now,
            )
            Attendance.objects.create(signup=extra_conf, status=Attendance.Status.PRESENT, recorded_by=self.lead_a)

        with CaptureQueriesContext(connection) as scaled_queries:
            ctx = shift_selectors.get_zone_lead_dashboard_context(self.lead_a)

        self.assertEqual(ctx['total_shifts_count'], 11)
        # Constant query count regardless of shift/volunteer growth (no N+1 queries)
        self.assertEqual(len(scaled_queries), len(baseline_queries))
        self.assertLessEqual(len(scaled_queries), 12)


class ShiftTaskAndCompletionReportTests(TestCase):
    """P0 Shift Task & Completion Management tests (RBAC, workflows, snapshots, cancellation, audit)."""

    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_task',
            email='admin_task@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.org1 = User.objects.create_user(
            username='org1_task',
            email='org1_task@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='org2_task',
            email='org2_task@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead_a = User.objects.create_user(
            username='lead_a_task',
            email='lead_a_task@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead_b = User.objects.create_user(
            username='lead_b_task',
            email='lead_b_task@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.vol_primary = User.objects.create_user(
            username='vol_primary_t',
            email='vol_primary_t@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_collab1 = User.objects.create_user(
            username='vol_collab1_t',
            email='vol_collab1_t@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_collab2 = User.objects.create_user(
            username='vol_collab2_t',
            email='vol_collab2_t@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_pending = User.objects.create_user(
            username='vol_pending_t',
            email='vol_pending_t@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        self.event1 = Event.objects.create(
            title='Expo Logistics',
            location='Main Grounds',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 12),
            status=Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        self.zone_a = Zone.objects.create(
            event=self.event1,
            name='Zone A Entry',
            zone_lead=self.lead_a,
            created_by=self.org1,
        )
        self.zone_b = Zone.objects.create(
            event=self.event1,
            name='Zone B Stage',
            zone_lead=self.lead_b,
            created_by=self.org1,
        )

        now = timezone.now()
        self.shift_a = Shift.objects.create(
            event=self.event1,
            zone=self.zone_a,
            title='Morning Gate Setup',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=4),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.org1,
        )
        self.shift_b = Shift.objects.create(
            event=self.event1,
            zone=self.zone_b,
            title='Stage Soundcheck',
            start_time=now + timedelta(days=3),
            end_time=now + timedelta(days=3, hours=3),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=self.org1,
        )
        self.shift_elapsed = Shift.objects.create(
            event=self.event1,
            zone=self.zone_a,
            title='Elapsed Early Shift',
            start_time=now - timedelta(hours=5),
            end_time=now - timedelta(hours=1),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=self.org1,
        )

        for vol in (self.vol_primary, self.vol_collab1, self.vol_collab2):
            Signup.objects.create(volunteer=vol, shift=self.shift_a, status=Signup.Status.CONFIRMED)
        Signup.objects.create(volunteer=self.vol_pending, shift=self.shift_a, status=Signup.Status.PENDING)
        Signup.objects.create(volunteer=self.vol_primary, shift=self.shift_elapsed, status=Signup.Status.CONFIRMED)

    def test_task_creation_editing_confirmed_assignee_validation_and_cross_zone_permissions(self):
        self.client.force_login(self.lead_a)
        # Create task 1 with primary + multiple collaborators
        create_resp = self.client.post(
            reverse('shifts:zone_lead_task_create', args=[self.shift_a.id]),
            {
                'title': 'Erect Canopy Tents',
                'description': 'Secure all 4 corner weights.',
                'is_required': 'on',
                'primary_assignee': self.vol_primary.id,
                'collaborators': [self.vol_collab1.id, self.vol_collab2.id],
            },
        )
        t1 = ShiftTask.objects.get(title='Erect Canopy Tents')
        self.assertRedirects(create_resp, reverse('shifts:zone_lead_task_detail', args=[t1.id]))
        self.assertTrue(t1.is_required)
        self.assertEqual(t1.primary_assignee, self.vol_primary)
        self.assertEqual(t1.collaborators.count(), 2)
        self.assertTrue(AuditLog.objects.filter(entity_type='ShiftTask', entity_id=str(t1.id), action='TASK_CREATED').exists())

        # Assign second task on same shift to same primary volunteer (multiple tasks per volunteer allowed)
        t2 = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift_a,
            data={
                'title': 'Check Radio Channels',
                'is_required': False,
                'primary_assignee': self.vol_primary,
                'collaborators': [],
            },
        )
        self.assertEqual(ShiftTask.objects.filter(shift=self.shift_a, primary_assignee=self.vol_primary).count(), 2)
        self.assertFalse(t2.is_required)

        # Reject PENDING/unconfirmed volunteer and primary==collaborator
        with self.assertRaises(ValidationError):
            shift_services.create_shift_task(
                actor=self.lead_a,
                shift=self.shift_a,
                data={
                    'title': 'Invalid Pending Assignee',
                    'primary_assignee': self.vol_pending,
                    'collaborators': [],
                },
            )
        with self.assertRaises(ValidationError):
            shift_services.create_shift_task(
                actor=self.lead_a,
                shift=self.shift_a,
                data={
                    'title': 'Invalid Overlap Assignee',
                    'primary_assignee': self.vol_primary,
                    'collaborators': [self.vol_primary],
                },
            )

        # Cross-zone and role boundary checks (403)
        self.client.force_login(self.lead_b)
        self.assertEqual(self.client.get(reverse('shifts:zone_lead_task_create', args=[self.shift_a.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('shifts:zone_lead_task_detail', args=[t1.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('shifts:zone_lead_task_edit', args=[t1.id])).status_code, 403)
        self.assertEqual(self.client.post(reverse('shifts:zone_lead_task_verify_direct', args=[t1.id])).status_code, 403)
        self.assertEqual(self.client.post(reverse('shifts:zone_lead_report_submit', args=[self.shift_a.id])).status_code, 403)

        for non_lead in (self.org1, self.vol_primary):
            self.client.force_login(non_lead)
            self.assertEqual(self.client.get(reverse('shifts:zone_lead_task_create', args=[self.shift_a.id])).status_code, 403)
            self.assertEqual(self.client.post(reverse('shifts:zone_lead_task_verify_direct', args=[t1.id])).status_code, 403)

    def _collaborator_checkbox_pattern(self, volunteer_id: int, checked: bool = False) -> str:
        pattern = r'name="collaborators"\s+value="%d"' % volunteer_id
        return pattern + r'\s+checked' if checked else pattern

    def test_task_form_renders_checkbox_collaborator_selector(self):
        self.client.force_login(self.lead_a)
        response = self.client.get(
            reverse('shifts:zone_lead_task_create', args=[self.shift_a.id])
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        # Accessible group semantics for the checkbox collection.
        self.assertRegex(html, r'<fieldset[^>]*>')
        self.assertRegex(html, r'<legend class="form-label">Collaborating Volunteers')
        # Each eligible volunteer is an individual checkbox named 'collaborators'.
        for volunteer in (self.vol_primary, self.vol_collab1, self.vol_collab2):
            self.assertRegex(html, self._collaborator_checkbox_pattern(volunteer.id))
        self.assertRegex(html, r'<input\s[^>]*type="checkbox"\s+name="collaborators"')
        # PENDING volunteers are not offered.
        self.assertNotRegex(html, self._collaborator_checkbox_pattern(self.vol_pending.id))

    def test_task_form_edit_checks_existing_collaborators(self):
        task = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift_a,
            data={
                'title': 'Checkbox Edit Task',
                'is_required': True,
                'primary_assignee': self.vol_primary,
                'collaborators': [self.vol_collab1, self.vol_collab2],
            },
        )
        self.client.force_login(self.lead_a)
        response = self.client.get(
            reverse('shifts:zone_lead_task_edit', args=[task.id])
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        for volunteer in (self.vol_collab1, self.vol_collab2):
            self.assertRegex(
                html, self._collaborator_checkbox_pattern(volunteer.id, checked=True)
            )
        # The primary assignee is never pre-checked as a collaborator.
        self.assertNotRegex(
            html, self._collaborator_checkbox_pattern(self.vol_primary.id, checked=True)
        )

    def test_task_form_preserves_checked_collaborators_after_invalid_post(self):
        self.client.force_login(self.lead_a)
        response = self.client.post(
            reverse('shifts:zone_lead_task_create', args=[self.shift_a.id]),
            {
                'title': '   ',
                'description': '',
                'is_required': 'on',
                'primary_assignee': self.vol_primary.id,
                'collaborators': [self.vol_collab1.id, self.vol_collab2.id],
            },
        )
        # Blank title is invalid, so the bound form is re-rendered.
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        for volunteer in (self.vol_collab1, self.vol_collab2):
            self.assertRegex(
                html, self._collaborator_checkbox_pattern(volunteer.id, checked=True)
            )
        # The primary assignee is never rendered as a checked collaborator.
        self.assertNotRegex(
            html, self._collaborator_checkbox_pattern(self.vol_primary.id, checked=True)
        )

    def test_ineligible_selected_collaborators_are_not_preserved(self):
        inactive_vol = User.objects.create_user(
            username='vol_inactive_counter_t',
            email='vol_inactive_counter_t@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_active=False,
        )
        Signup.objects.create(
            volunteer=inactive_vol,
            shift=self.shift_a,
            status=Signup.Status.CONFIRMED,
        )

        self.client.force_login(self.lead_a)
        response = self.client.post(
            reverse('shifts:zone_lead_task_create', args=[self.shift_a.id]),
            {
                'title': '   ',
                'description': '',
                'is_required': 'on',
                'primary_assignee': self.vol_primary.id,
                'collaborators': [self.vol_collab1.id, inactive_vol.id],
            },
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        # Only the eligible submitted collaborator is rendered as selected.
        self.assertRegex(
            html, self._collaborator_checkbox_pattern(self.vol_collab1.id, checked=True)
        )
        self.assertNotRegex(
            html, self._collaborator_checkbox_pattern(inactive_vol.id)
        )
        # The ineligible account is not offered at all, so it cannot stay selected.
        self.assertNotRegex(html, self._collaborator_checkbox_pattern(inactive_vol.id, checked=True))
        self.assertNotIn(inactive_vol.username, html)

    def test_task_form_collaborator_choices_exclude_ineligible_accounts(self):
        inactive_vol = User.objects.create_user(
            username='vol_inactive_t',
            email='vol_inactive_t@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_active=False,
        )
        deleted_vol = User.objects.create_user(
            username='vol_deleted_t',
            email='vol_deleted_t@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        deleted_vol.is_deleted = True
        deleted_vol.save(update_fields=['is_deleted'])
        non_volunteer = User.objects.create_user(
            username='vol_promoted_t',
            email='vol_promoted_t@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
        )
        for volunteer in (inactive_vol, deleted_vol, non_volunteer):
            Signup.objects.create(
                volunteer=volunteer,
                shift=self.shift_a,
                status=Signup.Status.CONFIRMED,
            )
        # Change role after the CONFIRMED signup exists (save() enforces VOLUNTEER).
        User.objects.filter(pk=non_volunteer.pk).update(role=User.Role.ZONE_LEAD)

        self.client.force_login(self.lead_a)
        response = self.client.get(
            reverse('shifts:zone_lead_task_create', args=[self.shift_a.id])
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        for volunteer in (inactive_vol, deleted_vol, non_volunteer):
            self.assertNotRegex(
                html, self._collaborator_checkbox_pattern(volunteer.id)
            )
        # Eligible CONFIRMED Volunteers remain selectable.
        for volunteer in (self.vol_primary, self.vol_collab1, self.vol_collab2):
            self.assertRegex(html, self._collaborator_checkbox_pattern(volunteer.id))

    def test_volunteer_progress_primary_submission_rework_and_resubmission_history(self):
        task = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift_a,
            data={
                'title': 'Setup Scanner Tablets',
                'is_required': True,
                'primary_assignee': self.vol_primary,
                'collaborators': [self.vol_collab1],
            },
        )

        # Unassigned/pending volunteer receives 403
        self.client.force_login(self.vol_pending)
        self.assertEqual(self.client.get(reverse('shifts:volunteer_task_detail', args=[task.id])).status_code, 403)
        self.assertEqual(self.client.post(reverse('shifts:volunteer_task_start', args=[task.id])).status_code, 403)

        # Collaborator can view and start progress, CANNOT submit completion (403)
        self.client.force_login(self.vol_collab1)
        self.assertEqual(self.client.get(reverse('shifts:volunteer_task_detail', args=[task.id])).status_code, 200)
        start_resp = self.client.post(reverse('shifts:volunteer_task_start', args=[task.id]))
        self.assertRedirects(start_resp, reverse('shifts:volunteer_task_detail', args=[task.id]))
        task.refresh_from_db()
        self.assertEqual(task.status, ShiftTask.Status.IN_PROGRESS)

        self.assertEqual(
            self.client.post(
                reverse('shifts:volunteer_task_submit', args=[task.id]),
                {'completion_notes': 'Collaborator attempting final submit'},
            ).status_code,
            403,
        )
        self.assertEqual(TaskSubmission.objects.filter(task=task).count(), 0)

        # Primary assignee submits completion -> AWAITING_VERIFICATION + Submission #1
        self.client.force_login(self.vol_primary)
        sub1_resp = self.client.post(
            reverse('shifts:volunteer_task_submit', args=[task.id]),
            {'completion_notes': 'Tablets charged and paired'},
        )
        self.assertRedirects(sub1_resp, reverse('shifts:volunteer_task_detail', args=[task.id]))
        task.refresh_from_db()
        self.assertEqual(task.status, ShiftTask.Status.AWAITING_VERIFICATION)
        sub1 = TaskSubmission.objects.get(task=task, submission_number=1)
        self.assertEqual(sub1.submitted_by, self.vol_primary)
        self.assertEqual(sub1.decision, TaskSubmission.Decision.PENDING_REVIEW)

        # Zone Lead reject without reason blocked
        self.client.force_login(self.lead_a)
        bad_rej = self.client.post(
            reverse('shifts:zone_lead_submission_reject', args=[task.id, sub1.id]),
            {'reason': '   '},
            follow=True,
        )
        self.assertContains(bad_rej, 'rework reason is required')
        task.refresh_from_db()
        self.assertEqual(task.status, ShiftTask.Status.AWAITING_VERIFICATION)

        # Zone Lead reject with reason -> REWORK_REQUIRED & sub1 REJECTED immutably
        self.client.post(
            reverse('shifts:zone_lead_submission_reject', args=[task.id, sub1.id]),
            {'reason': 'Backup power bank missing'},
        )
        task.refresh_from_db()
        sub1.refresh_from_db()
        self.assertEqual(task.status, ShiftTask.Status.REWORK_REQUIRED)
        self.assertEqual(task.rework_reason, 'Backup power bank missing')
        self.assertEqual(sub1.decision, TaskSubmission.Decision.REJECTED)
        self.assertEqual(sub1.decision_remarks, 'Backup power bank missing')

        # Finalized TaskSubmission cannot be overwritten
        sub1.decision = TaskSubmission.Decision.APPROVED
        with self.assertRaises(ValidationError):
            sub1.save()

        # Primary resumes & resubmits -> Submission #2 preserved alongside #1
        self.client.force_login(self.vol_primary)
        self.client.post(reverse('shifts:volunteer_task_start', args=[task.id]))
        self.client.post(
            reverse('shifts:volunteer_task_submit', args=[task.id]),
            {'completion_notes': 'Power bank attached and tested'},
        )
        sub2 = TaskSubmission.objects.get(task=task, submission_number=2)
        self.assertEqual(TaskSubmission.objects.filter(task=task).count(), 2)

        # Zone Lead approves #2 -> VERIFIED (VOLUNTEER_SUBMISSION), #1 still REJECTED
        self.client.force_login(self.lead_a)
        self.client.post(
            reverse('shifts:zone_lead_submission_approve', args=[task.id, sub2.id]),
            {'remarks': 'Verified on site'},
        )
        task.refresh_from_db()
        sub1.refresh_from_db()
        sub2.refresh_from_db()
        self.assertEqual(task.status, ShiftTask.Status.VERIFIED)
        self.assertEqual(task.verification_method, ShiftTask.VerificationMethod.VOLUNTEER_SUBMISSION)
        self.assertEqual(task.verified_by, self.lead_a)
        self.assertEqual(task.verification_remarks, 'Verified on site')
        self.assertEqual(sub1.decision, TaskSubmission.Decision.REJECTED)
        self.assertEqual(sub2.decision, TaskSubmission.Decision.APPROVED)

    def test_direct_verification_creates_no_fake_volunteer_submission(self):
        t_pend = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift_a,
            data={'title': 'Direct From Pending', 'is_required': True, 'primary_assignee': self.vol_primary},
        )
        t_prog = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift_a,
            data={'title': 'Direct From In Progress', 'is_required': True, 'primary_assignee': self.vol_primary},
        )
        shift_services.start_task_progress(actor=self.vol_primary, task=t_prog)

        self.client.force_login(self.lead_a)
        for task in (t_pend, t_prog):
            self.client.post(
                reverse('shifts:zone_lead_task_verify_direct', args=[task.id]),
                {'remarks': 'Checked directly by Lead'},
            )
            task.refresh_from_db()
            self.assertEqual(task.status, ShiftTask.Status.VERIFIED)
            self.assertEqual(task.verification_method, ShiftTask.VerificationMethod.DIRECT)
            self.assertEqual(task.verified_by, self.lead_a)
            self.assertEqual(task.verification_remarks, 'Checked directly by Lead')
            # Strictly NO fake TaskSubmission created for DIRECT verification
            self.assertEqual(TaskSubmission.objects.filter(task=task).count(), 0)
            self.assertTrue(
                AuditLog.objects.filter(
                    entity_type='ShiftTask',
                    entity_id=str(task.id),
                    action='TASK_VERIFIED_DIRECT',
                    result='SUCCESS',
                ).exists()
            )

    def test_confirmed_signup_cancellation_detaches_assignees_flags_reassignment_and_blocks_completed_report(self):
        t_primary = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift_a,
            data={
                'title': 'Critical Gate Keys',
                'is_required': True,
                'primary_assignee': self.vol_primary,
                'collaborators': [self.vol_collab1],
            },
        )
        t_other = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift_a,
            data={
                'title': 'Support Signage',
                'is_required': False,
                'primary_assignee': self.vol_collab1,
                'collaborators': [self.vol_primary],
            },
        )
        sub1 = shift_services.submit_task_completion(
            actor=self.vol_primary,
            task=t_primary,
            completion_notes='Dropped off initial set',
        )
        t_no_sub = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift_a,
            data={
                'title': 'Task Without Pending Submission',
                'is_required': True,
                'primary_assignee': self.vol_primary,
            },
        )
        shift_services.start_task_progress(actor=self.vol_primary, task=t_no_sub)

        # Primary volunteer cancels CONFIRMED signup before shift.start_time
        signup_primary = Signup.objects.get(volunteer=self.vol_primary, shift=self.shift_a)
        shift_services.cancel_confirmed_signup(
            actor=self.vol_primary,
            signup=signup_primary,
            reason='Family emergency',
        )

        t_primary.refresh_from_db()
        t_no_sub.refresh_from_db()
        sub1.refresh_from_db()
        self.assertIsNone(t_primary.primary_assignee)
        self.assertTrue(t_primary.needs_reassignment)
        self.assertEqual(t_primary.status, ShiftTask.Status.PENDING)
        self.assertIsNone(t_no_sub.primary_assignee)
        self.assertTrue(t_no_sub.needs_reassignment)
        self.assertEqual(TaskSubmission.objects.filter(task=t_no_sub).count(), 0)
        # Historical submission preserved immutably and finalized as REJECTED with cancellation note
        self.assertEqual(TaskSubmission.objects.filter(task=t_primary).count(), 1)
        self.assertEqual(sub1.submitted_by, self.vol_primary)
        self.assertEqual(sub1.submission_number, 1)
        self.assertEqual(sub1.completion_notes, 'Dropped off initial set')
        self.assertEqual(sub1.decision, TaskSubmission.Decision.REJECTED)
        self.assertEqual(sub1.reviewed_by, self.vol_primary)
        self.assertIsNotNone(sub1.reviewed_at)
        self.assertIn('Family emergency', sub1.decision_remarks)
        # Removed from collaborator list on t_other
        self.assertFalse(ShiftTaskCollaborator.objects.filter(task=t_other, volunteer=self.vol_primary).exists())
        # Alert created for Zone Lead
        self.assertTrue(
            Announcement.objects.filter(
                event=self.event1,
                is_system_generated=True,
                title__icontains='Reassignment Needed',
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                entity_type='ShiftTask',
                entity_id=str(t_primary.id),
                action='TASK_PRIMARY_UNASSIGNED_BY_SIGNUP_CANCEL',
            ).exists()
        )

        # COMPLETED report blocked while unassigned task exists
        shift_services.direct_verify_task(actor=self.lead_a, task=t_other)
        with self.assertRaises(ValidationError):
            shift_services.submit_shift_completion_report(
                actor=self.lead_a,
                shift=self.shift_a,
                outcome=ShiftCompletionReport.Outcome.COMPLETED,
            )

        # Reassign both tasks to vol_collab2 -> pending_submission is None, can_direct_verify=True,
        # and old submission sub1 cannot be approved or rejected for the new assignee
        shift_services.update_shift_task(
            actor=self.lead_a,
            task=t_primary,
            data={
                'title': t_primary.title,
                'description': t_primary.description,
                'is_required': True,
                'primary_assignee': self.vol_collab2,
                'collaborators': [],
            },
        )
        shift_services.update_shift_task(
            actor=self.lead_a,
            task=t_no_sub,
            data={
                'title': t_no_sub.title,
                'is_required': True,
                'primary_assignee': self.vol_collab2,
                'collaborators': [],
            },
        )
        t_primary.refresh_from_db()
        self.assertFalse(t_primary.needs_reassignment)
        self.assertEqual(t_primary.primary_assignee, self.vol_collab2)

        self.client.force_login(self.lead_a)
        zl_detail = self.client.get(reverse('shifts:zone_lead_task_detail', args=[t_primary.id]))
        self.assertContains(zl_detail, 'Verify Directly')
        self.assertContains(zl_detail, 'Dropped off initial set')
        self.assertNotContains(zl_detail, 'Review Pending Volunteer Submission')

        with self.assertRaises(ValidationError):
            shift_services.approve_task_submission(actor=self.lead_a, task=t_primary, submission=sub1)
        with self.assertRaises(ValidationError):
            shift_services.reject_task_submission(actor=self.lead_a, task=t_primary, submission=sub1, reason='Stale')

        shift_services.direct_verify_task(actor=self.lead_a, task=t_primary, remarks='Reassigned and verified')
        shift_services.direct_verify_task(actor=self.lead_a, task=t_no_sub, remarks='No-submission task verified')

        report = shift_services.submit_shift_completion_report(
            actor=self.lead_a,
            shift=self.shift_a,
            outcome=ShiftCompletionReport.Outcome.COMPLETED,
        )
        self.assertEqual(report.outcome, ShiftCompletionReport.Outcome.COMPLETED)

    def test_completion_report_validation_snapshots_organizer_review_and_revisions(self):
        # Elapsed shift still shows 'Shift Ended' phase and NEVER auto-creates report or verifies tasks
        t_elapsed_req = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift_elapsed,
            data={'title': 'Close Perimeter', 'is_required': True, 'primary_assignee': self.vol_primary},
        )
        t_elapsed_opt = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=self.shift_elapsed,
            data={'title': 'Optional Photo Log', 'is_required': False, 'primary_assignee': self.vol_primary},
        )
        self.client.force_login(self.lead_a)
        dash = self.client.get(reverse('core:zone_lead_dashboard'))
        self.assertContains(dash, 'Shift Ended')
        self.assertFalse(ShiftCompletionReport.objects.filter(shift=self.shift_elapsed).exists())
        t_elapsed_req.refresh_from_db()
        self.assertEqual(t_elapsed_req.status, ShiftTask.Status.PENDING)

        # COMPLETED blocked when required task unverified; NOT_COMPLETED/PARTIALLY_COMPLETED require remarks
        with self.assertRaises(ValidationError):
            shift_services.submit_shift_completion_report(
                actor=self.lead_a,
                shift=self.shift_elapsed,
                outcome=ShiftCompletionReport.Outcome.COMPLETED,
            )
        with self.assertRaises(ValidationError):
            shift_services.submit_shift_completion_report(
                actor=self.lead_a,
                shift=self.shift_elapsed,
                outcome=ShiftCompletionReport.Outcome.NOT_COMPLETED,
                summary_remarks='   ',
            )
        self.assertTrue(
            AuditLog.objects.filter(
                entity_type='Shift',
                entity_id=str(self.shift_elapsed.id),
                action='SHIFT_REPORT_SUBMITTED',
                result='FAILURE',
            ).exists()
        )

        # Submit v1 PARTIALLY_COMPLETED report -> snapshot frozen
        v1_resp = self.client.post(
            reverse('shifts:zone_lead_report_submit', args=[self.shift_elapsed.id]),
            {
                'outcome': ShiftCompletionReport.Outcome.PARTIALLY_COMPLETED,
                'summary_remarks': 'Close Perimeter awaiting final sweep.',
                'optional_tasks_notes': 'Photo Log skipped due to rain.',
            },
        )
        self.assertRedirects(v1_resp, reverse('shifts:zone_lead_shift_detail', args=[self.shift_elapsed.id]))
        report = ShiftCompletionReport.objects.get(shift=self.shift_elapsed)
        rev1 = report.current_revision
        self.assertEqual(rev1.version_number, 1)
        self.assertEqual(rev1.outcome, ShiftCompletionReport.Outcome.PARTIALLY_COMPLETED)
        snap1_req = next(item for item in rev1.task_snapshot if item['task_id'] == t_elapsed_req.id)
        self.assertEqual(snap1_req['status'], ShiftTask.Status.PENDING)

        # Later verifying t_elapsed_req does NOT mutate v1 snapshot
        shift_services.direct_verify_task(actor=self.lead_a, task=t_elapsed_req, remarks='Done post-shift')
        rev1.refresh_from_db()
        self.assertEqual(
            next(item for item in rev1.task_snapshot if item['task_id'] == t_elapsed_req.id)['status'],
            ShiftTask.Status.PENDING,
        )

        # Other Organizer (org2) blocked (403) from reviewing org1's shift report
        self.client.force_login(self.org2)
        self.assertEqual(
            self.client.post(
                reverse('shifts:organizer_report_review', args=[self.shift_elapsed.id]),
                {'decision': ShiftCompletionReportReview.Decision.ACKNOWLEDGED},
            ).status_code,
            403,
        )

        # Owning Organizer (org1) requesting revision without notes blocked; with notes succeeds
        self.client.force_login(self.org1)
        bad_rev = self.client.post(
            reverse('shifts:organizer_report_review', args=[self.shift_elapsed.id]),
            {'decision': ShiftCompletionReportReview.Decision.REVISION_REQUESTED, 'review_notes': ''},
            follow=True,
        )
        self.assertContains(bad_rev, 'explanation is required')

        self.client.post(
            reverse('shifts:organizer_report_review', args=[self.shift_elapsed.id]),
            {
                'decision': ShiftCompletionReportReview.Decision.REVISION_REQUESTED,
                'review_notes': 'Required perimeter task is now verified; please submit final report.',
            },
        )
        report.refresh_from_db()
        self.assertEqual(report.review_status, ShiftCompletionReport.ReviewStatus.REVISION_REQUESTED)

        # COMPLETED with incomplete optional task requires optional_tasks_notes
        self.client.force_login(self.lead_a)
        missing_opt_doc = self.client.post(
            reverse('shifts:zone_lead_report_submit', args=[self.shift_elapsed.id]),
            {
                'outcome': ShiftCompletionReport.Outcome.COMPLETED,
                'summary_remarks': 'All required tasks done.',
                'optional_tasks_notes': '',
            },
            follow=True,
        )
        self.assertContains(missing_opt_doc, 'Incomplete optional tasks must be documented')

        # Revised v2 COMPLETED with documented optional task creates v2 while preserving v1 + review
        self.client.post(
            reverse('shifts:zone_lead_report_submit', args=[self.shift_elapsed.id]),
            {
                'outcome': ShiftCompletionReport.Outcome.COMPLETED,
                'summary_remarks': 'Perimeter verified cleanly.',
                'optional_tasks_notes': 'Optional Photo Log skipped intentionally due to rain.',
            },
        )
        report.refresh_from_db()
        self.assertEqual(report.current_revision.version_number, 2)
        self.assertEqual(report.outcome, ShiftCompletionReport.Outcome.COMPLETED)
        self.assertEqual(ShiftCompletionReportRevision.objects.filter(report=report).count(), 2)
        self.assertEqual(rev1.reviews.first().decision, ShiftCompletionReportReview.Decision.REVISION_REQUESTED)

        # Organizer acknowledges v2
        self.client.force_login(self.org1)
        self.client.post(
            reverse('shifts:organizer_report_review', args=[self.shift_elapsed.id]),
            {'decision': ShiftCompletionReportReview.Decision.ACKNOWLEDGED, 'review_notes': 'Thanks, looks complete.'},
        )
        report.refresh_from_db()
        self.assertEqual(report.review_status, ShiftCompletionReport.ReviewStatus.ACKNOWLEDGED)

        # Immutable snapshots & review records cannot be overwritten
        with self.assertRaises(ValidationError):
            rev1.summary_remarks = 'Tampered'
            rev1.save()


class ShiftTaskPostgresConcurrencyTests(TransactionTestCase):
    """Real PostgreSQL TransactionTestCase concurrency tests for Task & Completion Management."""

    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.org = User.objects.create_user(
            username='conc_t_org',
            email='conc_t_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead = User.objects.create_user(
            username='conc_t_lead',
            email='conc_t_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.vol = User.objects.create_user(
            username='conc_t_vol',
            email='conc_t_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.event = Event.objects.create(
            title='Task Concurrency Expo',
            location='Hall B',
            start_date=date(2026, 12, 18),
            end_date=date(2026, 12, 19),
            status=Event.Status.PUBLISHED,
            organizer=self.org,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Zone Task Concurrency',
            zone_lead=self.lead,
            created_by=self.org,
        )
        now = timezone.now()
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Concurrent Task Shift',
            start_time=now + timedelta(days=5),
            end_time=now + timedelta(days=5, hours=3),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=self.org,
        )
        Signup.objects.create(volunteer=self.vol, shift=self.shift, status=Signup.Status.CONFIRMED)

    def _run_concurrent_tasks(self, tasks):
        barrier = threading.Barrier(len(tasks))
        results = [None] * len(tasks)

        def runner(idx, fn):
            connections.close_all()
            try:
                barrier.wait(timeout=15)
                results[idx] = ('ok', fn())
            except Exception as exc:  # pragma: no cover - inspected below
                results[idx] = ('err', exc)
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=runner, args=(idx, fn))
            for idx, fn in enumerate(tasks)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
            self.assertFalse(t.is_alive(), 'Worker thread timed out / potential deadlock')
        return results

    def test_concurrent_task_submission_vs_direct_verify_postgresql(self):
        task = shift_services.create_shift_task(
            actor=self.lead,
            shift=self.shift,
            data={'title': 'Verify vs Submit Race', 'is_required': True, 'primary_assignee': self.vol},
        )
        results = self._run_concurrent_tasks([
            lambda: shift_services.submit_task_completion(
                actor=self.vol,
                task=ShiftTask.objects.select_related('shift__zone').get(pk=task.pk),
                completion_notes='Volunteer finished',
            ),
            lambda: shift_services.direct_verify_task(
                actor=self.lead,
                task=ShiftTask.objects.select_related('shift__zone').get(pk=task.pk),
                remarks='Zone Lead checked directly',
            ),
        ])

        ok_results = [r for k, r in results if k == 'ok']
        err_results = [r for k, r in results if k == 'err']
        self.assertEqual(len(ok_results), 1)
        self.assertEqual(len(err_results), 1)
        self.assertIsInstance(err_results[0], ValidationError)

        task.refresh_from_db()
        self.assertIn(task.status, (ShiftTask.Status.VERIFIED, ShiftTask.Status.AWAITING_VERIFICATION))
        if task.status == ShiftTask.Status.VERIFIED:
            self.assertEqual(task.verification_method, ShiftTask.VerificationMethod.DIRECT)
            self.assertEqual(TaskSubmission.objects.filter(task=task).count(), 0)
        else:
            self.assertEqual(TaskSubmission.objects.filter(task=task).count(), 1)
        self.assertEqual(AuditLog.objects.filter(entity_type='ShiftTask', result=AuditLog.Result.FAILURE).count(), 1)

    def test_concurrent_report_completed_vs_new_required_task_postgresql(self):
        t1 = shift_services.create_shift_task(
            actor=self.lead,
            shift=self.shift,
            data={'title': 'Existing Required Task', 'is_required': True, 'primary_assignee': self.vol},
        )
        shift_services.direct_verify_task(actor=self.lead, task=t1)

        results = self._run_concurrent_tasks([
            lambda: shift_services.submit_shift_completion_report(
                actor=self.lead,
                shift=Shift.objects.select_related('zone').get(pk=self.shift.pk),
                outcome=ShiftCompletionReport.Outcome.COMPLETED,
            ),
            lambda: shift_services.create_shift_task(
                actor=self.lead,
                shift=Shift.objects.select_related('zone').get(pk=self.shift.pk),
                data={'title': 'Newly Added Required Task', 'is_required': True, 'primary_assignee': self.vol},
            ),
        ])

        # Neither thread deadlocks; if new unverified task committed first, COMPLETED report raises ValidationError
        for kind, val in results:
            if kind == 'err':
                self.assertIsInstance(val, ValidationError)

        report = ShiftCompletionReport.objects.filter(shift=self.shift).first()
        new_task = ShiftTask.objects.filter(shift=self.shift, title='Newly Added Required Task').first()
        self.assertIsNotNone(new_task)
        if report is not None:
            # Report can only exist as COMPLETED if created before Newly Added Required Task was added
            self.assertEqual(len(report.current_revision.task_snapshot), 1)


class SignupLifecycleAndReapplicationTests(TestCase):
    """Comprehensive verification of signup withdrawal/cancellation deadlines, reapplication, history, and UI."""

    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_reapp',
            email='admin_reapp@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='org_reapp',
            email='org_reapp@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead_a = User.objects.create_user(
            username='lead_a_reapp',
            email='lead_a_reapp@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead_b = User.objects.create_user(
            username='lead_b_reapp',
            email='lead_b_reapp@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.vol1 = User.objects.create_user(
            username='vol1_reapp',
            email='vol1_reapp@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol2 = User.objects.create_user(
            username='vol2_reapp',
            email='vol2_reapp@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        today = date.today() + timedelta(days=2)
        self.event = Event.objects.create(
            title='Harbor Cleanup Expo',
            description='Published event',
            location='Waterfront',
            start_date=today,
            end_date=today + timedelta(days=3),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone_a = Zone.objects.create(
            event=self.event,
            name='Zone Alpha',
            zone_lead=self.lead_a,
            created_by=self.organizer,
        )
        self.zone_b = Zone.objects.create(
            event=self.event,
            name='Zone Beta',
            zone_lead=self.lead_b,
            created_by=self.organizer,
        )

        now = timezone.now()
        self.shift_future = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Harbor Check-In',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=3),
            capacity=2,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.shift_started = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Started Midday Shift',
            start_time=now - timedelta(minutes=20),
            end_time=now + timedelta(hours=2),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    def test_pending_withdraw_and_confirmed_cancel_before_and_after_start_time(self):
        # 1. Pending application can be withdrawn before start (preserves VOLUNTEER_WITHDRAWN)
        s_pend = shift_services.create_signup(actor=self.vol1, shift=self.shift_future, notes='Attempt 1')
        self.client.force_login(self.vol1)
        resp = self.client.post(
            reverse('shifts:volunteer_signup_withdraw', args=[s_pend.id]),
            {'cancellation_reason': 'Schedule shifted'},
        )
        self.assertRedirects(resp, reverse('shifts:volunteer_schedule'))
        s_pend.refresh_from_db()
        self.assertEqual(s_pend.status, Signup.Status.CANCELLED)
        self.assertEqual(s_pend.cancellation_type, Signup.CancellationType.VOLUNTEER_WITHDRAWN)
        self.assertEqual(s_pend.cancelled_by, self.vol1)
        self.assertIsNotNone(s_pend.cancelled_at)
        self.assertEqual(s_pend.cancellation_reason, 'Schedule shifted')

        # 2. Pending application CAN be withdrawn even at or after shift start_time,
        #    while Zone Lead and Admin approvals at/after shift start_time are REJECTED.
        s_started_pend = Signup.objects.create(
            volunteer=self.vol1,
            shift=self.shift_started,
            status=Signup.Status.PENDING,
        )

        # Zone Lead approval at/after shift start is rejected and audited as FAILURE
        self.client.force_login(self.lead_a)
        zl_detail = self.client.get(reverse('shifts:zone_lead_signup_detail', args=[s_started_pend.id]))
        self.assertContains(zl_detail, 'already started')
        late_zl_app = self.client.post(
            reverse('shifts:zone_lead_signup_approve', args=[s_started_pend.id]),
            follow=True,
        )
        self.assertContains(late_zl_app, 'before the shift start time')
        s_started_pend.refresh_from_db()
        self.assertEqual(s_started_pend.status, Signup.Status.PENDING)
        self.assertTrue(
            AuditLog.objects.filter(
                action='SIGNUP_APPROVED',
                entity_id=str(s_started_pend.id),
                result=AuditLog.Result.FAILURE,
            ).exists()
        )

        # Admin emergency override approval at/after shift start is also rejected
        self.client.force_login(self.admin)
        adm_detail = self.client.get(reverse('shifts:admin_signup_detail', args=[s_started_pend.id]))
        self.assertContains(adm_detail, 'already started')
        late_adm_app = self.client.post(
            reverse('shifts:admin_signup_approve', args=[s_started_pend.id]),
            {'override_reason': 'Late override attempt'},
            follow=True,
        )
        self.assertContains(late_adm_app, 'before the shift start time')
        s_started_pend.refresh_from_db()
        self.assertEqual(s_started_pend.status, Signup.Status.PENDING)
        self.assertTrue(
            AuditLog.objects.filter(
                action='ADMIN_OVERRIDE_SIGNUP_APPROVED',
                entity_id=str(s_started_pend.id),
                result=AuditLog.Result.FAILURE,
            ).exists()
        )

        # Volunteer CAN withdraw their PENDING application even after shift start
        self.client.force_login(self.vol1)
        sched = self.client.get(reverse('shifts:volunteer_schedule'))
        self.assertNotContains(sched, 'Cannot withdraw after shift has started')
        post_start_withdraw = self.client.post(
            reverse('shifts:volunteer_signup_withdraw', args=[s_started_pend.id]),
            {'cancellation_reason': 'Withdrawing after start because never confirmed'},
        )
        self.assertRedirects(post_start_withdraw, reverse('shifts:volunteer_schedule'))
        s_started_pend.refresh_from_db()
        self.assertEqual(s_started_pend.status, Signup.Status.CANCELLED)
        self.assertEqual(s_started_pend.cancellation_type, Signup.CancellationType.VOLUNTEER_WITHDRAWN)
        self.assertEqual(s_started_pend.cancelled_by, self.vol1)
        self.assertIsNotNone(s_started_pend.cancelled_at)

        # After post-start withdrawal, reapplication remains blocked because shift already started
        with self.assertRaises(ValidationError):
            shift_services.create_signup(actor=self.vol1, shift=self.shift_started)

        # 3 & 4. Confirmed signup cancelled before start vs blocked after start
        s_conf_started = Signup.objects.create(
            volunteer=self.vol2,
            shift=self.shift_started,
            status=Signup.Status.CONFIRMED,
        )
        self.client.force_login(self.vol2)
        late_cancel = self.client.post(
            reverse('shifts:volunteer_signup_cancel', args=[s_conf_started.id]),
            follow=True,
        )
        self.assertContains(late_cancel, 'before the shift start time')
        s_conf_started.refresh_from_db()
        self.assertEqual(s_conf_started.status, Signup.Status.CONFIRMED)

        sched2 = self.client.get(reverse('shifts:volunteer_schedule'))
        self.assertContains(sched2, 'Cannot cancel after shift has started')

    def test_reapplication_allowed_after_rejection_withdrawal_volunteer_and_zone_lead_cancel(self):
        # Attempt 1: Rejected by Zone Lead
        s1 = shift_services.create_signup(actor=self.vol1, shift=self.shift_future, notes='First')
        shift_services.reject_signup(actor=self.lead_a, signup=s1, rejection_reason='Need orientation first')

        self.client.force_login(self.vol1)
        disc_rej = self.client.get(reverse('shifts:volunteer_shift_list'))
        self.assertContains(disc_rej, 'Your previous application was declined. You may apply again.')
        self.assertContains(disc_rej, 'Apply Again')

        # Attempt 2: Volunteer reapplies -> withdrawn -> volunteer notice shown
        s2 = shift_services.create_signup(actor=self.vol1, shift=self.shift_future, notes='Second')
        self.assertNotEqual(s1.id, s2.id)
        shift_services.withdraw_pending_signup(actor=self.vol1, signup=s2, reason='Wrong slot')
        disc_wd = self.client.get(reverse('shifts:volunteer_shift_list'))
        self.assertContains(disc_wd, 'You withdrew your previous application. You may apply again.')

        # Attempt 3: Volunteer reapplies -> approved -> volunteer cancels before start
        s3 = shift_services.create_signup(actor=self.vol1, shift=self.shift_future, notes='Third')
        shift_services.approve_signup(actor=self.lead_a, signup=s3)
        shift_services.cancel_confirmed_signup(actor=self.vol1, signup=s3, reason='Family matter')
        s3.refresh_from_db()
        self.assertEqual(s3.cancellation_type, Signup.CancellationType.VOLUNTEER_CANCELLED)
        disc_vc = self.client.get(reverse('shifts:volunteer_shift_list'))
        self.assertContains(disc_vc, 'You cancelled your previous signup. You may apply again.')

        # Attempt 4: Volunteer reapplies -> approved -> Zone Lead cancels (with cross-zone permission check)
        s4 = shift_services.create_signup(actor=self.vol1, shift=self.shift_future, notes='Fourth')
        shift_services.approve_signup(actor=self.lead_a, signup=s4)

        # Cross-zone Zone Lead denied
        self.client.force_login(self.lead_b)
        self.assertEqual(
            self.client.post(
                reverse('shifts:zone_lead_signup_cancel', args=[s4.id]),
                {'cancellation_reason': 'Unauthorized'},
            ).status_code,
            403,
        )

        # Assigned Zone Lead cancels s4 via HTTP POST
        self.client.force_login(self.lead_a)
        zl_cancel_resp = self.client.post(
            reverse('shifts:zone_lead_signup_cancel', args=[s4.id]),
            {'cancellation_reason': 'Rebalancing shift coverage'},
        )
        self.assertRedirects(zl_cancel_resp, reverse('shifts:zone_lead_signup_detail', args=[s4.id]))
        s4.refresh_from_db()
        self.assertEqual(s4.status, Signup.Status.CANCELLED)
        self.assertEqual(s4.cancellation_type, Signup.CancellationType.ZONE_LEAD_CANCELLED)
        self.assertEqual(s4.cancelled_by, self.lead_a)
        self.assertEqual(s4.cancellation_reason, 'Rebalancing shift coverage')

        self.client.force_login(self.vol1)
        disc_zl = self.client.get(reverse('shifts:volunteer_shift_list'))
        self.assertContains(disc_zl, 'Your previous signup was cancelled. You may apply again.')

        # Attempt 5: Volunteer reapplies -> stays PENDING, all 4 prior historical attempts remain intact
        s5 = shift_services.create_signup(actor=self.vol1, shift=self.shift_future, notes='Fifth attempt')
        self.assertEqual(Signup.objects.filter(volunteer=self.vol1, shift=self.shift_future).count(), 5)
        s1.refresh_from_db()
        s2.refresh_from_db()
        s3.refresh_from_db()
        s4.refresh_from_db()
        self.assertEqual(s1.status, Signup.Status.REJECTED)
        self.assertEqual(s1.rejection_reason, 'Need orientation first')
        self.assertEqual(s2.cancellation_type, Signup.CancellationType.VOLUNTEER_WITHDRAWN)
        self.assertEqual(s3.cancellation_type, Signup.CancellationType.VOLUNTEER_CANCELLED)
        self.assertEqual(s4.cancellation_type, Signup.CancellationType.ZONE_LEAD_CANCELLED)

        # Duplicate active application is blocked both at service and DB levels
        with self.assertRaises(ValidationError):
            shift_services.create_signup(actor=self.vol1, shift=self.shift_future, notes='Duplicate active')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Signup.objects.create(volunteer=self.vol1, shift=self.shift_future, status=Signup.Status.PENDING)

        # Zone Lead Signup Requests queue and Detail view show previous attempts and reasons
        self.client.force_login(self.lead_a)
        req_list = self.client.get(reverse('shifts:zone_lead_request_list'))
        self.assertContains(req_list, 'Need orientation first')
        self.assertContains(req_list, 'Rebalancing shift coverage')

        req_detail = self.client.get(reverse('shifts:zone_lead_signup_detail', args=[s5.id]))
        self.assertContains(req_detail, 'Previous Application History')
        self.assertContains(req_detail, 'Need orientation first')
        self.assertContains(req_detail, 'Family matter')
        self.assertContains(req_detail, 'Rebalancing shift coverage')

        # Volunteer Schedule & Application History preserves all 5 rows
        self.client.force_login(self.vol1)
        sched = self.client.get(reverse('shifts:volunteer_schedule'))
        self.assertContains(sched, 'Complete Application History')
        self.assertContains(sched, 'Need orientation first')
        self.assertContains(sched, 'Family matter')

    def test_reapplication_blocked_for_started_cancelled_unpublished_full_and_overlapping_shifts(self):
        # Setup: vol1 rejected once on shift_future so this is a reapplication scenario
        s_rej = shift_services.create_signup(actor=self.vol1, shift=self.shift_future)
        shift_services.reject_signup(actor=self.lead_a, signup=s_rej, rejection_reason='Full temporarily')

        # 1. Blocked when shift has started
        self.shift_future.start_time = timezone.now() - timedelta(minutes=5)
        self.shift_future.save()
        with self.assertRaises(ValidationError):
            shift_services.create_signup(actor=self.vol1, shift=self.shift_future)
        self.client.force_login(self.vol1)
        detail_started = self.client.get(reverse('shifts:volunteer_shift_detail', args=[self.shift_future.id]))
        self.assertNotContains(detail_started, 'Apply Again')

        # Restore future start time
        self.shift_future.start_time = timezone.now() + timedelta(days=2)
        self.shift_future.save()

        # 2. Blocked when shift is full (capacity=2)
        vol3 = User.objects.create_user(
            username='vol3_reapp',
            email='vol3_reapp@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        Signup.objects.create(volunteer=self.vol2, shift=self.shift_future, status=Signup.Status.CONFIRMED)
        Signup.objects.create(volunteer=vol3, shift=self.shift_future, status=Signup.Status.CONFIRMED)
        # Verify rejected/cancelled do NOT consume capacity, and 2 confirmed == full
        with self.assertRaises(ValidationError):
            shift_services.create_signup(actor=self.vol1, shift=self.shift_future)
        disc_full = self.client.get(reverse('shifts:volunteer_shift_list'))
        self.assertNotContains(disc_full, 'Apply Again')

        # Increase capacity so space opens, test overlap conflict
        self.shift_future.capacity = 4
        self.shift_future.save()

        # 3. Blocked when volunteer has an overlapping confirmed shift
        overlapping = Shift.objects.create(
            event=self.event,
            zone=self.zone_b,
            title='Overlapping Shift',
            start_time=self.shift_future.start_time + timedelta(minutes=30),
            end_time=self.shift_future.end_time + timedelta(minutes=30),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        Signup.objects.create(volunteer=self.vol1, shift=overlapping, status=Signup.Status.CONFIRMED)
        with self.assertRaises(ValidationError):
            shift_services.create_signup(actor=self.vol1, shift=self.shift_future)
        disc_ov = self.client.get(reverse('shifts:volunteer_shift_list'))
        self.assertContains(disc_ov, 'overlapping confirmed shift')
        self.assertNotContains(disc_ov, 'Apply Again')

        # Cancel overlap -> now check unpublished event / draft shift / shift_cancelled block
        Signup.objects.filter(volunteer=self.vol1, shift=overlapping).update(
            status=Signup.Status.CANCELLED,
            cancelled_by=self.vol1,
            cancelled_at=timezone.now(),
            cancellation_type=Signup.CancellationType.VOLUNTEER_CANCELLED,
        )

        # 4. Draft / unpublished event blocks reapplication
        self.shift_future.status = Shift.Status.DRAFT
        self.shift_future.save()
        with self.assertRaises(ValidationError):
            shift_services.create_signup(actor=self.vol1, shift=self.shift_future)

        # 5. Shift cancellation cascades SHIFT_CANCELLED and permanently blocks reapplication
        self.shift_future.status = Shift.Status.PUBLISHED
        self.shift_future.save()
        s_active = shift_services.create_signup(actor=self.vol1, shift=self.shift_future)
        shift_services.cancel_shift(actor=self.organizer, shift=self.shift_future, reason='Severe weather')
        s_active.refresh_from_db()
        self.assertEqual(s_active.cancellation_type, Signup.CancellationType.SHIFT_CANCELLED)
        with self.assertRaises(ValidationError):
            shift_services.create_signup(actor=self.vol1, shift=self.shift_future)

        disc_sc = self.client.get(reverse('shifts:volunteer_shift_list'))
        self.assertContains(disc_sc, 'This shift is no longer available.')
        detail_sc = self.client.get(reverse('shifts:volunteer_shift_detail', args=[self.shift_future.id]))
        self.assertContains(detail_sc, 'This shift is no longer available.')
        self.assertNotContains(detail_sc, 'Apply Again')

    def test_n_plus_one_queries_bounded_across_history_and_request_pages(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from shifts import selectors as shift_selectors

        with CaptureQueriesContext(connection) as base_disc:
            shift_selectors.get_discoverable_shifts_context(self.vol1, {})
        with CaptureQueriesContext(connection) as base_sched:
            shift_selectors.get_volunteer_schedule_context(self.vol1, {})
        with CaptureQueriesContext(connection) as base_zl:
            shift_selectors.get_zone_lead_pending_requests_context(self.lead_a, {})

        # Create 6 shifts with multiple prior attempts + pending requests
        now = timezone.now()
        for idx in range(6):
            sh = Shift.objects.create(
                event=self.event,
                zone=self.zone_a,
                title=f'Scale Shift {idx}',
                start_time=now + timedelta(days=5 + idx),
                end_time=now + timedelta(days=5 + idx, hours=2),
                capacity=5,
                status=Shift.Status.PUBLISHED,
                created_by=self.organizer,
            )
            r1 = shift_services.create_signup(actor=self.vol1, shift=sh)
            shift_services.reject_signup(actor=self.lead_a, signup=r1, rejection_reason=f'Declined {idx}')
            r2 = shift_services.create_signup(actor=self.vol1, shift=sh)
            shift_services.withdraw_pending_signup(actor=self.vol1, signup=r2, reason=f'Withdrawn {idx}')
            shift_services.create_signup(actor=self.vol1, shift=sh)

        with CaptureQueriesContext(connection) as scaled_disc:
            shift_selectors.get_discoverable_shifts_context(self.vol1, {})
        with CaptureQueriesContext(connection) as scaled_sched:
            shift_selectors.get_volunteer_schedule_context(self.vol1, {})
        with CaptureQueriesContext(connection) as scaled_zl:
            zl_ctx = shift_selectors.get_zone_lead_pending_requests_context(self.lead_a, {})

        self.assertEqual(len(zl_ctx['signups']), 6)
        self.assertLessEqual(len(scaled_disc), len(base_disc) + 2)
        self.assertLessEqual(len(scaled_sched), len(base_sched) + 2)
        self.assertLessEqual(len(scaled_zl), len(base_zl) + 2)


class SignupReapplicationPostgresConcurrencyTests(TransactionTestCase):
    """Verify PostgreSQL partial unique constraint & locking block concurrent duplicate reapplications."""

    def setUp(self):
        self.password = 'PgReapp!2026'
        self.organizer = User.objects.create_user(
            username='org_pg_reapp',
            email='org_pg_reapp@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead = User.objects.create_user(
            username='lead_pg_reapp',
            email='lead_pg_reapp@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.vol = User.objects.create_user(
            username='vol_pg_reapp',
            email='vol_pg_reapp@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        today = date.today() + timedelta(days=3)
        self.event = Event.objects.create(
            title='PG Reapply Event',
            location='Main Pier',
            start_date=today,
            end_date=today + timedelta(days=2),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='PG Zone',
            zone_lead=self.lead,
            created_by=self.organizer,
        )
        now = timezone.now()
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='PG Reapply Shift',
            start_time=now + timedelta(days=3),
            end_time=now + timedelta(days=3, hours=3),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        prior = shift_services.create_signup(actor=self.vol, shift=self.shift)
        shift_services.reject_signup(actor=self.lead, signup=prior, rejection_reason='Prior rejection')

    def test_concurrent_reapplication_requests_create_only_one_active_signup_postgresql(self):
        barrier = threading.Barrier(2)
        results = []
        lock = threading.Lock()

        def worker(note_label: str):
            try:
                barrier.wait(timeout=10)
                s = shift_services.create_signup(actor=self.vol, shift=self.shift, notes=note_label)
                with lock:
                    results.append(('ok', s.id))
            except Exception as exc:
                with lock:
                    results.append(('err', exc))
            finally:
                connections.close_all()

        t1 = threading.Thread(target=worker, args=('Race 1',))
        t2 = threading.Thread(target=worker, args=('Race 2',))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        ok_results = [r for k, r in results if k == 'ok']
        err_results = [r for k, r in results if k == 'err']
        self.assertEqual(len(ok_results), 1)
        self.assertEqual(len(err_results), 1)
        self.assertIsInstance(err_results[0], ValidationError)

        # Total: 1 historical REJECTED + 1 new PENDING active signup
        self.assertEqual(Signup.objects.filter(volunteer=self.vol, shift=self.shift).count(), 2)
        self.assertEqual(
            Signup.objects.filter(
                volunteer=self.vol,
                shift=self.shift,
                status__in=(Signup.Status.PENDING, Signup.Status.CONFIRMED),
            ).count(),
            1,
        )


class Phase1LiveUpdatesAndScheduleNotificationsTests(TestCase):
    """Stage 5 Phase 1 tests for /api/live/my-schedule/, Zone Lead badge, and schedule-change notifications."""

    def setUp(self):
        self.password = 'Phase1Pass!2026'
        self.admin = User.objects.create_user(
            username='p1_admin',
            email='p1_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.organizer = User.objects.create_user(
            username='p1_org',
            email='p1_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.lead_a = User.objects.create_user(
            username='p1_lead_a',
            email='p1_lead_a@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.lead_empty = User.objects.create_user(
            username='p1_lead_empty',
            email='p1_lead_empty@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.vol_confirmed = User.objects.create_user(
            username='p1_vol_conf',
            email='p1_vol_conf@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_pending = User.objects.create_user(
            username='p1_vol_pend',
            email='p1_vol_pend@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_rejected = User.objects.create_user(
            username='p1_vol_rej',
            email='p1_vol_rej@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_cancelled = User.objects.create_user(
            username='p1_vol_canc',
            email='p1_vol_canc@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_inactive = User.objects.create_user(
            username='p1_vol_inact',
            email='p1_vol_inact@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            is_active=True,
        )
        self.vol_role_changed = User.objects.create_user(
            username='p1_vol_org',
            email='p1_vol_org@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol_unrelated = User.objects.create_user(
            username='p1_vol_other',
            email='p1_vol_other@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        today = timezone.now().date()
        self.event = Event.objects.create(
            title='Phase 1 Live Festival',
            description='Published event',
            location='Harbor Plaza North',
            start_date=today + timedelta(days=2),
            end_date=today + timedelta(days=5),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.draft_event = Event.objects.create(
            title='Phase 1 Draft Event',
            description='Draft event',
            location='Hidden Hall',
            start_date=today + timedelta(days=2),
            end_date=today + timedelta(days=5),
            status=Event.Status.DRAFT,
            organizer=self.organizer,
        )
        self.zone_a = Zone.objects.create(
            event=self.event,
            name='Alpha Gate',
            zone_lead=self.lead_a,
            created_by=self.organizer,
        )
        self.zone_b = Zone.objects.create(
            event=self.event,
            name='Beta Dock',
            zone_lead=self.lead_empty,
            created_by=self.organizer,
        )
        self.draft_zone = Zone.objects.create(
            event=self.draft_event,
            name='Draft Zone',
            created_by=self.organizer,
        )

        # Build the fixture from the application timezone (Asia/Kolkata): timezone.now()
        # is UTC, so replacing the hour directly would store 10:00 UTC and render 15:30 IST,
        # contradicting the IST time assertions in the schedule-change tests.
        base_day = (timezone.localtime() + timedelta(days=3)).replace(
            hour=10, minute=0, second=0, microsecond=0
        )
        self.shift_pub = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Main Entrance Check-In',
            start_time=base_day,
            end_time=base_day + timedelta(hours=2),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.shift_pub_two = Shift.objects.create(
            event=self.event,
            zone=self.zone_b,
            title='Water Station Team',
            start_time=base_day + timedelta(hours=4),
            end_time=base_day + timedelta(hours=6),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.shift_draft = Shift.objects.create(
            event=self.event,
            zone=self.zone_a,
            title='Unpublished Shift',
            start_time=base_day + timedelta(days=1),
            end_time=base_day + timedelta(days=1, hours=2),
            capacity=4,
            status=Shift.Status.DRAFT,
            created_by=self.organizer,
        )
        self.shift_under_draft_event = Shift.objects.create(
            event=self.draft_event,
            zone=self.draft_zone,
            title='Shift Under Draft Event',
            start_time=base_day + timedelta(days=1),
            end_time=base_day + timedelta(days=1, hours=2),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

        self.s_conf = shift_services.create_signup(actor=self.vol_confirmed, shift=self.shift_pub)
        shift_services.approve_signup(actor=self.lead_a, signup=self.s_conf)

        self.s_pend = shift_services.create_signup(actor=self.vol_pending, shift=self.shift_pub)

        self.s_rej = shift_services.create_signup(actor=self.vol_rejected, shift=self.shift_pub)
        shift_services.reject_signup(actor=self.lead_a, signup=self.s_rej, rejection_reason='Full team')

        self.s_canc = shift_services.create_signup(actor=self.vol_cancelled, shift=self.shift_pub)
        shift_services.withdraw_pending_signup(actor=self.vol_cancelled, signup=self.s_canc)

        self.s_inact = shift_services.create_signup(actor=self.vol_inactive, shift=self.shift_pub)
        User.objects.filter(pk=self.vol_inactive.pk).update(is_active=False)

        self.s_role = shift_services.create_signup(actor=self.vol_role_changed, shift=self.shift_pub)
        User.objects.filter(pk=self.vol_role_changed.pk).update(role=User.Role.ORGANIZER)

        self.s_other = shift_services.create_signup(actor=self.vol_unrelated, shift=self.shift_pub_two)
        shift_services.approve_signup(actor=self.lead_empty, signup=self.s_other)

        # Clear Zone Lead notifications from setup when testing clean 0-count badge baseline
        Notification.objects.filter(recipient=self.lead_a).update(is_read=True, read_at=timezone.now())
        Notification.objects.filter(recipient=self.lead_empty).update(is_read=True, read_at=timezone.now())

    def test_shift_time_change_notifies_only_active_confirmed_and_pending_volunteers(self):
        new_start = self.shift_pub.start_time + timedelta(hours=1)
        new_end = self.shift_pub.end_time + timedelta(hours=1)
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_pub,
            data={
                'zone': self.zone_a,
                'title': self.shift_pub.title,
                'description': self.shift_pub.description,
                'start_time': new_start,
                'end_time': new_end,
                'capacity': self.shift_pub.capacity,
            },
        )

        for eligible in (self.vol_confirmed, self.vol_pending):
            qs = Notification.objects.filter(
                recipient=eligible,
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
            )
            self.assertEqual(qs.count(), 1)
            notif = qs.first()
            self.assertIsNone(notif.signup)
            self.assertEqual(notif.shift_id, self.shift_pub.id)
            self.assertIsNotNone(notif.source_audit_log_id)
            self.assertFalse(notif.is_read)
            self.assertIn(self.event.title, notif.message)
            self.assertIn(self.shift_pub.title, notif.message)
            self.assertIn('10:00 AM', notif.message)
            self.assertIn('11:00 AM', notif.message)

        for excluded in (
            self.vol_rejected,
            self.vol_cancelled,
            self.vol_inactive,
            self.vol_role_changed,
            self.vol_unrelated,
        ):
            self.assertFalse(
                Notification.objects.filter(
                    recipient=excluded,
                    notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
                ).exists()
            )

    def test_second_edit_preserves_history_and_replay_or_duplicate_is_blocked(self):
        # Edit 1: timing change
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_pub,
            data={
                'zone': self.zone_a,
                'title': self.shift_pub.title,
                'description': '',
                'start_time': self.shift_pub.start_time + timedelta(hours=1),
                'end_time': self.shift_pub.end_time + timedelta(hours=1),
                'capacity': self.shift_pub.capacity,
            },
        )
        # Edit 2: zone + capacity change
        self.shift_pub.refresh_from_db()
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_pub,
            data={
                'zone': self.zone_b,
                'title': self.shift_pub.title,
                'description': '',
                'start_time': self.shift_pub.start_time,
                'end_time': self.shift_pub.end_time,
                'capacity': 7,
            },
        )

        notifs = list(
            Notification.objects.filter(
                recipient=self.vol_confirmed,
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
            ).order_by('id')
        )
        self.assertEqual(len(notifs), 2)
        self.assertIn('timing changed', notifs[0].message.lower())
        self.assertIn('Alpha Gate', notifs[1].message)
        self.assertIn('Beta Dock', notifs[1].message)
        self.assertIn('from 5 to 7', notifs[1].message)

        # Replay of identical change event (same AuditLog) creates 0 duplicates
        latest_audit = AuditLog.objects.filter(
            entity_type='Shift',
            entity_id=str(self.shift_pub.id),
            action='SHIFT_UPDATED',
        ).order_by('-id').first()
        with transaction.atomic():
            locked_event = Event.objects.select_for_update().get(pk=self.event.pk)
            locked_shift = Shift.objects.select_for_update().select_related('zone').get(pk=self.shift_pub.pk)
            replayed = shift_services.dispatch_shift_schedule_change_notifications(
                locked_shift=locked_shift,
                locked_event=locked_event,
                change_summary_lines=['Shift capacity changed from 5 to 7 volunteers.'],
                audit_log=latest_audit,
                changed_at=timezone.now(),
            )
        self.assertEqual(replayed, [])
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.vol_confirmed,
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
            ).count(),
            2,
        )

        # DB Partial UniqueConstraint rejects direct duplicate insert for same (recipient, shift, source_audit_log)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Notification.objects.create(
                    recipient=self.vol_confirmed,
                    signup=None,
                    shift=self.shift_pub,
                    source_audit_log=latest_audit,
                    notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
                    title='Dup',
                    message='Dup',
                    is_actionable=False,
                )

    def test_event_location_change_notifies_across_published_shifts_only(self):
        event_services.update_event(
            actor=self.organizer,
            event=self.event,
            data={
                'title': self.event.title,
                'description': self.event.description,
                'location': 'Harbor Plaza South Wing',
                'start_date': self.event.start_date,
                'end_date': self.event.end_date,
                'status': Event.Status.PUBLISHED,
            },
        )
        for recipient in (self.vol_confirmed, self.vol_pending, self.vol_unrelated):
            n = Notification.objects.get(
                recipient=recipient,
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
            )
            self.assertIn('Harbor Plaza North', n.message)
            self.assertIn('Harbor Plaza South Wing', n.message)

        # Draft event location edit produces zero notifications
        event_services.update_event(
            actor=self.organizer,
            event=self.draft_event,
            data={
                'title': self.draft_event.title,
                'description': self.draft_event.description,
                'location': 'Draft Location Two',
                'start_date': self.draft_event.start_date,
                'end_date': self.draft_event.end_date,
                'status': Event.Status.DRAFT,
            },
        )
        self.assertEqual(
            Notification.objects.filter(
                shift=self.shift_under_draft_event,
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
            ).count(),
            0,
        )

    def test_unpublished_shifts_and_metadata_only_edits_create_no_notifications(self):
        # Metadata-only edit on published shift (title/description only)
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_pub,
            data={
                'zone': self.zone_a,
                'title': 'Main Entrance Check-In Renamed',
                'description': 'Clarified description only',
                'start_time': self.shift_pub.start_time,
                'end_time': self.shift_pub.end_time,
                'capacity': self.shift_pub.capacity,
            },
        )
        # Edit on DRAFT shift
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_draft,
            data={
                'zone': self.zone_a,
                'title': self.shift_draft.title,
                'description': '',
                'start_time': self.shift_draft.start_time + timedelta(hours=2),
                'end_time': self.shift_draft.end_time + timedelta(hours=2),
                'capacity': 10,
            },
        )
        self.assertEqual(
            Notification.objects.filter(
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
            ).count(),
            0,
        )

    def test_volunteer_mark_read_mark_all_read_permissions_and_unread_counts(self):
        # Trigger two edits -> 2 unread notifications for vol_confirmed
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_pub,
            data={
                'zone': self.zone_a,
                'title': self.shift_pub.title,
                'description': '',
                'start_time': self.shift_pub.start_time + timedelta(hours=1),
                'end_time': self.shift_pub.end_time + timedelta(hours=1),
                'capacity': self.shift_pub.capacity,
            },
        )
        self.shift_pub.refresh_from_db()
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_pub,
            data={
                'zone': self.zone_a,
                'title': self.shift_pub.title,
                'description': '',
                'start_time': self.shift_pub.start_time,
                'end_time': self.shift_pub.end_time,
                'capacity': 8,
            },
        )

        notifs = list(
            Notification.objects.filter(
                recipient=self.vol_confirmed,
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
            ).order_by('id')
        )
        self.assertEqual(len(notifs), 2)

        # Other volunteer / Zone Lead / Organizer cannot mark vol_confirmed's notification read
        for intruder in (self.vol_pending, self.lead_a, self.organizer):
            self.client.force_login(intruder)
            self.assertEqual(
                self.client.post(reverse('shifts:volunteer_notification_read', args=[notifs[0].id])).status_code,
                403,
            )

        self.client.force_login(self.vol_confirmed)
        dash_resp = self.client.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, 'Unread: 2')

        sched_resp = self.client.get(reverse('shifts:volunteer_schedule'))
        self.assertEqual(sched_resp.status_code, 200)
        self.assertContains(sched_resp, 'Unread: 2')
        self.assertContains(sched_resp, 'data-live-poll-url="/api/live/my-schedule/"')

        # Mark single read preserves ?status= filter redirect and updates count to 1
        mark_one = self.client.post(
            reverse('shifts:volunteer_notification_read', args=[notifs[0].id]),
            {'next': 'schedule', 'status': Signup.Status.CONFIRMED},
        )
        self.assertRedirects(mark_one, f"{reverse('shifts:volunteer_schedule')}?status=CONFIRMED")
        notifs[0].refresh_from_db()
        self.assertTrue(notifs[0].is_read)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.vol_confirmed,
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
                is_read=False,
            ).count(),
            1,
        )

        # Mark all read from dashboard sets unread to 0
        mark_all = self.client.post(
            reverse('shifts:volunteer_notifications_read_all'),
            {'next': 'dashboard'},
        )
        self.assertRedirects(mark_all, reverse('core:volunteer_dashboard'))
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.vol_confirmed,
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
                is_read=False,
            ).count(),
            0,
        )

    def test_zone_lead_signup_requested_uniqueness_and_zero_badge_intact(self):
        # Even at 0 unread notifications, the shared sidebar/header notification badge
        # always renders (hidden) via the unified data-global-notif-badge element.
        self.client.force_login(self.lead_a)
        dash = self.client.get(reverse('core:zone_lead_dashboard'))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, 'data-global-notif-badge')
        self.assertContains(dash, 'hidden')

        req_live = self.client.get(reverse('shifts:live_zone_lead_requests'))
        self.assertEqual(req_live.status_code, 200)
        self.assertEqual(req_live.json()['unread_notifications_count'], 0)

        # Existing SIGNUP_REQUESTED uniqueness guarantees remain enforced
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Notification.objects.create(
                    recipient=self.lead_a,
                    signup=self.s_pend,
                    notification_type=Notification.Type.SIGNUP_REQUESTED,
                    title='Duplicate',
                    message='Duplicate',
                    is_actionable=True,
                )

    def test_shift_deletion_preserves_historical_notification_content(self):
        shift_services.update_shift(
            actor=self.organizer,
            shift=self.shift_pub_two,
            data={
                'zone': self.zone_b,
                'title': self.shift_pub_two.title,
                'description': '',
                'start_time': self.shift_pub_two.start_time + timedelta(hours=1),
                'end_time': self.shift_pub_two.end_time + timedelta(hours=1),
                'capacity': 6,
            },
        )
        notif = Notification.objects.get(
            recipient=self.vol_unrelated,
            shift=self.shift_pub_two,
            notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
        )
        saved_message = notif.message
        saved_title = notif.title

        # Clear signups so Shift can be deleted, then delete Shift
        Signup.objects.filter(shift=self.shift_pub_two).delete()
        self.shift_pub_two.delete()

        notif.refresh_from_db()
        self.assertIsNone(notif.shift)
        self.assertEqual(notif.title, saved_title)
        self.assertEqual(notif.message, saved_message)

    def test_live_my_schedule_api_permissions_filters_and_cache_headers(self):
        endpoint = reverse('shifts:live_volunteer_schedule')
        self.assertEqual(self.client.get(endpoint).status_code, 302)

        for denied in (self.admin, self.organizer, self.lead_a):
            self.client.force_login(denied)
            self.assertEqual(self.client.get(endpoint).status_code, 403)

        self.client.force_login(self.vol_confirmed)
        ok_resp = self.client.get(endpoint, {'status': Signup.Status.CONFIRMED})
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(
            ok_resp.headers.get('Cache-Control'),
            'no-store, no-cache, must-revalidate, private',
        )
        payload = ok_resp.json()
        self.assertEqual(payload['status_filter'], Signup.Status.CONFIRMED)
        self.assertEqual(payload['confirmed_count'], 1)
        self.assertIn(self.shift_pub.title, payload['html'])

        empty_resp = self.client.get(endpoint, {'status': Signup.Status.REJECTED})
        self.assertEqual(empty_resp.status_code, 200)
        self.assertIn('No shift registrations found.', empty_resp.json()['html'])


class Phase1ScheduleChangeRollbackTransactionTests(TransactionTestCase):
    """Verify PostgreSQL transaction rollback removes schedule-change Notifications and AuditLogs."""

    def setUp(self):
        self.organizer = User.objects.create_user(
            username='p1_rb_org',
            email='p1_rb_org@example.com',
            password='Phase1Rollback!2026',
            role=User.Role.ORGANIZER,
        )
        self.lead = User.objects.create_user(
            username='p1_rb_lead',
            email='p1_rb_lead@example.com',
            password='Phase1Rollback!2026',
            role=User.Role.ZONE_LEAD,
        )
        self.vol = User.objects.create_user(
            username='p1_rb_vol',
            email='p1_rb_vol@example.com',
            password='Phase1Rollback!2026',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        today = timezone.now().date()
        self.event = Event.objects.create(
            title='Rollback Event',
            location='Original Hall',
            start_date=today + timedelta(days=2),
            end_date=today + timedelta(days=4),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Rollback Zone',
            zone_lead=self.lead,
            created_by=self.organizer,
        )
        start = timezone.now() + timedelta(days=3)
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Rollback Shift',
            start_time=start,
            end_time=start + timedelta(hours=2),
            capacity=3,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.signup = shift_services.create_signup(actor=self.vol, shift=self.shift)
        shift_services.approve_signup(actor=self.lead, signup=self.signup)

    def test_failed_shift_update_rolls_back_notifications_and_audit_log(self):
        # Capacity reduction failure rolls back cleanly without creating notifications or audit entries
        with self.assertRaises(ValidationError):
            shift_services.update_shift(
                actor=self.organizer,
                shift=self.shift,
                data={
                    'zone': self.zone,
                    'title': self.shift.title,
                    'description': '',
                    'start_time': self.shift.start_time + timedelta(hours=1),
                    'end_time': self.shift.end_time + timedelta(hours=1),
                    'capacity': 0,
                },
            )
        self.assertEqual(
            Notification.objects.filter(notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED).count(),
            0,
        )
        self.assertFalse(AuditLog.objects.filter(action='SHIFT_UPDATED', entity_id=str(self.shift.id)).exists())

        # Mid-transaction error after notification dispatch rolls back Notification, AuditLog, and Shift changes
        original_dispatch = shift_services.dispatch_shift_schedule_change_notifications

        def failing_after_dispatch(*args, **kwargs):
            original_dispatch(*args, **kwargs)
            raise RuntimeError('Simulated post-dispatch DB failure')

        original_end = self.shift.end_time
        with mock.patch('shifts.services.dispatch_shift_schedule_change_notifications', side_effect=failing_after_dispatch):
            with self.assertRaises(RuntimeError):
                shift_services.update_shift(
                    actor=self.organizer,
                    shift=self.shift,
                    data={
                        'zone': self.zone,
                        'title': self.shift.title,
                        'description': '',
                        'start_time': self.shift.start_time + timedelta(hours=1),
                        'end_time': self.shift.end_time + timedelta(hours=1),
                        'capacity': 4,
                    },
                )

        self.shift.refresh_from_db()
        self.assertEqual(self.shift.end_time, original_end)
        self.assertEqual(self.shift.capacity, 3)
        self.assertEqual(
            Notification.objects.filter(notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED).count(),
            0,
        )
        self.assertFalse(AuditLog.objects.filter(action='SHIFT_UPDATED', entity_id=str(self.shift.id)).exists())

    def test_failed_event_update_rolls_back_notifications_and_audit_log(self):
        original_notify = shift_services.notify_event_location_changed

        def failing_after_event_notify(*args, **kwargs):
            original_notify(*args, **kwargs)
            raise RuntimeError('Simulated event location update failure')

        with mock.patch('events.services.notify_event_location_changed', side_effect=failing_after_event_notify):
            with self.assertRaises(RuntimeError):
                event_services.update_event(
                    actor=self.organizer,
                    event=self.event,
                    data={
                        'title': self.event.title,
                        'description': '',
                        'location': 'Should Rollback Hall',
                        'start_date': self.event.start_date,
                        'end_date': self.event.end_date,
                        'status': Event.Status.PUBLISHED,
                    },
                )

        self.event.refresh_from_db()
        self.assertEqual(self.event.location, 'Original Hall')
        self.assertEqual(
            Notification.objects.filter(notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED).count(),
            0,
        )
        self.assertFalse(AuditLog.objects.filter(action='EVENT_UPDATED', entity_id=str(self.event.id)).exists())


class OrganizerShiftSearchTests(TestCase):
    """Phase 4 regression tests for Organizer/Admin keyword shift search, scoping, and pagination."""

    def setUp(self):
        self.password = 'Str0ngPass!2026'
        self.admin = User.objects.create_user(
            username='admin_p4s',
            email='admin_p4s@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.org_a = User.objects.create_user(
            username='org_a_p4s',
            email='org_a_p4s@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org_b = User.objects.create_user(
            username='org_b_p4s',
            email='org_b_p4s@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.volunteer = User.objects.create_user(
            username='vol_p4s',
            email='vol_p4s@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.zone_lead = User.objects.create_user(
            username='lead_p4s',
            email='lead_p4s@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )

        self.event_a = Event.objects.create(
            title='Harbor Cleanup Beacon',
            description='Coastal volunteers',
            location='Pier 9',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 12),
            status=Event.Status.PUBLISHED,
            organizer=self.org_a,
        )
        self.zone_a1 = Zone.objects.create(
            event=self.event_a,
            name='North Pier BeaconZone',
            description='Dockside zone',
            created_by=self.org_a,
        )
        self.zone_a2 = Zone.objects.create(
            event=self.event_a,
            name='South Logistics Gate',
            description='Supply hub',
            created_by=self.org_a,
        )

        self.event_b = Event.objects.create(
            title='Private Summit Beacon',
            description='Org B event',
            location='Other Hall',
            start_date=date(2026, 12, 14),
            end_date=date(2026, 12, 15),
            status=Event.Status.PUBLISHED,
            organizer=self.org_b,
        )
        self.zone_b = Zone.objects.create(
            event=self.event_b,
            name='Beacon Secret Sector',
            description='Org B zone',
            created_by=self.org_b,
        )

        base_start = timezone.now() + timedelta(days=5)
        self.shift_a_beacon = Shift.objects.create(
            event=self.event_a,
            zone=self.zone_a1,
            title='Beacon Registration Desk',
            description='Coordinate Beacon arrival badges and harbor packets',
            start_time=base_start,
            end_time=base_start + timedelta(hours=3),
            capacity=6,
            status=Shift.Status.PUBLISHED,
            created_by=self.org_a,
        )
        self.shift_a_medical = Shift.objects.create(
            event=self.event_a,
            zone=self.zone_a2,
            title='First Aid Triage Post',
            description='Support clinic kit staging',
            start_time=base_start + timedelta(hours=4),
            end_time=base_start + timedelta(hours=7),
            capacity=4,
            status=Shift.Status.DRAFT,
            created_by=self.org_a,
        )
        self.shift_b_beacon = Shift.objects.create(
            event=self.event_b,
            zone=self.zone_b,
            title='Beacon Exclusive Shift',
            description='Org B confidential shift',
            start_time=base_start + timedelta(hours=1),
            end_time=base_start + timedelta(hours=4),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.org_b,
        )

    def test_case_insensitive_partial_search_by_shift_event_and_zone_without_duplicates(self):
        self.client.force_login(self.org_a)

        # Matches title, description, event.title, AND zone.name -> must still appear once
        resp_multi = self.client.get(reverse('shifts:shift_list'), {'q': 'beac'})
        self.assertEqual(resp_multi.status_code, 200)
        results_multi = list(resp_multi.context['shifts'])
        self.assertEqual(len(results_multi), 2)
        self.assertIn(self.shift_a_beacon, results_multi)
        self.assertIn(self.shift_a_medical, results_multi)  # matches event title "Harbor Cleanup Beacon"
        self.assertNotIn(self.shift_b_beacon, results_multi)

        # Shift-only keyword
        resp_title = self.client.get(reverse('shifts:shift_list'), {'q': 'triage'})
        self.assertEqual(list(resp_title.context['shifts']), [self.shift_a_medical])

        # Zone-only keyword
        resp_zone = self.client.get(reverse('shifts:shift_list'), {'q': 'south logistics'})
        self.assertEqual(list(resp_zone.context['shifts']), [self.shift_a_medical])

        # Combined status filter + search
        resp_combo = self.client.get(
            reverse('shifts:shift_list'),
            {'q': 'harbor', 'status': Shift.Status.PUBLISHED},
        )
        self.assertEqual(list(resp_combo.context['shifts']), [self.shift_a_beacon])

    def test_cross_organizer_isolation_and_foreign_event_filter_blocked(self):
        self.client.force_login(self.org_a)
        resp = self.client.get(reverse('shifts:shift_list'), {'q': 'Exclusive'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context['shifts']), 0)
        self.assertContains(resp, 'No shifts match the current search or filters.')
        self.assertNotContains(resp, 'Beacon Exclusive Shift')

        # Attempting to filter explicitly by Org B's event ID or zone ID must return 0 rows
        resp_foreign_event = self.client.get(
            reverse('shifts:shift_list'),
            {'event': self.event_b.id},
        )
        self.assertEqual(len(resp_foreign_event.context['shifts']), 0)

    def test_admin_retains_global_keyword_shift_search_across_organizers(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('shifts:shift_list'), {'q': 'Beacon Exclusive'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(list(resp.context['shifts']), [self.shift_b_beacon])

        resp_all_beacon = self.client.get(reverse('shifts:shift_list'), {'q': 'Beacon'})
        self.assertIn(self.shift_a_beacon, list(resp_all_beacon.context['shifts']))
        self.assertIn(self.shift_b_beacon, list(resp_all_beacon.context['shifts']))

    def test_pagination_preserves_search_query_and_filters(self):
        base_start = timezone.now() + timedelta(days=10)
        for idx in range(26):
            Shift.objects.create(
                event=self.event_a,
                zone=self.zone_a1,
                title=f'Harbor Surge Shift {idx:02d}',
                start_time=base_start + timedelta(hours=idx),
                end_time=base_start + timedelta(hours=idx + 1),
                capacity=3,
                status=Shift.Status.PUBLISHED,
                created_by=self.org_a,
            )

        self.client.force_login(self.org_a)
        resp_p1 = self.client.get(
            reverse('shifts:shift_list'),
            {'q': 'Harbor Surge', 'status': Shift.Status.PUBLISHED},
        )
        self.assertEqual(resp_p1.status_code, 200)
        self.assertEqual(resp_p1.context['total_count'], 26)
        self.assertEqual(len(resp_p1.context['shifts']), 25)
        self.assertContains(resp_p1, 'q=Harbor%20Surge&status=PUBLISHED&page=2')

        resp_p2 = self.client.get(
            reverse('shifts:shift_list'),
            {'q': 'Harbor Surge', 'status': Shift.Status.PUBLISHED, 'page': 2},
        )
        self.assertEqual(resp_p2.status_code, 200)
        self.assertEqual(len(resp_p2.context['shifts']), 1)
        self.assertContains(resp_p2, 'Harbor Surge Shift 25')
        self.assertContains(resp_p2, 'q=Harbor%20Surge&status=PUBLISHED&page=1')

    def test_rbac_blocks_volunteer_and_zone_lead_from_shift_search(self):
        for role_user in (self.volunteer, self.zone_lead):
            self.client.force_login(role_user)
            resp = self.client.get(reverse('shifts:shift_list'), {'q': 'Beacon'})
            self.assertEqual(resp.status_code, 403)


class ShiftCreateIdempotencyTests(TestCase):
    """Duplicate-shift protection for the Create Shift form (single-use token ledger)."""

    password = 'IdemPass!2026'

    def setUp(self):
        self.org1 = User.objects.create_user(
            username='idem_org1',
            email='idem_org1@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.org2 = User.objects.create_user(
            username='idem_org2',
            email='idem_org2@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='idem_lead',
            email='idem_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.event1 = Event.objects.create(
            title='Idempotency Expo',
            location='Hall 1',
            start_date=date(2026, 12, 12),
            end_date=date(2026, 12, 13),
            status=Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        self.event2 = Event.objects.create(
            title='Second Organizer Expo',
            location='Hall 2',
            start_date=date(2026, 12, 12),
            end_date=date(2026, 12, 13),
            status=Event.Status.PUBLISHED,
            organizer=self.org2,
        )
        self.zone1 = Zone.objects.create(
            event=self.event1,
            name='Gate A',
            zone_lead=self.zone_lead,
            created_by=self.org1,
        )
        self.zone2 = Zone.objects.create(
            event=self.event2,
            name='Gate B',
            created_by=self.org2,
        )

    def _create_url(self, event=None) -> str:
        return reverse('shifts:shift_create', args=[(event or self.event1).id])

    def _render_token(self, *, user=None, event=None) -> str:
        """Render the Create Shift form and return the token it issued."""
        self.client.force_login(user or self.org1)
        response = self.client.get(self._create_url(event))
        self.assertEqual(response.status_code, 200)
        token = response.context['submission_token']
        self.assertTrue(token)
        return token

    def _future_window(self):
        start = timezone.now() + timedelta(days=5)
        return start, start + timedelta(hours=2)

    def _payload(self, token, *, zone=None, title='Idempotent Gate Shift') -> dict:
        start, end = self._future_window()
        return {
            'submission_token': token,
            'zone': (zone or self.zone1).id,
            'title': title,
            'description': 'Handle arrivals',
            'start_time': timezone.localtime(start).strftime('%Y-%m-%dT%H:%M'),
            'end_time': timezone.localtime(end).strftime('%Y-%m-%dT%H:%M'),
            'capacity': 5,
            'status': Shift.Status.PUBLISHED,
        }

    def test_valid_token_creates_exactly_one_shift(self):
        token = self._render_token()
        response = self.client.post(self._create_url(), self._payload(token))

        self.assertEqual(Shift.objects.filter(event=self.event1).count(), 1)
        shift = Shift.objects.get(event=self.event1)
        self.assertEqual(shift.title, 'Idempotent Gate Shift')
        self.assertRedirects(response, reverse('shifts:shift_detail', args=[shift.id]))

        claim = IdempotentSubmission.objects.get()
        self.assertEqual(claim.scope, 'shift-create')
        self.assertEqual(claim.actor_id, self.org1.id)
        self.assertEqual(claim.entity_id, shift.id)

        self.assertEqual(
            AuditLog.objects.filter(
                action='SHIFT_CREATED',
                entity_type='Shift',
                entity_id=str(shift.id),
            ).count(),
            1,
        )
        self.assertEqual(Notification.objects.filter(shift=shift).count(), 1)

    def test_reposting_same_token_returns_the_original_shift(self):
        token = self._render_token()
        self.client.post(self._create_url(), self._payload(token))
        shift = Shift.objects.get(event=self.event1)

        replay = self.client.post(self._create_url(), self._payload(token), follow=True)

        self.assertEqual(replay.status_code, 200)
        self.assertEqual(
            replay.redirect_chain[0][0],
            reverse('shifts:shift_detail', args=[shift.id]),
        )
        self.assertContains(replay, 'This form was already submitted.')
        self.assertEqual(Shift.objects.filter(event=self.event1).count(), 1)
        self.assertEqual(Shift.objects.get(event=self.event1).id, shift.id)

    def test_replay_creates_no_additional_audit_entries_or_notifications(self):
        token = self._render_token()
        self.client.post(self._create_url(), self._payload(token))
        shift = Shift.objects.get(event=self.event1)
        audit_count = AuditLog.objects.count()
        notification_count = Notification.objects.count()

        self.client.post(self._create_url(), self._payload(token))

        self.assertEqual(Shift.objects.count(), 1)
        self.assertEqual(AuditLog.objects.count(), audit_count)
        self.assertEqual(
            AuditLog.objects.filter(action='SHIFT_CREATED', entity_id=str(shift.id)).count(),
            1,
        )
        self.assertEqual(Notification.objects.count(), notification_count)
        self.assertEqual(
            Notification.objects.filter(
                shift=shift,
                notification_type=Notification.Type.SHIFT_CREATED,
            ).count(),
            1,
        )
        self.assertEqual(IdempotentSubmission.objects.count(), 1)

    def test_two_renders_with_identical_details_create_two_independent_shifts(self):
        token_a = self._render_token()
        token_b = self._render_token()
        self.assertNotEqual(token_a, token_b)

        payload_a = self._payload(token_a)
        payload_b = self._payload(token_b)
        payload_b['start_time'] = payload_a['start_time']
        payload_b['end_time'] = payload_a['end_time']
        self.assertEqual(
            {k: v for k, v in payload_a.items() if k != 'submission_token'},
            {k: v for k, v in payload_b.items() if k != 'submission_token'},
        )

        self.client.post(self._create_url(), payload_a)
        self.client.post(self._create_url(), payload_b)

        shifts = Shift.objects.filter(event=self.event1, title='Idempotent Gate Shift')
        self.assertEqual(shifts.count(), 2)
        self.assertEqual(len({s.id for s in shifts}), 2)
        self.assertEqual(IdempotentSubmission.objects.count(), 2)
        self.assertEqual(AuditLog.objects.filter(action='SHIFT_CREATED').count(), 2)
        self.assertEqual(
            Notification.objects.filter(notification_type=Notification.Type.SHIFT_CREATED).count(),
            2,
        )

    def test_invalid_or_missing_tokens_are_rejected_with_otherwise_valid_form(self):
        for label, token in (
            ('missing', None),
            ('blank', ''),
            ('too short', 'a' * 15),
            ('too long', 'a' * 129),
            ('illegal characters', 'a' * 20 + '!'),
        ):
            with self.subTest(label=label):
                self.client.force_login(self.org1)
                payload = self._payload('placeholder')
                if token is None:
                    payload.pop('submission_token')
                else:
                    payload['submission_token'] = token

                response = self.client.post(self._create_url(), payload)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'This form is no longer valid.')
                self.assertEqual(Shift.objects.count(), 0)
                self.assertEqual(IdempotentSubmission.objects.count(), 0)
                self.assertEqual(AuditLog.objects.filter(action='SHIFT_CREATED').count(), 0)
                self.assertEqual(Notification.objects.count(), 0)

    def test_token_issued_to_another_actor_cannot_reach_that_actor_s_shift(self):
        org1_token = self._render_token(user=self.org1)
        self.client.post(self._create_url(self.event1), self._payload(org1_token))
        org1_shift = Shift.objects.get(event=self.event1)

        # org2 submits org1's token to their own event: the hash is actor-scoped, so
        # this is a brand new submission for org2 and must never resolve to org1's shift.
        self.client.force_login(self.org2)
        response = self.client.post(
            self._create_url(self.event2),
            self._payload(org1_token, zone=self.zone2, title='Org2 Gate Shift'),
        )
        self.assertEqual(response.status_code, 302)

        org2_shift = Shift.objects.get(event=self.event2)
        self.assertNotEqual(org2_shift.id, org1_shift.id)
        self.assertEqual(org2_shift.created_by_id, self.org2.id)
        self.assertEqual(Shift.objects.filter(event=self.event1).count(), 1)

        # Replaying that token as org2 resolves to org2's own shift, never org1's.
        replay = self.client.post(
            self._create_url(self.event2),
            self._payload(org1_token, zone=self.zone2, title='Org2 Gate Shift'),
            follow=True,
        )
        self.assertEqual(
            replay.redirect_chain[0][0],
            reverse('shifts:shift_detail', args=[org2_shift.id]),
        )
        self.assertEqual(Shift.objects.filter(event=self.event2).count(), 1)
        org1_shift.refresh_from_db()
        self.assertEqual(org1_shift.created_by_id, self.org1.id)
        self.assertEqual(IdempotentSubmission.objects.count(), 2)

    def test_failed_creation_rolls_back_the_idempotency_claim(self):
        token = self._render_token()
        start, end = self._future_window()
        data = {
            'zone': self.zone2,  # belongs to org2's event, not self.event1
            'title': 'Rollback Shift',
            'description': '',
            'start_time': start,
            'end_time': end,
            'capacity': 3,
            'status': Shift.Status.DRAFT,
        }

        with self.assertRaises(ValidationError):
            shift_services.create_shift_from_submission(
                actor=self.org1,
                event=self.event1,
                data=data,
                token=token,
            )

        self.assertEqual(IdempotentSubmission.objects.count(), 0)
        self.assertEqual(Shift.objects.count(), 0)
        self.assertEqual(AuditLog.objects.filter(action='SHIFT_CREATED').count(), 0)

        # The same token is still usable once the invalid data is corrected.
        data['zone'] = self.zone1
        shift, created = shift_services.create_shift_from_submission(
            actor=self.org1,
            event=self.event1,
            data=data,
            token=token,
        )
        self.assertTrue(created)
        self.assertEqual(Shift.objects.count(), 1)
        self.assertEqual(IdempotentSubmission.objects.get().entity_id, shift.id)

    def test_edit_path_is_unaffected_by_the_submission_ledger(self):
        token = self._render_token()
        self.client.post(self._create_url(), self._payload(token))
        shift = Shift.objects.get(event=self.event1)

        edit_url = reverse('shifts:shift_edit', args=[shift.id])
        form_page = self.client.get(edit_url)
        self.assertEqual(form_page.status_code, 200)
        self.assertNotContains(form_page, 'name="submission_token"')

        start, end = self._future_window()
        response = self.client.post(
            edit_url,
            {
                'zone': self.zone1.id,
                'title': 'Edited Gate Shift',
                'description': 'Updated duties',
                'start_time': timezone.localtime(start).strftime('%Y-%m-%dT%H:%M'),
                'end_time': timezone.localtime(end).strftime('%Y-%m-%dT%H:%M'),
                'capacity': 9,
            },
        )

        self.assertRedirects(response, reverse('shifts:shift_detail', args=[shift.id]))
        shift.refresh_from_db()
        self.assertEqual(shift.title, 'Edited Gate Shift')
        self.assertEqual(shift.capacity, 9)
        self.assertEqual(IdempotentSubmission.objects.count(), 1)
        self.assertEqual(AuditLog.objects.filter(action='SHIFT_CREATED').count(), 1)
        self.assertEqual(Shift.objects.filter(event=self.event1).count(), 1)


class ShiftCreateIdempotencyConcurrencyTests(TransactionTestCase):
    """Proves one token cannot create two shifts across independent DB connections."""

    password = 'IdemRace!2026'

    def setUp(self):
        self.organizer = User.objects.create_user(
            username='idem_race_org',
            email='idem_race_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.zone_lead = User.objects.create_user(
            username='idem_race_lead',
            email='idem_race_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.event = Event.objects.create(
            title='Idempotency Race Summit',
            location='Hall R',
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 21),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Race Gate',
            zone_lead=self.zone_lead,
            created_by=self.organizer,
        )

    def _run_concurrent_tasks(self, tasks):
        barrier = threading.Barrier(len(tasks))
        results = [None] * len(tasks)

        def runner(idx, fn):
            connections.close_all()
            try:
                barrier.wait(timeout=15)
                results[idx] = ('ok', fn())
            except Exception as exc:  # pragma: no cover - inspected below
                results[idx] = ('err', exc)
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=runner, args=(idx, fn), daemon=True)
            for idx, fn in enumerate(tasks)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        alive_threads = [thread for thread in threads if thread.is_alive()]
        self.assertFalse(
            alive_threads,
            f'{len(alive_threads)} worker thread(s) timed out / potential deadlock',
        )
        return results

    def test_concurrent_same_token_creates_one_shift_only(self):
        self.client.force_login(self.organizer)
        form_response = self.client.get(reverse('shifts:shift_create', args=[self.event.id]))
        self.assertEqual(form_response.status_code, 200)
        token = form_response.context['submission_token']

        start = timezone.now() + timedelta(days=6)
        base_data = {
            'zone': self.zone,
            'title': 'Racing Gate Shift',
            'description': '',
            'start_time': start,
            'end_time': start + timedelta(hours=2),
            'capacity': 4,
            'status': Shift.Status.PUBLISHED,
        }

        def submit():
            return shift_services.create_shift_from_submission(
                actor=self.organizer,
                event=self.event,
                data=dict(base_data),
                token=token,
            )

        results = self._run_concurrent_tasks([submit, submit])

        errors = [payload for kind, payload in results if kind == 'err']
        self.assertFalse(errors, [repr(error) for error in errors])
        successes = [payload for kind, payload in results if kind == 'ok']
        self.assertEqual(len(successes), 2)

        shift_ids = {shift.id for shift, _created in successes}
        self.assertEqual(len(shift_ids), 1, 'Both requests must resolve to the same shift')
        created_flags = sorted(created for _shift, created in successes)
        self.assertEqual(created_flags, [False, True])

        self.assertEqual(Shift.objects.filter(event=self.event).count(), 1)
        self.assertEqual(IdempotentSubmission.objects.count(), 1)
        self.assertEqual(AuditLog.objects.filter(action='SHIFT_CREATED').count(), 1)
        self.assertEqual(
            Notification.objects.filter(notification_type=Notification.Type.SHIFT_CREATED).count(),
            1,
        )


