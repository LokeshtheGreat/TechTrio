"""Transactional domain services for Events and Zones.

Follows canonical global lock order:
    Event -> Zone (by id) -> User -> Shift (by id) -> Signup (by id) -> Notification (by id).
"""
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.models import User
from audit.services import record_audit_log
from core.locks import maintenance_write_transaction
from core.permissions import (
    is_admin,
    is_event_organizer,
    is_organizer,
)
from events.models import Announcement, Event, Zone
from shifts.models import Attendance
from shifts.services import notify_event_location_changed, sync_zone_pending_notifications


def _serialize_event(event: Event) -> dict:
    return {
        'id': event.id,
        'title': event.title,
        'location': event.location,
        'start_date': event.start_date.isoformat() if event.start_date else None,
        'end_date': event.end_date.isoformat() if event.end_date else None,
        'status': event.status,
        'organizer_id': event.organizer_id,
        'organizer_username': event.organizer.username if event.organizer_id else None,
    }


def _serialize_zone(zone: Zone) -> dict:
    return {
        'id': zone.id,
        'event_id': zone.event_id,
        'name': zone.name,
        'zone_lead_id': zone.zone_lead_id,
        'zone_lead_username': zone.zone_lead.username if zone.zone_lead_id else None,
        'created_by_id': zone.created_by_id,
    }


def _validate_organizer_candidate(organizer: User | None) -> User:
    if organizer is None:
        raise ValidationError({'organizer': 'An active Organizer must be selected.'})
    if not organizer.is_active or getattr(organizer, 'is_deleted', False):
        raise ValidationError({'organizer': 'Inactive or deleted users cannot be assigned as Event Organizer.'})
    if organizer.role != User.Role.ORGANIZER:
        raise ValidationError({'organizer': 'Only users with the ORGANIZER role can own an event.'})
    return organizer


def _validate_event_creation_status(status: str) -> str:
    """Return a creation status, allowing only DRAFT or PUBLISHED.

    COMPLETED and CANCELLED are terminal lifecycle stages reachable only via
    ``update_event_status`` (the Publish / Complete / Cancel lifecycle actions).
    """
    resolved = status or Event.Status.DRAFT
    if resolved not in Event.LIFECYCLE_SELECTABLE_STATUSES:
        raise ValidationError(
            {
                'status': (
                    'Events can only be created as Draft or Published. '
                    'Complete or cancel an event through its lifecycle actions.'
                )
            }
        )
    return resolved


def _validate_ordinary_event_status_change(*, locked_event: Event, new_status: str) -> None:
    """Block COMPLETED/CANCELLED transitions made through ordinary event editing."""
    if (
        locked_event.status in Event.TERMINAL_STATUSES
        or new_status in Event.TERMINAL_STATUSES
    ):
        raise ValidationError(
            {
                'status': (
                    'Event status cannot be changed to Completed or Cancelled '
                    'through ordinary event editing. Use the authorized lifecycle '
                    'actions instead.'
                )
            }
        )


def create_event(*, actor: User, data: dict) -> Event:
    """Create an Event and atomically record an AuditLog entry.

    Admins must explicitly assign an active ORGANIZER.
    Organizers are automatically assigned as the owner regardless of POST data.
    """
    if is_admin(actor):
        organizer = _validate_organizer_candidate(data.get('organizer'))
    elif actor.is_authenticated and actor.is_active and actor.role == User.Role.ORGANIZER:
        organizer = actor
    else:
        raise PermissionDenied('Only Organizers and Admins can create events.')

    initial_status = _validate_event_creation_status(
        data.get('status') or Event.Status.DRAFT
    )

    with maintenance_write_transaction():
        locked_organizer = User.objects.select_for_update().get(pk=organizer.pk)
        _validate_organizer_candidate(locked_organizer)
        event = Event.objects.create(
            title=data['title'],
            description=data.get('description', ''),
            location=data['location'],
            start_date=data['start_date'],
            end_date=data['end_date'],
            status=initial_status,
            organizer=locked_organizer,
        )
        record_audit_log(
            actor=actor,
            action='EVENT_CREATED',
            entity_type='Event',
            entity_id=event.id,
            previous_state=None,
            new_state=_serialize_event(event),
        )
        return event


