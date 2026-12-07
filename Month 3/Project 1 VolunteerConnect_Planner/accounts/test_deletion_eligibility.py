"""Stage A6.2 tests: Read-only Account Deletion Eligibility Checks across all roles and scenarios."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from accounts.deletion_services import (
    DeletionBlockerCode,
    evaluate_account_deletion_eligibility,
)
from accounts.models import User
from events.models import Event, Zone
from shifts.models import (
    Attendance,
    Shift,
    ShiftCompletionReport,
    ShiftCompletionReportRevision,
    ShiftTask,
    ShiftTaskCollaborator,
    Signup,
)


class AccountDeletionEligibilityTests(TestCase):
    """Verify role-specific blockers, historical exclusions, read-only behavior, and O(1) queries."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()

        self.admin1 = User.objects.create_user(
            username='elig_admin1',
            email='elig_admin1@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.organizer = User.objects.create_user(
            username='elig_org',
            email='elig_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='elig_lead',
            email='elig_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='elig_vol',
            email='elig_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.coworker = User.objects.create_user(
            username='elig_coworker',
            email='elig_coworker@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

    def _make_event(self, *, title='Event', status=Event.Status.PUBLISHED, organizer=None) -> Event:
        return Event.objects.create(
            title=title,
            location='Harbor',
            start_date=self.today - timedelta(days=5),
            end_date=self.today + timedelta(days=5),
            status=status,
            organizer=organizer or self.organizer,
        )

    def _make_zone(self, *, event: Event, name='Zone A', zone_lead=None) -> Zone:
        return Zone.objects.create(
            event=event,
            name=name,
            zone_lead=zone_lead,
            created_by=event.organizer,
        )

    def _make_shift(
        self,
        *,
        zone: Zone,
        title='Shift',
        start_offset_hours: int = 12,
        duration_hours: int = 2,
        status: str = Shift.Status.PUBLISHED,
        cancellation_reason: str = '',
    ) -> Shift:
        start = self.now + timedelta(hours=start_offset_hours)
        return Shift.objects.create(
            event=zone.event,
            zone=zone,
            title=title,
            start_time=start,
            end_time=start + timedelta(hours=duration_hours),
            capacity=5,
            status=status,
            cancellation_reason=cancellation_reason or ('Cancelled by organizer' if status == Shift.Status.CANCELLED else ''),
            created_by=zone.event.organizer,
        )

    def test_last_active_admin_and_inactive_second_admin(self):
        # An inactive or already-deleted second admin does NOT count as another active admin
        User.objects.create_user(
            username='elig_admin_inactive',
            email='elig_admin_inactive@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_active=False,
        )
        User.objects.create_user(
            username='elig_admin_deleted',
            email='elig_admin_deleted@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_active=True,
            is_deleted=True,
            deleted_at=self.now,
        )

        result = evaluate_account_deletion_eligibility(self.admin1, now=self.now)
        self.assertFalse(result.eligible)
        self.assertEqual(result.blocker_codes, [DeletionBlockerCode.LAST_ACTIVE_ADMIN])

    def test_non_final_admin_requires_demotion(self):
        User.objects.create_user(
            username='elig_admin2',
            email='elig_admin2@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )

        result = evaluate_account_deletion_eligibility(self.admin1, now=self.now)
        self.assertFalse(result.eligible)
        self.assertEqual(result.blocker_codes, [DeletionBlockerCode.ADMIN_DEMOTION_REQUIRED])

    def test_organizer_with_draft_and_published_events_blocked(self):
        draft_ev = self._make_event(title='Draft Cleanup', status=Event.Status.DRAFT)
        pub_ev = self._make_event(title='Published Cleanup', status=Event.Status.PUBLISHED)

        result = evaluate_account_deletion_eligibility(self.organizer, now=self.now)
        self.assertFalse(result.eligible)
        self.assertEqual(result.blocker_codes, [DeletionBlockerCode.ORGANIZER_ACTIVE_EVENTS])
        returned_ids = {rec['id'] for rec in result.blockers[0].records}
        self.assertEqual(returned_ids, {draft_ev.id, pub_ev.id})

    def test_organizer_with_completed_event_and_outstanding_reports_blocked(self):
        comp_ev = self._make_event(title='Completed Harbor', status=Event.Status.COMPLETED)
        zone = self._make_zone(event=comp_ev, zone_lead=self.lead)
        s1 = self._make_shift(zone=zone, title='Morning', start_offset_hours=-6)
        s2 = self._make_shift(zone=zone, title='Afternoon', start_offset_hours=-4)

        r1 = ShiftCompletionReport.objects.create(
            shift=s1,
            outcome=ShiftCompletionReport.Outcome.COMPLETED,
            review_status=ShiftCompletionReport.ReviewStatus.PENDING_REVIEW,
            submitted_by=self.lead,
        )
        r2 = ShiftCompletionReport.objects.create(
            shift=s2,
            outcome=ShiftCompletionReport.Outcome.PARTIALLY_COMPLETED,
            review_status=ShiftCompletionReport.ReviewStatus.REVISION_REQUESTED,
            submitted_by=self.lead,
        )
        rev = ShiftCompletionReportRevision.objects.create(
            report=r2,
            version_number=1,
            outcome=ShiftCompletionReport.Outcome.PARTIALLY_COMPLETED,
            summary_remarks='Need notes',
            task_snapshot=[],
            submitted_by=self.lead,
        )
        r2.current_revision = rev
        r2.save(update_fields=['current_revision'])

        result = evaluate_account_deletion_eligibility(self.organizer, now=self.now)
        self.assertFalse(result.eligible)
        self.assertEqual(
            result.blocker_codes,
            [DeletionBlockerCode.ORGANIZER_OUTSTANDING_COMPLETION_REPORTS],
        )
        self.assertEqual({r['id'] for r in result.blockers[0].records}, {r1.id, r2.id})

    def test_organizer_with_only_finalized_historical_events_eligible(self):
        comp_ev = self._make_event(title='Finalized Event', status=Event.Status.COMPLETED)
        self._make_event(title='Cancelled Event', status=Event.Status.CANCELLED)
        zone = self._make_zone(event=comp_ev, zone_lead=self.lead)
        shift = self._make_shift(zone=zone, start_offset_hours=-8)
        ShiftCompletionReport.objects.create(
            shift=shift,
            outcome=ShiftCompletionReport.Outcome.COMPLETED,
            review_status=ShiftCompletionReport.ReviewStatus.ACKNOWLEDGED,
            submitted_by=self.lead,
        )

        result = evaluate_account_deletion_eligibility(self.organizer, now=self.now)
        self.assertTrue(result.eligible)
        self.assertEqual(result.blockers, ())

    def test_zone_lead_active_vs_historical_zone_assignments(self):
        draft_ev = self._make_event(title='Upcoming Draft', status=Event.Status.DRAFT)
        active_zone = self._make_zone(event=draft_ev, name='North Pier', zone_lead=self.lead)

        blocked = evaluate_account_deletion_eligibility(self.lead, now=self.now)
        self.assertFalse(blocked.eligible)
        self.assertEqual(blocked.blocker_codes, [DeletionBlockerCode.ZONE_LEAD_ACTIVE_ASSIGNMENTS])
        self.assertEqual(blocked.blockers[0].records[0]['id'], active_zone.id)

        # Transition event to COMPLETED -> assignment is now purely historical
        draft_ev.status = Event.Status.COMPLETED
        draft_ev.save(update_fields=['status'])

        allowed = evaluate_account_deletion_eligibility(self.lead, now=self.now)
        self.assertTrue(allowed.eligible)
        self.assertEqual(allowed.blockers, ())

    def test_volunteer_upcoming_pending_signup_blocked(self):
        ev = self._make_event()
        zone = self._make_zone(event=ev)
        shift = self._make_shift(zone=zone, start_offset_hours=24)
        signup = Signup.objects.create(
            volunteer=self.volunteer,
            shift=shift,
            status=Signup.Status.PENDING,
        )

        result = evaluate_account_deletion_eligibility(self.volunteer, now=self.now)
        self.assertFalse(result.eligible)
        self.assertEqual(result.blocker_codes, [DeletionBlockerCode.VOLUNTEER_PENDING_SIGNUPS])
        self.assertEqual(result.blockers[0].records[0]['id'], signup.id)

    def test_volunteer_upcoming_confirmed_signup_blocked(self):
        ev = self._make_event()
        zone = self._make_zone(event=ev)
        shift = self._make_shift(zone=zone, start_offset_hours=24)
        signup = Signup.objects.create(
            volunteer=self.volunteer,
            shift=shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )

        result = evaluate_account_deletion_eligibility(self.volunteer, now=self.now)
        self.assertFalse(result.eligible)
        self.assertEqual(
            result.blocker_codes,
            [DeletionBlockerCode.VOLUNTEER_UPCOMING_CONFIRMED_SIGNUPS],
        )
        self.assertEqual(result.blockers[0].records[0]['id'], signup.id)

    def test_volunteer_in_progress_shift_participation_blocked(self):
        ev = self._make_event()
        zone = self._make_zone(event=ev)
        live_shift = self._make_shift(zone=zone, start_offset_hours=-1, duration_hours=3)
        signup = Signup.objects.create(
            volunteer=self.volunteer,
            shift=live_shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )

        result = evaluate_account_deletion_eligibility(self.volunteer, now=self.now)
        self.assertFalse(result.eligible)
        self.assertEqual(
            result.blocker_codes,
            [DeletionBlockerCode.VOLUNTEER_ACTIVE_SHIFT_PARTICIPATION],
        )
        self.assertEqual(result.blockers[0].records[0]['id'], signup.id)

    def test_volunteer_open_tasks_primary_and_collaborator_on_live_shift_blocked(self):
        ev = self._make_event()
        zone = self._make_zone(event=ev)
        live_shift = self._make_shift(zone=zone, start_offset_hours=-1, duration_hours=4)

        Signup.objects.create(
            volunteer=self.volunteer,
            shift=live_shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )
        Signup.objects.create(
            volunteer=self.coworker,
            shift=live_shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )

        primary_task = ShiftTask.objects.create(
            shift=live_shift,
            title='Set up check-in booth',
            primary_assignee=self.volunteer,
            status=ShiftTask.Status.IN_PROGRESS,
            created_by=self.lead,
        )
        collab_task = ShiftTask.objects.create(
            shift=live_shift,
            title='Unload supplies',
            primary_assignee=self.coworker,
            status=ShiftTask.Status.AWAITING_VERIFICATION,
            created_by=self.lead,
        )
        ShiftTaskCollaborator.objects.create(
            task=collab_task,
            volunteer=self.volunteer,
            added_by=self.lead,
        )
        # Verified task on the same shift should NOT show up under open tasks
        ShiftTask.objects.create(
            shift=live_shift,
            title='Already Verified',
            primary_assignee=self.volunteer,
            status=ShiftTask.Status.VERIFIED,
            verified_by=self.lead,
            verified_at=self.now,
            verification_method=ShiftTask.VerificationMethod.DIRECT,
            created_by=self.lead,
        )

        result = evaluate_account_deletion_eligibility(self.volunteer, now=self.now)
        self.assertFalse(result.eligible)
        self.assertIn(DeletionBlockerCode.VOLUNTEER_OPEN_LIVE_SHIFT_TASKS, result.blocker_codes)
        task_blocker = next(
            b for b in result.blockers if b.code == DeletionBlockerCode.VOLUNTEER_OPEN_LIVE_SHIFT_TASKS
        )
        roles_by_id = {r['id']: r['assignment_role'] for r in task_blocker.records}
        self.assertEqual(roles_by_id, {primary_task.id: 'PRIMARY', collab_task.id: 'COLLABORATOR'})

    def test_volunteer_with_only_historical_participation_and_completed_tasks_eligible(self):
        ev = self._make_event()
        zone = self._make_zone(event=ev)
        past_shift = self._make_shift(zone=zone, start_offset_hours=-10, duration_hours=2)
        cancelled_shift = self._make_shift(
            zone=zone,
            title='Cancelled Shift',
            start_offset_hours=24,
            duration_hours=2,
            status=Shift.Status.CANCELLED,
        )
        ended_pending_shift = self._make_shift(
            zone=zone,
            title='Ended Pending Shift',
            start_offset_hours=-6,
            duration_hours=2,
        )

        su_past = Signup.objects.create(
            volunteer=self.volunteer,
            shift=past_shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )
        Attendance.objects.create(
            signup=su_past,
            status=Attendance.Status.PRESENT,
            recorded_by=self.lead,
        )
        Signup.objects.create(
            volunteer=self.volunteer,
            shift=cancelled_shift,
            status=Signup.Status.CANCELLED,
            cancelled_by=self.organizer,
            cancelled_at=self.now,
            cancellation_type=Signup.CancellationType.SHIFT_CANCELLED,
        )
        Signup.objects.create(
            volunteer=self.volunteer,
            shift=ended_pending_shift,
            status=Signup.Status.PENDING,
        )
        ShiftTask.objects.create(
            shift=past_shift,
            title='Verified Historical Task',
            primary_assignee=self.volunteer,
            status=ShiftTask.Status.VERIFIED,
            verified_by=self.lead,
            verified_at=self.now - timedelta(hours=8),
            verification_method=ShiftTask.VerificationMethod.DIRECT,
            created_by=self.lead,
        )
        # Unverified task on an already-ended shift is historical, not a live-shift obligation
        ShiftTask.objects.create(
            shift=past_shift,
            title='Optional Past Task',
            primary_assignee=self.volunteer,
            is_required=False,
            status=ShiftTask.Status.PENDING,
            created_by=self.lead,
        )

        result = evaluate_account_deletion_eligibility(self.volunteer, now=self.now)
        self.assertTrue(result.eligible)
        self.assertEqual(result.blockers, ())

    def test_already_deleted_and_inactive_accounts(self):
        deleted_user = User.objects.create_user(
            username='elig_deleted',
            email='elig_deleted@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_active=False,
            is_deleted=True,
            deleted_at=self.now,
        )
        del_result = evaluate_account_deletion_eligibility(deleted_user, now=self.now)
        self.assertFalse(del_result.eligible)
        self.assertEqual(del_result.blocker_codes, [DeletionBlockerCode.ACCOUNT_ALREADY_DELETED])

        # Inactive but not deleted Volunteer with no active responsibilities evaluates safely
        inactive_vol = User.objects.create_user(
            username='elig_inactive_vol',
            email='elig_inactive_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_active=False,
            is_deleted=False,
        )
        inact_result = evaluate_account_deletion_eligibility(inactive_vol, now=self.now)
        self.assertTrue(inact_result.eligible)
        self.assertFalse(inact_result.is_active)
        self.assertFalse(inact_result.is_deleted)

        # Inactive Admin without other active admins is NOT last *active* admin, yet still requires demotion
        inactive_admin = User.objects.create_user(
            username='elig_inactive_admin',
            email='elig_inactive_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_active=False,
            is_deleted=False,
        )
        inact_admin_result = evaluate_account_deletion_eligibility(inactive_admin, now=self.now)
        self.assertFalse(inact_admin_result.eligible)
        self.assertEqual(
            inact_admin_result.blocker_codes,
            [DeletionBlockerCode.ADMIN_DEMOTION_REQUIRED],
        )

    def test_multiple_simultaneous_blockers_and_o1_queries_and_no_mutation(self):
        ev_active = self._make_event(title='Active Multi Event', status=Event.Status.PUBLISHED)
        zone = self._make_zone(event=ev_active, name='Multi Zone')
        s_live = self._make_shift(zone=zone, title='Live Shift', start_offset_hours=-1, duration_hours=3)
        s_future_conf = self._make_shift(zone=zone, title='Future Conf', start_offset_hours=10)
        s_future_pend = self._make_shift(zone=zone, title='Future Pend', start_offset_hours=20)

        su_live = Signup.objects.create(
            volunteer=self.volunteer,
            shift=s_live,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )
        su_future_conf = Signup.objects.create(
            volunteer=self.volunteer,
            shift=s_future_conf,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )
        su_future_pend = Signup.objects.create(
            volunteer=self.volunteer,
            shift=s_future_pend,
            status=Signup.Status.PENDING,
        )
        ShiftTask.objects.create(
            shift=s_live,
            title='Live Multi Task',
            primary_assignee=self.volunteer,
            status=ShiftTask.Status.PENDING,
            created_by=self.lead,
        )

        # Evaluate with constant query count (O(1): 6 read queries for non-admin user)
        with self.assertNumQueries(6):
            result = evaluate_account_deletion_eligibility(self.volunteer, now=self.now)

        self.assertFalse(result.eligible)
        self.assertEqual(
            set(result.blocker_codes),
            {
                DeletionBlockerCode.VOLUNTEER_ACTIVE_SHIFT_PARTICIPATION,
                DeletionBlockerCode.VOLUNTEER_UPCOMING_CONFIRMED_SIGNUPS,
                DeletionBlockerCode.VOLUNTEER_PENDING_SIGNUPS,
                DeletionBlockerCode.VOLUNTEER_OPEN_LIVE_SHIFT_TASKS,
            },
        )

        # Adding more rows does NOT increase query count (no N+1)
        for idx in range(4):
            extra_shift = self._make_shift(zone=zone, title=f'Extra {idx}', start_offset_hours=30 + idx)
            Signup.objects.create(volunteer=self.volunteer, shift=extra_shift, status=Signup.Status.PENDING)

        with self.assertNumQueries(6):
            result_more = evaluate_account_deletion_eligibility(self.volunteer, now=self.now)
        self.assertEqual(len(result_more.blockers), 4)

        # Verify read-only behavior: zero mutations on user or signups
        self.volunteer.refresh_from_db()
        su_live.refresh_from_db()
        su_future_conf.refresh_from_db()
        su_future_pend.refresh_from_db()
        self.assertTrue(self.volunteer.is_active)
        self.assertFalse(self.volunteer.is_deleted)
        self.assertEqual(su_live.status, Signup.Status.CONFIRMED)
        self.assertEqual(su_future_conf.status, Signup.Status.CONFIRMED)
        self.assertEqual(su_future_pend.status, Signup.Status.PENDING)
