"""Template context processors for navigation indicators."""
from django.urls import reverse

from accounts.models import AccountDeletionRequest, User
from chat.selectors import get_total_unread_chat_count
from shifts.models import Notification, Signup


def navigation_indicators(request):
    """Expose role-scoped unread notification, chat, and pending request counts to templates."""
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated or not user.is_active or getattr(user, 'is_deleted', False):
        return {}

    shared_indicators = {
        'global_unread_notifications_count': Notification.objects.filter(
            recipient=user,
            is_read=False,
        ).count(),
        'global_notifications_poll_url': reverse('core:live_notifications_summary'),
    }

    if user.role == User.Role.ZONE_LEAD:
        return {
            **shared_indicators,
            'unread_chat_count': get_total_unread_chat_count(user),
        }

    if user.role == User.Role.VOLUNTEER:
        return {
            **shared_indicators,
            'unread_chat_count': get_total_unread_chat_count(user),
        }

    if user.role == User.Role.ADMIN:
        return {
            **shared_indicators,
            'admin_pending_requests_count': Signup.objects.filter(
                status=Signup.Status.PENDING,
            ).count(),
            'admin_deletion_requests_count': AccountDeletionRequest.objects.filter(
                status=AccountDeletionRequest.Status.PENDING,
            ).count(),
            'unread_chat_count': get_total_unread_chat_count(user),
        }

    # Organizers (and any unrecognised role) have no chat-unread indicator in the
    # sidebar or header, so skip the get_total_unread_chat_count() query for them.
    return dict(shared_indicators)


def turnstile_settings(request):
    """Expose only safe public Cloudflare Turnstile site-key/enabled flags to templates."""
    del request
    from django.conf import settings

    enabled = bool(getattr(settings, 'TURNSTILE_ENABLED', False))
    site_key = (getattr(settings, 'TURNSTILE_SITE_KEY', '') or '').strip() if enabled else ''
    return {
        'turnstile_enabled': enabled,
        'turnstile_site_key': site_key,
        'turnstile_misconfigured': enabled and not site_key,
    }