def update_event(*, actor: User, event: Event, data: dict) -> Event:
    """Update an Event after verifying ownership, logging previous and new state."""
    if not is_event_organizer(actor, event):
        raise PermissionDenied('You do not have permission to edit this event.')

    now = timezone.now()
    with maintenance_write_transaction():
        locked = Event.objects.select_for_update().select_related('organizer').get(pk=event.pk)
        previous = _serialize_event(locked)
        previous_status = locked.status
        previous_location = locked.location
        previous_title = locked.title
        previous_description = locked.description
        previous_start_date = locked.start_date
        previous_end_date = locked.end_date
        organizer_changed = False

        if is_admin(actor) and 'organizer' in data:
            new_organizer = _validate_organizer_candidate(data.get('organizer'))
            locked_new_organizer = User.objects.select_for_update().get(pk=new_organizer.pk)
            _validate_organizer_candidate(locked_new_organizer)
            if locked_new_organizer.pk != locked.organizer_id:
                locked.organizer = locked_new_organizer
                organizer_changed = True

        locked.title = data['title']
        locked.description = data.get('description', '')
        locked.location = data['location']
        locked.start_date = data['start_date']
        locked.end_date = data['end_date']
        if 'status' in data and data['status'] and data['status'] != locked.status:
            _validate_ordinary_event_status_change(
                locked_event=locked,
                new_status=data['status'],
            )
            _validate_event_status_transition(
                locked_event=locked,
                new_status=data['status'],
            )
            locked.status = data['status']
        locked.save()

        audit_entry = record_audit_log(
            actor=actor,
            action='EVENT_ORGANIZER_REASSIGNED' if organizer_changed else 'EVENT_UPDATED',
            entity_type='Event',
            entity_id=locked.id,
            previous_state=previous,
            new_state=_serialize_event(locked),
        )

        if locked.status != previous_status:
            event_zones = list(
                Zone.objects.select_for_update(of=('self',))
                .select_related('zone_lead')
                .filter(event=locked)
                .order_by('id')
            )
            for event_zone in event_zones:
                sync_zone_pending_notifications(locked_zone=event_zone, locked_event=locked)

        location_changed = locked.status == Event.Status.PUBLISHED and locked.location != previous_location
        if location_changed:
            notify_event_location_changed(
                locked_event=locked,
                previous_location=previous_location,
                audit_log=audit_entry,
                changed_at=now,
            )

        changed_parts = []
        if locked.title != previous_title:
            changed_parts.append(f'title updated to "{locked.title}"')
        if locked.location != previous_location:
            changed_parts.append(f'location updated to "{locked.location}"')
        if locked.start_date != previous_start_date or locked.end_date != previous_end_date:
            changed_parts.append(f'dates updated to {locked.start_date} – {locked.end_date}')
        if locked.status != previous_status:
            changed_parts.append(f'status changed to {locked.get_status_display()}')
        if locked.description != previous_description and not changed_parts:
            changed_parts.append('event description updated')

        if changed_parts and (
            locked.status == Event.Status.PUBLISHED or previous_status == Event.Status.PUBLISHED
        ):
            from shifts.notification_services import notify_event_updated

            notify_event_updated(
                locked_event=locked,
                actor=actor,
                audit_log=audit_entry,
                summary='; '.join(changed_parts) + '.',
                changed_at=now,
                exclude_volunteers=location_changed,
            )

        return locked


def _validate_event_status_transition(*, locked_event: Event, new_status: str) -> None:
    """Enforce the Event lifecycle transition map plus historical safeguards.

    Permitted: DRAFT -> PUBLISHED, DRAFT -> CANCELLED, PUBLISHED -> COMPLETED,
    PUBLISHED -> CANCELLED. Every other transition is rejected, including any
    transition out of the terminal COMPLETED / CANCELLED stages.
    """
    if new_status == locked_event.status:
        return

    # Historical safeguard keeps its specific message and is checked first so an
    # attendance-protected cancellation never degrades into a generic error.
    if (
        locked_event.status == Event.Status.COMPLETED
        and new_status == Event.Status.CANCELLED
        and Attendance.objects.filter(signup__shift__event=locked_event).exists()
    ):
        raise ValidationError(
            {
                'status': (
                    'Completed events with recorded volunteer attendance '
                    'cannot be cancelled.'
                )
            }
        )

    allowed_next = Event.ALLOWED_STATUS_TRANSITIONS.get(
        locked_event.status, frozenset()
    )
    if new_status not in allowed_next:
        raise ValidationError(
            {
                'status': (
                    'Invalid event status transition from '
                    f'{locked_event.get_status_display()} to '
                    f'{dict(Event.Status.choices).get(new_status, new_status)}.'
                )
            }
        )


