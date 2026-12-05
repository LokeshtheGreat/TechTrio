"""Foundational role and object-level permission helpers for VolunteerConnect."""
from functools import wraps

from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

from accounts.models import User

ROLE_DASHBOARD_URLS = {
    User.Role.ADMIN: 'core:admin_dashboard',
    User.Role.ORGANIZER: 'core:organizer_dashboard',
    User.Role.ZONE_LEAD: 'core:zone_lead_dashboard',
    User.Role.VOLUNTEER: 'core:volunteer_dashboard',
}


def has_role(user, *roles: str) -> bool:
    """Return True if the user is authenticated, active, and holds one of the given roles.

    Note: Application RBAC relies strictly on ``user.role``, intentionally keeping
    Django's ``is_staff`` and ``is_superuser`` flags separate for ``/admin/`` access.
    """
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and not getattr(user, 'is_deleted', False)
        and getattr(user, 'role', None) in roles
    )


def is_admin(user) -> bool:
    return has_role(user, User.Role.ADMIN)


def is_organizer(user) -> bool:
    return has_role(user, User.Role.ORGANIZER)


def is_zone_lead(user) -> bool:
    return has_role(user, User.Role.ZONE_LEAD)


def is_volunteer(user) -> bool:
    return has_role(user, User.Role.VOLUNTEER)


def is_genuinely_email_verified(user) -> bool:
    """Return True strictly when the user has genuinely verified their email address."""
    return bool(user and user.is_authenticated and getattr(user, 'is_email_verified', False))


def has_volunteer_verification_clearance(user) -> bool:
    """Return True for non-Volunteer roles, genuinely verified Volunteers, or legacy-exempt Volunteers."""
    if not user or not user.is_authenticated:
        return False
    if getattr(user, 'role', None) != User.Role.VOLUNTEER:
        return True
    return bool(
        getattr(user, 'is_email_verified', False)
        or getattr(user, 'is_legacy_email_exempt', False)
    )


def assert_verified_volunteer(user) -> None:
    """Raise PermissionDenied when an unverified non-exempt Volunteer invokes a protected action."""
    if getattr(user, 'role', None) == User.Role.VOLUNTEER and not has_volunteer_verification_clearance(user):
        raise PermissionDenied(
            'Email verification is required before performing this Volunteer operation.'
        )


def is_event_organizer(user, event) -> bool:
    """Return True if user is an Admin or the Organizer who owns the given event."""
    if is_admin(user):
        return True
    return is_organizer(user) and event.organizer_id == user.id


def can_view_event(user, event) -> bool:
    """Return True if user can view the event (owner/Admin, or any Organizer if PUBLISHED)."""
    if is_event_organizer(user, event):
        return True
    return is_organizer(user) and event.status == 'PUBLISHED'


def can_manage_zone(user, zone) -> bool:
    """Return True if user is an Admin or the owning Organizer of the zone's event."""
    return is_event_organizer(user, zone.event)


def is_assigned_zone_lead(user, zone) -> bool:
    """Return True if user is an Admin or the Zone Lead assigned to the given zone."""
    if is_admin(user):
        return True
    return is_zone_lead(user) and zone.zone_lead_id == user.id


def get_dashboard_url_name(user) -> str:
    """Return the landing dashboard URL name for the given authenticated user's role."""
    role = getattr(user, 'role', None)
    if role in ROLE_DASHBOARD_URLS:
        return ROLE_DASHBOARD_URLS[role]
    raise PermissionDenied('Account does not have a valid application role.')


def role_required(*allowed_roles: str, require_verified_volunteer: bool = True):
    """Decorator enforcing authentication, role membership, and Volunteer email verification."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not has_role(request.user, *allowed_roles):
                raise PermissionDenied('You do not have permission to access this resource.')
            if require_verified_volunteer and not has_volunteer_verification_clearance(request.user):
                raise PermissionDenied(
                    'Email verification is required before accessing this Volunteer resource.'
                )
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


class RoleRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """CBV mixin enforcing authentication, application role, and Volunteer email verification."""

    allowed_roles: tuple[str, ...] = ()
    require_verified_volunteer: bool = True

    def test_func(self) -> bool:
        if not has_role(self.request.user, *self.allowed_roles):
            return False
        if self.require_verified_volunteer and not has_volunteer_verification_clearance(self.request.user):
            return False
        return True

    def handle_no_permission(self):
        if not self.request.user.is_authenticated:
            return super().handle_no_permission()
        raise PermissionDenied('You do not have permission to access this resource.')
