"""Template context processors for navigation indicators."""
from accounts.models import User
from chat.selectors import get_total_unread_chat_count
from shifts.models import Notification, Signup


def navigation_indicators(request):
    """Expose role-scoped unread notification, chat, and pending request counts to templates."""
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated or not user.is_active or getattr(user, 'is_deleted', False):
        return {}

    if user.role == User.Role.ZONE_LEAD:
        return {
            'zone_lead_unread_notifications_count': Notification.objects.filter(
                recipient=user,
                notification_type=Notification.Type.SIGNUP_REQUESTED,
                is_read=False,
            ).count(),
            'unread_chat_count': get_total_unread_chat_count(user),
        }

    if user.role == User.Role.VOLUNTEER:
        return {
            'volunteer_unread_notifications_count': Notification.objects.filter(
                recipient=user,
                notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
                is_read=False,
            ).count(),
            'unread_chat_count': get_total_unread_chat_count(user),
        }

    if user.role == User.Role.ADMIN:
        return {
            'admin_pending_requests_count': Signup.objects.filter(
                status=Signup.Status.PENDING,
            ).count(),
            'unread_chat_count': get_total_unread_chat_count(user),
        }

    return {}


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