def update_event_status(*, actor: User, event: Event, new_status: str) -> Event:
    """Transition an Event status atomically with audit logging and notification sync."""
    if not is_event_organizer(actor, event):
        raise PermissionDenied('You do not have permission to update this event status.')
    if new_status not in Event.Status.values:
        raise ValidationError({'status': 'Invalid event status.'})

    with maintenance_write_transaction():
        locked = Event.objects.select_for_update().select_related('organizer').get(pk=event.pk)
        _validate_event_status_transition(locked_event=locked, new_status=new_status)
        previous = _serialize_event(locked)
        previous_status = locked.status
        locked.status = new_status
        locked.save()
        audit_entry = record_audit_log(
            actor=actor,
            action='EVENT_STATUS_CHANGED',
            entity_type='Event',
            entity_id=locked.id,
            previous_state=previous,
            new_state=_serialize_event(locked),
        )
        if locked.status != previous_status:
            event_zones = list(
                Zone.objects.select_for_update(of=('self',))
                .select_related('zone_lead')
                .filter(event=locked)
                .order_by('id')
            )
            for event_zone in event_zones:
                sync_zone_pending_notifications(locked_zone=event_zone, locked_event=locked)
            if locked.status == Event.Status.PUBLISHED or previous_status == Event.Status.PUBLISHED:
                from shifts.notification_services import notify_event_updated

                notify_event_updated(
                    locked_event=locked,
                    actor=actor,
                    audit_log=audit_entry,
                    summary=f'Event status changed from {previous_status} to {locked.get_status_display()}.',
                )
            if locked.status == Event.Status.COMPLETED:
                # Completing an event ends its operational assignment, so its Zone Leads
                # become eligible for another event. Runs last so the status-change
                # notifications above still reach the currently assigned leads. Zone
                # rows and their audit history are preserved.
                for event_zone in event_zones:
                    release_zone_lead_assignment(
                        actor=actor,
                        zone=event_zone,
                        reason='Released automatically when the event was completed.',
                    )
        return locked


def create_zone(*, actor: User, event: Event, data: dict) -> Zone:
    """Create a Zone belonging to the specified Event."""
    if not is_event_organizer(actor, event):
        raise PermissionDenied('You do not have permission to create zones for this event.')

    with maintenance_write_transaction():
        zone = Zone.objects.create(
            event=event,
            name=data['name'],
            description=data.get('description', ''),
            created_by=actor,
        )
        record_audit_log(
            actor=actor,
            action='ZONE_CREATED',
            entity_type='Zone',
            entity_id=zone.id,
            previous_state=None,
            new_state=_serialize_zone(zone),
        )
        return zone


def update_zone(*, actor: User, zone: Zone, data: dict) -> Zone:
    """Update a Zone's metadata (event ownership enforced; zone_lead unchanged)."""
    if not is_event_organizer(actor, zone.event):
        raise PermissionDenied('You do not have permission to edit this zone.')

    with maintenance_write_transaction():
        locked = Zone.objects.select_for_update(of=('self',)).select_related('zone_lead').get(pk=zone.pk)
        previous = _serialize_zone(locked)
        locked.name = data['name']
        locked.description = data.get('description', '')
        locked.save()
        record_audit_log(
            actor=actor,
            action='ZONE_UPDATED',
            entity_type='Zone',
            entity_id=locked.id,
            previous_state=previous,
            new_state=_serialize_zone(locked),
        )
        return locked


def release_zone_lead_assignment(*, actor: User, zone: Zone, reason: str = '') -> bool:
    """Release a Zone's Zone Lead while preserving its accountability history.

    Only the active assignment reference is cleared: the Zone row, its Shifts, and every
    prior AuditLog entry stay intact, and a ZONE_LEAD_REMOVED entry records who held the
    assignment, who released it, and why. Returns True when an assignment was released.
    """
    if not zone.zone_lead_id:
        return False

    previous = _serialize_zone(zone)
    zone.zone_lead = None
    zone.save()
    record_audit_log(
        actor=actor,
        action='ZONE_LEAD_REMOVED',
        entity_type='Zone',
        entity_id=zone.id,
        previous_state=previous,
        new_state=_serialize_zone(zone),
        reason=(reason or '').strip(),
    )
    return True


