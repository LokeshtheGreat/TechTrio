"""Centralized Notification Centre creation, dispatch, permission checks, and lifecycle services."""
from __future__ import annotations

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.formatting import format_shift_moment
from core.locks import maintenance_write_transaction
from core.permissions import (
    assert_verified_volunteer,
    has_volunteer_verification_clearance,
    is_admin,
    is_event_organizer,
)
from events.models import Announcement, Event, Zone
from shifts.models import Notification, Shift, Signup, ShiftApplicationRestriction


def _eligible_recipient_filter():
    """Return baseline Q filter for active, non-deleted accounts."""
    return Q(is_active=True, is_deleted=False)


def _create_dedup_notification(
    *,
    recipient_id: int,
    notification_type: str,
    title: str,
    message: str,
    event_id: int | None = None,
    shift_id: int | None = None,
    signup_id: int | None = None,
    announcement_id: int | None = None,
    chat_room_id: int | None = None,
    chat_message_id: int | None = None,
    source_audit_log_id: int | None = None,
    is_actionable: bool = False,
    resolved_reason: str = '',
    now=None,
) -> Notification | None:
    """Create a notification row safely under unique constraints using a nested savepoint."""
    timestamp = now or timezone.now()
    try:
        with transaction.atomic():
            return Notification.objects.create(
                recipient_id=recipient_id,
                signup_id=signup_id,
                shift_id=shift_id,
                event_id=event_id,
                announcement_id=announcement_id,
                chat_room_id=chat_room_id,
                chat_message_id=chat_message_id,
                source_audit_log_id=source_audit_log_id,
                notification_type=notification_type,
                title=title[:200],
                message=message,
                is_read=False,
                read_at=None,
                is_actionable=is_actionable,
                resolved_at=None if is_actionable else timestamp,
                resolved_reason=resolved_reason[:255],
                last_notified_at=timestamp,
            )
    except IntegrityError:
        return None


