"""Stage A6.5 tests: Historical Privacy, Anonymized Display & Django Admin Protection."""
from datetime import timedelta
from unittest import mock

from django.contrib import admin
from django.contrib.admin.models import ADDITION, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.deletion_services import delete_and_anonymize_user_account
from accounts.models import User
from core.formatting import format_user_attribution
from audit.models import AuditLog
from audit.services import redact_audit_logs_for_deleted_user, redact_exact_user_text
from events.models import Announcement, Event, Zone
from shifts.models import (
    Attendance,
    Shift,
    ShiftCompletionReport,
    ShiftCompletionReportReview,
    ShiftCompletionReportRevision,
    ShiftTask,
    ShiftTaskCollaborator,
    Signup,
)
from shifts.performance_selectors import get_volunteer_performance_profile


def _seed_completed_history(*, organizer: User, lead: User, volunteer: User, coworker: User, admin_actor: User):
    """Create a complete historical operational graph across Event, Zone, Shift, Tasks, Report, Audit, Announcement."""
    now = timezone.now().replace(second=0, microsecond=0)
    today = timezone.localdate()

    event = Event.objects.create(
        title='Privacy Audit Cleanup',
        location='Harbor District',
        start_date=today - timedelta(days=10),
        end_date=today - timedelta(days=7),
        status=Event.Status.COMPLETED,
        organizer=organizer,
    )
    zone = Zone.objects.create(
        event=event,
        name='North Pier',
        zone_lead=lead,
        created_by=organizer,
    )
    shift = Shift.objects.create(
        event=event,
        zone=zone,
        title='Morning Sorting Shift',
        start_time=now - timedelta(days=8, hours=4),
        end_time=now - timedelta(days=8, hours=1),
        capacity=6,
        status=Shift.Status.PUBLISHED,
        created_by=organizer,
    )
    vol_signup = Signup.objects.create(
        volunteer=volunteer,
        shift=shift,
        status=Signup.Status.CONFIRMED,
        reviewed_by=lead,
        reviewed_at=now - timedelta(days=9),
    )
    coworker_signup = Signup.objects.create(
        volunteer=coworker,
        shift=shift,
        status=Signup.Status.CONFIRMED,
        reviewed_by=lead,
        reviewed_at=now - timedelta(days=9),
    )
    attendance = Attendance.objects.create(
        signup=vol_signup,
        status=Attendance.Status.PRESENT,
        recorded_by=lead,
    )

    primary_task = ShiftTask.objects.create(
        shift=shift,
        title='Check-in Desk',
        primary_assignee=volunteer,
        status=ShiftTask.Status.VERIFIED,
        verified_by=lead,
        verified_at=now - timedelta(days=8),
        verification_method=ShiftTask.VerificationMethod.VOLUNTEER_SUBMISSION,
        created_by=lead,
    )
    collab_task = ShiftTask.objects.create(
        shift=shift,
        title='Inventory Count',
        primary_assignee=coworker,
        status=ShiftTask.Status.VERIFIED,
        verified_by=lead,
        verified_at=now - timedelta(days=8),
        verification_method=ShiftTask.VerificationMethod.DIRECT,
        created_by=lead,
    )
    ShiftTaskCollaborator.objects.create(
        task=primary_task,
        volunteer=coworker,
        added_by=lead,
    )
    ShiftTaskCollaborator.objects.create(
        task=collab_task,
        volunteer=volunteer,
        added_by=lead,
    )

    task_snapshot = [
        {
            'title': 'Check-in Desk',
            'is_required': True,
            'primary_assignee': volunteer.username,
            'verified_by': lead.username,
            'collaborators': [volunteer.username, coworker.username],
            'status': 'VERIFIED',
            'verification_method': 'VOLUNTEER_SUBMISSION',
        },
        {
            'title': 'Inventory Count',
            'is_required': False,
            'primary_assignee': coworker.username,
            'verified_by': lead.username,
            'collaborators': [coworker.username, volunteer.username],
            'status': 'VERIFIED',
            'verification_method': 'DIRECT',
        },
    ]
    report = ShiftCompletionReport.objects.create(
        shift=shift,
        outcome=ShiftCompletionReport.Outcome.COMPLETED,
        review_status=ShiftCompletionReport.ReviewStatus.ACKNOWLEDGED,
        submitted_by=lead,
    )
    revision = ShiftCompletionReportRevision.objects.create(
        report=report,
        version_number=1,
        outcome=ShiftCompletionReport.Outcome.COMPLETED,
        task_snapshot=task_snapshot,
        submitted_by=lead,
    )
    report.current_revision = revision
    report.save(update_fields=['current_revision'])
    review = ShiftCompletionReportReview.objects.create(
        revision=revision,
        decision=ShiftCompletionReportReview.Decision.ACKNOWLEDGED,
        reviewed_by=organizer,
    )

    announcement = Announcement.objects.create(
        title=f'Roster update for @{volunteer.username}',
        message=(
            f'Primary assignee @{volunteer.username} ({volunteer.email}) '
            f'cooperated with @{coworker.username} cleanly.'
        ),
        event=event,
        created_by=organizer,
    )

    vol_audit = AuditLog.objects.create(
        actor=volunteer,
        actor_username_snapshot=volunteer.username,
        actor_role_snapshot=volunteer.role,
        action='VOLUNTEER_PROFILE_UPDATED',
        entity_type='User',
        entity_id=str(volunteer.id),
        previous_state={
            'username': volunteer.username,
            'email': volunteer.email,
            'phone': volunteer.phone,
            'first_name': volunteer.first_name,
            'last_name': volunteer.last_name,
            'skills_bio': volunteer.skills_bio,
        },
        new_state={
            'primary_assignee': volunteer.username,
            'verified_by': lead.username,
            'collaborators': [volunteer.username, coworker.username],
            'actor_username': volunteer.username,
        },
        reason=f'Requested by @{volunteer.username} ({volunteer.email})',
        details=f'Participants: {volunteer.username} and {coworker.username}',
    )
    coworker_audit = AuditLog.objects.create(
        actor=coworker,
        actor_username_snapshot=coworker.username,
        actor_role_snapshot=coworker.role,
        action='TASK_SUBMITTED',
        entity_type='ShiftTask',
        entity_id=str(collab_task.id),
        previous_state={'primary_assignee': coworker.username},
        new_state={'primary_assignee': coworker.username},
        reason=f'Submitted by @{coworker.username}',
        details=f'Operator {coworker.username} ({coworker.email}) finished count',
    )

    admin_log = LogEntry.objects.create(
        user=admin_actor,
        content_type=ContentType.objects.get_for_model(User),
        object_id=str(volunteer.id),
        object_repr=f'{volunteer.username} (Volunteer)',
        action_flag=ADDITION,
        change_message='Seeded admin entry',
    )

    return {
        'event': event,
        'zone': zone,
        'shift': shift,
        'vol_signup': vol_signup,
        'coworker_signup': coworker_signup,
        'attendance': attendance,
        'primary_task': primary_task,
        'collab_task': collab_task,
        'report': report,
        'revision': revision,
        'review': review,
        'announcement': announcement,
        'vol_audit': vol_audit,
        'coworker_audit': coworker_audit,
        'admin_log': admin_log,
    }


