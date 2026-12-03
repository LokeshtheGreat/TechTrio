"""Stage A6.3 tests: Transactional Account Anonymization Service & concurrency serialization."""
from datetime import timedelta
import threading
from unittest import mock

from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.deletion_services import (
    AccountDeletionBlockedError,
    DeletionBlockerCode,
    delete_and_anonymize_user_account,
)
from accounts.models import (
    EmailVerificationToken,
    SocialAccount,
    TwoFactorChallenge,
    TwoFactorRecoveryCode,
    User,
    UserSession,
)
from accounts.session_services import create_or_update_user_session
from audit.models import AuditLog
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
from shifts.performance_selectors import get_volunteer_performance_profile


class AccountAnonymizationServiceTests(TestCase):
    """Verify transactional User tombstone anonymization, auth purge, and historical/A5 preservation."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()

        self.admin = User.objects.create_user(
            username='anon_admin',
            email='anon_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.organizer = User.objects.create_user(
            username='anon_organizer',
            email='anon_organizer@example.com',
            password='StrongPassword123!',
            first_name='Olivia',
            last_name='Organizer',
            phone='555-0101',
            skills_bio='Event planning',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='anon_lead',
            email='anon_lead@example.com',
            password='StrongPassword123!',
            first_name='Liam',
            last_name='Lead',
            phone='555-0102',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='anon_volunteer',
            email='anon_volunteer@example.com',
            password='StrongPassword123!',
            first_name='Vera',
            last_name='Volunteer',
            phone='555-0199',
            skills_bio='First aid certified',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
            email_verified_at=self.now - timedelta(days=30),
            is_legacy_email_exempt=True,
            is_two_factor_enabled=True,
            two_factor_enabled_at=self.now - timedelta(days=10),
            is_staff=True,
            is_superuser=False,
        )
        self.coworker = User.objects.create_user(
            username='anon_coworker',
            email='anon_coworker@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

    def _seed_auth_and_notification_artifacts(self, user: User) -> dict[str, int]:
        social = SocialAccount.objects.create(
            user=user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id=f'google-sub-{user.id}',
            email=user.email,
            email_verified=True,
        )
        evt = EmailVerificationToken.objects.create(
            user=user,
            email=user.email,
            token_hash=f'hash-{user.id}',
            expires_at=self.now + timedelta(hours=12),
        )
        tfc = TwoFactorChallenge.objects.create(
            user=user,
            purpose=TwoFactorChallenge.Purpose.LOGIN,
            salt='salt123456789012',
            code_hash='codehash1234567890',
            expires_at=self.now + timedelta(minutes=10),
            ip_address='198.51.100.24',
        )
        tfrc = TwoFactorRecoveryCode.objects.create(
            user=user,
            code_hash='rechash-1234',
        )
        notif = Notification.objects.create(
            recipient=user,
            title='Personal Alert',
            message='Reminder',
        )
        group = Group.objects.create(name=f'grp_{user.id}')
        perm = Permission.objects.first()
        user.groups.add(group)
        if perm is not None:
            user.user_permissions.add(perm)
        session = create_or_update_user_session(
            user=user,
            raw_session_key=f'raw-session-{user.id}',
            device_label='Chrome on Windows',
            ip_address='198.51.100.24',
        )
        return {
            'social_id': social.id,
            'evt_id': evt.id,
            'tfc_id': str(tfc.id),
            'tfrc_id': tfrc.id,
            'notif_id': notif.id,
            'session_id': str(session.id),
        }

    def _create_historical_volunteer_records(self) -> dict:
        event = Event.objects.create(
            title='Historical Cleanup',
            location='Bayfront',
            start_date=self.today - timedelta(days=10),
            end_date=self.today - timedelta(days=8),
            status=Event.Status.COMPLETED,
            organizer=self.organizer,
        )
        zone = Zone.objects.create(
            event=event,
            name='Pier Zone',
            zone_lead=self.lead,
            created_by=self.organizer,
        )
        shifts = []
        attendances = []
        for idx in range(3):
            start = self.now - timedelta(days=9 - idx)
            shift = Shift.objects.create(
                event=event,
                zone=zone,
                title=f'Past Shift {idx + 1}',
                start_time=start,
                end_time=start + timedelta(hours=2),
                capacity=5,
                status=Shift.Status.PUBLISHED,
                created_by=self.organizer,
            )
            signup = Signup.objects.create(
                volunteer=self.volunteer,
                shift=shift,
                status=Signup.Status.CONFIRMED,
                reviewed_by=self.lead,
            )
            att = Attendance.objects.create(
                signup=signup,
                status=Attendance.Status.PRESENT,
                recorded_by=self.lead,
            )
            shifts.append(shift)
            attendances.append(att)

        Signup.objects.create(
            volunteer=self.coworker,
            shift=shifts[0],
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )
        primary_task = ShiftTask.objects.create(
            shift=shifts[0],
            title='Check-in Roster',
            primary_assignee=self.volunteer,
            status=ShiftTask.Status.VERIFIED,
            verified_by=self.lead,
            verified_at=self.now - timedelta(days=9),
            verification_method=ShiftTask.VerificationMethod.VOLUNTEER_SUBMISSION,
            created_by=self.lead,
        )
        sub = TaskSubmission.objects.create(
            task=primary_task,
            submission_number=1,
            submitted_by=self.volunteer,
            completion_notes='Done',
            decision=TaskSubmission.Decision.APPROVED,
            reviewed_by=self.lead,
            reviewed_at=self.now - timedelta(days=9),
        )
        collab_task = ShiftTask.objects.create(
            shift=shifts[0],
            title='Gear Packup',
            primary_assignee=self.coworker,
            status=ShiftTask.Status.VERIFIED,
            verified_by=self.lead,
            verified_at=self.now - timedelta(days=9),
            verification_method=ShiftTask.VerificationMethod.DIRECT,
            created_by=self.lead,
        )
        collab_link = ShiftTaskCollaborator.objects.create(
            task=collab_task,
            volunteer=self.volunteer,
            added_by=self.lead,
        )
        report = ShiftCompletionReport.objects.create(
            shift=shifts[0],
            outcome=ShiftCompletionReport.Outcome.COMPLETED,
            review_status=ShiftCompletionReport.ReviewStatus.ACKNOWLEDGED,
            submitted_by=self.lead,
        )
        revision = ShiftCompletionReportRevision.objects.create(
            report=report,
            version_number=1,
            outcome=ShiftCompletionReport.Outcome.COMPLETED,
            task_snapshot=[],
            submitted_by=self.lead,
        )
        report.current_revision = revision
        report.save(update_fields=['current_revision'])
        review = ShiftCompletionReportReview.objects.create(
            revision=revision,
            decision=ShiftCompletionReportReview.Decision.ACKNOWLEDGED,
            reviewed_by=self.organizer,
        )
        announcement = Announcement.objects.create(
            title='Wrap Up',
            message='Thanks team',
            event=event,
            created_by=self.organizer,
        )
        hist_audit = AuditLog.objects.create(
            actor=self.volunteer,
            action='SIGNUP_CREATED',
            entity_type='Signup',
            entity_id=str(attendances[0].signup_id),
            result=AuditLog.Result.SUCCESS,
        )
        return {
            'event': event,
            'zone': zone,
            'shifts': shifts,
            'attendances': attendances,
            'primary_task': primary_task,
            'submission': sub,
            'collab_task': collab_task,
            'collab_link': collab_link,
            'report': report,
            'revision': revision,
            'review': review,
            'announcement': announcement,
            'hist_audit': hist_audit,
        }

    def test_eligible_volunteer_anonymization_preserves_history_and_a5_metrics(self):
        vol_id = self.volunteer.id
        self._seed_auth_and_notification_artifacts(self.volunteer)
        records = self._create_historical_volunteer_records()

        # Simulate active logged-in browser client session before deletion
        self.client.force_login(self.volunteer)
        self.assertEqual(self.client.get(reverse('accounts:profile')).status_code, 200)

        a5_before = get_volunteer_performance_profile(self.volunteer)
        self.assertEqual(a5_before['verified_shifts_attended'], 3)
        self.assertEqual(a5_before['attendance_rate_display'], '100%')
        self.assertEqual(a5_before['verified_tasks_total'], 2)
        self.assertEqual(a5_before['scheduled_participation_hours'], 6.0)

        anonymized = delete_and_anonymize_user_account(self.volunteer, now=self.now)

        # Tombstone User identity & flags scrubbed, PK and role preserved
        anonymized.refresh_from_db()
        self.assertEqual(anonymized.id, vol_id)
        self.assertEqual(anonymized.role, User.Role.VOLUNTEER)
        self.assertEqual(anonymized.username, f'deleted_user_{vol_id}')
        self.assertEqual(anonymized.email, f'deleted+{vol_id}@anonymized.invalid')
        self.assertEqual(anonymized.first_name, '')
        self.assertEqual(anonymized.last_name, '')
        self.assertEqual(anonymized.phone, '')
        self.assertEqual(anonymized.skills_bio, '')
        self.assertFalse(anonymized.has_usable_password())
        self.assertFalse(anonymized.is_active)
        self.assertTrue(anonymized.is_deleted)
        self.assertEqual(anonymized.deleted_at, self.now)
        self.assertFalse(anonymized.is_email_verified)
        self.assertIsNone(anonymized.email_verified_at)
        self.assertFalse(anonymized.is_legacy_email_exempt)
        self.assertFalse(anonymized.is_two_factor_enabled)
        self.assertIsNone(anonymized.two_factor_enabled_at)
        self.assertFalse(anonymized.is_staff)
        self.assertFalse(anonymized.is_superuser)
        self.assertEqual(anonymized.groups.count(), 0)
        self.assertEqual(anonymized.user_permissions.count(), 0)
        self.assertEqual(anonymized.display_name, 'Deleted User')

        # Auth/OAuth/2FA/session/notification PII records deleted
        self.assertEqual(SocialAccount.objects.filter(user_id=vol_id).count(), 0)
        self.assertEqual(EmailVerificationToken.objects.filter(user_id=vol_id).count(), 0)
        self.assertEqual(TwoFactorChallenge.objects.filter(user_id=vol_id).count(), 0)
        self.assertEqual(TwoFactorRecoveryCode.objects.filter(user_id=vol_id).count(), 0)
        self.assertEqual(UserSession.objects.filter(user_id=vol_id).count(), 0)
        self.assertEqual(Notification.objects.filter(recipient_id=vol_id).count(), 0)

        # Existing browser client session is rejected (is_active=False -> AnonymousUser -> login redirect)
        resp = self.client.get(reverse('accounts:profile'))
        self.assertRedirects(
            resp,
            f"{reverse('accounts:login')}?next={reverse('accounts:profile')}",
            fetch_redirect_response=False,
        )
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

        # Operational history & FKs preserved intact
        self.assertEqual(Signup.objects.filter(volunteer_id=vol_id).count(), 3)
        self.assertEqual(Attendance.objects.filter(signup__volunteer_id=vol_id).count(), 3)
        self.assertEqual(ShiftTask.objects.filter(primary_assignee_id=vol_id).count(), 1)
        self.assertEqual(ShiftTaskCollaborator.objects.filter(volunteer_id=vol_id).count(), 1)
        self.assertEqual(TaskSubmission.objects.filter(submitted_by_id=vol_id).count(), 1)
        self.assertTrue(AuditLog.objects.filter(pk=records['hist_audit'].pk).exists())

        # A5 performance metrics remain identical
        a5_after = get_volunteer_performance_profile(anonymized)
        self.assertEqual(a5_after, a5_before)

        # Sanitized USER_ACCOUNT_DELETED AuditLog created with zero original PII
        del_audit = AuditLog.objects.filter(
            action='USER_ACCOUNT_DELETED',
            entity_type='User',
            entity_id=str(vol_id),
        ).get()
        self.assertEqual(del_audit.actor_id, vol_id)
        self.assertEqual(del_audit.actor_username_snapshot, 'Deleted User')
        self.assertEqual(del_audit.actor_role_snapshot, User.Role.VOLUNTEER)
        self.assertEqual(
            del_audit.new_state,
            {
                'user_id': vol_id,
                'deleted_at': self.now.isoformat(),
                'former_role': User.Role.VOLUNTEER,
            },
        )
        serialized = f'{del_audit.actor_username_snapshot}|{del_audit.new_state}|{del_audit.reason}|{del_audit.details}'
        for pii in ('anon_volunteer', 'anon_volunteer@example.com', 'Vera', 'Volunteer', '555-0199', '198.51.100.24'):
            self.assertNotIn(pii, serialized)

        # Append-only protection on AuditLog remains enforced
        with self.assertRaises(ValidationError):
            AuditLog.objects.filter(pk=del_audit.pk).delete()

    def test_eligible_organizer_with_finalized_history_anonymized(self):
        records = self._create_historical_volunteer_records()
        # Additional cancelled event
        Event.objects.create(
            title='Cancelled Event',
            location='West Pier',
            start_date=self.today - timedelta(days=3),
            end_date=self.today - timedelta(days=2),
            status=Event.Status.CANCELLED,
            organizer=self.organizer,
        )
        org_id = self.organizer.id
        anonymized = delete_and_anonymize_user_account(self.organizer, now=self.now)

        self.assertTrue(anonymized.is_deleted)
        self.assertFalse(anonymized.is_active)
        self.assertEqual(Event.objects.filter(organizer_id=org_id).count(), 2)
        self.assertTrue(ShiftCompletionReportReview.objects.filter(pk=records['review'].pk).exists())
        self.assertTrue(Announcement.objects.filter(pk=records['announcement'].pk).exists())

    def test_eligible_zone_lead_with_historical_assignment_detached_and_anonymized(self):
        records = self._create_historical_volunteer_records()
        zone = records['zone']
        lead_id = self.lead.id
        self.assertEqual(zone.zone_lead_id, lead_id)

        anonymized = delete_and_anonymize_user_account(self.lead, now=self.now)
        self.assertTrue(anonymized.is_deleted)

        zone.refresh_from_db()
        self.assertIsNone(zone.zone_lead_id)
        # Historical Zone remains valid for subsequent saves after Zone Lead detachment
        zone.description = 'Updated post-event zone note'
        zone.save()

        # Attendance/task/report historical attribution to lead_id remains intact
        self.assertEqual(Attendance.objects.filter(recorded_by_id=lead_id).count(), 3)
        self.assertEqual(ShiftTask.objects.filter(verified_by_id=lead_id).count(), 2)
        self.assertEqual(ShiftCompletionReport.objects.filter(submitted_by_id=lead_id).count(), 1)
        self.assertEqual(ShiftCompletionReportRevision.objects.filter(submitted_by_id=lead_id).count(), 1)

    def test_admin_deletion_policy_last_and_non_last_admin(self):
        with self.assertRaises(AccountDeletionBlockedError) as ctx:
            delete_and_anonymize_user_account(self.admin, now=self.now)
        self.assertEqual(ctx.exception.eligibility.blocker_codes, [DeletionBlockerCode.LAST_ACTIVE_ADMIN])
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertFalse(self.admin.is_deleted)

        admin2 = User.objects.create_user(
            username='anon_admin2',
            email='anon_admin2@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        with self.assertRaises(AccountDeletionBlockedError) as ctx2:
            delete_and_anonymize_user_account(admin2, now=self.now)
        self.assertEqual(ctx2.exception.eligibility.blocker_codes, [DeletionBlockerCode.ADMIN_DEMOTION_REQUIRED])
        admin2.refresh_from_db()
        self.assertTrue(admin2.is_active)
        self.assertFalse(admin2.is_deleted)

    def test_blocked_account_remains_completely_unchanged(self):
        self._seed_auth_and_notification_artifacts(self.volunteer)
        ev = Event.objects.create(
            title='Upcoming Event',
            location='East Pier',
            start_date=self.today,
            end_date=self.today + timedelta(days=5),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        zone = Zone.objects.create(event=ev, name='East Zone', created_by=self.organizer)
        future_shift = Shift.objects.create(
            event=ev,
            zone=zone,
            title='Future Shift',
            start_time=self.now + timedelta(hours=24),
            end_time=self.now + timedelta(hours=26),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        Signup.objects.create(
            volunteer=self.volunteer,
            shift=future_shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )

        with self.assertRaises(AccountDeletionBlockedError):
            delete_and_anonymize_user_account(self.volunteer, now=self.now)

        self.volunteer.refresh_from_db()
        self.assertTrue(self.volunteer.is_active)
        self.assertFalse(self.volunteer.is_deleted)
        self.assertEqual(self.volunteer.username, 'anon_volunteer')
        self.assertEqual(self.volunteer.email, 'anon_volunteer@example.com')
        self.assertEqual(SocialAccount.objects.filter(user=self.volunteer).count(), 1)
        self.assertEqual(EmailVerificationToken.objects.filter(user=self.volunteer).count(), 1)
        self.assertEqual(TwoFactorChallenge.objects.filter(user=self.volunteer).count(), 1)
        self.assertEqual(TwoFactorRecoveryCode.objects.filter(user=self.volunteer).count(), 1)
        self.assertEqual(UserSession.objects.filter(user=self.volunteer).count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=self.volunteer).count(), 1)
        self.assertFalse(AuditLog.objects.filter(action='USER_ACCOUNT_DELETED').exists())

    def test_already_deleted_account_rejected_including_stale_instance(self):
        delete_and_anonymize_user_account(self.volunteer, now=self.now)
        stale_ref = User(pk=self.volunteer.pk, username='anon_volunteer', is_deleted=False)

        with self.assertRaises(AccountDeletionBlockedError) as ctx:
            delete_and_anonymize_user_account(stale_ref, now=self.now)
        self.assertEqual(ctx.exception.eligibility.blocker_codes, [DeletionBlockerCode.ACCOUNT_ALREADY_DELETED])
        self.assertEqual(
            AuditLog.objects.filter(action='USER_ACCOUNT_DELETED', entity_id=str(self.volunteer.id)).count(),
            1,
        )

    def test_transaction_rollback_restores_all_records_on_failure(self):
        self._seed_auth_and_notification_artifacts(self.lead)
        records = self._create_historical_volunteer_records()
        zone = records['zone']

        with mock.patch(
            'accounts.deletion_services._anonymization_checkpoint',
            side_effect=RuntimeError('Simulated DB crash'),
        ):
            with self.assertRaises(RuntimeError):
                delete_and_anonymize_user_account(self.lead, now=self.now)

        self.lead.refresh_from_db()
        zone.refresh_from_db()
        self.assertTrue(self.lead.is_active)
        self.assertFalse(self.lead.is_deleted)
        self.assertEqual(self.lead.username, 'anon_lead')
        self.assertEqual(self.lead.email, 'anon_lead@example.com')
        self.assertEqual(zone.zone_lead_id, self.lead.id)
        self.assertEqual(SocialAccount.objects.filter(user=self.lead).count(), 1)
        self.assertEqual(TwoFactorRecoveryCode.objects.filter(user=self.lead).count(), 1)
        self.assertEqual(UserSession.objects.filter(user=self.lead).count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=self.lead).count(), 1)
        self.assertFalse(AuditLog.objects.filter(action='USER_ACCOUNT_DELETED').exists())


class AccountAnonymizationConcurrencyTests(TransactionTestCase):
    """Verify mutual-exclusion serialization between anonymization and concurrent commitment writes."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()

        self.admin = User.objects.create_user(
            username='conc_anon_admin',
            email='conc_anon_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.organizer = User.objects.create_user(
            username='conc_anon_org',
            email='conc_anon_org@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='conc_anon_lead',
            email='conc_anon_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='conc_anon_vol',
            email='conc_anon_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.event = Event.objects.create(
            title='Concurrent Event',
            location='Harbor',
            start_date=self.today,
            end_date=self.today + timedelta(days=5),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Concurrent Zone',
            created_by=self.organizer,
        )
        self.future_shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Concurrent Shift',
            start_time=self.now + timedelta(hours=24),
            end_time=self.now + timedelta(hours=26),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

    def test_concurrent_deletion_vs_volunteer_signup_mutual_exclusion(self):
        barrier = threading.Barrier(2)
        outcomes: dict[str, str] = {}

        def _do_delete():
            try:
                barrier.wait(timeout=5)
                delete_and_anonymize_user_account(self.volunteer, now=self.now)
                outcomes['delete'] = 'ok'
            except AccountDeletionBlockedError:
                outcomes['delete'] = 'blocked'
            except ValidationError:
                outcomes['delete'] = 'validation_error'
            finally:
                connections.close_all()

        def _do_signup():
            try:
                barrier.wait(timeout=5)
                shift_services.create_signup(actor=self.volunteer, shift=self.future_shift)
                outcomes['signup'] = 'ok'
            except PermissionDenied:
                outcomes['signup'] = 'denied'
            except ValidationError:
                outcomes['signup'] = 'validation_error'
            finally:
                connections.close_all()

        t1 = threading.Thread(target=_do_delete)
        t2 = threading.Thread(target=_do_signup)
        t1.start()
        t2.start()
        t1.join(timeout=20)
        t2.join(timeout=20)

        self.volunteer.refresh_from_db()
        signup_exists = Signup.objects.filter(
            volunteer=self.volunteer,
            shift=self.future_shift,
            status=Signup.Status.PENDING,
        ).exists()

        # Mutual exclusion invariant: NEVER both deleted AND holding an active signup
        self.assertFalse(self.volunteer.is_deleted and signup_exists)
        if outcomes.get('delete') == 'ok':
            self.assertEqual(outcomes.get('signup'), 'denied')
            self.assertTrue(self.volunteer.is_deleted)
            self.assertFalse(signup_exists)
        else:
            self.assertEqual(outcomes.get('signup'), 'ok')
            self.assertEqual(outcomes.get('delete'), 'blocked')
            self.assertFalse(self.volunteer.is_deleted)
            self.assertTrue(signup_exists)

    def test_concurrent_deletion_vs_zone_lead_assignment_mutual_exclusion(self):
        barrier = threading.Barrier(2)
        outcomes: dict[str, str] = {}

        def _do_delete():
            try:
                barrier.wait(timeout=5)
                delete_and_anonymize_user_account(self.lead, now=self.now)
                outcomes['delete'] = 'ok'
            except AccountDeletionBlockedError:
                outcomes['delete'] = 'blocked'
            except ValidationError:
                outcomes['delete'] = 'validation_error'
            finally:
                connections.close_all()

        def _do_assign():
            try:
                barrier.wait(timeout=5)
                event_services.assign_zone_lead(
                    actor=self.organizer,
                    zone=self.zone,
                    zone_lead=self.lead,
                )
                outcomes['assign'] = 'ok'
            except ValidationError:
                outcomes['assign'] = 'validation_error'
            finally:
                connections.close_all()

        t1 = threading.Thread(target=_do_delete)
        t2 = threading.Thread(target=_do_assign)
        t1.start()
        t2.start()
        t1.join(timeout=20)
        t2.join(timeout=20)

        self.lead.refresh_from_db()
        self.zone.refresh_from_db()

        # Mutual exclusion invariant: NEVER both deleted AND assigned to an active zone
        self.assertFalse(self.lead.is_deleted and self.zone.zone_lead_id == self.lead.id)
        if outcomes.get('delete') == 'ok':
            self.assertEqual(outcomes.get('assign'), 'validation_error')
            self.assertTrue(self.lead.is_deleted)
            self.assertIsNone(self.zone.zone_lead_id)
        else:
            self.assertEqual(outcomes.get('assign'), 'ok')
            self.assertIn(outcomes.get('delete'), ('blocked', 'validation_error'))
            self.assertFalse(self.lead.is_deleted)
            self.assertEqual(self.zone.zone_lead_id, self.lead.id)