def notify_chat_message_created(
    *,
    locked_room,
    message,
    locked_event=None,
    locked_shift=None,
    sender,
    now=None,
) -> list[Notification]:
    """
    Create lightweight chat alert notifications for authorized recipients (excluding sender).

    Security & privacy guarantees:
    - Never duplicates ChatMessage.body or exposes sender username/email/name.
    - Enforces live Event Chat / Shift Chat authorization rules when choosing recipients.
    - Leaves ChatReadCursor completely independent.
    """
    from chat.models import ChatRoom

    if not locked_room or not message or not sender:
        return []

    timestamp = now or message.created_at or timezone.now()
    recipient_ids: set[int] = set()

    if locked_room.room_type == ChatRoom.RoomType.EVENT and locked_event is not None:
        notif_type = Notification.Type.CHAT_EVENT_MESSAGE
        title = f'New message in Event Chat: {locked_event.title}'
        body = (
            f'A new message was posted in the Event Chat for "{locked_event.title}". '
            f'Open the chat room to read and reply.'
        )

        # Admins, owning Organizer, assigned Zone Leads, and CONFIRMED event volunteers.
        recipient_ids.update(
            User.objects.filter(_eligible_recipient_filter(), role=User.Role.ADMIN)
            .exclude(id=sender.id)
            .values_list('id', flat=True)
        )
        if locked_event.organizer_id and locked_event.organizer_id != sender.id:
            if User.objects.filter(
                _eligible_recipient_filter(),
                id=locked_event.organizer_id,
                role=User.Role.ORGANIZER,
            ).exists():
                recipient_ids.add(locked_event.organizer_id)

        recipient_ids.update(
            Zone.objects.filter(
                event_id=locked_event.id,
                zone_lead__isnull=False,
                zone_lead__is_active=True,
                zone_lead__is_deleted=False,
                zone_lead__role=User.Role.ZONE_LEAD,
            )
            .exclude(zone_lead_id=sender.id)
            .values_list('zone_lead_id', flat=True)
        )
        recipient_ids.update(
            Signup.objects.filter(
                shift__event_id=locked_event.id,
                status=Signup.Status.CONFIRMED,
                volunteer__is_active=True,
                volunteer__is_deleted=False,
                volunteer__role=User.Role.VOLUNTEER,
                volunteer__is_email_verified=True,
            )
            .exclude(volunteer_id=sender.id)
            .values_list('volunteer_id', flat=True)
        )
        event_id = locked_event.id
        shift_id = None
    elif locked_room.room_type == ChatRoom.RoomType.SHIFT and locked_shift is not None:
        event = locked_event or locked_shift.event
        notif_type = Notification.Type.CHAT_SHIFT_MESSAGE
        title = f'New message in Shift Chat: {locked_shift.title}'
        body = (
            f'A new message was posted in the Shift Chat for "{locked_shift.title}" '
            f'({event.title}). Open the chat room to read and reply.'
        )

        # Strictly assigned Zone Lead and CONFIRMED shift volunteers (excludes Admin and Organizer).
        zone = getattr(locked_shift, 'zone', None)
        if zone and zone.zone_lead_id and zone.zone_lead_id != sender.id:
            if User.objects.filter(
                _eligible_recipient_filter(),
                id=zone.zone_lead_id,
                role=User.Role.ZONE_LEAD,
            ).exists():
                recipient_ids.add(zone.zone_lead_id)

        recipient_ids.update(
            Signup.objects.filter(
                shift_id=locked_shift.id,
                status=Signup.Status.CONFIRMED,
                volunteer__is_active=True,
                volunteer__is_deleted=False,
                volunteer__role=User.Role.VOLUNTEER,
                volunteer__is_email_verified=True,
            )
            .exclude(volunteer_id=sender.id)
            .values_list('volunteer_id', flat=True)
        )
        event_id = event.id
        shift_id = locked_shift.id
    else:
        return []

    created: list[Notification] = []
    for recipient_id in sorted(recipient_ids):
        notif = _create_dedup_notification(
            recipient_id=recipient_id,
            notification_type=notif_type,
            title=title,
            message=body,
            event_id=event_id,
            shift_id=shift_id,
            chat_room_id=locked_room.id,
            chat_message_id=message.id,
            is_actionable=False,
            now=timestamp,
        )
        if notif is not None:
            created.append(notif)
    return created


def mark_chat_room_notifications_read(*, actor, room, max_message_id: int | None = None) -> int:
    """
    Mark unread chat notifications for this room as read when the user opens or reads the chat room.

    Does not touch unrelated notifications or other rooms.
    """
    if not actor or not getattr(actor, 'is_authenticated', False) or not room:
        return 0
    now = timezone.now()
    qs = Notification.objects.filter(
        recipient=actor,
        chat_room=room,
        notification_type__in=[
            Notification.Type.CHAT_EVENT_MESSAGE,
            Notification.Type.CHAT_SHIFT_MESSAGE,
        ],
        is_read=False,
    )
    if max_message_id is not None:
        qs = qs.filter(Q(chat_message_id__lte=max_message_id) | Q(chat_message_id__isnull=True))
    return qs.update(is_read=True, read_at=now, updated_at=now)


