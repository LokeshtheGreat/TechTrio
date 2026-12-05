"""Issue #19 tests: Admin-approved account deletion requests."""
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.deletion_services import (
    AccountDeletionBlockedError,
    DELETE_ACCOUNT_CONFIRMATION_PHRASE,
    approve_account_deletion_request,
    reject_account_deletion_request,
    submit_account_deletion_request,
)
from accounts.models import AccountDeletionRequest, User
from audit.models import AuditLog
from events.models import Event, Zone
from shifts.models import Notification, Shift, Signup


class AccountDeletionRequestWorkflowTests(TestCase):
    """Service-level tests for request submission, decisions, and safeguards."""

    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.today = timezone.localdate()

        self.admin = User.objects.create_user(
            username='del_admin',
            email='del_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.second_admin = User.objects.create_user(
            username='del_admin_two',
            email='del_admin_two@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.organizer = User.objects.create_user(
            username='del_organizer',
            email='del_organizer@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='del_volunteer',
            email='del_volunteer@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

    # -- helpers -----------------------------------------------------------

    def _blocking_signup(self, *, volunteer: User) -> Signup:
        event = Event.objects.create(
            title='Blocking Event',
            location='Harbor',
            start_date=self.today - timedelta(days=1),
            end_date=self.today + timedelta(days=5),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        zone = Zone.objects.create(
            event=event,
            name='Zone A',
            created_by=self.organizer,
        )
        start = self.now + timedelta(hours=24)
        shift = Shift.objects.create(
            event=event,
            zone=zone,
            title='Upcoming Shift',
            start_time=start,
            end_time=start + timedelta(hours=2),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        return Signup.objects.create(
            volunteer=volunteer,
            shift=shift,
            status=Signup.Status.CONFIRMED,
        )

    # -- submission --------------------------------------------------------

    def test_request_submission_creates_pending_request_and_audit(self):
        deletion_request = submit_account_deletion_request(
            actor=self.volunteer,
            reason='Moving abroad next month.',
        )

        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.PENDING)
        self.assertEqual(deletion_request.requester_id, self.volunteer.id)
        self.assertEqual(deletion_request.reason, 'Moving abroad next month.')
        self.assertIsNone(deletion_request.reviewed_by_id)
        self.assertIsNone(deletion_request.reviewed_at)

        audit = AuditLog.objects.get(action='USER_ACCOUNT_DELETION_REQUESTED')
        self.assertEqual(audit.entity_type, 'AccountDeletionRequest')
        self.assertEqual(str(audit.entity_id), str(deletion_request.id))
        self.assertNotIn(self.volunteer.email, str(audit.new_state))

        # An eligible account is untouched until an Admin decides.
        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)
        self.assertTrue(self.volunteer.is_active)

    def test_duplicate_pending_request_is_prevented(self):
        submit_account_deletion_request(actor=self.volunteer)

        with self.assertRaises(ValidationError):
            submit_account_deletion_request(actor=self.volunteer)

        self.assertEqual(
            AccountDeletionRequest.objects.filter(requester=self.volunteer).count(),
            1,
        )

    def test_database_constraint_blocks_a_second_pending_request(self):
        """The partial unique constraint backs up the service-level duplicate check."""
        from django.db import IntegrityError, transaction

        submit_account_deletion_request(actor=self.volunteer)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AccountDeletionRequest.objects.create(requester=self.volunteer)

        self.assertEqual(
            AccountDeletionRequest.objects.filter(
                requester=self.volunteer,
                status=AccountDeletionRequest.Status.PENDING,
            ).count(),
            1,
        )

    def test_ineligible_account_cannot_submit_request(self):
        self._blocking_signup(volunteer=self.volunteer)

        with self.assertRaises(AccountDeletionBlockedError):
            submit_account_deletion_request(actor=self.volunteer)

        self.assertFalse(
            AccountDeletionRequest.objects.filter(requester=self.volunteer).exists()
        )

    # -- decisions ---------------------------------------------------------

    def test_admin_approval_anonymizes_requester_and_records_audit(self):
        deletion_request = submit_account_deletion_request(actor=self.volunteer)
        original_email = self.volunteer.email

        decided = approve_account_deletion_request(
            actor=self.admin,
            request_id=deletion_request.id,
            decision_reason='Eligible and approved.',
        )

        self.assertEqual(decided.status, AccountDeletionRequest.Status.APPROVED)
        self.assertEqual(decided.reviewed_by_id, self.admin.id)
        self.assertIsNotNone(decided.reviewed_at)

        anonymized = User.objects.get(pk=self.volunteer.id)
        self.assertTrue(anonymized.is_deleted)
        self.assertEqual(anonymized.username, f'deleted_user_{self.volunteer.id}')
        self.assertEqual(anonymized.email, f'deleted+{self.volunteer.id}@anonymized.invalid')
        self.assertNotEqual(anonymized.email, original_email)
        self.assertFalse(anonymized.is_active)

        audit = AuditLog.objects.get(action='USER_ACCOUNT_DELETION_APPROVED')
        self.assertEqual(audit.entity_type, 'AccountDeletionRequest')
        self.assertEqual(str(audit.entity_id), str(deletion_request.id))
        self.assertEqual(audit.actor_username_snapshot, self.admin.username)
        self.assertNotIn(original_email, str(audit.new_state))

    def test_admin_rejection_keeps_account_and_notifies_requester(self):
        deletion_request = submit_account_deletion_request(actor=self.volunteer)

        decided = reject_account_deletion_request(
            actor=self.admin,
            request_id=deletion_request.id,
            decision_reason='Please finish your open shift first.',
        )

        self.assertEqual(decided.status, AccountDeletionRequest.Status.REJECTED)
        self.assertEqual(decided.decision_reason, 'Please finish your open shift first.')
        self.assertEqual(decided.reviewed_by_id, self.admin.id)

        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)
        self.assertTrue(self.volunteer.is_active)

        notification = Notification.objects.get(
            recipient=self.volunteer,
            resolved_reason='account_deletion_rejected',
        )
        self.assertIn('declined', notification.title.lower())
        self.assertIn('Please finish your open shift first.', notification.message)

        audit = AuditLog.objects.get(action='USER_ACCOUNT_DELETION_REJECTED')
        self.assertEqual(str(audit.entity_id), str(deletion_request.id))
        self.assertEqual(audit.reason, 'Please finish your open shift first.')

    def test_rejection_requires_a_reason(self):
        deletion_request = submit_account_deletion_request(actor=self.volunteer)

        with self.assertRaises(ValidationError):
            reject_account_deletion_request(
                actor=self.admin,
                request_id=deletion_request.id,
                decision_reason='   ',
            )

        deletion_request.refresh_from_db()
        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.PENDING)

    def test_admin_cannot_approve_own_request(self):
        deletion_request = submit_account_deletion_request(actor=self.volunteer)
        User.objects.filter(pk=self.volunteer.id).update(role=User.Role.ADMIN)
        requester_as_admin = User.objects.get(pk=self.volunteer.id)

        with self.assertRaises(PermissionDenied):
            approve_account_deletion_request(
                actor=requester_as_admin,
                request_id=deletion_request.id,
            )

        deletion_request.refresh_from_db()
        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.PENDING)
        requester_as_admin.refresh_from_db()
        self.assertFalse(requester_as_admin.is_deleted)

    def test_admin_accounts_cannot_be_deleted_through_workflow(self):
        with self.assertRaises(ValidationError):
            submit_account_deletion_request(actor=self.admin)

        self.assertFalse(
            AccountDeletionRequest.objects.filter(requester=self.admin).exists()
        )

        # A user promoted to Admin after requesting can no longer be deleted.
        deletion_request = submit_account_deletion_request(actor=self.volunteer)
        User.objects.filter(pk=self.volunteer.id).update(role=User.Role.ADMIN)

        with self.assertRaises((ValidationError, AccountDeletionBlockedError)):
            approve_account_deletion_request(
                actor=self.second_admin,
                request_id=deletion_request.id,
            )

        promoted = User.objects.get(pk=self.volunteer.id)
        self.assertTrue(promoted.is_active)
        self.assertFalse(promoted.is_deleted)
        self.assertEqual(promoted.role, User.Role.ADMIN)

    def test_eligibility_is_rechecked_before_approval(self):
        deletion_request = submit_account_deletion_request(actor=self.volunteer)
        self._blocking_signup(volunteer=self.volunteer)

        with self.assertRaises(AccountDeletionBlockedError):
            approve_account_deletion_request(
                actor=self.admin,
                request_id=deletion_request.id,
            )

        deletion_request.refresh_from_db()
        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.PENDING)
        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)
        self.assertFalse(
            AuditLog.objects.filter(action='USER_ACCOUNT_DELETION_APPROVED').exists()
        )

    def test_repeated_approval_and_post_decision_review_are_blocked(self):
        deletion_request = submit_account_deletion_request(actor=self.volunteer)
        approve_account_deletion_request(actor=self.admin, request_id=deletion_request.id)

        with self.assertRaises(ValidationError):
            approve_account_deletion_request(
                actor=self.second_admin,
                request_id=deletion_request.id,
            )
        with self.assertRaises(ValidationError):
            reject_account_deletion_request(
                actor=self.second_admin,
                request_id=deletion_request.id,
                decision_reason='Too late.',
            )

        self.assertEqual(
            AuditLog.objects.filter(action='USER_ACCOUNT_DELETION_APPROVED').count(),
            1,
        )
        self.assertFalse(
            AuditLog.objects.filter(action='USER_ACCOUNT_DELETION_REJECTED').exists()
        )

    def test_non_admin_cannot_approve_or_reject(self):
        deletion_request = submit_account_deletion_request(actor=self.volunteer)

        for actor in (self.organizer, self.second_admin):
            if actor.role == User.Role.ADMIN:
                continue
            with self.assertRaises(PermissionDenied):
                approve_account_deletion_request(actor=actor, request_id=deletion_request.id)
            with self.assertRaises(PermissionDenied):
                reject_account_deletion_request(
                    actor=actor,
                    request_id=deletion_request.id,
                    decision_reason='Not allowed.',
                )

        deletion_request.refresh_from_db()
        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.PENDING)


