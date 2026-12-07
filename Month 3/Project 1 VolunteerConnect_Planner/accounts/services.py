"""Transactional account governance, email verification, and registration services."""
from datetime import timedelta
import hashlib
import logging
import secrets

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from accounts.models import EmailVerificationToken, SocialAccount, User
from accounts.session_services import revoke_sessions_in_locked_transaction
from audit.services import record_audit_log
from core.locks import maintenance_write_transaction
from core.permissions import is_admin
from events.models import Zone

logger = logging.getLogger(__name__)

ALLOWED_ASSIGNABLE_ROLES = (
    User.Role.VOLUNTEER,
    User.Role.ORGANIZER,
    User.Role.ZONE_LEAD,
)


def _serialize_user_role_state(user: User) -> dict:
    return {
        'user_id': user.id,
        'username': user.username,
        'email': user.email,
        'role': user.role,
    }


def change_user_role(*, actor: User, target_user: User, new_role: str) -> User:
    """Change a target user's application role between VOLUNTEER, ORGANIZER, and ZONE_LEAD.

    Enforces server-side RBAC, blocks self-demotion/self-change, protects the last
    active ADMIN account, blocks demoting an assigned Zone Lead before unassignment,
    preserves ``is_staff`` and ``is_superuser``, and logs an atomic AuditLog entry.
    """
    if not is_admin(actor):
        raise PermissionDenied('Only Administrators can modify user roles.')

    if new_role not in ALLOWED_ASSIGNABLE_ROLES:
        raise ValidationError(
            {'role': 'Choose Volunteer, Organizer, or Zone Lead.'}
        )

    if target_user.pk == actor.pk:
        raise ValidationError('Administrators cannot change their own role.')

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=target_user.pk)

        if not locked_user.is_active:
            raise ValidationError('Inactive accounts cannot have their role changed.')

        if locked_user.role == new_role:
            raise ValidationError({'role': 'This user already has the selected role.'})

        if locked_user.role == User.Role.ADMIN:
            active_admin_count = User.objects.select_for_update().filter(
                role=User.Role.ADMIN,
                is_active=True,
            ).count()
            if active_admin_count <= 1:
                raise ValidationError(
                    'The last active Administrator account must keep the Administrator role.'
                )

        if locked_user.role == User.Role.ZONE_LEAD and new_role != User.Role.ZONE_LEAD:
            assigned_zone = Zone.objects.filter(zone_lead=locked_user).select_related('event').first()
            if assigned_zone is not None:
                raise ValidationError(
                    f'{locked_user.username} is still assigned as Zone Lead for '
                    f'"{assigned_zone.name}" ({assigned_zone.event.title}). '
                    'Remove that assignment before changing their role.'
                )

        previous_state = _serialize_user_role_state(locked_user)
        locked_user.role = new_role
        # Only update role and updated_at; never modify is_staff or is_superuser
        locked_user.save(update_fields=['role', 'updated_at'])

        record_audit_log(
            actor=actor,
            action='USER_ROLE_CHANGED',
            entity_type='User',
            entity_id=locked_user.id,
            previous_state=previous_state,
            new_state=_serialize_user_role_state(locked_user),
        )
        revoke_sessions_in_locked_transaction(
            locked_user=locked_user,
            actor=actor,
            reason='role_changed',
        )
        return locked_user


VERIFICATION_RESULT_VERIFIED = 'verified'
VERIFICATION_RESULT_EXPIRED = 'expired'
VERIFICATION_RESULT_REUSED = 'reused'
VERIFICATION_RESULT_INVALID = 'invalid'


def hash_verification_token(raw_token: str) -> str:
    """Return deterministic SHA-256 hex digest of a raw verification token."""
    return hashlib.sha256((raw_token or '').encode('utf-8')).hexdigest()


def get_verification_resend_status(user: User, *, now=None) -> dict:
    """Inspect resend cooldown and hourly flood caps for a User without modifying state."""
    current_ts = now or timezone.now()
    cooldown_seconds = max(0, int(getattr(settings, 'EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS', 60)))
    max_per_hour = max(1, int(getattr(settings, 'EMAIL_VERIFICATION_MAX_RESENDS_PER_HOUR', 5)))

    latest_token = (
        EmailVerificationToken.objects.filter(user=user)
        .order_by('-created_at', '-id')
        .first()
    )
    cooldown_remaining = 0
    if latest_token is not None and cooldown_seconds > 0:
        elapsed = (current_ts - latest_token.created_at).total_seconds()
        if elapsed < cooldown_seconds:
            cooldown_remaining = max(1, int(cooldown_seconds - elapsed + 0.999))

    hour_ago = current_ts - timedelta(hours=1)
    recent_count = EmailVerificationToken.objects.filter(
        user=user,
        created_at__gte=hour_ago,
    ).count()
    hourly_limit_reached = recent_count >= max_per_hour

    return {
        'can_resend': cooldown_remaining == 0 and not hourly_limit_reached,
        'cooldown_remaining_seconds': cooldown_remaining,
        'hourly_limit_reached': hourly_limit_reached,
    }