def notify_event_updated(
    *,
    locked_event: Event,
    actor,
    audit_log,
    summary: str,
    changed_at=None,
    exclude_volunteers: bool = False,
) -> list[Notification]:
    """
    Notify assigned Zone Leads, participating Volunteers, and Organizer (if external actor)
    when a published event's operational details or status change.
    """
    if not locked_event or not audit_log:
        return []

    timestamp = changed_at or timezone.now()
    recipient_ids: set[int] = set()

    if locked_event.organizer_id and (actor is None or locked_event.organizer_id != actor.id):
        if User.objects.filter(
            _eligible_recipient_filter(),
            id=locked_event.organizer_id,
            role=User.Role.ORGANIZER,
        ).exists():
            recipient_ids.add(locked_event.organizer_id)

    recipient_ids.update(
        Zone.objects.filter(
            event_id=locked_event.id,
            zone_lead__isnull=False,
            zone_lead__is_active=True,
            zone_lead__is_deleted=False,
            zone_lead__role=User.Role.ZONE_LEAD,
        )
        .exclude(zone_lead_id=actor.id if actor else -1)
        .values_list('zone_lead_id', flat=True)
    )

    if not exclude_volunteers:
        recipient_ids.update(
            Signup.objects.filter(
                shift__event_id=locked_event.id,
                status__in=[Signup.Status.CONFIRMED, Signup.Status.PENDING],
                volunteer__is_active=True,
                volunteer__is_deleted=False,
                volunteer__role=User.Role.VOLUNTEER,
                volunteer__is_email_verified=True,
            )
            .exclude(volunteer_id=actor.id if actor else -1)
            .values_list('volunteer_id', flat=True)
        )

    title = f'Event updated: {locked_event.title}'
    message = f'{locked_event.title}: {summary}'.strip()

    created: list[Notification] = []
    for recipient_id in sorted(recipient_ids):
        notif = _create_dedup_notification(
            recipient_id=recipient_id,
            notification_type=Notification.Type.EVENT_UPDATED,
            title=title,
            message=message,
            event_id=locked_event.id,
            source_audit_log_id=audit_log.id,
            is_actionable=False,
            now=timestamp,
        )
        if notif is not None:
            created.append(notif)
    return created


def notify_shift_created(
    *,
    locked_shift: Shift,
    locked_zone: Zone,
    locked_event: Event,
    actor,
    audit_log,
    now=None,
) -> list[Notification]:
    """Notify the assigned Zone Lead when a shift becomes published in their zone."""
    if not locked_shift or not locked_zone or not locked_event or not audit_log:
        return []
    if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status != Event.Status.PUBLISHED:
        return []
    if not locked_zone.zone_lead_id or (actor and locked_zone.zone_lead_id == actor.id):
        return []
    if not User.objects.filter(
        _eligible_recipient_filter(),
        id=locked_zone.zone_lead_id,
        role=User.Role.ZONE_LEAD,
    ).exists():
        return []

    timestamp = now or timezone.now()
    shift_start_ist = timezone.localtime(locked_shift.start_time)
    title = f'New published shift in {locked_zone.name}: {locked_shift.title}'
    message = (
        f'Shift "{locked_shift.title}" in zone "{locked_zone.name}" ({locked_event.title}) '
        f'on {format_shift_moment(shift_start_ist)} IST is now published.'
    )
    notif = _create_dedup_notification(
        recipient_id=locked_zone.zone_lead_id,
        notification_type=Notification.Type.SHIFT_CREATED,
        title=title,
        message=message,
        event_id=locked_event.id,
        shift_id=locked_shift.id,
        source_audit_log_id=audit_log.id,
        is_actionable=False,
        now=timestamp,
    )
    return [notif] if notif is not None else []


