"""Centralized role-scoped query selectors and status filtering for Events and Zones."""
from django.core.paginator import Paginator
from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from accounts.models import User
from chat.selectors import get_unread_counts_for_rooms
from core.permissions import is_admin, is_event_organizer, is_organizer, is_zone_lead
from events.models import Announcement, Event, EventRegistration, Zone


def get_allowed_event_status_choices(user: User) -> list[tuple[str, str]]:
    """Return selectable event status filter choices permitted for the user's role.

    - ADMIN: all statuses including DRAFT.
    - ORGANIZER: PUBLISHED, COMPLETED, CANCELLED (DRAFT excluded from filter choices).
    - ZONE_LEAD / VOLUNTEER: PUBLISHED only (never DRAFT).
    """
    if is_admin(user):
        return list(Event.Status.choices)
    if is_organizer(user):
        return [
            (Event.Status.PUBLISHED, Event.Status.PUBLISHED.label),
            (Event.Status.COMPLETED, Event.Status.COMPLETED.label),
            (Event.Status.CANCELLED, Event.Status.CANCELLED.label),
        ]
    return [
        (Event.Status.PUBLISHED, Event.Status.PUBLISHED.label),
    ]


def validate_status_filter(user: User, raw_status: str | None) -> str:
    """Validate requested status query param against role-allowed statuses.

    Unauthorized or unknown status filters (such as DRAFT for non-Admins) are
    safely ignored so they cannot be used to probe restricted events.
    """
    candidate = (raw_status or '').strip()
    allowed_codes = {code for code, _ in get_allowed_event_status_choices(user)}
    if candidate in allowed_codes:
        return candidate
    return ''


def get_visible_events_queryset(user: User) -> QuerySet[Event]:
    """Return the base Event queryset permitted for the user's role."""
    base_qs = Event.objects.select_related('organizer').annotate(
        zone_count=Count('zones', distinct=True),
        shift_count=Count('shifts', distinct=True),
    ).order_by('-start_date', '-created_at')

    if is_admin(user):
        return base_qs
    if is_organizer(user):
        return base_qs.filter(
            Q(organizer=user) | Q(status=Event.Status.PUBLISHED)
        )
    if is_zone_lead(user):
        return base_qs.filter(
            Q(status=Event.Status.PUBLISHED)
            | Q(zones__zone_lead=user, status__in=[Event.Status.PUBLISHED, Event.Status.COMPLETED, Event.Status.CANCELLED])
        ).distinct()
    return base_qs.filter(status=Event.Status.PUBLISHED)


def get_filtered_events_context(user: User, params) -> dict:
    """Build role-scoped Event Management context for HTML views and JSON polling."""
    status_choices = get_allowed_event_status_choices(user)
    status_filter = validate_status_filter(user, params.get('status'))
    search_query = (params.get('q') or '').strip()

    base_qs = get_visible_events_queryset(user)
    if search_query:
        base_qs = base_qs.filter(
            Q(title__icontains=search_query) | Q(location__icontains=search_query)
        )

    if is_admin(user):
        events = base_qs.filter(status=status_filter) if status_filter else base_qs
        return {
            'is_admin_view': True,
            'events': events,
            'status_choices': status_choices,
            'status_filter': status_filter,
            'search_query': search_query,
        }

    my_events = base_qs.filter(organizer=user)
    if status_filter:
        my_events = my_events.filter(status=status_filter)

    # Available Events: strictly active (PUBLISHED) events owned by other Organizers
    if status_filter and status_filter != Event.Status.PUBLISHED:
        available_events = Event.objects.none()
    else:
        available_events = base_qs.filter(
            status=Event.Status.PUBLISHED,
        ).exclude(organizer=user)

    return {
        'is_admin_view': False,
        'my_events': my_events,
        'available_events': available_events,
        'status_choices': status_choices,
        'status_filter': status_filter,
        'search_query': search_query,
    }