def issue_and_send_verification_email(
    *,
    user: User,
    request=None,
    is_initial: bool = False,
    enforce_cooldown: bool = True,
    now=None,
) -> EmailVerificationToken:
    """Create a single-use SHA-256 hashed verification token and send verification email."""
    current_ts = now or timezone.now()
    ttl_seconds = max(60, int(getattr(settings, 'EMAIL_VERIFICATION_TOKEN_TTL_SECONDS', 86400)))
    cooldown_seconds = max(0, int(getattr(settings, 'EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS', 60)))
    max_per_hour = max(1, int(getattr(settings, 'EMAIL_VERIFICATION_MAX_RESENDS_PER_HOUR', 5)))

    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_verification_token(raw_token)

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        if not locked_user.is_active or getattr(locked_user, 'is_deleted', False):
            raise ValidationError('Inactive or deleted accounts cannot verify an email address.')
        if locked_user.is_email_verified:
            raise ValidationError('This email address is already verified.')

        if enforce_cooldown and not is_initial:
            latest_token = (
                EmailVerificationToken.objects.select_for_update()
                .filter(user=locked_user)
                .order_by('-created_at', '-id')
                .first()
            )
            if latest_token is not None and cooldown_seconds > 0:
                elapsed = (current_ts - latest_token.created_at).total_seconds()
                if elapsed < cooldown_seconds:
                    wait_seconds = max(1, int(cooldown_seconds - elapsed + 0.999))
                    raise ValidationError(
                        f'Please wait {wait_seconds} seconds before requesting another verification email.'
                    )

            hour_ago = current_ts - timedelta(hours=1)
            recent_count = EmailVerificationToken.objects.filter(
                user=locked_user,
                created_at__gte=hour_ago,
            ).count()
            if recent_count >= max_per_hour:
                raise ValidationError(
                    'Too many verification email requests in a short period. Please try again later.'
                )

        EmailVerificationToken.objects.filter(
            user=locked_user,
            used_at__isnull=True,
            revoked_at__isnull=True,
        ).update(revoked_at=current_ts)

        target_email = locked_user.email.strip().lower()
        token_obj = EmailVerificationToken.objects.create(
            user=locked_user,
            email=target_email,
            token_hash=token_hash,
            expires_at=current_ts + timedelta(seconds=ttl_seconds),
        )
        # Keep token creation timestamp aligned when explicit `now` is provided cleanly
        if now is not None:
            EmailVerificationToken.objects.filter(pk=token_obj.pk).update(created_at=current_ts)
            token_obj.refresh_from_db()

        record_audit_log(
            actor=locked_user,
            action='USER_EMAIL_VERIFICATION_SENT',
            entity_type='User',
            entity_id=locked_user.id,
            previous_state=None,
            new_state={
                'user_id': locked_user.id,
                'is_initial': is_initial,
                'expires_at': token_obj.expires_at.isoformat(),
            },
        )

    verify_path = reverse('accounts:verify_email', args=[raw_token])
    verify_url = request.build_absolute_uri(verify_path) if request is not None else verify_path
    ttl_hours = max(1, ttl_seconds // 3600)

    subject = render_to_string(
        'emails/verification_email_subject.txt',
        {'user': user},
    ).strip()
    body = render_to_string(
        'emails/verification_email.txt',
        {
            'user': user,
            'verify_url': verify_url,
            'ttl_hours': ttl_hours,
        },
    )

    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email.strip().lower()],
            fail_silently=False,
        )
    except Exception:
        # Log sanitized metadata only — never log raw tokens, email bodies, or SMTP credentials
        logger.warning(
            'Verification email delivery failed for user_id=%s (role=%s).',
            user.id,
            user.role,
        )
        raise ValidationError(
            'Verification link was created, but email delivery is currently unavailable. Please try resending shortly.'
        )

    return token_obj


def resend_verification_for_email(*, email: str, request=None, now=None) -> None:
    """Silently handle anonymous verification resend without exposing account existence."""
    normalized_email = (email or '').strip().lower()
    if not normalized_email:
        return

    user = User.objects.filter(
        email__iexact=normalized_email,
        is_active=True,
        role=User.Role.VOLUNTEER,
        is_email_verified=False,
    ).first()
    if user is None:
        return

    try:
        issue_and_send_verification_email(
            user=user,
            request=request,
            is_initial=False,
            enforce_cooldown=True,
            now=now,
        )
    except ValidationError:
        # Suppress cooldown/delivery differences from unauthenticated callers to prevent enumeration
        return


