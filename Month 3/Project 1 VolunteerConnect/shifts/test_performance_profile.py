"""Stage A5 tests: Read-only Volunteer Trust & Performance Profile calculations, RBAC, and O(1) queries."""
from datetime import datetime, timedelta, timezone as dt_timezone

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from events.models import Event, Zone
from shifts import services as shift_services
from shifts.models import Attendance, Shift, ShiftTask, ShiftTaskCollaborator, Signup
from shifts.performance_selectors import (
    INSUFFICIENT_HISTORY_MIN_OUTCOMES,
    get_volunteer_performance_profile,
    get_volunteer_performance_profiles,
)


class VolunteerPerformanceProfileTests(TestCase):
    """Verify A5 indicator math, threshold rules, live updates, RBAC isolation, and O(1) queries."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username='a5_admin',
            email='a5_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.org1 = User.objects.create_user(
            username='a5_org1',
            email='a5_org1@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.org2 = User.objects.create_user(
            username='a5_org2',
            email='a5_org2@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead_a = User.objects.create_user(
            username='a5_lead_a',
            email='a5_lead_a@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.lead_b = User.objects.create_user(
            username='a5_lead_b',
            email='a5_lead_b@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.vol1 = User.objects.create_user(
            username='a5_vol1',
            email='a5_vol1@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.vol2 = User.objects.create_user(
            username='a5_vol2',
            email='a5_vol2@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        self.event1 = Event.objects.create(
            title='Harbor Cleanup',
            location='Harbor',
            start_date=datetime(2026, 12, 1, tzinfo=dt_timezone.utc).date(),
            end_date=datetime(2026, 12, 10, tzinfo=dt_timezone.utc).date(),
            status=Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        self.event2 = Event.objects.create(
            title='Uptown Gala',
            location='Uptown',
            start_date=datetime(2026, 12, 1, tzinfo=dt_timezone.utc).date(),
            end_date=datetime(2026, 12, 10, tzinfo=dt_timezone.utc).date(),
            status=Event.Status.PUBLISHED,
            organizer=self.org2,
        )
        self.zone_a = Zone.objects.create(
            event=self.event1,
            name='Zone Alpha',
            zone_lead=self.lead_a,
            created_by=self.org1,
        )
        self.zone_b = Zone.objects.create(
            event=self.event2,
            name='Zone Beta',
            zone_lead=self.lead_b,
            created_by=self.org2,
        )

    def _make_shift(
        self,
        *,
        zone: Zone,
        title: str,
        start: datetime,
        hours: float = 2.0,
        status: str = Shift.Status.PUBLISHED,
        capacity: int = 5,
    ) -> Shift:
        return Shift.objects.create(
            event=zone.event,
            zone=zone,
            title=title,
            start_time=start,
            end_time=start + timedelta(hours=hours),
            capacity=capacity,
            status=status,
            cancellation_reason='Weather' if status == Shift.Status.CANCELLED else '',
            created_by=zone.event.organizer,
        )

    def _confirm_and_attend(
        self,
        *,
        volunteer: User,
        shift: Shift,
        lead: User,
        attendance_status: str | None = None,
        check_in_time=None,
    ) -> Signup:
        signup = Signup.objects.create(
            volunteer=volunteer,
            shift=shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=lead,
        )
        if attendance_status is not None:
            Attendance.objects.create(
                signup=signup,
                status=attendance_status,
                check_in_time=check_in_time,
                recorded_by=lead,
            )
        return signup

    def test_empty_volunteer_history(self):
        profile = get_volunteer_performance_profile(self.vol1)
        self.assertFalse(profile['has_history'])
        self.assertEqual(profile['verified_shifts_attended'], 0)
        self.assertIsNone(profile['attendance_rate'])
        self.assertEqual(profile['attendance_rate_display'], 'Insufficient history')
        self.assertIsNone(profile['punctuality_rate'])
        self.assertEqual(profile['punctuality_display'], 'Insufficient history')
        self.assertEqual(profile['verified_tasks_total'], 0)
        self.assertEqual(profile['scheduled_participation_hours'], 0.0)
        self.assertEqual(profile['scheduled_participation_hours_display'], '0.0 hrs')
        self.assertEqual(profile['volunteer_cancelled_count'], 0)

        self.client.force_login(self.vol1)
        dash = self.client.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, 'No recorded volunteer activity yet')

    def test_attendance_threshold_excused_missing_and_punctuality(self):
        base = datetime(2026, 12, 2, 9, 0, tzinfo=dt_timezone.utc)
        s1 = self._make_shift(zone=self.zone_a, title='S1', start=base, hours=2.0)
        s2 = self._make_shift(zone=self.zone_a, title='S2', start=base + timedelta(days=1), hours=3.0)
        s_excused = self._make_shift(zone=self.zone_a, title='S Excused', start=base + timedelta(days=2), hours=4.0)
        s_unrecorded = self._make_shift(zone=self.zone_a, title='S Unrec', start=base + timedelta(days=3), hours=5.0)
        s_absent = self._make_shift(zone=self.zone_a, title='S Absent', start=base + timedelta(days=4), hours=4.0)
        s_late = self._make_shift(zone=self.zone_a, title='S Late', start=base + timedelta(days=5), hours=2.5)

        # PRESENT even with late check_in_time must classify strictly by Attendance.status
        self._confirm_and_attend(
            volunteer=self.vol1,
            shift=s1,
            lead=self.lead_a,
            attendance_status=Attendance.Status.PRESENT,
            check_in_time=s1.start_time + timedelta(minutes=45),
        )
        self._confirm_and_attend(
            volunteer=self.vol1,
            shift=s2,
            lead=self.lead_a,
            attendance_status=Attendance.Status.PRESENT,
        )
        # EXCUSED & unrecorded must NOT satisfy threshold or lower attendance rate
        self._confirm_and_attend(
            volunteer=self.vol1,
            shift=s_excused,
            lead=self.lead_a,
            attendance_status=Attendance.Status.EXCUSED,
        )
        self._confirm_and_attend(
            volunteer=self.vol1,
            shift=s_unrecorded,
            lead=self.lead_a,
            attendance_status=None,
        )

        below_thresh = get_volunteer_performance_profile(self.vol1)
        self.assertTrue(below_thresh['has_history'])
        self.assertEqual(below_thresh['verified_shifts_attended'], 2)
        self.assertEqual(below_thresh['excused_count'], 1)
        self.assertEqual(below_thresh['unrecorded_confirmed_count'], 1)
        self.assertEqual(below_thresh['eligible_attendance_count'], 2)
        self.assertFalse(below_thresh['attendance_rate_eligible'])
        self.assertEqual(below_thresh['attendance_rate_display'], 'Insufficient history')
        self.assertFalse(below_thresh['punctuality_eligible'])
        self.assertEqual(below_thresh['punctuality_display'], 'Insufficient history')

        # Adding 1 ABSENT brings eligible attendance outcomes to 3 -> rate becomes 66.7%,
        # while attended shifts remains 2 -> punctuality MUST still stay Insufficient history!
        self._confirm_and_attend(
            volunteer=self.vol1,
            shift=s_absent,
            lead=self.lead_a,
            attendance_status=Attendance.Status.ABSENT,
        )
        att_only = get_volunteer_performance_profile(self.vol1)
        self.assertTrue(att_only['attendance_rate_eligible'])
        self.assertEqual(att_only['attendance_rate'], 66.7)
        self.assertEqual(att_only['attendance_rate_display'], '66.7%')
        self.assertFalse(att_only['punctuality_eligible'])
        self.assertEqual(att_only['punctuality_display'], 'Insufficient history')
        self.assertEqual(att_only['scheduled_participation_hours'], 5.0)  # 2.0 + 3.0 only

        # Adding 1 LATE brings attended to 3 (2 PRESENT + 1 LATE) -> punctuality 66.7%, rate 75% (3/4)
        self._confirm_and_attend(
            volunteer=self.vol1,
            shift=s_late,
            lead=self.lead_a,
            attendance_status=Attendance.Status.LATE,
        )
        full = get_volunteer_performance_profile(self.vol1)
        self.assertEqual(INSUFFICIENT_HISTORY_MIN_OUTCOMES, 3)
        self.assertEqual(full['verified_shifts_attended'], 3)
        self.assertEqual(full['eligible_attendance_count'], 4)
        self.assertEqual(full['attendance_rate'], 75.0)
        self.assertEqual(full['attendance_rate_display'], '75%')
        self.assertTrue(full['punctuality_eligible'])
        self.assertEqual(full['punctuality_rate'], 66.7)
        self.assertEqual(full['punctuality_display'], '66.7%')
        self.assertEqual(full['scheduled_participation_hours'], 7.5)  # 2.0 + 3.0 + 2.5

    def test_participation_hours_midnight_crossing_and_cancelled_shift_exclusion(self):
        # Crosses UTC midnight: 22:00 -> 02:30 next day = 4.5 hrs
        midnight_start = datetime(2026, 12, 3, 22, 0, tzinfo=dt_timezone.utc)
        s_mid = self._make_shift(zone=self.zone_a, title='Overnight Watch', start=midnight_start, hours=4.5)
        self._confirm_and_attend(
            volunteer=self.vol1,
            shift=s_mid,
            lead=self.lead_a,
            attendance_status=Attendance.Status.PRESENT,
        )

        # Cancelled shift must be excluded even if a historical confirmed+attendance record existed
        s_canc = self._make_shift(
            zone=self.zone_a,
            title='Cancelled Shift',
            start=datetime(2026, 12, 4, 10, 0, tzinfo=dt_timezone.utc),
            hours=5.0,
        )
        self._confirm_and_attend(
            volunteer=self.vol1,
            shift=s_canc,
            lead=self.lead_a,
            attendance_status=Attendance.Status.PRESENT,
        )
        Shift.objects.filter(pk=s_canc.pk).update(
            status=Shift.Status.CANCELLED,
            cancellation_reason='Weather cancel',
        )

        profile = get_volunteer_performance_profile(self.vol1)
        self.assertEqual(profile['verified_shifts_attended'], 1)
        self.assertEqual(profile['scheduled_participation_hours'], 4.5)
        self.assertEqual(profile['scheduled_participation_hours_display'], '4.5 hrs')

    def test_verified_task_attribution_and_unverified_exclusion(self):
        start = datetime(2026, 12, 5, 10, 0, tzinfo=dt_timezone.utc)
        shift = self._make_shift(zone=self.zone_a, title='Task Shift', start=start, hours=3.0)
        self._confirm_and_attend(volunteer=self.vol1, shift=shift, lead=self.lead_a, attendance_status=Attendance.Status.PRESENT)
        self._confirm_and_attend(volunteer=self.vol2, shift=shift, lead=self.lead_a, attendance_status=Attendance.Status.PRESENT)

        # 1. Primary verified via submission (with 1st rejected + 2nd approved -> counts ONCE)
        t_sub = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=shift,
            data={'title': 'Setup Booth', 'primary_assignee': self.vol1, 'collaborators': [self.vol2]},
        )
        sub1 = shift_services.submit_task_completion(actor=self.vol1, task=t_sub, completion_notes='Try 1')
        shift_services.reject_task_submission(actor=self.lead_a, task=t_sub, submission=sub1, reason='Missing banner')
        sub2 = shift_services.submit_task_completion(actor=self.vol1, task=t_sub, completion_notes='Try 2')
        shift_services.approve_task_submission(actor=self.lead_a, task=t_sub, submission=sub2, remarks='Looks good')

        # 2. Primary verified directly by Zone Lead
        t_direct = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=shift,
            data={'title': 'Radio Check', 'primary_assignee': self.vol1, 'collaborators': []},
        )
        shift_services.direct_verify_task(actor=self.lead_a, task=t_direct)

        # 3. Unverified awaiting submission -> MUST NOT count
        t_awaiting = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=shift,
            data={'title': 'Inventory Count', 'primary_assignee': self.vol1, 'collaborators': [self.vol2]},
        )
        shift_services.submit_task_completion(actor=self.vol1, task=t_awaiting, completion_notes='Self reported')

        # 4. Rework required -> MUST NOT count
        t_rework = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=shift,
            data={'title': 'Signage', 'primary_assignee': self.vol1, 'collaborators': []},
        )
        bad_sub = shift_services.submit_task_completion(actor=self.vol1, task=t_rework, completion_notes='Incomplete')
        shift_services.reject_task_submission(actor=self.lead_a, task=t_rework, submission=bad_sub, reason='Fix sign')

        # 5. Collaborator on task where vol2 is primary -> counts as collaborator for vol1
        t_collab = shift_services.create_shift_task(
            actor=self.lead_a,
            shift=shift,
            data={'title': 'Gate Sweep', 'primary_assignee': self.vol2, 'collaborators': [self.vol1]},
        )
        shift_services.direct_verify_task(actor=self.lead_a, task=t_collab)

        # 6. Deduplication guard: even if raw DB has collaborator row for primary_assignee, count ONCE
        ShiftTaskCollaborator.objects.bulk_create([
            ShiftTaskCollaborator(task=t_direct, volunteer=self.vol1, added_by=self.lead_a)
        ])

        p1 = get_volunteer_performance_profile(self.vol1)
        self.assertEqual(p1['verified_tasks_primary'], 2)
        self.assertEqual(p1['verified_tasks_collaborator'], 1)
        self.assertEqual(p1['verified_tasks_total'], 3)

        p2 = get_volunteer_performance_profile(self.vol2)
        self.assertEqual(p2['verified_tasks_primary'], 1)
        self.assertEqual(p2['verified_tasks_collaborator'], 1)
        self.assertEqual(p2['verified_tasks_total'], 2)

    def test_volunteer_cancellation_attribution_and_live_auto_update(self):
        future = timezone.now() + timedelta(days=5)
        s_vol_cancel = self._make_shift(zone=self.zone_a, title='Vol Cancel', start=future)
        s_withdrawn = self._make_shift(zone=self.zone_a, title='Pending Withdraw', start=future + timedelta(days=1))
        s_rejected = self._make_shift(zone=self.zone_a, title='Rejected', start=future + timedelta(days=2))
        s_lead_cancel = self._make_shift(zone=self.zone_a, title='Lead Cancel', start=future + timedelta(days=3))
        s_shift_cancel = self._make_shift(zone=self.zone_a, title='Shift Cancel', start=future + timedelta(days=4))

        # Confirmed -> Volunteer cancelled before start (should count = 1)
        su_vc = shift_services.create_signup(actor=self.vol1, shift=s_vol_cancel)
        shift_services.approve_signup(actor=self.lead_a, signup=su_vc)
        shift_services.cancel_confirmed_signup(actor=self.vol1, signup=su_vc, reason='Schedule conflict')

        # Pending -> Volunteer withdrawn (must NOT count)
        su_w = shift_services.create_signup(actor=self.vol1, shift=s_withdrawn)
        shift_services.withdraw_pending_signup(actor=self.vol1, signup=su_w)

        # Pending -> Rejected by Zone Lead (must NOT count)
        su_r = shift_services.create_signup(actor=self.vol1, shift=s_rejected)
        shift_services.reject_signup(actor=self.lead_a, signup=su_r, rejection_reason='Full coverage')

        # Confirmed -> Cancelled by Zone Lead (must NOT count)
        su_lc = shift_services.create_signup(actor=self.vol1, shift=s_lead_cancel)
        shift_services.approve_signup(actor=self.lead_a, signup=su_lc)
        shift_services.cancel_signup_by_zone_lead(actor=self.lead_a, signup=su_lc, reason='Role reassigned')

        # Confirmed -> Shift cancelled by Organizer cascade (must NOT count)
        su_sc = shift_services.create_signup(actor=self.vol1, shift=s_shift_cancel)
        shift_services.approve_signup(actor=self.lead_a, signup=su_sc)
        shift_services.cancel_shift(actor=self.org1, shift=s_shift_cancel, reason='Rainout')

        p_before = get_volunteer_performance_profile(self.vol1)
        self.assertEqual(p_before['volunteer_cancelled_count'], 1)
        self.assertEqual(p_before['verified_shifts_attended'], 0)

        # Automatic reflection when a new Attendance is recorded via service
        s_live = self._make_shift(zone=self.zone_a, title='Live Update Shift', start=future + timedelta(days=5), hours=3.0)
        su_live = shift_services.create_signup(actor=self.vol1, shift=s_live)
        shift_services.approve_signup(actor=self.lead_a, signup=su_live)
        shift_services.record_attendance(
            actor=self.lead_a,
            signup=su_live,
            status=Attendance.Status.PRESENT,
        )
        p_after = get_volunteer_performance_profile(self.vol1)
        self.assertEqual(p_after['verified_shifts_attended'], 1)
        self.assertEqual(p_after['scheduled_participation_hours'], 3.0)

    def test_rbac_cross_zone_and_cross_organizer_isolation(self):
        base = datetime(2026, 12, 6, 9, 0, tzinfo=dt_timezone.utc)
        # Activity in Org2 / Zone Beta (must remain hidden from Org1 / Zone Lead A)
        s_b1 = self._make_shift(zone=self.zone_b, title='Beta Shift 1', start=base, hours=4.0)
        s_b2 = self._make_shift(zone=self.zone_b, title='Beta Shift 2', start=base + timedelta(days=1), hours=4.0)
        s_b3 = self._make_shift(zone=self.zone_b, title='Beta Shift 3', start=base + timedelta(days=2), hours=4.0)
        for s in (s_b1, s_b2, s_b3):
            self._confirm_and_attend(volunteer=self.vol1, shift=s, lead=self.lead_b, attendance_status=Attendance.Status.PRESENT)

        # Activity in Org1 / Zone Alpha: 1 confirmed shift + 1 pending request
        s_a1 = self._make_shift(zone=self.zone_a, title='Alpha Shift 1', start=base + timedelta(days=3), hours=2.0)
        s_a_pend = self._make_shift(zone=self.zone_a, title='Alpha Request', start=timezone.now() + timedelta(days=6), hours=2.0)
        self._confirm_and_attend(volunteer=self.vol1, shift=s_a1, lead=self.lead_a, attendance_status=Attendance.Status.PRESENT)
        pend_a = Signup.objects.create(volunteer=self.vol1, shift=s_a_pend, status=Signup.Status.PENDING)

        # Activity in another Event owned by SAME Organizer (Org1) -> must NOT appear on event1 shift_detail
        event1_second = Event.objects.create(
            title='Harbor Second Event',
            location='South Pier',
            start_date=datetime(2026, 12, 1, tzinfo=dt_timezone.utc).date(),
            end_date=datetime(2026, 12, 10, tzinfo=dt_timezone.utc).date(),
            status=Event.Status.PUBLISHED,
            organizer=self.org1,
        )
        zone_a2 = Zone.objects.create(
            event=event1_second,
            name='Zone Alpha Second',
            created_by=self.org1,
        )
        s_a_other_event = self._make_shift(
            zone=zone_a2,
            title='Second Event Shift',
            start=base + timedelta(days=4),
            hours=5.0,
        )
        self._confirm_and_attend(
            volunteer=self.vol1,
            shift=s_a_other_event,
            lead=self.org1,
            attendance_status=Attendance.Status.PRESENT,
        )

        # 1. Volunteer sees full platform-wide history (5 attended, 19.0 hrs) on dashboard & profile
        self.client.force_login(self.vol1)
        dash_resp = self.client.get(reverse('core:volunteer_dashboard'))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertEqual(dash_resp.context['performance_profile']['verified_shifts_attended'], 5)
        self.assertEqual(dash_resp.context['performance_profile']['scheduled_participation_hours'], 19.0)

        prof_resp = self.client.get(reverse('accounts:profile'))
        self.assertEqual(prof_resp.status_code, 200)
        self.assertContains(prof_resp, 'My Volunteer Performance Profile')

        sched_resp = self.client.get(reverse('shifts:volunteer_schedule'))
        self.assertContains(sched_resp, 'Attendance: Present')

        # 2. Zone Lead A sees ONLY Zone Alpha metrics (1 attended, Insufficient history), never Zone Beta or event1_second
        self.client.force_login(self.lead_a)
        zl_detail = self.client.get(reverse('shifts:zone_lead_signup_detail', args=[pend_a.id]))
        self.assertEqual(zl_detail.status_code, 200)
        self.assertEqual(zl_detail.context['performance_profile']['verified_shifts_attended'], 1)
        self.assertEqual(zl_detail.context['performance_profile']['scheduled_participation_hours'], 2.0)
        self.assertEqual(zl_detail.context['performance_profile']['attendance_rate_display'], 'Insufficient history')
        self.assertNotContains(zl_detail, '19.0 hrs')

        # Cross-zone isolation: Zone Lead B cannot view Zone Alpha's signup review
        self.client.force_login(self.lead_b)
        cross_zl = self.client.get(reverse('shifts:zone_lead_signup_detail', args=[pend_a.id]))
        self.assertEqual(cross_zl.status_code, 403)

        # 3. Organizer 1 sees ONLY event1 metrics (1 attended, 2.0 hrs) on shift_detail for s_a1,
        # excluding BOTH Org2's event2 AND Org1's own event1_second
        self.client.force_login(self.org1)
        org1_shift = self.client.get(reverse('shifts:shift_detail', args=[s_a1.id]))
        self.assertEqual(org1_shift.status_code, 200)
        self.assertContains(org1_shift, 'Confirmed Volunteers &amp; Performance Summary')
        self.assertContains(org1_shift, 'Scheduled Participation Hours')
        self.assertContains(org1_shift, f'Event: {self.event1.title}')
        self.assertEqual(org1_shift.context['performance_scope_label'], f'Event: {self.event1.title}')
        roster_perf = org1_shift.context['confirmed_signups'][0].performance_profile
        self.assertEqual(roster_perf['verified_shifts_attended'], 1)
        self.assertEqual(roster_perf['scheduled_participation_hours'], 2.0)
        self.assertEqual(roster_perf['scope_label'], f'Event: {self.event1.title}')
        self.assertNotContains(org1_shift, '7.0 hrs')
        self.assertNotContains(org1_shift, '19.0 hrs')

        # Cross-organizer isolation: Org1 blocked from Org2's shift_detail (403)
        cross_org = self.client.get(reverse('shifts:shift_detail', args=[s_b1.id]))
        self.assertEqual(cross_org.status_code, 403)

        # 4. Admin sees platform-wide volunteer performance on admin_user_detail & shift_detail
        self.client.force_login(self.admin)
        admin_vol = self.client.get(reverse('accounts:admin_user_detail', args=[self.vol1.id]))
        self.assertEqual(admin_vol.status_code, 200)
        self.assertEqual(admin_vol.context['performance_profile']['verified_shifts_attended'], 5)
        self.assertEqual(admin_vol.context['performance_profile']['scheduled_participation_hours'], 19.0)

        admin_shift = self.client.get(reverse('shifts:shift_detail', args=[s_a1.id]))
        self.assertEqual(admin_shift.status_code, 200)
        self.assertEqual(admin_shift.context['performance_scope_label'], 'All Platform Activity')
        self.assertEqual(admin_shift.context['confirmed_signups'][0].performance_profile['verified_shifts_attended'], 5)

        # Non-volunteer user detail does NOT render Volunteer Performance Profile
        admin_org = self.client.get(reverse('accounts:admin_user_detail', args=[self.org1.id]))
        self.assertEqual(admin_org.status_code, 200)
        self.assertIsNone(admin_org.context['performance_profile'])
        self.assertNotContains(admin_org, 'admin-volunteer-performance-card')

        # Volunteer cannot view Admin user detail
        self.client.force_login(self.vol1)
        self.assertEqual(
            self.client.get(reverse('accounts:admin_user_detail', args=[self.vol2.id])).status_code,
            403,
        )

    def test_bulk_selector_query_count_is_constant_o1(self):
        base = datetime(2026, 12, 7, 10, 0, tzinfo=dt_timezone.utc)
        shift = self._make_shift(zone=self.zone_a, title='Bulk Shift', start=base, capacity=25)
        volunteers = [
            User.objects.create_user(
                username=f'a5_bulk_vol_{i}',
                email=f'a5_bulk_{i}@example.com',
                password='StrongPassword123!',
                role=User.Role.VOLUNTEER,
                is_email_verified=True,
            )
            for i in range(15)
        ]
        for v in volunteers:
            self._confirm_and_attend(volunteer=v, shift=shift, lead=self.lead_a, attendance_status=Attendance.Status.PRESENT)
            shift_services.create_shift_task(
                actor=self.lead_a,
                shift=shift,
                data={'title': f'Task {v.username}', 'primary_assignee': v, 'collaborators': []},
            )

        with CaptureQueriesContext(connection) as ctx_single:
            res_single = get_volunteer_performance_profiles([volunteers[0].id])

        with CaptureQueriesContext(connection) as ctx_many:
            res_many = get_volunteer_performance_profiles([v.id for v in volunteers])

        self.assertEqual(len(res_single), 1)
        self.assertEqual(len(res_many), 15)
        self.assertEqual(len(ctx_single), 4)
        self.assertEqual(len(ctx_many), 4)