class AccountDeletionRequestViewTests(TestCase):
    """View-level tests for the requester page and the Admin review queue."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username='view_del_admin',
            email='view_del_admin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.other_admin = User.objects.create_user(
            username='view_del_admin_two',
            email='view_del_admin_two@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='view_del_volunteer',
            email='view_del_volunteer@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.organizer = User.objects.create_user(
            username='view_del_organizer',
            email='view_del_organizer@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )

    def test_status_page_is_read_only_and_cannot_create_requests(self):
        self.client.force_login(self.volunteer)
        status_url = reverse('accounts:account_deletion_request')

        page = self.client.get(status_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Account Deletion Request Status')
        self.assertContains(page, 'data-testid="deletion-request-history-empty"')
        self.assertNotContains(page, 'data-testid="deletion-request-form"')
        self.assertNotContains(page, '<textarea')

        # The status page rejects any write attempt and never files a request.
        self.assertEqual(
            self.client.post(status_url, {'reason': 'Starting a new role.'}).status_code,
            405,
        )
        self.assertEqual(
            self.client.post(
                status_url,
                {
                    'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                    'confirm_permanent_deletion': 'on',
                },
            ).status_code,
            405,
        )
        self.assertFalse(
            AccountDeletionRequest.objects.filter(requester=self.volunteer).exists()
        )

    def test_status_page_shows_only_the_signed_in_users_requests(self):
        submit_account_deletion_request(actor=self.organizer, reason='Organizer private note.')
        submit_account_deletion_request(actor=self.volunteer, reason='Volunteer private note.')

        self.client.force_login(self.volunteer)
        page = self.client.get(reverse('accounts:account_deletion_request'))

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'deletion-request-pending')
        self.assertContains(page, 'Volunteer private note.')
        self.assertNotContains(page, 'Organizer private note.')
        self.assertNotContains(page, self.organizer.display_username)

    def test_submission_through_delete_page_redirects_to_read_only_status_page(self):
        self.client.force_login(self.volunteer)

        response = self.client.post(
            reverse('accounts:account_delete'),
            {
                'current_password': 'StrongPassword123!',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
                'reason': 'Starting a new role.',
            },
        )

        status_url = reverse('accounts:account_deletion_request')
        self.assertRedirects(response, status_url)

        deletion_request = AccountDeletionRequest.objects.get(requester=self.volunteer)
        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.PENDING)
        self.assertEqual(deletion_request.reason, 'Starting a new role.')

        page = self.client.get(status_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'deletion-request-pending')
        self.assertContains(page, 'Starting a new role.')
        self.assertNotContains(page, 'data-testid="deletion-request-form"')

    def test_legacy_immediate_deletion_endpoint_cannot_bypass_admin_approval(self):
        """Regression: /profile/delete/ only files a request; it never anonymizes."""
        self.client.force_login(self.volunteer)
        endpoint = reverse('accounts:account_delete')

        page = self.client.get(endpoint)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Administrator Approval Required')
        self.assertContains(page, 'Submit Deletion Request for Review')

        response = self.client.post(
            endpoint,
            {
                'current_password': 'StrongPassword123!',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
                'reason': 'Trying the legacy route.',
            },
        )
        self.assertRedirects(response, reverse('accounts:account_deletion_request'))

        # The account and its personal data are untouched without an Admin decision.
        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)
        self.assertTrue(self.volunteer.is_active)
        self.assertEqual(self.volunteer.username, 'view_del_volunteer')
        self.assertEqual(self.volunteer.email, 'view_del_volunteer@example.com')

        requests = AccountDeletionRequest.objects.filter(requester=self.volunteer)
        self.assertEqual(requests.count(), 1)
        self.assertEqual(requests.first().status, AccountDeletionRequest.Status.PENDING)
        self.assertFalse(AuditLog.objects.filter(action='USER_ACCOUNT_DELETED').exists())
        self.assertFalse(Notification.objects.filter(recipient=self.volunteer).exists())

        # Replaying the legacy endpoint cannot delete the account either.
        replay = self.client.post(
            endpoint,
            {
                'current_password': 'StrongPassword123!',
                'confirmation_phrase': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
                'confirm_permanent_deletion': 'on',
            },
        )
        self.assertContains(replay, 'already awaiting Administrator review')
        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)
        self.assertEqual(
            AccountDeletionRequest.objects.filter(requester=self.volunteer).count(),
            1,
        )

    def test_admin_dashboard_links_to_deletion_queue_with_pending_count(self):
        submit_account_deletion_request(actor=self.volunteer)
        self.client.force_login(self.admin)

        response = self.client.get(reverse('core:admin_dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, reverse('accounts:admin_deletion_request_list')
        )
        self.assertContains(response, '1 awaiting review')

        # The queue is also a first-class Admin sidebar entry with an active state.
        self.assertContains(response, '>Account Deletion Requests<')
        queue = self.client.get(reverse('accounts:admin_deletion_request_list'))
        self.assertEqual(queue.status_code, 200)
        self.assertContains(
            queue,
            f'<a href="{reverse("accounts:admin_deletion_request_list")}" class="nav-link is-active">',
            html=False,
        )

    def test_pending_request_page_shows_status_without_form(self):
        submit_account_deletion_request(actor=self.volunteer)
        self.client.force_login(self.volunteer)

        response = self.client.get(reverse('accounts:account_deletion_request'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-testid="deletion-request-pending"')
        self.assertNotContains(response, 'data-testid="deletion-request-form"')

    def test_admin_accounts_are_redirected_away_from_request_page(self):
        self.client.force_login(self.admin)

        response = self.client.get(reverse('accounts:account_deletion_request'))

        self.assertRedirects(response, reverse('accounts:profile'))

    def test_non_admin_cannot_access_review_queue_or_decide(self):
        deletion_request = submit_account_deletion_request(actor=self.volunteer)

        for actor in (self.volunteer, self.organizer):
            self.client.force_login(actor)
            self.assertEqual(
                self.client.get(reverse('accounts:admin_deletion_request_list')).status_code,
                403,
            )
            self.assertEqual(
                self.client.get(
                    reverse('accounts:admin_deletion_request_detail', args=[deletion_request.id])
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    reverse(
                        'accounts:admin_deletion_request_approve', args=[deletion_request.id]
                    ),
                    {'decision_reason': ''},
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    reverse(
                        'accounts:admin_deletion_request_reject', args=[deletion_request.id]
                    ),
                    {'decision_reason': 'No.'},
                ).status_code,
                403,
            )

        deletion_request.refresh_from_db()
        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.PENDING)

    def test_admin_approves_through_review_queue_and_pii_is_not_exposed(self):
        deletion_request = submit_account_deletion_request(actor=self.volunteer)
        original_email = self.volunteer.email
        self.client.force_login(self.admin)

        queue_response = self.client.get(reverse('accounts:admin_deletion_request_list'))
        self.assertEqual(queue_response.status_code, 200)
        self.assertContains(
            queue_response,
            reverse('accounts:admin_deletion_request_detail', args=[deletion_request.id]),
        )

        response = self.client.post(
            reverse('accounts:admin_deletion_request_approve', args=[deletion_request.id]),
            {'decision_reason': 'Approved after review.'},
        )
        self.assertRedirects(
            response,
            reverse('accounts:admin_deletion_request_detail', args=[deletion_request.id]),
        )

        self.volunteer.refresh_from_db()
        self.assertTrue(self.volunteer.is_deleted)
        deletion_request.refresh_from_db()
        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.APPROVED)

        after_response = self.client.get(reverse('accounts:admin_deletion_request_list'))
        self.assertNotContains(after_response, original_email)
        self.assertNotContains(after_response, 'view_del_volunteer')

    def test_admin_rejects_through_review_queue(self):
        deletion_request = submit_account_deletion_request(actor=self.volunteer)
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('accounts:admin_deletion_request_reject', args=[deletion_request.id]),
            {'decision_reason': 'Open commitments remain.'},
        )
        self.assertRedirects(
            response,
            reverse('accounts:admin_deletion_request_detail', args=[deletion_request.id]),
        )

        deletion_request.refresh_from_db()
        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.REJECTED)
        self.volunteer.refresh_from_db()
        self.assertFalse(self.volunteer.is_deleted)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.volunteer,
                resolved_reason='account_deletion_rejected',
            ).exists()
        )
