"""Centralized role-scoped query selectors and status filtering for Events and Zones."""
from django.core.paginator import Paginator
from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from accounts.models import User
from chat.selectors import get_unread_counts_for_rooms
from core.permissions import is_admin, is_event_organizer, is_organizer, is_zone_lead
from events.models import Announcement, Event, Zone
from shifts.models import Signup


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


def get_zone_lead_announcements_context(user: User, params) -> dict:
    """Return active platform-wide and assigned-event announcements for the Zone Lead."""
    if not is_zone_lead(user):
        empty_page = Paginator(Announcement.objects.none(), 10).get_page(1)
        return {
            'assigned_zone': None,
            'page_obj': empty_page,
            'announcements': empty_page.object_list,
            'total_count': 0,
            'scope_filter': '',
        }

    assigned_zone = Zone.objects.select_related('event').filter(zone_lead=user).first()
    scope_filter = (params.get('scope') or '').strip().lower()
    if scope_filter not in {'platform', 'event'}:
        scope_filter = ''

    visibility_q = Q(event__isnull=True)
    if assigned_zone is not None:
        visibility_q |= Q(
            event_id=assigned_zone.event_id,
            event__status=Event.Status.PUBLISHED,
        )

    qs = (
        Announcement.objects.filter(is_active=True)
        .filter(visibility_q)
        .select_related('event', 'created_by')
        .order_by('-created_at', '-id')
    )
    if scope_filter == 'platform':
        qs = qs.filter(event__isnull=True)
    elif scope_filter == 'event':
        qs = qs.filter(event__isnull=False)

    paginator = Paginator(qs, 10)
    page_obj = paginator.get_page(params.get('page'))
    return {
        'assigned_zone': assigned_zone,
        'page_obj': page_obj,
        'announcements': page_obj.object_list,
        'total_count': paginator.count,
        'scope_filter': scope_filter,
    }


def get_organizer_announcements_context(user: User, params) -> dict:
    """Return announcements visible to this Organizer plus every row they may manage.

    Visibility: own announcements of any status, other users' active platform-wide
    announcements, and other users' active announcements on PUBLISHED events.
    Other users' inactive or draft-event announcements remain hidden.
    """
    from events.services import can_manage_announcement

    search_query = (params.get('q') or '').strip()
    event_filter = (params.get('event') or '').strip()
    status_filter = (params.get('status') or '').strip()
    if status_filter not in {'active', 'inactive'}:
        status_filter = ''

    owned_events = Event.objects.filter(organizer=user).order_by('title')
    qs = (
        Announcement.objects.filter(
            Q(event__organizer=user)
            | Q(event__isnull=True, is_active=True)
            | Q(event__status=Event.Status.PUBLISHED, is_active=True)
        )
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
    announcements_list = list(page_obj.object_list)
    for ann in announcements_list:
        ann.can_manage = can_manage_announcement(user, ann)

    has_published_owned_event = owned_events.filter(status=Event.Status.PUBLISHED).exists()
    filter_events = Event.objects.filter(
        Q(organizer=user) | Q(status=Event.Status.PUBLISHED)
    ).order_by('title')
    return {
        'page_obj': page_obj,
        'announcements': announcements_list,
        'total_count': paginator.count,
        'events': filter_events,
        'has_published_owned_event': has_published_owned_event,
        'event_filter': event_filter,
        'status_filter': status_filter,
        'search_query': search_query,
    }


def get_admin_announcements_context(user: User, params) -> dict:
    """Return global Admin announcements list with scope, event, active status, and search filters."""
    from events.services import can_manage_announcement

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
    announcements_list = list(page_obj.object_list)
    for ann in announcements_list:
        ann.can_manage = can_manage_announcement(user, ann)
    return {
        'page_obj': page_obj,
        'announcements': announcements_list,
        'total_count': paginator.count,
        'events': Event.objects.order_by('title'),
        'scope_filter': scope_filter,
        'event_filter': event_filter,
        'status_filter': status_filter,
        'search_query': search_query,
    }


def get_volunteer_events_context(user: User, params) -> dict:
    """Return PUBLISHED events with Volunteer's shift participation summary and unread chat counts."""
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

    confirmed_by_event: dict[int, int] = {}
    pending_by_event: dict[int, int] = {}
    if event_ids:
        for row in (
            Signup.objects.filter(
                volunteer=user,
                shift__event_id__in=event_ids,
                status__in=[Signup.Status.CONFIRMED, Signup.Status.PENDING],
            )
            .values('shift__event_id', 'status')
            .annotate(total=Count('id'))
        ):
            ev_id = row['shift__event_id']
            if row['status'] == Signup.Status.CONFIRMED:
                confirmed_by_event[ev_id] = int(row['total'])
            elif row['status'] == Signup.Status.PENDING:
                pending_by_event[ev_id] = int(row['total'])

    confirmed_event_ids: list[int] = []
    for ev in events:
        ev.confirmed_shifts_count = confirmed_by_event.get(ev.id, 0)
        ev.pending_shifts_count = pending_by_event.get(ev.id, 0)
        ev.can_access_event_chat = ev.confirmed_shifts_count > 0
        ev.has_ended = today > ev.end_date
        if ev.can_access_event_chat:
            confirmed_event_ids.append(ev.id)

    event_unread_map, _ = get_unread_counts_for_rooms(user=user, event_ids=confirmed_event_ids)
    for ev in events:
        ev.unread_chat_count = event_unread_map.get(ev.id, 0)

    return {
        'events': events,
        'search_query': search_query,
    }
