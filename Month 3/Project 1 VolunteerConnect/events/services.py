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
    assert_verified_volunteer,
    has_volunteer_verification_clearance,
    is_admin,
    is_event_organizer,
    is_organizer,
)
from events.models import Announcement, Event, EventRegistration, Zone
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

    with maintenance_write_transaction():
        locked_organizer = User.objects.select_for_update().get(pk=organizer.pk)
        _validate_organizer_candidate(locked_organizer)
        event = Event.objects.create(
            title=data['title'],
            description=data.get('description', ''),
            location=data['location'],
            start_date=data['start_date'],
            end_date=data['end_date'],
            status=data.get('status', Event.Status.DRAFT),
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
        if 'status' in data and data['status']:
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

        if locked.status == Event.Status.PUBLISHED and locked.location != previous_location:
            notify_event_location_changed(
                locked_event=locked,
                previous_location=previous_location,
                audit_log=audit_entry,
                changed_at=now,
            )

        return locked


def _validate_event_status_transition(*, locked_event: Event, new_status: str) -> None:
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
        record_audit_log(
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
            raise ValidationError({'zone_lead': 'Assigned user must have the ZONE_LEAD role.'})
        if not zone_lead.is_active or getattr(zone_lead, 'is_deleted', False):
            raise ValidationError({'zone_lead': 'Inactive or deleted users cannot be assigned as a Zone Lead.'})

    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=zone.event_id)
        locked = Zone.objects.select_for_update(of=('self',)).select_related('zone_lead', 'event').get(pk=zone.pk)
        previous = _serialize_zone(locked)

        locked_zone_lead = None
        if zone_lead is not None:
            locked_zone_lead = User.objects.select_for_update().get(pk=zone_lead.pk)
            if locked_zone_lead.role != User.Role.ZONE_LEAD:
                raise ValidationError({'zone_lead': 'Assigned user must have the ZONE_LEAD role.'})
            if not locked_zone_lead.is_active or getattr(locked_zone_lead, 'is_deleted', False):
                raise ValidationError({'zone_lead': 'Inactive or deleted users cannot be assigned as a Zone Lead.'})
            existing_zone = Zone.objects.filter(zone_lead=locked_zone_lead).exclude(pk=locked.pk).first()
            if existing_zone is not None:
                raise ValidationError(
                    {
                        'zone_lead': (
                            f'{locked_zone_lead.username} is already assigned to zone '
                            f'"{existing_zone.name}" in "{existing_zone.event.title}".'
                        )
                    }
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


def _serialize_event_registration(registration: EventRegistration) -> dict:
    return {
        'id': registration.id,
        'event_id': registration.event_id,
        'volunteer_id': registration.volunteer_id,
        'status': registration.status,
        'reviewed_by_id': registration.reviewed_by_id,
        'reviewed_at': registration.reviewed_at.isoformat() if registration.reviewed_at else None,
        'rejection_reason': registration.rejection_reason,
    }


def submit_event_registration(*, actor: User, event: Event) -> EventRegistration:
    """Submit an EventRegistration request for an active, verified Volunteer."""
    if (
        not actor
        or not getattr(actor, 'is_authenticated', False)
        or not actor.is_active
        or getattr(actor, 'is_deleted', False)
        or actor.role != User.Role.VOLUNTEER
    ):
        raise PermissionDenied('Only active Volunteer accounts can register for an event.')
    assert_verified_volunteer(actor)

    if event is None or event.pk is None:
        raise ValueError('A persisted Event instance is required.')

    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=event.pk)
        locked_volunteer = User.objects.select_for_update().get(pk=actor.pk)
        if (
            not locked_volunteer.is_active
            or getattr(locked_volunteer, 'is_deleted', False)
            or locked_volunteer.role != User.Role.VOLUNTEER
            or not has_volunteer_verification_clearance(locked_volunteer)
        ):
            raise PermissionDenied('Account is not eligible to register for events.')

        if locked_event.status != Event.Status.PUBLISHED:
            raise ValidationError('Registrations are only accepted for Published events.')
        if timezone.localdate() > locked_event.end_date:
            raise ValidationError('Registration is closed because this event has already ended.')

        existing = (
            EventRegistration.objects.select_for_update(of=('self',))
            .filter(
                event=locked_event,
                volunteer=locked_volunteer,
                status__in=[
                    EventRegistration.Status.PENDING,
                    EventRegistration.Status.APPROVED,
                ],
            )
            .first()
        )
        if existing is not None:
            if existing.status == EventRegistration.Status.APPROVED:
                raise ValidationError('You are already approved for this event.')
            raise ValidationError('You already have a pending registration for this event.')

        registration = EventRegistration.objects.create(
            event=locked_event,
            volunteer=locked_volunteer,
            status=EventRegistration.Status.PENDING,
        )
        record_audit_log(
            actor=locked_volunteer,
            action='EVENT_REGISTRATION_SUBMITTED',
            entity_type='EventRegistration',
            entity_id=registration.id,
            previous_state=None,
            new_state=_serialize_event_registration(registration),
        )
        return registration


def approve_event_registration(*, actor: User, registration: EventRegistration) -> EventRegistration:
    """Approve a PENDING EventRegistration (Admin or owning Organizer only)."""
    if registration is None or registration.pk is None:
        raise ValueError('A persisted EventRegistration instance is required.')
    if not is_event_organizer(actor, registration.event):
        raise PermissionDenied('Only Administrators or the owning Event Organizer can approve registrations.')

    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=registration.event_id)
        locked_volunteer = User.objects.select_for_update().get(pk=registration.volunteer_id)
        locked_reg = EventRegistration.objects.select_for_update(of=('self',)).get(pk=registration.pk)

        if not is_event_organizer(actor, locked_event):
            raise PermissionDenied('Only Administrators or the owning Event Organizer can approve registrations.')
        if locked_reg.status != EventRegistration.Status.PENDING:
            raise ValidationError('Only pending event registrations can be approved.')
        if locked_event.status != Event.Status.PUBLISHED:
            raise ValidationError('Event registrations can only be approved for Published events.')
        if not locked_volunteer.is_active or getattr(locked_volunteer, 'is_deleted', False):
            raise ValidationError('Cannot approve a registration for an inactive or deleted user.')

        previous = _serialize_event_registration(locked_reg)
        locked_reg.status = EventRegistration.Status.APPROVED
        locked_reg.reviewed_by = actor
        locked_reg.reviewed_at = timezone.now()
        locked_reg.rejection_reason = ''
        locked_reg.save()
        record_audit_log(
            actor=actor,
            action='EVENT_REGISTRATION_APPROVED',
            entity_type='EventRegistration',
            entity_id=locked_reg.id,
            previous_state=previous,
            new_state=_serialize_event_registration(locked_reg),
        )
        return locked_reg


