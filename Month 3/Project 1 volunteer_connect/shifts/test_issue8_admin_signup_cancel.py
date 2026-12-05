"""Issue #8: Admin-only emergency cancellation of CONFIRMED signups.

The dedicated Admin action reuses ``shifts.services.cancel_signup_by_zone_lead`` with
``require_confirmed=True``, so a confirmed spot can be freed without turning a pending
request into a cancellation and without duplicating cancellation business logic.
"""
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from events.models import Event, Zone
from shifts.models import Attendance, Notification, Shift, ShiftTask, Signup

__all__ = ['AdminConfirmedSignupCancellationTests']


class AdminConfirmedSignupCancellationTests(TestCase):
    password = 'Str0ngPass!2026'
    override_reason = 'Zone Lead unreachable; coverage must be rebalanced'
    cancellation_reason = 'Admin rebalanced shift coverage'

    def setUp(self):
        self.organizer = User.objects.create_user(
            username='i8_org',
            email='i8_org@example.com',
            password=self.password,
            role=User.Role.ORGANIZER,
        )
        self.admin = User.objects.create_user(
            username='i8_admin',
            email='i8_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
        )
        self.lead = User.objects.create_user(
            username='i8_lead',
            email='i8_lead@example.com',
            password=self.password,
            role=User.Role.ZONE_LEAD,
        )
        self.volunteer = User.objects.create_user(
            username='i8_vol',
            email='i8_vol@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.other_volunteer = User.objects.create_user(
            username='i8_vol_other',
            email='i8_vol_other@example.com',
            password=self.password,
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        today = timezone.localdate()
        self.event = Event.objects.create(
            title='Admin Cancel Expo',
            location='Depot',
            start_date=today,
            end_date=today + timedelta(days=10),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Main Gate',
            zone_lead=self.lead,
            created_by=self.organizer,
        )
        now = timezone.now()
        self.shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Future Gate Duty',
            start_time=now + timedelta(days=2),
            end_time=now + timedelta(days=2, hours=3),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        self.started_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Already Started Gate Duty',
            start_time=now - timedelta(hours=1),
            end_time=now + timedelta(hours=1),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    # --- helpers ---------------------------------------------------------

    def _signup(self, status, *, volunteer=None, shift=None):
        return Signup.objects.create(
            volunteer=volunteer or self.volunteer,
            shift=shift or self.shift,
            status=status,
        )

    def _post_cancel(self, signup, **overrides):
        payload = {
            'override_reason': self.override_reason,
            'cancellation_reason': self.cancellation_reason,
        }
        payload.update(overrides)
        return self.client.post(
            reverse('shifts:admin_signup_cancel', args=[signup.id]),
            payload,
        )

    # --- success path ----------------------------------------------------

    def test_admin_cancels_confirmed_signup_with_audit_notification_and_task_detachment(self):
        signup = self._signup(Signup.Status.CONFIRMED)
        task = ShiftTask.objects.create(
            shift=self.shift,
            title='Check-In Desk',
            primary_assignee=self.volunteer,
            created_by=self.organizer,
        )

        self.client.force_login(self.admin)
        response = self._post_cancel(signup)

        self.assertRedirects(
            response,
            reverse('shifts:admin_signup_detail', args=[signup.id]),
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CANCELLED)
        self.assertEqual(signup.cancellation_type, Signup.CancellationType.ZONE_LEAD_CANCELLED)
        self.assertEqual(signup.cancelled_by, self.admin)
        self.assertEqual(signup.cancellation_reason, self.cancellation_reason)
        self.assertIsNotNone(signup.cancelled_at)

        audit = AuditLog.objects.get(
            action='ADMIN_OVERRIDE_SIGNUP_CANCELLED',
            entity_type='Signup',
            entity_id=str(signup.id),
        )
        self.assertEqual(audit.result, AuditLog.Result.SUCCESS)
        self.assertEqual(audit.actor, self.admin)
        self.assertEqual(audit.reason, self.override_reason)
        self.assertIn(self.cancellation_reason, audit.details)

        notification = Notification.objects.get(recipient=self.volunteer, signup=signup)
        self.assertEqual(notification.notification_type, Notification.Type.SIGNUP_CANCELLED)
        self.assertIn(self.cancellation_reason, notification.message)

        task.refresh_from_db()
        self.assertIsNone(task.primary_assignee)

    def test_confirmed_signup_page_renders_confirmation_prompt_and_form(self):
        signup = self._signup(Signup.Status.CONFIRMED)
        self.client.force_login(self.admin)

        page = self.client.get(reverse('shifts:admin_signup_detail', args=[signup.id]))

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Emergency Cancel Confirmed Signup')
        self.assertContains(page, 'data-confirm="Emergency-cancel ')
        self.assertContains(page, reverse('shifts:admin_signup_cancel', args=[signup.id]))

    # --- reason validation ----------------------------------------------

    def test_missing_override_reason_leaves_confirmed_signup_unchanged(self):
        signup = self._signup(Signup.Status.CONFIRMED)
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('shifts:admin_signup_cancel', args=[signup.id]),
            {'override_reason': '   ', 'cancellation_reason': self.cancellation_reason},
            follow=True,
        )

        self.assertContains(response, 'non-empty emergency override reason is required')
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CONFIRMED)
        self.assertIsNone(signup.cancelled_at)
        self.assertIsNone(signup.cancelled_by)
        self.assertFalse(
            AuditLog.objects.filter(
                action='ADMIN_OVERRIDE_SIGNUP_CANCELLED',
                entity_id=str(signup.id),
            ).exists()
        )
        self.assertFalse(Notification.objects.filter(signup=signup).exists())

    def test_missing_cancellation_reason_leaves_confirmed_signup_unchanged(self):
        signup = self._signup(Signup.Status.CONFIRMED)
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('shifts:admin_signup_cancel', args=[signup.id]),
            {'override_reason': self.override_reason, 'cancellation_reason': ' '},
            follow=True,
        )

        self.assertContains(response, 'non-empty cancellation reason is required')
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CONFIRMED)
        self.assertFalse(
            AuditLog.objects.filter(
                action='ADMIN_OVERRIDE_SIGNUP_CANCELLED',
                entity_id=str(signup.id),
            ).exists()
        )

    def test_pending_signup_cannot_use_the_confirmed_cancellation_action(self):
        signup = self._signup(Signup.Status.PENDING)
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('shifts:admin_signup_cancel', args=[signup.id]),
            {
                'override_reason': self.override_reason,
                'cancellation_reason': self.cancellation_reason,
            },
            follow=True,
        )

        self.assertContains(response, 'Only confirmed signups can be cancelled')
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.PENDING)
        self.assertEqual(signup.cancellation_type, '')
        self.assertIsNone(signup.cancelled_by)
        self.assertFalse(
            AuditLog.objects.filter(
                action='ADMIN_OVERRIDE_SIGNUP_CANCELLED',
                entity_id=str(signup.id),
            ).exists()
        )
        self.assertFalse(Notification.objects.filter(signup=signup).exists())

    # --- authorization and safeguards ------------------------------------

    def test_non_admin_roles_receive_403_and_signup_state_is_unchanged(self):
        signup = self._signup(Signup.Status.CONFIRMED)
        for actor in (self.lead, self.organizer, self.volunteer):
            self.client.force_login(actor)
            response = self._post_cancel(signup)
            self.assertEqual(response.status_code, 403, actor.role)
            signup.refresh_from_db()
            self.assertEqual(signup.status, Signup.Status.CONFIRMED, actor.role)
        self.assertFalse(
            AuditLog.objects.filter(
                action='ADMIN_OVERRIDE_SIGNUP_CANCELLED',
                entity_id=str(signup.id),
            ).exists()
        )

    def test_cancel_endpoint_is_post_only(self):
        signup = self._signup(Signup.Status.CONFIRMED)
        self.client.force_login(self.admin)
        response = self.client.get(reverse('shifts:admin_signup_cancel', args=[signup.id]))
        self.assertEqual(response.status_code, 405)
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CONFIRMED)

    def test_started_shift_protection_is_preserved(self):
        signup = self._signup(Signup.Status.CONFIRMED, shift=self.started_shift)
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('shifts:admin_signup_cancel', args=[signup.id]),
            {
                'override_reason': self.override_reason,
                'cancellation_reason': self.cancellation_reason,
            },
            follow=True,
        )

        self.assertContains(response, 'before the shift start time')
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CONFIRMED)

    def test_recorded_attendance_blocks_admin_cancellation(self):
        signup = self._signup(Signup.Status.CONFIRMED)
        Attendance.objects.create(
            signup=signup,
            status=Attendance.Status.PRESENT,
            recorded_by=self.admin,
        )
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('shifts:admin_signup_cancel', args=[signup.id]),
            {
                'override_reason': self.override_reason,
                'cancellation_reason': self.cancellation_reason,
            },
            follow=True,
        )

        self.assertContains(response, 'after attendance has been recorded')
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CONFIRMED)

    def test_cancelled_signup_cannot_be_cancelled_twice(self):
        signup = self._signup(Signup.Status.CONFIRMED)
        self.client.force_login(self.admin)
        self._post_cancel(signup)
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CANCELLED)

        response = self.client.post(
            reverse('shifts:admin_signup_cancel', args=[signup.id]),
            {
                'override_reason': self.override_reason,
                'cancellation_reason': self.cancellation_reason,
            },
            follow=True,
        )

        self.assertContains(response, 'Cannot cancel signup because its current status is Cancelled')
        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.CANCELLED)

    # --- existing behaviour remains intact --------------------------------

    def test_zone_lead_cancellation_behaviour_is_unchanged(self):
        confirmed = self._signup(Signup.Status.CONFIRMED)
        pending = self._signup(
            Signup.Status.PENDING,
            volunteer=self.other_volunteer,
        )
        self.client.force_login(self.lead)

        self.client.post(
            reverse('shifts:zone_lead_signup_cancel', args=[confirmed.id]),
            {'cancellation_reason': 'Roster rebalanced by Zone Lead'},
        )
        confirmed.refresh_from_db()
        self.assertEqual(confirmed.status, Signup.Status.CANCELLED)
        self.assertEqual(confirmed.cancellation_type, Signup.CancellationType.ZONE_LEAD_CANCELLED)
        self.assertEqual(confirmed.cancelled_by, self.lead)
        self.assertTrue(
            AuditLog.objects.filter(
                action='SIGNUP_CANCELLED_BY_ZONE_LEAD',
                entity_id=str(confirmed.id),
                result=AuditLog.Result.SUCCESS,
            ).exists()
        )
        self.assertFalse(
            AuditLog.objects.filter(
                action='ADMIN_OVERRIDE_SIGNUP_CANCELLED',
                entity_id=str(confirmed.id),
            ).exists()
        )

        # Zone Lead may still cancel a PENDING request without an override reason.
        self.client.post(
            reverse('shifts:zone_lead_signup_cancel', args=[pending.id]),
            {'cancellation_reason': 'Duplicate request'},
        )
        pending.refresh_from_db()
        self.assertEqual(pending.status, Signup.Status.CANCELLED)
        self.assertEqual(pending.cancellation_type, Signup.CancellationType.ZONE_LEAD_CANCELLED)
        self.assertEqual(pending.rejection_reason, '')

    def test_admin_rejection_of_pending_signup_is_unchanged(self):
        signup = self._signup(Signup.Status.PENDING)
        self.client.force_login(self.admin)

        self.client.post(
            reverse('shifts:admin_signup_reject', args=[signup.id]),
            {
                'override_reason': self.override_reason,
                'rejection_reason': 'Applicant not eligible for this gate',
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, Signup.Status.REJECTED)
        self.assertEqual(signup.rejection_reason, 'Applicant not eligible for this gate')
        self.assertTrue(
            AuditLog.objects.filter(
                action='ADMIN_OVERRIDE_SIGNUP_REJECTED',
                entity_id=str(signup.id),
                result=AuditLog.Result.SUCCESS,
            ).exists()
        )
