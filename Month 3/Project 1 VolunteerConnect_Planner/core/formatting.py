"""Presentation helpers for shift date/time display.

Single source of truth for how shift schedules are rendered to users:

    Dec 2, 2026 \u00b7 08:30 PM \u2013 09:30 PM
    Dec 2, 2026 \u00b7 11:30 PM \u2013 Dec 3, 2026 \u00b7 01:00 AM   (crosses midnight)

Stored values stay timezone-aware UTC. Conversion to the configured display
timezone goes through ``timezone.localtime``, so no manual UTC offset
arithmetic is involved here and timezone handling is unchanged.
"""
from django.utils import timezone

DOT = '\u00b7'
DASH = '\u2013'


def _local(value):
    """Return ``value`` in the configured display timezone (IST)."""
    return timezone.localtime(value)


def format_shift_date(value: object) -> str:
    """Return ``MMM D, YYYY`` (abbreviated month, no period), e.g. ``Dec 2, 2026``."""
    local = _local(value)
    return f'{local:%b} {local.day}, {local.year}'


def format_shift_clock(value: object) -> str:
    """Return zero-padded 12-hour clock time, e.g. ``08:30 PM``."""
    local = _local(value)
    hour = local.hour % 12 or 12
    meridiem = 'AM' if local.hour < 12 else 'PM'
    return f'{hour:02d}:{local.minute:02d} {meridiem}'


def format_shift_month_day(value: object) -> str:
    """Return ``MMM D`` without the year, e.g. ``Dec 3``."""
    local = _local(value)
    return f'{local:%b} {local.day}'


def format_shift_moment(value: object) -> str:
    """Return a single instant as ``Dec 2, 2026 \u00b7 08:30 PM``."""
    return f'{format_shift_date(value)} {DOT} {format_shift_clock(value)}'


def format_shift_time_range(start_dt: object, end_dt: object) -> str:
    """Return just the clock range; the end date is included only when it differs."""
    start = _local(start_dt)
    end = _local(end_dt)
    if start.date() == end.date():
        return f'{format_shift_clock(start)} {DASH} {format_shift_clock(end)}'
    return (
        f'{format_shift_clock(start)} {DASH} '
        f'{format_shift_month_day(end)}, {format_shift_clock(end)}'
    )


# --- Historical user attribution -------------------------------------------
# Deleted accounts are anonymized in place (username/names/email/phone/bio are cleared)
# but keep their application role, so historical records can still attribute the action
# without exposing former personal information. The role-qualified tombstone below is the
# established format: it matches ``User.__str__`` and the scrubbed Django admin
# ``LogEntry.object_repr`` written by ``accounts.deletion_services``.


def format_user_attribution(user: object) -> str:
    """Return the privacy-safe label used to attribute a user in historical records.

    Active accounts keep their display name (full name, falling back to username).
    Anonymized accounts render as ``Deleted User (<Role>)``, e.g. ``Deleted User (Volunteer)``.
    No email, former name, phone, or bio is ever included.
    """
    if user is None:
        return 'Deleted User'
    if getattr(user, 'is_deleted', False):
        role_label = ''
        if hasattr(user, 'get_role_display'):
            role_label = (user.get_role_display() or '').strip()
        return f'Deleted User ({role_label})' if role_label else 'Deleted User'
    full_name = user.get_full_name().strip() if hasattr(user, 'get_full_name') else ''
    return full_name or getattr(user, 'username', '') or 'Deleted User'


def format_shift_window(start_dt: object, end_dt: object) -> str:
    """Return the canonical shift range, repeating the date only when it changes."""
    start = _local(start_dt)
    end = _local(end_dt)
    if start.date() == end.date():
        return f'{format_shift_date(start)} {DOT} {format_shift_time_range(start, end)}'
    return (
        f'{format_shift_date(start)} {DOT} {format_shift_clock(start)} {DASH} '
        f'{format_shift_date(end)} {DOT} {format_shift_clock(end)}'
    )