def get_filtered_zones_overview_context(user: User, params) -> dict:
    """Build role-scoped Zone Management overview context for HTML and polling."""
    status_choices = get_allowed_event_status_choices(user)
    status_filter = validate_status_filter(user, params.get('status'))
    search_query = (params.get('q') or '').strip()
    event_filter = (params.get('event') or '').strip()

    if is_admin(user):
        events = Event.objects.order_by('title')
        zones = Zone.objects.select_related('event', 'event__organizer', 'zone_lead')
    else:
        visibility = Q(organizer=user) | Q(status=Event.Status.PUBLISHED)
        events = Event.objects.filter(visibility).order_by('title')
        zones = Zone.objects.filter(
            Q(event__organizer=user) | Q(event__status=Event.Status.PUBLISHED)
        ).select_related('event', 'event__organizer', 'zone_lead')

    zones = zones.annotate(
        shift_count=Count('shifts', distinct=True),
    ).order_by('event__title', 'name')

    if event_filter.isdigit():
        zones = zones.filter(event_id=int(event_filter))
    if status_filter:
        zones = zones.filter(event__status=status_filter)
    if search_query:
        zones = zones.filter(
            Q(name__icontains=search_query) | Q(event__title__icontains=search_query)
        )

    return {
        'zones': zones,
        'events': events,
        'status_choices': status_choices,
        'event_filter': event_filter,
        'status_filter': status_filter,
        'search_query': search_query,
    }


def get_event_zones_context(user: User, event: Event, params) -> dict:
    """Build role-scoped Zone list context within a viewable Event."""
    can_manage = is_event_organizer(user, event)
    search_query = (params.get('q') or '').strip()
    zones = event.zones.select_related('zone_lead').annotate(
        shift_count=Count('shifts', distinct=True),
    ).order_by('name')
    if search_query:
        zones = zones.filter(
            Q(name__icontains=search_query) | Q(description__icontains=search_query)
        )
    return {
        'event': event,
        'zones': zones,
        'can_manage': can_manage,
        'search_query': search_query,
    }


def get_volunteer_announcements_context(params) -> dict:
    """Return active platform-wide and published-event announcements for Volunteers, newest first."""
    qs = (
        Announcement.objects.filter(is_active=True)
        .filter(Q(event__isnull=True) | Q(event__status=Event.Status.PUBLISHED))
        .select_related('event', 'created_by')
        .order_by('-created_at', '-id')
    )
    paginator = Paginator(qs, 10)
    page_obj = paginator.get_page(params.get('page'))
    return {
        'page_obj': page_obj,
        'announcements': page_obj.object_list,
        'total_count': paginator.count,
    }


def get_organizer_announcements_context(user: User, params) -> dict:
    """Return announcements scoped strictly to Events owned by this Organizer."""
    search_query = (params.get('q') or '').strip()
    event_filter = (params.get('event') or '').strip()
    status_filter = (params.get('status') or '').strip()
    if status_filter not in {'active', 'inactive'}:
        status_filter = ''

    owned_events = Event.objects.filter(organizer=user).order_by('title')
    qs = (
        Announcement.objects.filter(event__organizer=user)
        .select_related('event', 'created_by')
        .order_by('-created_at', '-id')
    )
    if event_filter.isdigit():
        qs = qs.filter(event_id=int(event_filter))
    if status_filter == 'active':
        qs = qs.filter(is_active=True)
    elif status_filter == 'inactive':
        qs = qs.filter(is_active=False)
    if search_query:
        qs = qs.filter(Q(title__icontains=search_query) | Q(message__icontains=search_query))

    paginator = Paginator(qs, 12)
    page_obj = paginator.get_page(params.get('page'))
    has_published_owned_event = owned_events.filter(status=Event.Status.PUBLISHED).exists()
    return {
        'page_obj': page_obj,
        'announcements': page_obj.object_list,
        'total_count': paginator.count,
        'events': owned_events,
        'has_published_owned_event': has_published_owned_event,
        'event_filter': event_filter,
        'status_filter': status_filter,
        'search_query': search_query,
    }