def verify_email_token(*, raw_token: str, now=None) -> str:
    """Consume a single-use email verification token atomically; block replay and expiry."""
    cleaned = (raw_token or '').strip()
    if not cleaned:
        return VERIFICATION_RESULT_INVALID

    current_ts = now or timezone.now()
    token_hash = hash_verification_token(cleaned)

    with maintenance_write_transaction():
        token_obj = (
            EmailVerificationToken.objects.select_for_update(of=('self',))
            .select_related('user')
            .filter(token_hash=token_hash)
            .first()
        )
        if token_obj is None:
            return VERIFICATION_RESULT_INVALID
        if token_obj.used_at is not None:
            return VERIFICATION_RESULT_REUSED
        if token_obj.revoked_at is not None:
            return VERIFICATION_RESULT_INVALID
        if token_obj.is_expired(now=current_ts):
            return VERIFICATION_RESULT_EXPIRED

        locked_user = User.objects.select_for_update().get(pk=token_obj.user_id)
        if (
            not locked_user.is_active
            or getattr(locked_user, 'is_deleted', False)
            or locked_user.email.strip().lower() != token_obj.email.strip().lower()
        ):
            return VERIFICATION_RESULT_INVALID

        token_obj.used_at = current_ts
        token_obj.save(update_fields=['used_at'])

        if not locked_user.is_email_verified:
            was_legacy = bool(locked_user.is_legacy_email_exempt)
            locked_user.is_email_verified = True
            locked_user.email_verified_at = current_ts
            locked_user.is_legacy_email_exempt = False
            locked_user.save(
                update_fields=[
                    'is_email_verified',
                    'email_verified_at',
                    'is_legacy_email_exempt',
                    'updated_at',
                ]
            )
            record_audit_log(
                actor=locked_user,
                action='USER_EMAIL_VERIFIED',
                entity_type='User',
                entity_id=locked_user.id,
                previous_state={
                    'is_email_verified': False,
                    'is_legacy_email_exempt': was_legacy,
                },
                new_state={
                    'is_email_verified': True,
                    'is_legacy_email_exempt': False,
                },
            )
        return VERIFICATION_RESULT_VERIFIED


def register_google_volunteer(
    *,
    username: str,
    claims: dict,
    first_name: str = '',
    last_name: str = '',
    now=None,
) -> User:
    """Create a verified VOLUNTEER account from validated Google OIDC claims and chosen username."""
    cleaned_username = (username or '').strip()
    if not cleaned_username:
        raise ValidationError({'username': 'Please choose a username.'})
    if not isinstance(claims, dict) or claims.get('email_verified') is not True:
        raise ValidationError('A verified Google identity is required to register.')

    sub = (claims.get('sub') or '').strip()
    google_email = (claims.get('email') or '').strip().lower()
    if not sub or not google_email:
        raise ValidationError('Google identity payload is missing required claims.')

    current_ts = now or timezone.now()
    with maintenance_write_transaction():
        if SocialAccount.objects.select_for_update().filter(
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id=sub,
        ).exists():
            raise ValidationError(
                'This Google account is already linked to an account. Please sign in with Google.'
            )

        if User.objects.filter(email__iexact=google_email).exists():
            raise ValidationError(
                'An account with this email address already exists. Sign in with your existing '
                'method and explicitly connect Google from Account Settings.'
            )

        if User.objects.filter(username__iexact=cleaned_username).exists():
            raise ValidationError({'username': 'That username is already taken. Please choose another.'})

        user = User(
            username=cleaned_username,
            email=google_email,
            first_name=(first_name or claims.get('first_name') or '').strip()[:150],
            last_name=(last_name or claims.get('last_name') or '').strip()[:150],
            role=User.Role.VOLUNTEER,
            is_staff=False,
            is_superuser=False,
            is_active=True,
            is_email_verified=True,
            email_verified_at=current_ts,
            is_legacy_email_exempt=False,
        )
        user.set_unusable_password()
        user.full_clean()
        user.save()

        SocialAccount.objects.create(
            user=user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id=sub,
            email=google_email,
            email_verified=True,
            last_login_at=current_ts,
        )

        record_audit_log(
            actor=user,
            action='USER_REGISTERED_GOOGLE',
            entity_type='User',
            entity_id=user.id,
            previous_state=None,
            new_state={
                'user_id': user.id,
                'role': user.role,
                'is_email_verified': True,
                'provider': SocialAccount.Provider.GOOGLE,
            },
        )
        return user