def notify_shift_cancelled(
    *,
    locked_shift: Shift,
    locked_zone: Zone,
    locked_event: Event,
    affected_volunteer_ids: list[int],
    actor,
    audit_log,
    reason: str = '',
    now=None,
) -> list[Notification]:
    """Notify assigned Zone Lead and affected volunteers when a shift is cancelled."""
    if not locked_shift or not locked_event or not audit_log:
        return []

    timestamp = now or timezone.now()
    recipient_ids: set[int] = set(affected_volunteer_ids or [])
    if locked_zone and locked_zone.zone_lead_id:
        recipient_ids.add(locked_zone.zone_lead_id)
    if actor is not None:
        recipient_ids.discard(actor.id)

    if not recipient_ids:
        return []

    eligible_ids = set(
        User.objects.filter(_eligible_recipient_filter(), id__in=recipient_ids)
        .values_list('id', flat=True)
    )
    reason_suffix = f' Reason: {reason}' if reason else ''
    shift_start_ist = timezone.localtime(locked_shift.start_time)
    title = f'Shift cancelled: {locked_shift.title}'
    message = (
        f'Shift "{locked_shift.title}" for event "{locked_event.title}" '
        f'scheduled on {format_shift_moment(shift_start_ist)} IST has been cancelled.{reason_suffix}'
    )

    created: list[Notification] = []
    for recipient_id in sorted(eligible_ids):
        notif = _create_dedup_notification(
            recipient_id=recipient_id,
            notification_type=Notification.Type.SHIFT_CANCELLED,
            title=title,
            message=message,
            event_id=locked_event.id,
            shift_id=locked_shift.id,
            source_audit_log_id=audit_log.id,
            is_actionable=False,
            now=timestamp,
        )
        if notif is not None:
            created.append(notif)
    return created


def notify_signup_decision(
    *,
    locked_signup: Signup,
    locked_shift: Shift,
    locked_event: Event,
    notification_type: str,
    title: str,
    message: str,
    recipient_id: int,
    audit_log=None,
    use_signup_fk: bool = True,
    now=None,
) -> Notification | None:
    """
    Notify a user of a signup lifecycle outcome (approval, rejection, cancellation).

    Note: Zone Lead notifications when a volunteer cancels a confirmed signup omit `signup_id`
    (linking `shift_id`, `event_id`, and `source_audit_log_id` instead) so per-signup
    Zone Lead lookup for SIGNUP_REQUESTED remains strictly 1:1.
    """
    if not recipient_id or not User.objects.filter(_eligible_recipient_filter(), id=recipient_id).exists():
        return None
    return _create_dedup_notification(
        recipient_id=recipient_id,
        notification_type=notification_type,
        title=title,
        message=message,
        event_id=locked_event.id if locked_event else None,
        shift_id=locked_shift.id if locked_shift else None,
        signup_id=locked_signup.id if (use_signup_fk and locked_signup) else None,
        source_audit_log_id=audit_log.id if audit_log else None,
        is_actionable=False,
        now=now,
    )


def notify_announcement_published(*, announcement: Announcement, actor=None, now=None) -> list[Notification]:
    """
    Create role- and event-scoped notifications when a visible announcement is published.

    - Platform-wide active announcements: Admin, Organizer, Zone Lead, and verified Volunteer.
    - Published-event announcements: Admin, owning Organizer, event's assigned Zone Leads,
      and verified Volunteers.
    """
    if not announcement or not announcement.is_active:
        return []
    event = announcement.event
    if event is not None and event.status != Event.Status.PUBLISHED:
        return []

    timestamp = now or timezone.now()
    recipient_ids: set[int] = set()

    # Admins and verified Volunteers can view both platform and published-event announcements.
    recipient_ids.update(
        User.objects.filter(_eligible_recipient_filter(), role=User.Role.ADMIN)
        .values_list('id', flat=True)
    )
    recipient_ids.update(
        User.objects.filter(
            _eligible_recipient_filter(),
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        ).values_list('id', flat=True)
    )

    if event is None:
        recipient_ids.update(
            User.objects.filter(
                _eligible_recipient_filter(),
                role__in=[User.Role.ORGANIZER, User.Role.ZONE_LEAD],
            ).values_list('id', flat=True)
        )
    else:
        if event.organizer_id and User.objects.filter(
            _eligible_recipient_filter(),
            id=event.organizer_id,
            role=User.Role.ORGANIZER,
        ).exists():
            recipient_ids.add(event.organizer_id)

        recipient_ids.update(
            Zone.objects.filter(
                event_id=event.id,
                zone_lead__isnull=False,
                zone_lead__is_active=True,
                zone_lead__is_deleted=False,
                zone_lead__role=User.Role.ZONE_LEAD,
            ).values_list('zone_lead_id', flat=True)
        )

    if actor is not None:
        recipient_ids.discard(actor.id)

    scope_label = event.title if event is not None else 'Platform Update'
    priority_label = 'URGENT: ' if announcement.priority == Announcement.Priority.URGENT else ''
    title = f'{priority_label}{announcement.title}'
    message = f'{scope_label} announcement posted: {announcement.title}. Open Announcements to read details.'

    created: list[Notification] = []
    for recipient_id in sorted(recipient_ids):
        notif = _create_dedup_notification(
            recipient_id=recipient_id,
            notification_type=Notification.Type.ANNOUNCEMENT_PUBLISHED,
            title=title,
            message=message,
            event_id=event.id if event else None,
            announcement_id=announcement.id,
            is_actionable=False,
            now=timestamp,
        )
        if notif is not None:
            created.append(notif)
    return created


