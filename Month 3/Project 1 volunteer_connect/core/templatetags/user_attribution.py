"""Template filters for privacy-safe historical user attribution.

Deleted accounts are anonymized in place but keep their role, so historical records
attribute them as ``Deleted User (<Role>)`` (see ``core.formatting.format_user_attribution``)
instead of a generic ``Deleted User`` label. Active accounts render exactly as before.
"""
from django import template

from core.formatting import format_user_attribution

register = template.Library()


@register.filter(name='attribution')
def attribution(user):
    """``{{ signup.volunteer|attribution }}`` -> name for active accounts, role-qualified tombstone."""
    return format_user_attribution(user)


@register.filter(name='attribution_handle')
def attribution_handle(user):
    """``{{ user|attribution_handle }}`` -> ``@username`` for active accounts, tombstone if deleted."""
    if user is None:
        return ''
    if getattr(user, 'is_deleted', False):
        return format_user_attribution(user)
    return getattr(user, 'display_handle', '') or ''
