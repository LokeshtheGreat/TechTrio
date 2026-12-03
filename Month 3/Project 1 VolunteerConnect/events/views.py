"""Views and live JSON polling endpoints for Event and Zone management."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.models import User
from audit import selectors as audit_selectors
from chat.selectors import get_unread_counts_for_rooms
from chat.services import can_access_event_chat
from core.permissions import can_view_event, is_admin, is_event_organizer, role_required
from events import selectors, services
from events.forms import AnnouncementForm, EventForm, EventStatusForm, ZoneForm, ZoneLeadAssignmentForm
from events.models import Announcement, Event, EventRegistration, Zone


def _authorized_event_or_403(user: User, event_id: int) -> Event:
    event = get_object_or_404(Event.objects.select_related('organizer'), pk=event_id)
    if not is_event_organizer(user, event):
        raise PermissionDenied('You do not have permission to manage this event.')
    return event


def _viewable_event_or_403(user: User, event_id: int) -> Event:
    event = get_object_or_404(Event.objects.select_related('organizer'), pk=event_id)
    if not can_view_event(user, event):
        raise PermissionDenied('You do not have permission to view this event.')
    return event


def _serialize_event_summary(event: Event) -> dict:
    return {
        'id': event.id,
        'title': event.title,
        'status': event.status,
        'organizer': event.organizer.display_username,
        'zone_count': getattr(event, 'zone_count', 0),
        'shift_count': getattr(event, 'shift_count', 0),
    }


def _serialize_zone_summary(zone: Zone) -> dict:
    return {
        'id': zone.id,
        'name': zone.name,
        'event_id': zone.event_id,
        'event_title': zone.event.title,
        'event_status': zone.event.status,
        'zone_lead': zone.zone_lead.display_username if zone.zone_lead_id else None,
        'shift_count': getattr(zone, 'shift_count', 0),
    }


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def event_list_view(request):
    """Display Events management view with role-based status filtering and live polling."""
    context = selectors.get_filtered_events_context(request.user, request.GET)
    context['page_title'] = 'Events Management'
    return render(request, 'events/event_list.html', context)


@require_GET
@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def live_event_list_api(request):
    """JSON polling endpoint returning filtered Event sections permitted for the user."""
    context = selectors.get_filtered_events_context(request.user, request.GET)
    html = render_to_string(
        'events/partials/_event_list_results.html',
        context,
        request=request,
    )
    payload = {
        'server_time': timezone.now().isoformat(),
        'is_admin_view': context['is_admin_view'],
        'applied_filters': {
            'q': context['search_query'],
            'status': context['status_filter'],
        },
        'html': html,
    }
    if context['is_admin_view']:
        payload['events'] = [_serialize_event_summary(ev) for ev in context['events']]
    else:
        payload['my_events'] = [_serialize_event_summary(ev) for ev in context['my_events']]
        payload['available_events'] = [
            _serialize_event_summary(ev) for ev in context['available_events']
        ]
    return JsonResponse(payload)


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def event_create_view(request):
    """Create a new Event (Admin explicitly selects Organizer; Organizer owns automatically)."""
    if request.method == 'POST':
        form = EventForm(request.POST, actor=request.user)
        if form.is_valid():
            try:
                event = services.create_event(actor=request.user, data=form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f'Event "{event.title}" created successfully.')
                return redirect('events:event_detail', event_id=event.id)
    else:
        form = EventForm(actor=request.user)

    return render(
        request,
        'events/event_form.html',
        {
            'page_title': 'Create Event',
            'form': form,
            'is_edit': False,
        },
    )


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def event_detail_view(request, event_id: int):
    """Display Event details (full controls if owner/Admin, read-only if active other event)."""
    event = _viewable_event_or_403(request.user, event_id)
    can_manage = is_event_organizer(request.user, event)
    zones = event.zones.select_related('zone_lead').annotate(
        shift_count=Count('shifts', distinct=True),
    ).order_by('name')
    status_form = EventStatusForm(initial={'status': event.status}) if can_manage else None
    event_audit_history = (
        audit_selectors.get_event_bounded_audit_entries(event=event, limit=12)
        if can_manage
        else []
    )
    event_registrations = (
        selectors.get_event_registrations_for_management(event=event)
        if can_manage
        else []
    )
    can_chat = can_access_event_chat(request.user, event)
    event_unread_chat_count = 0
    if can_chat:
        ev_unread, _ = get_unread_counts_for_rooms(user=request.user, event_ids=[event.id])
        event_unread_chat_count = ev_unread.get(event.id, 0)

    return render(
        request,
        'events/event_detail.html',
        {
            'page_title': event.title,
            'event': event,
            'zones': zones,
            'status_form': status_form,
            'can_manage': can_manage,
            'can_access_event_chat': can_chat,
            'event_unread_chat_count': event_unread_chat_count,
            'event_registrations': event_registrations,
            'event_audit_history': event_audit_history,
        },
    )


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def event_edit_view(request, event_id: int):
    """Edit an existing Event owned by the Organizer (or any Event for Admin)."""
    event = _authorized_event_or_403(request.user, event_id)

    if request.method == 'POST':
        form = EventForm(request.POST, instance=event, actor=request.user)
        if form.is_valid():
            try:
                updated = services.update_event(
                    actor=request.user,
                    event=event,
                    data=form.cleaned_data,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f'Event "{updated.title}" updated.')
                return redirect('events:event_detail', event_id=updated.id)
    else:
        form = EventForm(instance=event, actor=request.user)

    return render(
        request,
        'events/event_form.html',
        {
            'page_title': f'Edit Event: {event.title}',
            'form': form,
            'event': event,
            'is_edit': True,
        },
    )


@require_POST
@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def event_status_update_view(request, event_id: int):
    """Update Event status via POST (strictly owner or Admin)."""
    event = _authorized_event_or_403(request.user, event_id)
    form = EventStatusForm(request.POST)
    if form.is_valid():
        try:
            updated = services.update_event_status(
                actor=request.user,
                event=event,
                new_status=form.cleaned_data['status'],
            )
            messages.success(request, f'Event status updated to {updated.get_status_display()}.')
        except ValidationError as exc:
            messages.error(request, '; '.join(exc.messages))
    else:
        messages.error(request, 'Invalid event status submitted.')
    return redirect('events:event_detail', event_id=event.id)


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def zone_overview_view(request):
    """List Zones visible to the Organizer (own events + active other events) or Admin (all)."""
    context = selectors.get_filtered_zones_overview_context(request.user, request.GET)
    context['page_title'] = 'Zone Management'
    return render(request, 'events/zone_overview.html', context)


@require_GET
@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def live_zone_overview_api(request):
    """JSON polling endpoint returning filtered Zones visible to the user."""
    context = selectors.get_filtered_zones_overview_context(request.user, request.GET)
    html = render_to_string(
        'events/partials/_zone_overview_results.html',
        context,
        request=request,
    )
    return JsonResponse({
        'server_time': timezone.now().isoformat(),
        'applied_filters': {
            'q': context['search_query'],
            'event': context['event_filter'],
            'status': context['status_filter'],
        },
        'zones': [_serialize_zone_summary(z) for z in context['zones']],
        'html': html,
    })


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def zone_list_view(request, event_id: int):
    """List Zones belonging to a specific Event (read-only if active other event)."""
    event = _viewable_event_or_403(request.user, event_id)
    context = selectors.get_event_zones_context(request.user, event, request.GET)
    context['page_title'] = f'Zones: {event.title}'
    return render(request, 'events/zone_list.html', context)


@require_GET
@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def live_event_zones_api(request, event_id: int):
    """JSON polling endpoint returning Zones for a specific viewable Event."""
    event = _viewable_event_or_403(request.user, event_id)
    context = selectors.get_event_zones_context(request.user, event, request.GET)
    template_name = (
        'events/partials/_event_detail_zones.html'
        if request.GET.get('view') == 'detail'
        else 'events/partials/_zone_list_results.html'
    )
    html = render_to_string(template_name, context, request=request)
    return JsonResponse({
        'server_time': timezone.now().isoformat(),
        'event_id': event.id,
        'can_manage': context['can_manage'],
        'applied_filters': {'q': context['search_query']},
        'zones': [_serialize_zone_summary(z) for z in context['zones']],
        'html': html,
    })


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def zone_create_view(request, event_id: int):
    """Create a Zone belonging to the specified Event (owner or Admin only)."""
    event = _authorized_event_or_403(request.user, event_id)

    if request.method == 'POST':
        form = ZoneForm(request.POST, event=event)
        if form.is_valid():
            try:
                zone = services.create_zone(
                    actor=request.user,
                    event=event,
                    data=form.cleaned_data,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f'Zone "{zone.name}" added to "{event.title}".')
                return redirect('events:zone_detail', event_id=event.id, zone_id=zone.id)
    else:
        form = ZoneForm(event=event)

    return render(
        request,
        'events/zone_form.html',
        {
            'page_title': f'Create Zone in {event.title}',
            'form': form,
            'event': event,
            'is_edit': False,
        },
    )


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def zone_detail_view(request, event_id: int, zone_id: int):
    """View Zone details (full controls if owner/Admin, read-only if active other event)."""
    event = _viewable_event_or_403(request.user, event_id)
    can_manage = is_event_organizer(request.user, event)
    zone = get_object_or_404(
        Zone.objects.select_related('event', 'zone_lead', 'created_by'),
        pk=zone_id,
        event=event,
    )
    shifts = zone.shifts.order_by('start_time')

    return render(
        request,
        'events/zone_detail.html',
        {
            'page_title': f'Zone: {zone.name}',
            'event': event,
            'zone': zone,
            'shifts': shifts,
            'can_manage': can_manage,
        },
    )


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def zone_edit_view(request, event_id: int, zone_id: int):
    """Edit an existing Zone belonging to the specified Event (owner or Admin only)."""
    event = _authorized_event_or_403(request.user, event_id)
    zone = get_object_or_404(Zone, pk=zone_id, event=event)

    if request.method == 'POST':
        form = ZoneForm(request.POST, instance=zone, event=event)
        if form.is_valid():
            try:
                updated = services.update_zone(
                    actor=request.user,
                    zone=zone,
                    data=form.cleaned_data,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f'Zone "{updated.name}" updated.')
                return redirect('events:zone_detail', event_id=event.id, zone_id=updated.id)
    else:
        form = ZoneForm(instance=zone, event=event)

    return render(
        request,
        'events/zone_form.html',
        {
            'page_title': f'Edit Zone: {zone.name}',
            'form': form,
            'event': event,
            'zone': zone,
            'is_edit': True,
        },
    )


@role_required(User.Role.ADMIN)
def admin_zone_lead_list_view(request):
    """Admin overview of all Zones and 1:1 Zone Lead assignments."""
    zones = Zone.objects.select_related('event', 'event__organizer', 'zone_lead').order_by('event__title', 'name')
    zone_leads = User.objects.filter(role=User.Role.ZONE_LEAD).select_related('assigned_zone__event').order_by('username')

    return render(
        request,
        'events/admin_zone_lead_list.html',
        {
            'page_title': 'Zone Lead Assignment',
            'zones': zones,
            'zone_leads': zone_leads,
        },
    )


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def zone_assign_lead_view(request, zone_id: int):
    """Assign, reassign, or unassign a Zone Lead (Admin or Event-owning Organizer)."""
    zone = get_object_or_404(Zone.objects.select_related('event', 'event__organizer', 'zone_lead'), pk=zone_id)
    if not is_event_organizer(request.user, zone.event):
        raise PermissionDenied('You do not have permission to assign Zone Leads for this event.')

    if request.method == 'POST':
        form = ZoneLeadAssignmentForm(request.POST, zone=zone)
        if form.is_valid():
            try:
                updated = services.assign_zone_lead(
                    actor=request.user,
                    zone=zone,
                    zone_lead=form.cleaned_data['zone_lead'],
                    reason=form.cleaned_data.get('reason', ''),
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                if updated.zone_lead:
                    messages.success(
                        request,
                        f'{updated.zone_lead.display_username} assigned as Zone Lead for "{updated.name}".',
                    )
                else:
                    messages.info(request, f'Zone Lead removed from "{updated.name}".')
                return redirect('events:zone_detail', event_id=updated.event_id, zone_id=updated.id)
    else:
        form = ZoneLeadAssignmentForm(zone=zone)

    return render(
        request,
        'events/zone_assign_lead.html',
        {
            'page_title': f'Assign Zone Lead: {zone.name}',
            'zone': zone,
            'form': form,
        },
    )


# --- Announcements Feed (Volunteer) & Management (Organizer / Admin) ---

def _authorized_announcement_or_403(user: User, announcement_id: int) -> Announcement:
    announcement = get_object_or_404(
        Announcement.objects.select_related('event', 'event__organizer', 'created_by'),
        pk=announcement_id,
    )
    if not services.can_manage_announcement(user, announcement):
        raise PermissionDenied('You do not have permission to manage this announcement.')
    return announcement


def _announcement_list_url_name(is_admin_panel: bool) -> str:
    return 'events:admin_announcement_list' if is_admin_panel else 'events:organizer_announcement_list'


def _announcement_create_handler(request, *, is_admin_panel: bool):
    initial = {}
    preselected_event_id = request.GET.get('event', '').strip()
    if preselected_event_id.isdigit():
        candidate = Event.objects.filter(
            pk=int(preselected_event_id),
            status=Event.Status.PUBLISHED,
        ).first()
        if candidate and is_event_organizer(request.user, candidate):
            initial['event'] = candidate

    if request.method == 'POST':
        form = AnnouncementForm(request.POST, actor=request.user)
        if form.is_valid():
            try:
                created = services.create_announcement(actor=request.user, data=form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f'Announcement "{created.title}" published.')
                return redirect(_announcement_list_url_name(is_admin_panel))
    else:
        form = AnnouncementForm(actor=request.user, initial=initial)

    return render(
        request,
        'events/announcement_form.html',
        {
            'page_title': 'Create Announcement',
            'form': form,
            'is_edit': False,
            'is_admin_panel': is_admin_panel,
            'list_url_name': _announcement_list_url_name(is_admin_panel),
            'has_selectable_events': form.fields['event'].queryset.exists(),
        },
    )


def _announcement_edit_handler(request, announcement_id: int, *, is_admin_panel: bool):
    announcement = _authorized_announcement_or_403(request.user, announcement_id)
    if request.method == 'POST':
        form = AnnouncementForm(request.POST, instance=announcement, actor=request.user)
        if form.is_valid():
            try:
                updated = services.update_announcement(
                    actor=request.user,
                    announcement=announcement,
                    data=form.cleaned_data,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f'Announcement "{updated.title}" updated.')
                return redirect(_announcement_list_url_name(is_admin_panel))
    else:
        form = AnnouncementForm(instance=announcement, actor=request.user)

    return render(
        request,
        'events/announcement_form.html',
        {
            'page_title': f'Edit Announcement: {announcement.title}',
            'form': form,
            'announcement': announcement,
            'is_edit': True,
            'is_admin_panel': is_admin_panel,
            'list_url_name': _announcement_list_url_name(is_admin_panel),
            'has_selectable_events': form.fields['event'].queryset.exists(),
        },
    )


def _announcement_deactivate_handler(request, announcement_id: int, *, is_admin_panel: bool):
    announcement = _authorized_announcement_or_403(request.user, announcement_id)
    try:
        updated = services.deactivate_announcement(actor=request.user, announcement=announcement)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.warning(request, f'Announcement "{updated.title}" has been deactivated.')
    return redirect(_announcement_list_url_name(is_admin_panel))


@require_GET
@role_required(User.Role.VOLUNTEER)
def volunteer_announcements_view(request):
    """Read-only Announcements feed strictly scoped to active platform and published-event items."""
    context = selectors.get_volunteer_announcements_context(request.GET)
    context['page_title'] = 'Announcements'
    return render(request, 'events/volunteer_announcements.html', context)


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def organizer_announcement_list_view(request):
    """Organizer announcement console scoped strictly to owned events (Admin sees global view)."""
    if is_admin(request.user):
        return redirect('events:admin_announcement_list')
    context = selectors.get_organizer_announcements_context(request.user, request.GET)
    context.update({
        'page_title': 'Announcement Management',
        'is_admin_panel': False,
        'create_url_name': 'events:organizer_announcement_create',
        'edit_url_name': 'events:organizer_announcement_edit',
        'deactivate_url_name': 'events:organizer_announcement_deactivate',
        'reset_url_name': 'events:organizer_announcement_list',
    })
    return render(request, 'events/announcement_list.html', context)


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def organizer_announcement_create_view(request):
    """Create an event-scoped announcement (owned Published events only for Organizers)."""
    return _announcement_create_handler(request, is_admin_panel=False)


@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def organizer_announcement_edit_view(request, announcement_id: int):
    """Edit an announcement for an event the Organizer owns."""
    return _announcement_edit_handler(request, announcement_id, is_admin_panel=False)


@require_POST
@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def organizer_announcement_deactivate_view(request, announcement_id: int):
    """Deactivate an announcement belonging to an owned event."""
    return _announcement_deactivate_handler(request, announcement_id, is_admin_panel=False)


@role_required(User.Role.ADMIN)
def admin_announcement_list_view(request):
    """Admin global Announcements console with scope, event, active status, and text filters."""
    context = selectors.get_admin_announcements_context(request.GET)
    context.update({
        'page_title': 'Platform & Event Announcements',
        'is_admin_panel': True,
        'create_url_name': 'events:admin_announcement_create',
        'edit_url_name': 'events:admin_announcement_edit',
        'deactivate_url_name': 'events:admin_announcement_deactivate',
        'reset_url_name': 'events:admin_announcement_list',
    })
    return render(request, 'events/announcement_list.html', context)


@role_required(User.Role.ADMIN)
def admin_announcement_create_view(request):
    """Admin creation of platform-wide or event-specific announcements."""
    return _announcement_create_handler(request, is_admin_panel=True)


@role_required(User.Role.ADMIN)
def admin_announcement_edit_view(request, announcement_id: int):
    """Admin edit of any announcement."""
    return _announcement_edit_handler(request, announcement_id, is_admin_panel=True)


@require_POST
@role_required(User.Role.ADMIN)
def admin_announcement_deactivate_view(request, announcement_id: int):
    """Admin deactivation of any active announcement."""
    return _announcement_deactivate_handler(request, announcement_id, is_admin_panel=True)


@role_required(User.Role.VOLUNTEER)
def volunteer_event_list_view(request):
    """Published events discovery and EventRegistration status management for Volunteers."""
    context = selectors.get_volunteer_events_context(request.user, request.GET)
    context['page_title'] = 'Published Events & Registration'
    return render(request, 'events/volunteer_event_list.html', context)


@require_POST
@role_required(User.Role.VOLUNTEER)
def volunteer_event_register_view(request, event_id: int):
    """Submit a PENDING EventRegistration for a published Event."""
    event = get_object_or_404(Event, pk=event_id)
    try:
        services.submit_event_registration(actor=request.user, event=event)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(
            request,
            f'Event registration submitted for "{event.title}". Event Chat unlocks once approved.',
        )
    return redirect('events:volunteer_event_list')


@require_POST
@role_required(User.Role.VOLUNTEER)
def volunteer_event_registration_cancel_view(request, registration_id: int):
    """Cancel the Volunteer's own PENDING or APPROVED EventRegistration."""
    registration = get_object_or_404(EventRegistration.objects.select_related('event'), pk=registration_id)
    try:
        services.cancel_event_registration(actor=request.user, registration=registration)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.info(request, f'Event registration for "{registration.event.title}" cancelled.')
    return redirect('events:volunteer_event_list')


@require_POST
@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def event_registration_approve_view(request, registration_id: int):
    """Approve a PENDING EventRegistration (Admin or owning Organizer only)."""
    registration = get_object_or_404(
        EventRegistration.objects.select_related('event', 'volunteer'),
        pk=registration_id,
    )
    try:
        services.approve_event_registration(actor=request.user, registration=registration)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(
            request,
            f'Approved event registration for {registration.volunteer.display_username}.',
        )
    return redirect('events:event_detail', event_id=registration.event_id)


@require_POST
@role_required(User.Role.ORGANIZER, User.Role.ADMIN)
def event_registration_reject_view(request, registration_id: int):
    """Reject a PENDING EventRegistration with optional reason (Admin or owning Organizer only)."""
    registration = get_object_or_404(
        EventRegistration.objects.select_related('event', 'volunteer'),
        pk=registration_id,
    )
    reason = request.POST.get('rejection_reason', '')
    try:
        services.reject_event_registration(
            actor=request.user,
            registration=registration,
            rejection_reason=reason,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.info(
            request,
            f'Rejected event registration for {registration.volunteer.display_username}.',
        )
    return redirect('events:event_detail', event_id=registration.event_id)