class HistoricalPrivacyRedactionTests(TestCase):
    """Verify atomic redaction across AuditLogs, report snapshots, announcements, and A5 preservation."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username='priv_admin',
            email='priv_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.organizer = User.objects.create_user(
            username='priv_organizer',
            email='priv_organizer@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='priv_lead',
            email='priv_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        # Intentionally share a prefix so substring leakage tests catch bad replacements.
        self.alice = User.objects.create_user(
            username='priv_alice',
            email='priv_alice@example.com',
            password='StrongPassword123!',
            first_name='Alice',
            last_name='Vega',
            phone='555-0199',
            skills_bio='First aid lead',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.alice_smith = User.objects.create_user(
            username='priv_alice_smith',
            email='priv_alice_smith@example.com',
            password='StrongPassword123!',
            first_name='Alice',
            last_name='Smith',
            phone='555-0299',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.graph = _seed_completed_history(
            organizer=self.organizer,
            lead=self.lead,
            volunteer=self.alice,
            coworker=self.alice_smith,
            admin_actor=self.admin,
        )

    def test_exact_text_redaction_preserves_similar_prefix_usernames(self):
        text = 'Assigned @priv_alice (priv_alice@example.com); co-worker @priv_alice_smith stays priv_alice_smith.'
        redacted = redact_exact_user_text(
            text,
            original_username='priv_alice',
            original_email='priv_alice@example.com',
        )
        self.assertEqual(
            redacted,
            'Assigned Deleted User ([REDACTED]); co-worker @priv_alice_smith stays priv_alice_smith.',
        )

    def test_audit_snapshot_announcement_and_a5_integrity_after_anonymization(self):
        pre_profile = get_volunteer_performance_profile(self.alice)
        deleted_user = delete_and_anonymize_user_account(self.alice)

        vol_audit = AuditLog.objects.get(pk=self.graph['vol_audit'].pk)
        self.assertEqual(vol_audit.actor_username_snapshot, 'Deleted User')
        self.assertEqual(vol_audit.previous_state['username'], 'Deleted User')
        self.assertEqual(vol_audit.previous_state['email'], '[REDACTED]')
        self.assertEqual(vol_audit.previous_state['phone'], '[REDACTED]')
        self.assertEqual(vol_audit.previous_state['first_name'], '[REDACTED]')
        self.assertEqual(vol_audit.previous_state['last_name'], '[REDACTED]')
        self.assertEqual(vol_audit.previous_state['skills_bio'], '[REDACTED]')
        self.assertEqual(vol_audit.new_state['primary_assignee'], 'Deleted User')
        self.assertEqual(vol_audit.new_state['verified_by'], 'priv_lead')
        self.assertEqual(vol_audit.new_state['collaborators'], ['Deleted User', 'priv_alice_smith'])
        self.assertEqual(vol_audit.reason, 'Requested by Deleted User ([REDACTED])')
        self.assertEqual(vol_audit.details, 'Participants: Deleted User and priv_alice_smith')

        # Unrelated user's AuditLog remains untouched.
        coworker_audit = AuditLog.objects.get(pk=self.graph['coworker_audit'].pk)
        self.assertEqual(coworker_audit.actor_username_snapshot, 'priv_alice_smith')
        self.assertEqual(coworker_audit.details, 'Operator priv_alice_smith (priv_alice_smith@example.com) finished count')

        # Deletion audit entry itself contains zero former PII or tombstone identifier.
        del_audit = AuditLog.objects.filter(action='USER_ACCOUNT_DELETED', entity_id=str(deleted_user.id)).get()
        self.assertEqual(del_audit.actor_username_snapshot, 'Deleted User')
        self.assertNotIn('priv_alice', str(del_audit.new_state))
        self.assertNotIn('priv_alice@example.com', del_audit.details + del_audit.reason)
        self.assertNotIn('deleted_user_', str(del_audit.new_state) + del_audit.actor_username_snapshot)

        # Completion report snapshots redacted without touching coworker or FKs.
        revision = ShiftCompletionReportRevision.objects.get(pk=self.graph['revision'].pk)
        self.assertEqual(revision.task_snapshot[0]['primary_assignee'], 'Deleted User')
        self.assertEqual(revision.task_snapshot[0]['verified_by'], 'priv_lead')
        self.assertEqual(revision.task_snapshot[0]['collaborators'], ['Deleted User', 'priv_alice_smith'])
        self.assertEqual(revision.task_snapshot[1]['primary_assignee'], 'priv_alice_smith')
        self.assertEqual(revision.task_snapshot[1]['collaborators'], ['priv_alice_smith', 'Deleted User'])
        with self.assertRaises(ValidationError):
            revision.save()

        # Announcement redacted cleanly without touching @priv_alice_smith.
        ann = Announcement.objects.get(pk=self.graph['announcement'].pk)
        self.assertEqual(ann.title, 'Roster update for Deleted User')
        self.assertEqual(
            ann.message,
            'Primary assignee Deleted User ([REDACTED]) cooperated with @priv_alice_smith cleanly.',
        )

        # Operational history and A5 metrics remain intact under anonymized account.
        post_profile = get_volunteer_performance_profile(deleted_user)
        self.assertEqual(post_profile, pre_profile)

        # AuditLog ORM immutability remains strictly enforced.
        with self.assertRaises(ValidationError):
            AuditLog.objects.filter(pk=vol_audit.pk).update(details='tamper')
        with self.assertRaises(ValidationError):
            AuditLog.objects.filter(pk=vol_audit.pk).delete()

    def test_redactor_enforces_deleted_account_invariant(self):
        with transaction.atomic():
            with self.assertRaises(ValidationError):
                redact_audit_logs_for_deleted_user(
                    user_id=self.alice.id,
                    original_username='priv_alice',
                    original_email='priv_alice@example.com',
                )


class HistoricalDisplayAndSearchPrivacyTests(TestCase):
    """Verify templates, selectors, and searches render Deleted User cleanly and block tombstone leaks."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username='disp_admin',
            email='disp_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.organizer = User.objects.create_user(
            username='disp_organizer',
            email='disp_organizer@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='disp_lead',
            email='disp_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.target = User.objects.create_user(
            username='disp_target_vol',
            email='disp_target_vol@example.com',
            password='StrongPassword123!',
            first_name='Target',
            last_name='Volunteer',
            phone='555-8811',
            skills_bio='Secret medical cert',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.coworker = User.objects.create_user(
            username='disp_coworker',
            email='disp_coworker@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.graph = _seed_completed_history(
            organizer=self.organizer,
            lead=self.lead,
            volunteer=self.target,
            coworker=self.coworker,
            admin_actor=self.admin,
        )
        self.deleted_user = delete_and_anonymize_user_account(self.target)
        self.tombstone_username = self.deleted_user.username

    def _assert_no_leaks(self, html: str):
        self.assertIn('Deleted User', html)
        self.assertNotIn('disp_target_vol', html)
        self.assertNotIn('disp_target_vol@example.com', html)
        self.assertNotIn('555-8811', html)
        self.assertNotIn('Secret medical cert', html)
        self.assertNotIn(self.tombstone_username, html)
        self.assertNotIn('@anonymized.invalid', html)

    def test_admin_organizer_zone_lead_and_audit_views_hide_tombstone_and_former_pii(self):
        self.client.force_login(self.admin)
        for url in (
            reverse('accounts:admin_user_list'),
            reverse('accounts:admin_user_detail', args=[self.deleted_user.id]),
            reverse('audit:admin_audit_log_list'),
            reverse('shifts:admin_signup_detail', args=[self.graph['vol_signup'].id]),
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            self._assert_no_leaks(resp.content.decode())

        # Admin cannot change role of deleted tombstone.
        role_resp = self.client.post(
            reverse('accounts:admin_user_change_role', args=[self.deleted_user.id]),
            {'role': User.Role.ORGANIZER},
        )
        self.assertEqual(role_resp.status_code, 302)
        self.deleted_user.refresh_from_db()
        self.assertEqual(self.deleted_user.role, User.Role.VOLUNTEER)

        self.client.force_login(self.organizer)
        shift_resp = self.client.get(reverse('shifts:shift_detail', args=[self.graph['shift'].id]))
        self.assertEqual(shift_resp.status_code, 200)
        self._assert_no_leaks(shift_resp.content.decode())

        self.client.force_login(self.lead)
        for url in (
            reverse('shifts:zone_lead_shift_detail', args=[self.graph['shift'].id]),
            reverse('shifts:zone_lead_task_detail', args=[self.graph['primary_task'].id]),
            reverse('shifts:zone_lead_signup_detail', args=[self.graph['vol_signup'].id]),
            reverse('shifts:zone_lead_attendance_list'),
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            self._assert_no_leaks(resp.content.decode())

    def test_searches_do_not_expose_tombstone_or_former_username(self):
        self.client.force_login(self.admin)
        for q in ('disp_target_vol', 'disp_target_vol@example.com', self.tombstone_username):
            user_search = self.client.get(reverse('accounts:admin_user_list'), {'q': q})
            self.assertEqual(user_search.status_code, 200)
            self.assertEqual(user_search.context['users_list'].count(), 0)

            audit_search = self.client.get(reverse('audit:admin_audit_log_list'), {'actor': q})
            self.assertEqual(audit_search.status_code, 200)
            self.assertEqual(audit_search.context['audit_entries'], [])

        self.client.force_login(self.lead)
        for q in ('disp_target_vol', self.tombstone_username):
            att_search = self.client.get(reverse('shifts:zone_lead_attendance_list'), {'q': q})
            self.assertEqual(att_search.status_code, 200)
            self.assertEqual(att_search.context['signups'], [])

    def test_deleted_volunteer_attribution_is_role_qualified_on_historical_surfaces(self):
        """Every historical surface attributes the anonymized volunteer by role, never a bare tombstone."""
        expected = 'Deleted User (Volunteer)'

        self.client.force_login(self.organizer)
        shift_html = self.client.get(
            reverse('shifts:shift_detail', args=[self.graph['shift'].id])
        ).content.decode()
        self.assertIn(expected, shift_html)
        self._assert_no_leaks(shift_html)
        # Exception, by design: the immutable completion-report revision table renders its
        # frozen snapshot text verbatim. That payload was redacted to 'Deleted User' when the
        # account was deleted and carries no role, so it is not rewritten at display time.
        self.assertIn('>Deleted User<', shift_html)

        self.client.force_login(self.lead)
        for url in (
            reverse('shifts:zone_lead_shift_detail', args=[self.graph['shift'].id]),
            reverse('shifts:zone_lead_task_detail', args=[self.graph['primary_task'].id]),
            reverse('shifts:zone_lead_signup_detail', args=[self.graph['vol_signup'].id]),
            reverse('shifts:zone_lead_attendance_list'),
        ):
            html = self.client.get(url).content.decode()
            self.assertIn(expected, html, url)
            self.assertNotIn('>Deleted User<', html, url)
            self._assert_no_leaks(html)

        # Active volunteers must keep their real attribution on the same roster.
        self.assertIn('disp_coworker', self.client.get(
            reverse('shifts:zone_lead_attendance_list')
        ).content.decode())

        self.client.force_login(self.admin)
        admin_html = self.client.get(
            reverse('shifts:admin_signup_detail', args=[self.graph['vol_signup'].id])
        ).content.decode()
        self.assertIn(expected, admin_html)
        self._assert_no_leaks(admin_html)

        # A confirmed collaborator sees the anonymized primary assignee by role on the task page.
        self.client.force_login(self.coworker)
        task_html = self.client.get(
            reverse('shifts:volunteer_task_detail', args=[self.graph['primary_task'].id])
        ).content.decode()
        self.assertIn(expected, task_html)
        self.assertNotIn('>Deleted User<', task_html)
        self._assert_no_leaks(task_html)


class UserAttributionFormattingTests(TestCase):
    """Verify the shared attribution helper keeps active names and role-qualifies deleted users."""

    def test_attribution_formats_active_deleted_and_missing_users(self):
        active = User(
            username='attr_active',
            first_name='Ada',
            last_name='Volunteer',
            role=User.Role.VOLUNTEER,
        )
        self.assertEqual(format_user_attribution(active), 'Ada Volunteer')

        nameless = User(username='attr_nameless', role=User.Role.VOLUNTEER)
        self.assertEqual(format_user_attribution(nameless), 'attr_nameless')

        deleted = User(
            username='deleted_user_99',
            role=User.Role.VOLUNTEER,
            is_deleted=True,
        )
        self.assertEqual(format_user_attribution(deleted), 'Deleted User (Volunteer)')
        self.assertEqual(format_user_attribution(None), 'Deleted User')


class DjangoAdminProtectionTests(TestCase):
    """Verify UserAdmin read-only tombstone protection, search exclusion, LogEntry scrub, and active edits."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username='dj_superuser',
            email='dj_superuser@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.target = User.objects.create_user(
            username='dj_victim',
            email='dj_victim@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.active_user = User.objects.create_user(
            username='dj_active',
            email='dj_active@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        LogEntry.objects.create(
            user=self.superuser,
            content_type=ContentType.objects.get_for_model(User),
            object_id=str(self.target.pk),
            object_repr='dj_victim (Volunteer)',
            action_flag=ADDITION,
            change_message='Initial creation',
        )
        self.deleted_user = delete_and_anonymize_user_account(self.target, actor=self.superuser)

    def test_django_admin_protects_tombstone_while_allowing_active_user_management(self):
        # LogEntry object_repr scrubbed on deletion.
        entry = LogEntry.objects.get(object_id=str(self.deleted_user.pk))
        self.assertEqual(entry.object_repr, 'Deleted User (Volunteer)')

        self.client.force_login(self.superuser)

        changelist = self.client.get(reverse('admin:accounts_user_changelist'))
        self.assertEqual(changelist.status_code, 200)
        html = changelist.content.decode()
        self.assertIn('Deleted User', html)
        self.assertNotIn(self.deleted_user.username, html)
        self.assertNotIn(self.deleted_user.email, html)

        # Tombstone excluded from Django Admin search, while active user appears.
        search_tombstone = self.client.get(
            reverse('admin:accounts_user_changelist'),
            {'q': self.deleted_user.username},
        )
        self.assertEqual(search_tombstone.status_code, 200)
        self.assertEqual(search_tombstone.context['cl'].result_count, 0)

        search_active = self.client.get(
            reverse('admin:accounts_user_changelist'),
            {'q': 'dj_active'},
        )
        self.assertEqual(search_active.status_code, 200)
        self.assertEqual(search_active.context['cl'].result_count, 1)

        # Direct modification or deletion of deleted tombstone is forbidden.
        change_url = reverse('admin:accounts_user_change', args=[self.deleted_user.pk])
        get_change = self.client.get(change_url)
        self.assertEqual(get_change.status_code, 200)
        self.assertFalse(get_change.context['has_change_permission'])
        post_change = self.client.post(change_url, {'username': 'revived', 'is_active': 'on'})
        self.assertEqual(post_change.status_code, 403)
        self.deleted_user.refresh_from_db()
        self.assertTrue(self.deleted_user.is_deleted)
        self.assertFalse(self.deleted_user.is_active)

        delete_url = reverse('admin:accounts_user_delete', args=[self.deleted_user.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 403)
        self.assertEqual(self.client.post(delete_url, {'post': 'yes'}).status_code, 403)
        self.assertTrue(User.objects.filter(pk=self.deleted_user.pk).exists())

        # Bulk delete_queryset protects tombstones.
        bulk_resp = self.client.post(
            reverse('admin:accounts_user_changelist'),
            {'action': 'delete_selected', '_selected_action': [str(self.deleted_user.pk)]},
        )
        self.assertIn(bulk_resp.status_code, (200, 302))
        self.assertTrue(User.objects.filter(pk=self.deleted_user.pk, is_deleted=True).exists())

        # Direct save_model guard raises PermissionDenied on deleted users.
        user_admin = admin.site._registry[User]
        rf = RequestFactory()
        req = rf.post('/admin/accounts/user/')
        req.user = self.superuser
        with self.assertRaises(PermissionDenied):
            user_admin.save_model(req, self.deleted_user, None, change=True)

        # Active non-deleted user edits continue working normally.
        active_change = self.client.get(reverse('admin:accounts_user_change', args=[self.active_user.pk]))
        self.assertEqual(active_change.status_code, 200)
        self.assertTrue(active_change.context['has_change_permission'])


class HistoricalRedactionRollbackTests(TransactionTestCase):
    """Verify atomic guard and rollback when an exception occurs at checkpoint."""

    def test_redactor_requires_active_atomic_transaction(self):
        user = User.objects.create_user(
            username='no_tx_user',
            email='no_tx_user@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_deleted=True,
            deleted_at=timezone.now(),
        )
        with self.assertRaises(RuntimeError):
            redact_audit_logs_for_deleted_user(
                user_id=user.id,
                original_username='no_tx_user',
                original_email='no_tx_user@example.com',
            )

    def test_checkpoint_failure_rolls_back_all_redactions_and_user_state(self):
        admin_actor = User.objects.create_user(
            username='rb_admin',
            email='rb_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        organizer = User.objects.create_user(
            username='rb_organizer',
            email='rb_organizer@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        lead = User.objects.create_user(
            username='rb_lead',
            email='rb_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        volunteer = User.objects.create_user(
            username='rb_vol',
            email='rb_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            phone='555-3311',
            is_email_verified=True,
        )
        coworker = User.objects.create_user(
            username='rb_coworker',
            email='rb_coworker@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        graph = _seed_completed_history(
            organizer=organizer,
            lead=lead,
            volunteer=volunteer,
            coworker=coworker,
            admin_actor=admin_actor,
        )

        with mock.patch(
            'accounts.deletion_services._anonymization_checkpoint',
            side_effect=RuntimeError('forced mid-transaction failure'),
        ):
            with self.assertRaises(RuntimeError):
                delete_and_anonymize_user_account(volunteer, actor=admin_actor)

        volunteer.refresh_from_db()
        self.assertFalse(volunteer.is_deleted)
        self.assertTrue(volunteer.is_active)
        self.assertEqual(volunteer.username, 'rb_vol')
        self.assertEqual(volunteer.email, 'rb_vol@example.com')

        audit = AuditLog.objects.get(pk=graph['vol_audit'].pk)
        self.assertEqual(audit.actor_username_snapshot, 'rb_vol')
        self.assertEqual(audit.previous_state['username'], 'rb_vol')
        self.assertIn('rb_vol@example.com', audit.reason)

        revision = ShiftCompletionReportRevision.objects.get(pk=graph['revision'].pk)
        self.assertEqual(revision.task_snapshot[0]['primary_assignee'], 'rb_vol')

        ann = Announcement.objects.get(pk=graph['announcement'].pk)
        self.assertEqual(ann.title, 'Roster update for @rb_vol')

        entry = LogEntry.objects.get(pk=graph['admin_log'].pk)
        self.assertEqual(entry.object_repr, 'rb_vol (Volunteer)')
        self.assertFalse(AuditLog.objects.filter(action='USER_ACCOUNT_DELETED', entity_id=str(volunteer.id)).exists())