def assign_zone_lead(
    *,
    actor: User,
    zone: Zone,
    zone_lead: User | None,
    reason: str = '',
) -> Zone:
    """Assign, reassign, or unassign a Zone Lead on a Zone (Admin or owning Organizer)."""
    if not is_event_organizer(actor, zone.event):
        raise PermissionDenied('Only Administrators or the Event Owner can assign Zone Leads.')

    if zone_lead is not None:
        if zone_lead.role != User.Role.ZONE_LEAD:
            raise ValidationError({'zone_lead': 'Choose a user who has the Zone Lead role.'})
        if not zone_lead.is_active or getattr(zone_lead, 'is_deleted', False):
            raise ValidationError(
                {'zone_lead': "Inactive or deleted accounts can't be assigned as a Zone Lead."}
            )

    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=zone.event_id)
        locked = Zone.objects.select_for_update(of=('self',)).select_related('zone_lead', 'event').get(pk=zone.pk)
        previous = _serialize_zone(locked)

        locked_zone_lead = None
        if zone_lead is not None:
            locked_zone_lead = User.objects.select_for_update().get(pk=zone_lead.pk)
            if locked_zone_lead.role != User.Role.ZONE_LEAD:
                raise ValidationError({'zone_lead': 'Choose a user who has the Zone Lead role.'})
            if not locked_zone_lead.is_active or getattr(locked_zone_lead, 'is_deleted', False):
                raise ValidationError(
                {'zone_lead': "Inactive or deleted accounts can't be assigned as a Zone Lead."}
            )
            existing_zone = (
                Zone.objects.filter(zone_lead=locked_zone_lead)
                .exclude(pk=locked.pk)
                .select_related('event', 'zone_lead')
                .first()
            )
            if existing_zone is not None:
                if existing_zone.event.status not in Event.TERMINAL_STATUSES:
                    raise ValidationError(
                        {
                            'zone_lead': (
                                f'{locked_zone_lead.username} is already assigned to zone '
                                f'"{existing_zone.name}" in "{existing_zone.event.title}".'
                            )
                        }
                    )
                # The lead's only other assignment belongs to a finished event, so it is
                # historical rather than active: release it instead of blocking. This also
                # covers assignments left over from events completed before completion
                # released them, without touching stored data manually. The locked User row
                # above serializes concurrent assignments of the same Zone Lead.
                release_zone_lead_assignment(
                    actor=actor,
                    zone=existing_zone,
                    reason=(
                        'Released automatically when reassigned to zone '
                        f'"{locked.name}" in "{locked_event.title}".'
                    ),
                )

        if previous['zone_lead_id'] == (locked_zone_lead.id if locked_zone_lead else None):
            return locked

        if previous['zone_lead_id'] is None and locked_zone_lead is not None:
            action = 'ZONE_LEAD_ASSIGNED'
        elif previous['zone_lead_id'] is not None and locked_zone_lead is None:
            action = 'ZONE_LEAD_REMOVED'
        else:
            action = 'ZONE_LEAD_CHANGED'

        locked.zone_lead = locked_zone_lead
        locked.save()
        record_audit_log(
            actor=actor,
            action=action,
            entity_type='Zone',
            entity_id=locked.id,
            previous_state=previous,
            new_state=_serialize_zone(locked),
            reason=(reason or '').strip(),
        )
        sync_zone_pending_notifications(locked_zone=locked, locked_event=locked_event)
        return locked


def _serialize_announcement(announcement: Announcement) -> dict:
    return {
        'id': announcement.id,
        'title': announcement.title,
        'message': announcement.message,
        'event_id': announcement.event_id,
        'event_title': announcement.event.title if announcement.event_id else None,
        'scope': 'EVENT' if announcement.event_id else 'PLATFORM',
        'priority': announcement.priority,
        'is_system_generated': announcement.is_system_generated,
        'is_active': announcement.is_active,
        'created_by_id': announcement.created_by_id,
    }


def can_manage_announcement(actor: User, announcement: Announcement) -> bool:
    """Return True if actor is an active Admin or the Organizer owning the announcement's event."""
    if not actor or not getattr(actor, 'is_authenticated', False) or not actor.is_active:
        return False
    if is_admin(actor):
        return True
    if announcement.event_id is None:
        return False
    return actor.role == User.Role.ORGANIZER and announcement.event.organizer_id == actor.id


def _validate_announcement_payload(
    *,
    actor: User,
    title: str,
    message: str,
    priority: str,
    event: Event | None,
    require_published_event: bool,
) -> tuple[str, str, str, Event | None]:
    cleaned_title = (title or '').strip()
    cleaned_message = (message or '').strip()
    if not cleaned_title:
        raise ValidationError({'title': 'Announcement title is required.'})
    if len(cleaned_title) > 200:
        raise ValidationError({'title': 'Announcement title cannot exceed 200 characters.'})
    if not cleaned_message:
        raise ValidationError({'message': 'Announcement content is required.'})
    if priority not in Announcement.Priority.values:
        raise ValidationError({'priority': 'Invalid announcement priority selected.'})

    if event is None:
        if not is_admin(actor):
            raise PermissionDenied('Only Administrators can create or manage platform-wide announcements.')
        return cleaned_title, cleaned_message, priority, None

    if not is_event_organizer(actor, event):
        raise PermissionDenied('You do not have permission to manage announcements for this event.')
    if require_published_event and event.status != Event.Status.PUBLISHED:
        raise ValidationError({'event': 'Announcements can only be published for Published events.'})
    return cleaned_title, cleaned_message, priority, event


