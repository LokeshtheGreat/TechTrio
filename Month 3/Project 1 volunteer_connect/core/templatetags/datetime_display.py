"""Template filters for the shared shift date/time presentation helpers.

Loaded as a template builtin (see ``TEMPLATES`` in ``config/settings.py``) so
every template renders shift schedules through the same formatter.
"""
from django import template

from core import formatting

register = template.Library()


@register.filter(name='shift_window')
def shift_window(start_dt, end_dt):
    """``{{ shift.start_time|shift_window:shift.end_time }}``"""
    if not start_dt or not end_dt:
        return ''
    return formatting.format_shift_window(start_dt, end_dt)


@register.filter(name='shift_time_range')
def shift_time_range(start_dt, end_dt):
    """Clock range only, used when the date is already displayed alongside."""
    if not start_dt or not end_dt:
        return ''
    return formatting.format_shift_time_range(start_dt, end_dt)


@register.filter(name='shift_moment')
def shift_moment(value):
    """A single instant as ``Dec 2, 2026 \u00b7 08:30 PM``."""
    if not value:
        return ''
    return formatting.format_shift_moment(value)


@register.filter(name='shift_date')
def shift_date(value):
    """Date only as ``Dec 2, 2026``."""
    if not value:
        return ''
    return formatting.format_shift_date(value)