def authenticate_google_user(*, claims: dict, now=None) -> tuple[User | None, str]:
    """Authenticate an existing SocialAccount strictly by Google `sub`; never auto-link by email."""
    sub = (claims.get('sub') or '').strip()
    google_email = (claims.get('email') or '').strip().lower()
    current_ts = now or timezone.now()

    social = (
        SocialAccount.objects.select_related('user')
        .filter(provider=SocialAccount.Provider.GOOGLE, provider_user_id=sub)
        .first()
    )
    if social is not None:
        if not social.user.is_active or getattr(social.user, 'is_deleted', False):
            return None, 'disabled'
        with maintenance_write_transaction():
            locked_social = SocialAccount.objects.select_for_update().get(pk=social.pk)
            locked_social.last_login_at = current_ts
            locked_social.email = google_email
            locked_social.email_verified = True
            locked_social.save(update_fields=['last_login_at', 'email', 'email_verified', 'updated_at'])
        return social.user, 'authenticated'

    if User.objects.filter(email__iexact=google_email).exists():
        return None, 'email_collision'

    return None, 'needs_registration'


def link_google_account(*, actor: User, claims: dict, now=None) -> SocialAccount:
    """Explicitly link a verified Google identity to the currently authenticated user."""
    if not actor or not actor.is_authenticated or not actor.is_active or getattr(actor, 'is_deleted', False):
        raise PermissionDenied('You must be signed in to an active account to link Google.')
    if not isinstance(claims, dict) or claims.get('email_verified') is not True:
        raise ValidationError('Google email verification is required before linking.')

    sub = (claims.get('sub') or '').strip()
    google_email = (claims.get('email') or '').strip().lower()
    if not sub or not google_email:
        raise ValidationError('Google identity payload is incomplete.')

    current_ts = now or timezone.now()
    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=actor.pk)
        if not locked_user.is_active:
            raise PermissionDenied('Inactive accounts cannot link external providers.')

        existing_sub = (
            SocialAccount.objects.select_for_update()
            .filter(provider=SocialAccount.Provider.GOOGLE, provider_user_id=sub)
            .first()
        )
        if existing_sub is not None:
            if existing_sub.user_id == locked_user.id:
                raise ValidationError('This Google account is already connected to your profile.')
            raise ValidationError(
                'This Google account is already linked to another VolunteerConnect account.'
            )

        if SocialAccount.objects.select_for_update().filter(
            user=locked_user,
            provider=SocialAccount.Provider.GOOGLE,
        ).exists():
            raise ValidationError(
                'A Google account is already linked to your profile. Disconnect it first to link another.'
            )

        social = SocialAccount.objects.create(
            user=locked_user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_user_id=sub,
            email=google_email,
            email_verified=True,
        )

        # Only verify the user's primary email if the validated Google email matches it exactly
        email_matches_primary = google_email == locked_user.email.strip().lower()
        if email_matches_primary and not locked_user.is_email_verified:
            locked_user.is_email_verified = True
            locked_user.email_verified_at = current_ts
            locked_user.is_legacy_email_exempt = False
            locked_user.save(
                update_fields=[
                    'is_email_verified',
                    'email_verified_at',
                    'is_legacy_email_exempt',
                    'updated_at',
                ]
            )
            EmailVerificationToken.objects.filter(
                user=locked_user,
                used_at__isnull=True,
                revoked_at__isnull=True,
            ).update(revoked_at=current_ts)

        record_audit_log(
            actor=locked_user,
            action='USER_GOOGLE_LINKED',
            entity_type='User',
            entity_id=locked_user.id,
            previous_state=None,
            new_state={
                'provider': SocialAccount.Provider.GOOGLE,
                'email_matched_primary': email_matches_primary,
            },
        )
        return social


def unlink_google_account(*, actor: User, social_account: SocialAccount | None = None) -> None:
    """Explicitly unlink the authenticated user's Google identity unless it is their sole auth method."""
    if not actor or not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied('You must be signed in to disconnect Google.')

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().get(pk=actor.pk)
        if social_account is not None:
            target = SocialAccount.objects.select_for_update().filter(pk=social_account.pk).first()
            if target is None:
                raise ValidationError('No linked Google account was found.')
            if target.user_id != locked_user.id:
                raise PermissionDenied('You do not have permission to unlink another user\'s Google account.')
        else:
            target = (
                SocialAccount.objects.select_for_update()
                .filter(user=locked_user, provider=SocialAccount.Provider.GOOGLE)
                .first()
            )
            if target is None:
                raise ValidationError('No Google account is currently connected to your profile.')

        has_other_social = (
            SocialAccount.objects.filter(user=locked_user)
            .exclude(pk=target.pk)
            .exists()
        )
        if not locked_user.has_usable_password() and not has_other_social:
            raise ValidationError(
                'You cannot disconnect Google until you set a VolunteerConnect password in Account Settings.'
            )

        target.delete()
        record_audit_log(
            actor=locked_user,
            action='USER_GOOGLE_UNLINKED',
            entity_type='User',
            entity_id=locked_user.id,
            previous_state={'provider': SocialAccount.Provider.GOOGLE},
            new_state={'provider': None},
        )
