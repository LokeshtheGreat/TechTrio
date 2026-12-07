"""Custom User and authentication/security models for VolunteerConnect."""
import uuid

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone


def get_user_display_name(user) -> str:
    """Return 'Deleted User' for anonymized/missing accounts, else full name or username."""
    if user is None or getattr(user, 'is_deleted', False):
        return 'Deleted User'
    full_name = user.get_full_name().strip() if hasattr(user, 'get_full_name') else ''
    return full_name or getattr(user, 'username', '') or 'Deleted User'


class User(AbstractUser):
    """Unified platform identity supporting the four VolunteerConnect application roles."""

    class Role(models.TextChoices):
        ADMIN = 'ADMIN', 'Admin'
        ORGANIZER = 'ORGANIZER', 'Organizer'
        ZONE_LEAD = 'ZONE_LEAD', 'Zone Lead'
        VOLUNTEER = 'VOLUNTEER', 'Volunteer'

    class VerificationState(models.TextChoices):
        VERIFIED = 'VERIFIED', 'Verified'
        LEGACY_EXEMPT = 'LEGACY_EXEMPT', 'Legacy Exempt (Unverified)'
        UNVERIFIED = 'UNVERIFIED', 'Verification Pending'

    class TwoFactorMethod(models.TextChoices):
        EMAIL_OTP = 'EMAIL_OTP', 'Email OTP'

    email = models.EmailField(unique=True)
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.VOLUNTEER,
        db_index=True,
    )
    is_email_verified = models.BooleanField(default=False, db_index=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    is_legacy_email_exempt = models.BooleanField(default=False, db_index=True)
    is_two_factor_enabled = models.BooleanField(default=False, db_index=True)
    two_factor_enabled_at = models.DateTimeField(null=True, blank=True)
    two_factor_method = models.CharField(
        max_length=20,
        choices=TwoFactorMethod.choices,
        default=TwoFactorMethod.EMAIL_OTP,
    )
    phone = models.CharField(max_length=20, blank=True)
    skills_bio = models.TextField(blank=True)
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    REQUIRED_FIELDS = ['email']

    class Meta:
        indexes = [
            models.Index(fields=['role'], name='accounts_user_role_idx'),
        ]

    @property
    def verification_state(self) -> str:
        """Distinguish genuinely verified users, legacy exempt accounts, and unverified users."""
        if self.is_email_verified:
            return self.VerificationState.VERIFIED
        if self.is_legacy_email_exempt:
            return self.VerificationState.LEGACY_EXEMPT
        return self.VerificationState.UNVERIFIED

    @property
    def verification_status_label(self) -> str:
        return self.VerificationState(self.verification_state).label

    @property
    def display_name(self) -> str:
        """Return 'Deleted User' for anonymized accounts or full name/username for active accounts."""
        return get_user_display_name(self)

    @property
    def display_username(self) -> str:
        """Return 'Deleted User' for anonymized accounts or username for active accounts."""
        return 'Deleted User' if self.is_deleted else self.username

    @property
    def display_handle(self) -> str:
        """Return 'Deleted User' for anonymized accounts or @username for active accounts."""
        return 'Deleted User' if self.is_deleted else f'@{self.username}'

    @property
    def display_email(self) -> str:
        """Return blank string for anonymized accounts or email for active accounts."""
        return '' if self.is_deleted else self.email

    @property
    def display_phone(self) -> str:
        """Return blank string for anonymized accounts or phone for active accounts."""
        return '' if self.is_deleted else self.phone

    @property
    def display_skills_bio(self) -> str:
        """Return blank string for anonymized accounts or bio for active accounts."""
        return '' if self.is_deleted else self.skills_bio

    @property
    def has_volunteer_verification_clearance(self) -> bool:
        """Return True if non-Volunteer, genuinely email-verified, or legacy email-exempt."""
        if self.is_deleted:
            return False
        if self.role != self.Role.VOLUNTEER:
            return True
        return bool(self.is_email_verified or self.is_legacy_email_exempt)

    def __str__(self) -> str:
        if self.is_deleted:
            return f'Deleted User ({self.get_role_display()})'
        return f'{self.username} ({self.get_role_display()})'


class EmailVerificationToken(models.Model):
    """Single-use, time-limited, SHA-256 hashed token for volunteer email verification."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='email_verification_tokens',
    )
    email = models.EmailField()
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(
                fields=['user', '-created_at'],
                name='accounts_evt_user_created_idx',
            ),
        ]

    def is_expired(self, *, now=None) -> bool:
        check_ts = now or timezone.now()
        return check_ts >= self.expires_at

    def __str__(self) -> str:
        return f'VerificationToken(user_id={self.user_id}, used={self.used_at is not None})'


class SocialAccount(models.Model):
    """Normalized external OIDC/OAuth identity linked explicitly to one VolunteerConnect User.

    Intentionally stores no access tokens, refresh tokens, or raw ID tokens.
    """

    class Provider(models.TextChoices):
        GOOGLE = 'GOOGLE', 'Google'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='social_accounts',
    )
    provider = models.CharField(
        max_length=20,
        choices=Provider.choices,
        default=Provider.GOOGLE,
    )
    provider_user_id = models.CharField(max_length=255)
    email = models.EmailField()
    email_verified = models.BooleanField(default=False)
    linked_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_login_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['provider', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['provider', 'provider_user_id'],
                name='unique_social_provider_subject',
            ),
            models.UniqueConstraint(
                fields=['user', 'provider'],
                name='unique_social_user_provider',
            ),
            models.CheckConstraint(
                condition=~models.Q(provider_user_id=''),
                name='social_account_non_empty_subject',
            ),
        ]
        indexes = [
            models.Index(fields=['provider', 'email'], name='accounts_sa_prov_email_idx'),
        ]

    def __str__(self) -> str:
        return f'{self.get_provider_display()}:{self.email} -> User({self.user_id})'


class TwoFactorChallenge(models.Model):
    """Time-limited, single-use, HMAC-protected email OTP challenge."""

    class Purpose(models.TextChoices):
        LOGIN = 'LOGIN', 'Sign In'
        ENROLL = 'ENROLL', 'Enable 2FA'
        DISABLE = 'DISABLE', 'Disable 2FA'
        REGENERATE = 'REGENERATE', 'Regenerate Recovery Codes'
        DELETE_ACCOUNT = 'DELETE_ACCOUNT', 'Delete Account'

    class AuthMethod(models.TextChoices):
        PASSWORD = 'PASSWORD', 'Password'
        GOOGLE = 'GOOGLE', 'Google OAuth'
        SESSION = 'SESSION', 'Authenticated Session'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='two_factor_challenges',
    )
    purpose = models.CharField(max_length=20, choices=Purpose.choices)
    auth_method = models.CharField(
        max_length=20,
        choices=AuthMethod.choices,
        blank=True,
    )
    salt = models.CharField(max_length=32)
    code_hash = models.CharField(max_length=64)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(
                fields=['user', 'purpose', '-created_at'],
                name='accounts_tfc_user_purp_cr_idx',
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(max_attempts__gte=1),
                name='tfc_positive_max_attempts',
            ),
            models.CheckConstraint(
                condition=models.Q(failed_attempts__lte=models.F('max_attempts')),
                name='tfc_attempts_within_max',
            ),
            models.CheckConstraint(
                condition=~models.Q(salt=''),
                name='tfc_non_empty_salt',
            ),
            models.CheckConstraint(
                condition=~models.Q(code_hash=''),
                name='tfc_non_empty_code_hash',
            ),
        ]

    def is_expired(self, *, now=None) -> bool:
        check_ts = now or timezone.now()
        return check_ts >= self.expires_at

    def __str__(self) -> str:
        return f'TwoFactorChallenge(id={self.id}, user_id={self.user_id}, purpose={self.purpose})'


class TwoFactorRecoveryCode(models.Model):
    """Single-use hashed 2FA backup recovery code bound to one User."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='two_factor_recovery_codes',
    )
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    used_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ['created_at', 'id']
        indexes = [
            models.Index(
                fields=['user', 'used_at'],
                name='accounts_tfrc_user_used_idx',
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(code_hash=''),
                name='tfrc_non_empty_code_hash',
            ),
        ]

    def __str__(self) -> str:
        return f'TwoFactorRecoveryCode(user_id={self.user_id}, used={self.used_at is not None})'