def notify_security_event(
    *,
    user: User,
    title: str,
    message: str,
    target_kind: str = 'security_profile',
    audit_log=None,
    now=None,
) -> Notification | None:
    """
    Create an account & security alert containing zero sensitive secrets, OTPs, codes, or tokens.
    Coalesces repeated blocked account deletion attempts into a single unread alert.
    """
    if not user or not user.is_active or getattr(user, 'is_deleted', False):
        return None

    timestamp = now or timezone.now()
    if target_kind == 'security_delete_blocked':
        with maintenance_write_transaction():
            locked_user = User.objects.select_for_update().filter(pk=user.id).first()
            if (
                not locked_user
                or not locked_user.is_active
                or getattr(locked_user, 'is_deleted', False)
            ):
                return None

            existing_unread = (
                Notification.objects.select_for_update()
                .filter(
                    recipient_id=locked_user.id,
                    notification_type=Notification.Type.SECURITY_ALERT,
                    resolved_reason='security_delete_blocked',
                    is_read=False,
                )
                .order_by('-id')
                .first()
            )
            if existing_unread is not None:
                existing_unread.title = title[:200]
                existing_unread.message = message
                existing_unread.last_notified_at = timestamp
                if audit_log is not None and not Notification.objects.filter(
                    recipient_id=locked_user.id,
                    source_audit_log_id=audit_log.id,
                    shift__isnull=True,
                    event__isnull=True,
                ).exclude(pk=existing_unread.pk).exists():
                    existing_unread.source_audit_log = audit_log
                existing_unread.save(
                    update_fields=['title', 'message', 'last_notified_at', 'source_audit_log', 'updated_at']
                )
                return existing_unread

            return _create_dedup_notification(
                recipient_id=locked_user.id,
                notification_type=Notification.Type.SECURITY_ALERT,
                title=title,
                message=message,
                source_audit_log_id=audit_log.id if audit_log else None,
                is_actionable=False,
                resolved_reason=target_kind,
                now=timestamp,
            )

    return _create_dedup_notification(
        recipient_id=user.id,
        notification_type=Notification.Type.SECURITY_ALERT,
        title=title,
        message=message,
        source_audit_log_id=audit_log.id if audit_log else None,
        is_actionable=False,
        resolved_reason=target_kind,
        now=timestamp,
    )


def mark_centre_notification_read(*, actor: User, notification_id: int) -> Notification:
    """Mark a single recipient-owned notification as read without modifying ChatReadCursor.

    Unverified Volunteers may mark SECURITY_ALERT notifications read because those
    account-safety alerts remain openable without verification clearance.
    """
    with transaction.atomic():
        notification = (
            Notification.objects.select_for_update()
            .filter(id=notification_id)
            .first()
        )
        if notification is None:
            raise PermissionDenied('Notification could not be found.')
        if notification.recipient_id != actor.id:
            raise PermissionDenied('You may only manage your own notifications.')
        if notification.notification_type != Notification.Type.SECURITY_ALERT:
            assert_verified_volunteer(actor)
        if not notification.is_read:
            now = timezone.now()
            notification.is_read = True
            notification.read_at = now
            notification.save(update_fields=['is_read', 'read_at', 'updated_at'])
        return notification