def create_announcement(*, actor: User, data: dict) -> Announcement:
    """Create a manual platform-wide (Admin) or event-scoped (Admin/owning Organizer) Announcement."""
    if not (is_admin(actor) or (actor.is_authenticated and actor.is_active and actor.role == User.Role.ORGANIZER)):
        raise PermissionDenied('Only Administrators and Organizers can create announcements.')

    cleaned_title, cleaned_message, priority, target_event = _validate_announcement_payload(
        actor=actor,
        title=data.get('title', ''),
        message=data.get('message', ''),
        priority=data.get('priority', Announcement.Priority.NORMAL),
        event=data.get('event'),
        require_published_event=True,
    )

    with maintenance_write_transaction():
        locked_event = None
        if target_event is not None:
            locked_event = Event.objects.select_for_update().get(pk=target_event.pk)
            if not is_event_organizer(actor, locked_event):
                raise PermissionDenied('You do not have permission to manage announcements for this event.')
            if locked_event.status != Event.Status.PUBLISHED:
                raise ValidationError({'event': 'Announcements can only be published for Published events.'})

        announcement = Announcement.objects.create(
            title=cleaned_title,
            message=cleaned_message,
            event=locked_event,
            priority=priority,
            is_system_generated=False,
            created_by=actor,
            is_active=True,
        )
        record_audit_log(
            actor=actor,
            action='ANNOUNCEMENT_CREATED',
            entity_type='Announcement',
            entity_id=announcement.id,
            previous_state=None,
            new_state=_serialize_announcement(announcement),
        )
        from shifts.notification_services import notify_announcement_published

        notify_announcement_published(announcement=announcement, actor=actor)
        return announcement


def update_announcement(*, actor: User, announcement: Announcement, data: dict) -> Announcement:
    """Edit an Announcement's content, priority, or authorized scope atomically with audit logging."""
    if not can_manage_announcement(actor, announcement):
        raise PermissionDenied('You do not have permission to edit this announcement.')

    require_pub = announcement.is_active
    cleaned_title, cleaned_message, priority, target_event = _validate_announcement_payload(
        actor=actor,
        title=data.get('title', ''),
        message=data.get('message', ''),
        priority=data.get('priority', Announcement.Priority.NORMAL),
        event=data.get('event'),
        require_published_event=require_pub,
    )

    with maintenance_write_transaction():
        locked_event = None
        if target_event is not None:
            locked_event = Event.objects.select_for_update().get(pk=target_event.pk)
            if not is_event_organizer(actor, locked_event):
                raise PermissionDenied('You do not have permission to assign this event.')
            if require_pub and locked_event.status != Event.Status.PUBLISHED:
                raise ValidationError({'event': 'Announcements can only be published for Published events.'})

        locked = (
            Announcement.objects.select_for_update(of=('self',))
            .select_related('event')
            .get(pk=announcement.pk)
        )
        if not can_manage_announcement(actor, locked):
            raise PermissionDenied('You do not have permission to edit this announcement.')

        previous = _serialize_announcement(locked)
        locked.title = cleaned_title
        locked.message = cleaned_message
        locked.priority = priority
        locked.event = locked_event
        locked.save()

        record_audit_log(
            actor=actor,
            action='ANNOUNCEMENT_UPDATED',
            entity_type='Announcement',
            entity_id=locked.id,
            previous_state=previous,
            new_state=_serialize_announcement(locked),
        )
        return locked


def deactivate_announcement(*, actor: User, announcement: Announcement) -> Announcement:
    """Deactivate an active Announcement atomically with ownership check and audit logging."""
    if not can_manage_announcement(actor, announcement):
        raise PermissionDenied('You do not have permission to deactivate this announcement.')

    with maintenance_write_transaction():
        locked = (
            Announcement.objects.select_for_update(of=('self',))
            .select_related('event')
            .get(pk=announcement.pk)
        )
        if not can_manage_announcement(actor, locked):
            raise PermissionDenied('You do not have permission to deactivate this announcement.')
        if not locked.is_active:
            raise ValidationError('This announcement is already inactive.')

        previous = _serialize_announcement(locked)
        locked.is_active = False
        locked.save()
        record_audit_log(
            actor=actor,
            action='ANNOUNCEMENT_DEACTIVATED',
            entity_type='Announcement',
            entity_id=locked.id,
            previous_state=previous,
            new_state=_serialize_announcement(locked),
        )
        return locked