class UserSession(models.Model):
    """Tracked authenticated browser session storing only a hashed session identifier."""

    class LoginMethod(models.TextChoices):
        PASSWORD = 'PASSWORD', 'Password'
        GOOGLE = 'GOOGLE', 'Google OAuth'
        TWO_FACTOR_OTP = 'TWO_FACTOR_OTP', 'Email OTP'
        TWO_FACTOR_RECOVERY = 'TWO_FACTOR_RECOVERY', 'Recovery Code'
        REGISTRATION = 'REGISTRATION', 'Registration'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='user_sessions',
    )
    session_key_hash = models.CharField(max_length=64, unique=True)
    login_method = models.CharField(
        max_length=24,
        choices=LoginMethod.choices,
        default=LoginMethod.PASSWORD,
    )
    device_label = models.CharField(max_length=120, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True, db_index=True)
    revoked_reason = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ['-last_seen_at', '-created_at']
        indexes = [
            models.Index(
                fields=['user', 'revoked_at', '-last_seen_at'],
                name='accounts_us_user_rev_seen_idx',
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(session_key_hash=''),
                name='us_non_empty_session_hash',
            ),
        ]

    def is_active(self, *, now=None) -> bool:
        check_ts = now or timezone.now()
        return self.revoked_at is None and check_ts < self.expires_at

    def __str__(self) -> str:
        return f'UserSession(id={self.id}, user_id={self.user_id}, active={self.revoked_at is None})'