def mark_all_centre_notifications_read(*, actor: User) -> int:
    """Mark all unread notifications across every category for `actor` as read.

    Bulk read-state changes require Volunteer verification because they span
    non-security categories; individual security alerts remain openable.
    """
    assert_verified_volunteer(actor)
    now = timezone.now()
    return Notification.objects.filter(
        recipient=actor,
        is_read=False,
    ).update(is_read=True, read_at=now, updated_at=now)


def resolve_notification_target_url(*, actor: User, notification: Notification) -> tuple[str, str | None]:
    """
    Validate live object existence and actor permissions before resolving a click-through URL.

    Returns `(url, info_message)`. Raises PermissionDenied if the user no longer owns
    or is not permitted to view the referenced target.
    """
    from chat.services import can_access_event_chat, can_access_shift_chat

    if notification.recipient_id != actor.id:
        raise PermissionDenied('You may only access your own notifications.')

    ntype = notification.notification_type

    if (
        actor.role == User.Role.VOLUNTEER
        and ntype != Notification.Type.SECURITY_ALERT
        and not has_volunteer_verification_clearance(actor)
    ):
        raise PermissionDenied('Verify your email address before accessing this notification target.')

    if ntype == Notification.Type.CHAT_EVENT_MESSAGE:
        event = notification.event
        if event is None or notification.chat_room is None:
            return reverse('core:notification_centre'), 'That event chat room is no longer available.'
        if not can_access_event_chat(user=actor, event=event):
            raise PermissionDenied('You do not currently have access to that Event Chat room.')
        return reverse('chat:event_chat', kwargs={'event_id': event.id}), None

    if ntype == Notification.Type.CHAT_SHIFT_MESSAGE:
        shift = notification.shift
        if shift is None or notification.chat_room is None:
            return reverse('core:notification_centre'), 'That shift chat room is no longer available.'
        if not can_access_shift_chat(user=actor, shift=shift):
            raise PermissionDenied('You do not currently have access to that Shift Chat room.')
        return reverse('chat:shift_chat', kwargs={'shift_id': shift.id}), None

    if ntype == Notification.Type.EVENT_UPDATED:
        event = notification.event
        if event is None:
            return reverse('core:notification_centre'), 'That referenced event is no longer available.'
        if actor.role == User.Role.ADMIN or (
            actor.role == User.Role.ORGANIZER and event.organizer_id == actor.id
        ):
            return reverse('events:event_detail', kwargs={'event_id': event.id}), None
        if actor.role == User.Role.ZONE_LEAD:
            if event.status == Event.Status.PUBLISHED or Zone.objects.filter(event=event, zone_lead=actor).exists():
                return reverse('core:zone_lead_dashboard'), None
            raise PermissionDenied('You do not have permission to open this event update.')
        if actor.role == User.Role.VOLUNTEER:
            if Signup.objects.filter(
                volunteer=actor,
                shift__event=event,
                status__in=[Signup.Status.CONFIRMED, Signup.Status.PENDING],
            ).exists():
                return reverse('shifts:volunteer_schedule'), None
            if event.status == Event.Status.PUBLISHED:
                return reverse('events:volunteer_event_list'), None
            raise PermissionDenied('This event is not currently published.')
        raise PermissionDenied('You do not have permission to open this event update.')

    if ntype in {
        Notification.Type.SHIFT_CREATED,
        Notification.Type.SHIFT_SCHEDULE_CHANGED,
        Notification.Type.SHIFT_CANCELLED,
    }:
        shift = notification.shift
        if shift is None:
            return reverse('core:notification_centre'), 'That referenced shift is no longer available.'
        event = shift.event
        if actor.role == User.Role.ADMIN or (
            actor.role == User.Role.ORGANIZER and event.organizer_id == actor.id
        ):
            return reverse('shifts:shift_detail', kwargs={'shift_id': shift.id}), None
        if actor.role == User.Role.ZONE_LEAD:
            if shift.zone.zone_lead_id == actor.id and shift.status != Shift.Status.DRAFT:
                return reverse('shifts:zone_lead_shift_detail', kwargs={'shift_id': shift.id}), None
            return reverse('core:zone_lead_dashboard'), None
        if actor.role == User.Role.VOLUNTEER:
            if (
                ntype != Notification.Type.SHIFT_CANCELLED
                and shift.status == Shift.Status.PUBLISHED
                and event.status == Event.Status.PUBLISHED
            ):
                return reverse('shifts:volunteer_shift_detail', kwargs={'shift_id': shift.id}), None
            return reverse('shifts:volunteer_schedule'), None
        raise PermissionDenied('You do not have permission to open this shift notification.')

    if ntype == Notification.Type.SIGNUP_REQUESTED:
        signup = notification.signup
        if actor.role == User.Role.ADMIN:
            if signup is not None:
                return reverse('shifts:admin_signup_detail', kwargs={'signup_id': signup.id}), None
            return reverse('shifts:admin_pending_requests'), None
        if actor.role == User.Role.ZONE_LEAD:
            if signup is None or signup.shift is None:
                return reverse('shifts:zone_lead_request_list'), 'That signup request is no longer available.'
            if signup.shift.zone.zone_lead_id != actor.id:
                raise PermissionDenied('You are no longer the Zone Lead for that shift.')
            return reverse('shifts:zone_lead_signup_detail', kwargs={'signup_id': signup.id}), None
        raise PermissionDenied('You do not have permission to review signup requests.')

    if ntype in {
        Notification.Type.SIGNUP_APPROVED,
        Notification.Type.SIGNUP_REJECTED,
        Notification.Type.SIGNUP_CANCELLED,
    }:
        signup = notification.signup
        shift = notification.shift or (signup.shift if signup else None)
        if actor.role == User.Role.VOLUNTEER:
            if signup is not None and signup.volunteer_id != actor.id:
                raise PermissionDenied('You may only view your own shift signups.')
            if (
                ntype == Notification.Type.SIGNUP_APPROVED
                and shift is not None
                and shift.status == Shift.Status.PUBLISHED
                and shift.event.status == Event.Status.PUBLISHED
            ):
                return reverse('shifts:volunteer_shift_detail', kwargs={'shift_id': shift.id}), None
            return reverse('shifts:volunteer_schedule'), None
        if actor.role == User.Role.ZONE_LEAD:
            if shift is None:
                return reverse('core:zone_lead_dashboard'), 'That shift is no longer available.'
            if shift.zone.zone_lead_id != actor.id:
                raise PermissionDenied('You are no longer the Zone Lead for that shift.')
            return reverse('shifts:zone_lead_shift_detail', kwargs={'shift_id': shift.id}), None
        if actor.role == User.Role.ADMIN or (
            actor.role == User.Role.ORGANIZER and shift is not None and shift.event.organizer_id == actor.id
        ):
            if shift is not None:
                return reverse('shifts:shift_detail', kwargs={'shift_id': shift.id}), None
            return reverse('core:dashboard'), None
        raise PermissionDenied('You do not have permission to view that signup alert.')

    if ntype == Notification.Type.ANNOUNCEMENT_PUBLISHED:
        announcement = notification.announcement
        if announcement is None:
            fallback = (
                reverse('events:volunteer_announcements')
                if actor.role == User.Role.VOLUNTEER
                else reverse('events:organizer_announcement_list')
                if actor.role == User.Role.ORGANIZER
                else reverse('events:admin_announcement_list')
                if actor.role == User.Role.ADMIN
                else reverse('events:zone_lead_announcements')
            )
            return fallback, 'That announcement is no longer available.'

        event = announcement.event
        if actor.role == User.Role.ORGANIZER and event is not None and event.organizer_id != actor.id:
            raise PermissionDenied('You do not have permission to view announcements for another organizer event.')
        if actor.role == User.Role.ZONE_LEAD and event is not None:
            if not Zone.objects.filter(event=event, zone_lead=actor).exists():
                # The Zone Lead has been reassigned away from this event, so the
                # announcement is no longer visible to them. Send them to their
                # own announcements list instead of a 403, without exposing the
                # stale announcement content.
                return reverse('events:zone_lead_announcements'), 'That announcement is no longer available.'
        if event is not None and event.status != Event.Status.PUBLISHED:
            # The announcement's event is no longer published. Keep the
            # informational fallback on the role's announcements list without
            # exposing the stale announcement content.
            fallback = (
                reverse('events:volunteer_announcements')
                if actor.role == User.Role.VOLUNTEER
                else reverse('events:organizer_announcement_list')
                if actor.role == User.Role.ORGANIZER
                else reverse('events:admin_announcement_list')
                if actor.role == User.Role.ADMIN
                else reverse('events:zone_lead_announcements')
            )
            return fallback, 'That announcement is no longer available.'

        info_msg = None if announcement.is_active else 'This announcement has been deactivated.'
        if actor.role == User.Role.VOLUNTEER:
            return reverse('events:volunteer_announcements'), info_msg
        if actor.role == User.Role.ORGANIZER:
            return reverse('events:organizer_announcement_list'), info_msg
        if actor.role == User.Role.ADMIN:
            return reverse('events:admin_announcement_list'), info_msg
        if actor.role == User.Role.ZONE_LEAD:
            return reverse('events:zone_lead_announcements'), info_msg
        raise PermissionDenied('Unable to open announcement.')

    if ntype in {
        Notification.Type.SHIFT_APPLICATION_RESTRICTED,
        Notification.Type.SHIFT_APPLICATION_RESTRICTION_ACKNOWLEDGEMENT_REQUIRED,
        Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
    }:
        restriction = (
            ShiftApplicationRestriction.objects.filter(signup_id=notification.signup_id).first()
            if notification.signup_id
            else None
        )
        if restriction is None or restriction.shift is None:
            return reverse('core:notification_centre'), 'That application restriction is no longer available.'
        shift = restriction.shift
        if ntype == Notification.Type.SHIFT_APPLICATION_RESTRICTION_ACKNOWLEDGEMENT_REQUIRED:
            from shifts.services import get_required_restriction_ack_recipient

            required = get_required_restriction_ack_recipient(restriction=restriction)
            if required is None or actor.id != required.id:
                raise PermissionDenied('You may only open the acknowledgement for the required recipient.')
            if is_admin(actor):
                return reverse('shifts:admin_acknowledge_application_restriction', args=[restriction.id]), None
            if shift.zone is None or shift.zone.zone_lead_id != actor.id:
                raise PermissionDenied('You are not the assigned Zone Lead for that shift.')
            return reverse('shifts:zone_lead_acknowledge_application_restriction', args=[restriction.id]), None
        if actor.role == User.Role.ZONE_LEAD:
            if shift.zone is None or shift.zone.zone_lead_id != actor.id:
                raise PermissionDenied('You are not the assigned Zone Lead for that shift.')
            return reverse('shifts:zone_lead_shift_detail', args=[shift.id]), None
        if is_event_organizer(actor, shift.event):
            return reverse('shifts:shift_detail', args=[shift.id]), None
        raise PermissionDenied('You do not have permission to open that application restriction.')

    if ntype == Notification.Type.SECURITY_ALERT:
        if notification.resolved_reason == 'security_delete_blocked':
            return reverse('accounts:profile'), None
        return reverse('accounts:profile'), None

    return reverse('core:notification_centre'), None