def get_admin_announcements_context(params) -> dict:
    """Return global Admin announcements list with scope, event, active status, and search filters."""
    search_query = (params.get('q') or '').strip()
    scope_filter = (params.get('scope') or '').strip()
    if scope_filter not in {'platform', 'event'}:
        scope_filter = ''
    event_filter = (params.get('event') or '').strip()
    status_filter = (params.get('status') or '').strip()
    if status_filter not in {'active', 'inactive'}:
        status_filter = ''

    qs = Announcement.objects.select_related('event', 'created_by').order_by('-created_at', '-id')
    if scope_filter == 'platform':
        qs = qs.filter(event__isnull=True)
    elif scope_filter == 'event':
        qs = qs.filter(event__isnull=False)
    if event_filter.isdigit():
        qs = qs.filter(event_id=int(event_filter))
    if status_filter == 'active':
        qs = qs.filter(is_active=True)
    elif status_filter == 'inactive':
        qs = qs.filter(is_active=False)
    if search_query:
        qs = qs.filter(Q(title__icontains=search_query) | Q(message__icontains=search_query))

    paginator = Paginator(qs, 15)
    page_obj = paginator.get_page(params.get('page'))
    return {
        'page_obj': page_obj,
        'announcements': page_obj.object_list,
        'total_count': paginator.count,
        'events': Event.objects.order_by('title'),
        'scope_filter': scope_filter,
        'event_filter': event_filter,
        'status_filter': status_filter,
        'search_query': search_query,
    }


def get_volunteer_events_context(user: User, params) -> dict:
    """Return PUBLISHED events with Volunteer's EventRegistration status and unread chat counts."""
    search_query = (params.get('q') or '').strip()
    today = timezone.localdate()

    qs = (
        Event.objects.filter(status=Event.Status.PUBLISHED)
        .select_related('organizer')
        .annotate(
            zone_count=Count('zones', distinct=True),
            shift_count=Count('shifts', filter=Q(shifts__status='PUBLISHED'), distinct=True),
        )
        .order_by('start_date', 'id')
    )
    if search_query:
        qs = qs.filter(Q(title__icontains=search_query) | Q(location__icontains=search_query))

    events = list(qs)
    event_ids = [ev.id for ev in events]

    regs_by_event: dict[int, list[EventRegistration]] = {}
    if event_ids:
        for reg in EventRegistration.objects.filter(
            volunteer=user,
            event_id__in=event_ids,
        ).order_by('event_id', '-created_at', '-id'):
            regs_by_event.setdefault(reg.event_id, []).append(reg)

    approved_event_ids: list[int] = []
    for ev in events:
        ev_regs = regs_by_event.get(ev.id, [])
        latest_reg = ev_regs[0] if ev_regs else None
        active_reg = next(
            (
                r
                for r in ev_regs
                if r.status in (EventRegistration.Status.PENDING, EventRegistration.Status.APPROVED)
            ),
            None,
        )
        ev.latest_registration = latest_reg
        ev.active_registration = active_reg
        ev.can_register = active_reg is None and today <= ev.end_date
        ev.can_cancel_registration = active_reg is not None
        ev.can_access_event_chat = (
            active_reg is not None and active_reg.status == EventRegistration.Status.APPROVED
        )
        ev.is_registration_closed = today > ev.end_date
        if ev.can_access_event_chat:
            approved_event_ids.append(ev.id)

    event_unread_map, _ = get_unread_counts_for_rooms(user=user, event_ids=approved_event_ids)
    for ev in events:
        ev.unread_chat_count = event_unread_map.get(ev.id, 0)

    return {
        'events': events,
        'search_query': search_query,
    }


def get_event_registrations_for_management(*, event: Event) -> list[EventRegistration]:
    """Return all EventRegistrations strictly scoped to ``event`` for Admin or owning Organizer."""
    return list(
        EventRegistration.objects.filter(event=event)
        .select_related('volunteer', 'reviewed_by')
        .order_by('-created_at', '-id')
    )