class AccountDeletionRequest(models.Model):
    """Admin-reviewed request to permanently delete and anonymize a non-Admin account.

    The request is an append-only historical record: approving it anonymizes the
    requester through ``accounts.deletion_services.delete_and_anonymize_user_account``
    and the row keeps pointing at the anonymized tombstone for accountability.
    """

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending Admin Review'
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'

    # Pending requests are decided once; both decision states are terminal.
    ALLOWED_STATUS_TRANSITIONS: dict[str, frozenset[str]] = {
        Status.PENDING: frozenset({Status.APPROVED, Status.REJECTED}),
        Status.APPROVED: frozenset(),
        Status.REJECTED: frozenset(),
    }

    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='account_deletion_requests',
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    reason = models.TextField(blank=True)
    requested_at = models.DateTimeField(auto_now_add=True, db_index=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_account_deletion_requests',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.TextField(blank=True)

    class Meta:
        ordering = ['-requested_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['requester'],
                condition=models.Q(status='PENDING'),
                name='unique_pending_account_deletion_request',
            ),
            # A rejected request must explain why.
            models.CheckConstraint(
                condition=~models.Q(status='REJECTED', decision_reason=''),
                name='deletion_request_rejection_reason_required',
            ),
            # Decided requests must record who decided and when.
            models.CheckConstraint(
                condition=(
                    models.Q(status='PENDING')
                    | models.Q(reviewed_by__isnull=False, reviewed_at__isnull=False)
                ),
                name='deletion_request_decision_metadata_required',
            ),
        ]
        indexes = [
            models.Index(fields=['status', 'requested_at'], name='accounts_delreq_status_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if self.requester_id:
            if self.requester.role == User.Role.ADMIN:
                raise ValidationError(
                    {'requester': 'Administrator accounts cannot be deleted through this workflow.'}
                )
            # Only a live pending request is invalid for an already-anonymized account;
            # an approved/rejected row is retained history about that tombstone.
            if (
                getattr(self.requester, 'is_deleted', False)
                and self.status == self.Status.PENDING
            ):
                raise ValidationError({'requester': 'This account has already been deleted.'})
        if self.reviewed_by_id and self.reviewed_by_id == self.requester_id:
            raise ValidationError(
                {'reviewed_by': 'You cannot review your own account deletion request.'}
            )
        if self.status == self.Status.REJECTED and not (self.decision_reason or '').strip():
            raise ValidationError(
                {'decision_reason': 'A rejection reason is required when declining a deletion request.'}
            )
        if self.status != self.Status.PENDING and (self.reviewed_by_id is None or self.reviewed_at is None):
            raise ValidationError('Decided deletion requests require a reviewer and a decision timestamp.')
        if self.pk and not self._state.adding:
            original = (
                AccountDeletionRequest.objects.filter(pk=self.pk)
                .values('status', 'requester_id')
                .first()
            )
            if original is not None:
                if original['requester_id'] != self.requester_id:
                    raise ValidationError({'requester': 'A deletion request target cannot be changed.'})
                if self.status != original['status']:
                    allowed_next = self.ALLOWED_STATUS_TRANSITIONS.get(
                        original['status'], frozenset()
                    )
                    if self.status not in allowed_next:
                        raise ValidationError(
                            {
                                'status': (
                                    'Invalid deletion request status transition from '
                                    f'{original["status"]} to {self.status}.'
                                )
                            }
                        )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        requester_label = get_user_display_name(self.requester) if self.requester_id else 'Deleted User'
        return f'Deletion request #{self.pk} for {requester_label} [{self.status}]'