def reject_event_registration(
    *,
    actor: User,
    registration: EventRegistration,
    rejection_reason: str = '',
) -> EventRegistration:
    """Reject a PENDING EventRegistration (Admin or owning Organizer only)."""
    if registration is None or registration.pk is None:
        raise ValueError('A persisted EventRegistration instance is required.')
    if not is_event_organizer(actor, registration.event):
        raise PermissionDenied('Only Administrators or the owning Event Organizer can reject registrations.')

    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=registration.event_id)
        User.objects.select_for_update().get(pk=registration.volunteer_id)
        locked_reg = EventRegistration.objects.select_for_update(of=('self',)).get(pk=registration.pk)

        if not is_event_organizer(actor, locked_event):
            raise PermissionDenied('Only Administrators or the owning Event Organizer can reject registrations.')
        if locked_reg.status != EventRegistration.Status.PENDING:
            raise ValidationError('Only pending event registrations can be rejected.')

        previous = _serialize_event_registration(locked_reg)
        locked_reg.status = EventRegistration.Status.REJECTED
        locked_reg.reviewed_by = actor
        locked_reg.reviewed_at = timezone.now()
        locked_reg.rejection_reason = (rejection_reason or '').strip()
        locked_reg.save()
        record_audit_log(
            actor=actor,
            action='EVENT_REGISTRATION_REJECTED',
            entity_type='EventRegistration',
            entity_id=locked_reg.id,
            previous_state=previous,
            new_state=_serialize_event_registration(locked_reg),
            reason=locked_reg.rejection_reason,
        )
        return locked_reg


def cancel_event_registration(*, actor: User, registration: EventRegistration) -> EventRegistration:
    """Cancel a PENDING or APPROVED EventRegistration (owning Volunteer, Admin, or owning Organizer)."""
    if registration is None or registration.pk is None:
        raise ValueError('A persisted EventRegistration instance is required.')

    is_owner_volunteer = (
        actor is not None
        and getattr(actor, 'is_authenticated', False)
        and actor.is_active
        and not getattr(actor, 'is_deleted', False)
        and actor.role == User.Role.VOLUNTEER
        and registration.volunteer_id == actor.id
        and has_volunteer_verification_clearance(actor)
    )
    if not (is_owner_volunteer or is_event_organizer(actor, registration.event)):
        raise PermissionDenied('You do not have permission to cancel this event registration.')

    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=registration.event_id)
        locked_reg = EventRegistration.objects.select_for_update(of=('self',)).get(pk=registration.pk)

        if not (is_owner_volunteer or is_event_organizer(actor, locked_event)):
            raise PermissionDenied('You do not have permission to cancel this event registration.')
        if locked_reg.status not in (
            EventRegistration.Status.PENDING,
            EventRegistration.Status.APPROVED,
        ):
            raise ValidationError('Only pending or approved event registrations can be cancelled.')

        previous = _serialize_event_registration(locked_reg)
        locked_reg.status = EventRegistration.Status.CANCELLED
        locked_reg.save()
        record_audit_log(
            actor=actor,
            action='EVENT_REGISTRATION_CANCELLED',
            entity_type='EventRegistration',
            entity_id=locked_reg.id,
            previous_state=previous,
            new_state=_serialize_event_registration(locked_reg),
        )
        return locked_reg
