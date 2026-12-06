"""Transactional domain services for Shift management, Signups, Attendance, and Notifications.

Canonical global lock order across all event/zone/shift/signup workflows:
    Event -> Zone (by id) -> User (by id) -> Shift (by id) -> Signup (by id) -> Notification (by id)
"""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import User
from audit.services import record_audit_log, record_failed_audit_log
from core.formatting import format_shift_clock, format_shift_moment, format_shift_window
from core.idempotency import claim_submission, is_well_formed_submission_token
from core.locks import maintenance_write_transaction
from core.permissions import (
    assert_verified_volunteer,
    is_admin,
    is_event_organizer,
    is_volunteer,
    is_zone_lead,
)
from events.models import Announcement, Event, Zone
from shifts.models import (
    Attendance,
    Notification,
    Shift,
    ShiftApplicationRestriction,
    ShiftRestrictionAcknowledgement,
    ShiftCompletionReport,
    ShiftCompletionReportReview,
    ShiftCompletionReportRevision,
    ShiftTask,
    ShiftTaskCollaborator,
    Signup,
    TaskSubmission,
)


def _serialize_shift(shift: Shift) -> dict:
    return {
        'id': shift.id,
        'event_id': shift.event_id,
        'zone_id': shift.zone_id,
        'title': shift.title,
        'start_time': shift.start_time.isoformat() if shift.start_time else None,
        'end_time': shift.end_time.isoformat() if shift.end_time else None,
        'capacity': shift.capacity,
        'status': shift.status,
        'cancelled_by_id': shift.cancelled_by_id,
        'cancellation_reason': shift.cancellation_reason,
    }


def _serialize_signup(signup: Signup, *, extra: dict | None = None) -> dict:
    payload = {
        'id': signup.id,
        'volunteer_id': signup.volunteer_id,
        'shift_id': signup.shift_id,
        'status': signup.status,
        'reviewed_by_id': signup.reviewed_by_id,
        'reviewed_at': signup.reviewed_at.isoformat() if signup.reviewed_at else None,
        'rejection_reason': signup.rejection_reason,
        'cancelled_by_id': signup.cancelled_by_id,
        'cancelled_at': signup.cancelled_at.isoformat() if signup.cancelled_at else None,
        'cancellation_reason': signup.cancellation_reason,
        'cancellation_type': signup.cancellation_type,
    }
    if extra:
        payload.update(extra)
    return payload


def _serialize_attendance(attendance: Attendance, *, is_override: bool = False) -> dict:
    return {
        'id': attendance.id,
        'signup_id': attendance.signup_id,
        'volunteer_id': attendance.signup.volunteer_id if attendance.signup_id else None,
        'shift_id': attendance.signup.shift_id if attendance.signup_id else None,
        'status': attendance.status,
        'check_in_time': attendance.check_in_time.isoformat() if attendance.check_in_time else None,
        'recorded_by_id': attendance.recorded_by_id,
        'is_admin_override': is_override,
    }


def _serialize_task(task: ShiftTask) -> dict:
    return {
        'id': task.id,
        'shift_id': task.shift_id,
        'title': task.title,
        'is_required': task.is_required,
        'primary_assignee_id': task.primary_assignee_id,
        'needs_reassignment': task.needs_reassignment,
        'deadline': task.deadline.isoformat() if task.deadline else None,
        'status': task.status,
        'verification_method': task.verification_method,
        'verified_by_id': task.verified_by_id,
        'verified_at': task.verified_at.isoformat() if task.verified_at else None,
        'verification_remarks': task.verification_remarks,
        'rework_reason': task.rework_reason,
    }


def _build_signup_notification_copy(*, event: Event, zone: Zone, shift: Shift) -> tuple[str, str]:
    """Build privacy-safe operational notification text with zero volunteer PII or username."""
    title = f'Pending Signup Request: {shift.title}'[:200]
    message = (
        f'A new signup request is awaiting review for shift "{shift.title}" '
        f'({format_shift_moment(shift.start_time)} IST) in zone "{zone.name}" '
        f'for event "{event.title}".'
    )
    return title, message


def _format_local_clock(dt) -> str:
    """Format an aware datetime's 12-hour clock in the application timezone (IST)."""
    return format_shift_clock(dt)


def _format_local_window(start_dt, end_dt) -> str:
    """Format a start/end window in the application timezone (IST)."""
    return format_shift_window(start_dt, end_dt)


def _collect_shift_schedule_changes(
    *,
    prev_start,
    prev_end,
    prev_zone_id: int,
    prev_zone_name: str,
    prev_capacity: int,
    new_shift: Shift,
) -> list[str]:
    """Build human-readable descriptions of meaningful schedule changes from DB state."""
    changes: list[str] = []
    prev_start_ist = timezone.localtime(prev_start)
    prev_end_ist = timezone.localtime(prev_end)
    new_start_ist = timezone.localtime(new_shift.start_time)
    new_end_ist = timezone.localtime(new_shift.end_time)

    if prev_start != new_shift.start_time or prev_end != new_shift.end_time:
        prev_window = _format_local_window(prev_start_ist, prev_end_ist)
        new_window = _format_local_window(new_start_ist, new_end_ist)
        date_changed = (
            prev_start_ist.date() != new_start_ist.date()
            or prev_end_ist.date() != new_end_ist.date()
        )
        label = 'Shift date and timing changed' if date_changed else 'Shift timing changed'
        changes.append(f'{label} from {prev_window} to {new_window} IST.')

    if prev_zone_id != new_shift.zone_id:
        changes.append(f'Shift zone changed from "{prev_zone_name}" to "{new_shift.zone.name}".')

    if prev_capacity != new_shift.capacity:
        changes.append(
            f'Shift capacity changed from {prev_capacity} to {new_shift.capacity} volunteers.'
        )

    return changes


def dispatch_shift_schedule_change_notifications(
    *,
    locked_shift: Shift,
    locked_event: Event,
    change_summary_lines: list[str],
    audit_log,
    changed_at=None,
    is_location_change: bool = False,
) -> list[Notification]:
    """Create idempotent schedule-change Notifications for active CONFIRMED/PENDING volunteers.

    Caller must run inside ``maintenance_write_transaction()`` holding locks on
    ``Event -> Zone -> Shift`` before locking eligible ``Signup`` rows.
    """
    if not change_summary_lines:
        return []
    if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status != Event.Status.PUBLISHED:
        return []
    if audit_log is None or getattr(audit_log, 'pk', None) is None:
        raise ValidationError('Schedule-change notifications require a persisted source AuditLog.')

    current_ts = changed_at or timezone.now()
    changed_at_ist = timezone.localtime(current_ts)

    eligible_signups = list(
        Signup.objects.select_for_update(of=('self',))
        .select_related('volunteer')
        .filter(
            shift=locked_shift,
            status__in=[Signup.Status.CONFIRMED, Signup.Status.PENDING],
            volunteer__is_active=True,
            volunteer__role=User.Role.VOLUNTEER,
        )
        .order_by('id')
    )
    if not eligible_signups:
        return []

    prefix = 'Event Location Updated' if is_location_change else 'Shift Schedule Updated'
    title = f'{prefix}: {locked_shift.title}'[:200]
    changes_text = ' '.join(change_summary_lines)
    message = (
        f'Event: "{locked_event.title}" · Shift: "{locked_shift.title}" '
        f'(Zone: "{locked_shift.zone.name}", Event Location: "{locked_event.location}"). '
        f'{changes_text} '
        f'Changed on {changed_at_ist:%Y-%m-%d %H:%M:%S} IST.'
    )

    created: list[Notification] = []
    seen_recipient_ids: set[int] = set()
    for signup in eligible_signups:
        recipient_id = signup.volunteer_id
        if recipient_id in seen_recipient_ids:
            continue
        seen_recipient_ids.add(recipient_id)

        if Notification.objects.filter(
            recipient_id=recipient_id,
            shift=locked_shift,
            source_audit_log=audit_log,
        ).exists():
            continue

        try:
            with transaction.atomic():
                notif = Notification.objects.create(
                    recipient_id=recipient_id,
                    signup=None,
                    shift=locked_shift,
                    source_audit_log=audit_log,
                    notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
                    title=title,
                    message=message,
                    is_read=False,
                    read_at=None,
                    is_actionable=False,
                    resolved_at=None,
                    resolved_reason='',
                    last_notified_at=current_ts,
                )
                created.append(notif)
        except IntegrityError:
            # Concurrent/replayed execution for the same (recipient, shift, source_audit_log).
            continue

    return created


def notify_event_location_changed(
    *,
    locked_event: Event,
    previous_location: str,
    audit_log,
    changed_at=None,
) -> list[Notification]:
    """Notify eligible volunteers on PUBLISHED shifts when a PUBLISHED Event's location changes.

    Caller must run inside ``maintenance_write_transaction()`` with ``locked_event`` locked.
    Acquires downstream locks in canonical order: Zone -> Shift -> Signup -> Notification.
    """
    if locked_event.status != Event.Status.PUBLISHED:
        return []
    if locked_event.location == previous_location:
        return []

    list(
        Zone.objects.select_for_update(of=('self',))
        .filter(event=locked_event)
        .order_by('id')
    )
    published_shifts = list(
        Shift.objects.select_for_update(of=('self',))
        .select_related('zone')
        .filter(event=locked_event, status=Shift.Status.PUBLISHED)
        .order_by('id')
    )
    if not published_shifts:
        return []

    change_lines = [
        f'Event location changed from "{previous_location}" to "{locked_event.location}".'
    ]
    all_created: list[Notification] = []
    for shift in published_shifts:
        all_created.extend(
            dispatch_shift_schedule_change_notifications(
                locked_shift=shift,
                locked_event=locked_event,
                change_summary_lines=change_lines,
                audit_log=audit_log,
                changed_at=changed_at,
                is_location_change=True,
            )
        )
    return all_created


def resolve_signup_notifications(
    *,
    signup_ids: list[int],
    reason: str,
    exclude_recipient_id: int | None = None,
    mark_read_for_actor_id: int | None = None,
    now=None,
) -> int:
    """Resolve active actionable notifications for the given signup IDs under caller locks."""
    if not signup_ids:
        return 0

    resolved_ts = now or timezone.now()
    qs = Notification.objects.select_for_update().filter(
        signup_id__in=signup_ids,
        notification_type=Notification.Type.SIGNUP_REQUESTED,
        is_actionable=True,
    ).order_by('id')
    if exclude_recipient_id is not None:
        qs = qs.exclude(recipient_id=exclude_recipient_id)

    updated_count = 0
    cleaned_reason = (reason or '').strip()[:255]
    for notif in qs:
        notif.is_actionable = False
        notif.resolved_at = resolved_ts
        notif.resolved_reason = cleaned_reason
        if mark_read_for_actor_id is not None and notif.recipient_id == mark_read_for_actor_id:
            if not notif.is_read:
                notif.is_read = True
                notif.read_at = resolved_ts
        notif.save()
        updated_count += 1
    return updated_count


def upsert_signup_notification(
    *,
    signup: Signup,
    shift: Shift,
    zone: Zone,
    event: Event,
    now=None,
) -> Notification | None:
    """Create or reactivate the Zone Lead notification for an eligible PENDING signup.

    Caller must hold upstream locks (Event -> Zone -> ... -> Signup).
    Never creates duplicates; reactivates previously resolved rows when the same
    Zone Lead is reassigned while the signup remains PENDING.
    """
    current_ts = now or timezone.now()
    if (
        signup.status != Signup.Status.PENDING
        or shift.status != Shift.Status.PUBLISHED
        or event.status != Event.Status.PUBLISHED
    ):
        resolve_signup_notifications(
            signup_ids=[signup.id],
            reason='Signup or shift is no longer actionable',
            now=current_ts,
        )
        return None

    recipient = zone.zone_lead if zone.zone_lead_id else None
    if (
        recipient is None
        or not recipient.is_active
        or recipient.role != User.Role.ZONE_LEAD
    ):
        resolve_signup_notifications(
            signup_ids=[signup.id],
            reason='Zone Lead assignment removed',
            now=current_ts,
        )
        return None

    # Deactivate any other recipient's actionable notification for this signup first
    # so the partial unique active constraint stays satisfied.
    resolve_signup_notifications(
        signup_ids=[signup.id],
        reason='Zone Lead reassigned',
        exclude_recipient_id=recipient.id,
        now=current_ts,
    )

    title, message = _build_signup_notification_copy(event=event, zone=zone, shift=shift)
    existing = (
        Notification.objects.select_for_update()
        .filter(
            recipient=recipient,
            signup=signup,
            notification_type=Notification.Type.SIGNUP_REQUESTED,
        )
        .first()
    )
    if existing is not None:
        existing.title = title
        existing.message = message
        existing.is_read = False
        existing.read_at = None
        existing.is_actionable = True
        existing.resolved_at = None
        existing.resolved_reason = ''
        existing.last_notified_at = current_ts
        existing.save()
        return existing

    try:
        with maintenance_write_transaction():
            return Notification.objects.create(
                recipient=recipient,
                signup=signup,
                notification_type=Notification.Type.SIGNUP_REQUESTED,
                title=title,
                message=message,
                is_read=False,
                read_at=None,
                is_actionable=True,
                resolved_at=None,
                resolved_reason='',
                last_notified_at=current_ts,
            )
    except IntegrityError:
        existing = (
            Notification.objects.select_for_update()
            .get(
                recipient=recipient,
                signup=signup,
                notification_type=Notification.Type.SIGNUP_REQUESTED,
            )
        )
        existing.title = title
        existing.message = message
        existing.is_read = False
        existing.read_at = None
        existing.is_actionable = True
        existing.resolved_at = None
        existing.resolved_reason = ''
        existing.last_notified_at = current_ts
        existing.save()
        return existing


def sync_zone_pending_notifications(*, locked_zone: Zone, locked_event: Event, now=None) -> None:
    """Synchronize notifications for all signups in a locked Zone following Event/Zone changes.

    Lock progression inside: Shift (by id) -> Signup (by id) -> Notification (by id).
    Caller must already hold Event and Zone locks.
    """
    current_ts = now or timezone.now()
    locked_shifts = list(
        Shift.objects.select_for_update(of=('self',))
        .filter(zone=locked_zone)
        .order_by('id')
    )
    if not locked_shifts:
        return

    shift_by_id = {s.id: s for s in locked_shifts}
    zone_signups = list(
        Signup.objects.select_for_update(of=('self',))
        .filter(shift_id__in=shift_by_id.keys())
        .order_by('id')
    )
    if not zone_signups:
        return

    if locked_event.status != Event.Status.PUBLISHED:
        resolve_signup_notifications(
            signup_ids=[s.id for s in zone_signups],
            reason=f'Event status changed to {locked_event.get_status_display()}',
            now=current_ts,
        )
        return

    lead = locked_zone.zone_lead if locked_zone.zone_lead_id else None
    if lead is None or not lead.is_active or lead.role != User.Role.ZONE_LEAD:
        resolve_signup_notifications(
            signup_ids=[s.id for s in zone_signups],
            reason='Zone Lead assignment removed',
            now=current_ts,
        )
        return

    eligible_signups = []
    ineligible_ids = []
    for signup in zone_signups:
        shift = shift_by_id[signup.shift_id]
        if signup.status == Signup.Status.PENDING and shift.status == Shift.Status.PUBLISHED:
            eligible_signups.append((signup, shift))
        else:
            ineligible_ids.append(signup.id)

    if ineligible_ids:
        resolve_signup_notifications(
            signup_ids=ineligible_ids,
            reason='Signup or shift is no longer actionable',
            now=current_ts,
        )

    for signup, shift in eligible_signups:
        upsert_signup_notification(
            signup=signup,
            shift=shift,
            zone=locked_zone,
            event=locked_event,
            now=current_ts,
        )


def assert_shift_can_confirm(*, locked_shift: Shift, locked_volunteer: User) -> None:
    """Verify capacity and non-overlapping CONFIRMED schedule constraints under row locks.

    Callers must acquire locks in canonical order before calling.
    Adjacent shifts (where existing.end_time == target.start_time or vice versa) are allowed.
    """
    if locked_shift.status != Shift.Status.PUBLISHED or locked_shift.event.status != Event.Status.PUBLISHED:
        raise ValidationError('This shift is not currently published and open for participation.')

    confirmed_count = Signup.objects.filter(
        shift=locked_shift,
        status=Signup.Status.CONFIRMED,
    ).count()
    if confirmed_count >= locked_shift.capacity:
        raise ValidationError('This shift is already at full capacity.')

    conflict = (
        Signup.objects.filter(
            volunteer=locked_volunteer,
            status=Signup.Status.CONFIRMED,
        )
        .exclude(shift=locked_shift)
        .filter(
            shift__start_time__lt=locked_shift.end_time,
            shift__end_time__gt=locked_shift.start_time,
        )
        .select_related('shift')
        .first()
    )
    if conflict is not None:
        raise ValidationError(
            f'Schedule conflict: volunteer already has a confirmed overlapping shift ("{conflict.shift.title}").'
        )


SHIFT_CREATE_SUBMISSION_SCOPE = 'shift-create'


def create_shift(*, actor: User, event: Event, data: dict) -> Shift:
    """Create a Shift under an Event and same-Event Zone with audit logging.

    Callers that must make one rendered form create at most one Shift should use
    ``create_shift_from_submission``, which claims a single-use token before
    calling this function. Shift names and details are never unique.
    """
    if not is_event_organizer(actor, event):
        raise PermissionDenied('You do not have permission to create shifts for this event.')

    zone = data['zone']
    if zone.event_id != event.id:
        raise ValidationError({'zone': 'Shift zone must belong to the same event as the shift.'})

    initial_status = data.get('status', Shift.Status.DRAFT)
    if initial_status not in (Shift.Status.DRAFT, Shift.Status.PUBLISHED):
        raise ValidationError({'status': 'New shifts may only start as DRAFT or PUBLISHED.'})

    with maintenance_write_transaction():
        shift = Shift.objects.create(
            event=event,
            zone=zone,
            title=data['title'],
            description=data.get('description', ''),
            start_time=data['start_time'],
            end_time=data['end_time'],
            capacity=data['capacity'],
            status=initial_status,
            created_by=actor,
        )
        audit_entry = record_audit_log(
            actor=actor,
            action='SHIFT_CREATED',
            entity_type='Shift',
            entity_id=shift.id,
            previous_state=None,
            new_state=_serialize_shift(shift),
        )
        if shift.status == Shift.Status.PUBLISHED and event.status == Event.Status.PUBLISHED:
            from shifts.notification_services import notify_shift_created

            notify_shift_created(
                locked_shift=shift,
                locked_zone=zone,
                locked_event=event,
                actor=actor,
                audit_log=audit_entry,
            )
        return shift


def create_shift_from_submission(
    *, actor: User, event: Event, data: dict, token: str
) -> tuple[Shift, bool]:
    """Create at most one Shift per rendered Create Shift form.

    Returns ``(shift, created)``. ``created`` is ``False`` when the submitted
    token was already consumed: the repeated request is a retry of a submission
    that already succeeded, so it resolves to that Shift instead of creating,
    auditing or notifying a second time.

    A submission that fails validation rolls back the claim with it, so the same
    form can be corrected and resubmitted. Distinct renders always carry distinct
    tokens, so genuinely separate shifts are never merged, even when every field
    including the title is identical.
    """
    if not is_event_organizer(actor, event):
        raise PermissionDenied('You do not have permission to create shifts for this event.')
    if not is_well_formed_submission_token(token):
        raise ValidationError(
            'This form is no longer valid. Please reload the Create Shift form and submit again.'
        )

    with maintenance_write_transaction():
        claim, existing_claim = claim_submission(
            scope=SHIFT_CREATE_SUBMISSION_SCOPE,
            actor=actor,
            token=token,
        )
        if claim is None:
            shift = None
            if existing_claim is not None and existing_claim.entity_id:
                shift = Shift.objects.filter(
                    pk=existing_claim.entity_id,
                    event=event,
                    created_by=actor,
                ).first()
            if shift is None:
                raise ValidationError(
                    'This form was already submitted. Please reopen the Create Shift form to create another shift.'
                )
            return shift, False

        shift = create_shift(actor=actor, event=event, data=data)
        claim.entity_id = shift.id
        claim.save(update_fields=['entity_id'])
        return shift, True


def update_shift(*, actor: User, shift: Shift, data: dict) -> Shift:
    """Edit a non-cancelled Shift while protecting capacity and syncing Zone Lead notifications.

    Lock order: Event -> Zone(s ordered by id) -> Shift -> Signup(by id) -> Notification(by id).
    """
    if not is_event_organizer(actor, shift.event):
        raise PermissionDenied('You do not have permission to edit this shift.')

    if shift.status == Shift.Status.CANCELLED:
        raise ValidationError('Cancelled shifts cannot be edited.')

    target_zone = data['zone']
    if target_zone.event_id != shift.event_id:
        raise ValidationError({'zone': 'Shift zone must belong to the same event as the shift.'})

    now = timezone.now()
    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=shift.event_id)
        previous_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=shift.pk)
        zone_ids = sorted({previous_zone_id, target_zone.id})
        locked_zones = {
            z.id: z
            for z in Zone.objects.select_for_update(of=('self',))
            .select_related('zone_lead')
            .filter(pk__in=zone_ids)
            .order_by('id')
        }
        locked = Shift.objects.select_for_update(of=('self',)).select_related('zone').get(pk=shift.pk)

        if locked.status == Shift.Status.CANCELLED:
            raise ValidationError('Cancelled shifts cannot be edited.')

        has_attendance = Attendance.objects.filter(signup__shift=locked).exists()
        has_ended = locked.end_time is not None and now >= locked.end_time
        if has_attendance or has_ended:
            reason = (
                'once attendance has been recorded for this shift'
                if has_attendance
                else 'after the shift has ended'
            )
            field_errors = {}
            if target_zone.id != locked.zone_id:
                field_errors['zone'] = f'Shift zone cannot be changed {reason}.'
            if data['start_time'] != locked.start_time:
                field_errors['start_time'] = f'Shift start time cannot be changed {reason}.'
            if data['end_time'] != locked.end_time:
                field_errors['end_time'] = f'Shift end time cannot be changed {reason}.'
            if field_errors:
                raise ValidationError(field_errors)

        confirmed_count = Signup.objects.filter(
            shift=locked,
            status=Signup.Status.CONFIRMED,
        ).count()
        if data['capacity'] < confirmed_count:
            raise ValidationError(
                {
                    'capacity': (
                        f'Capacity cannot be reduced below {confirmed_count} '
                        'because that many volunteers are already confirmed.'
                    )
                }
            )

        previous = _serialize_shift(locked)
        prev_start = locked.start_time
        prev_end = locked.end_time
        prev_zone = locked_zones[previous_zone_id]
        prev_capacity = locked.capacity

        new_zone = locked_zones[target_zone.id]
        locked.zone = new_zone
        locked.title = data['title']
        locked.description = data.get('description', '')
        locked.start_time = data['start_time']
        locked.end_time = data['end_time']
        locked.capacity = data['capacity']
        locked.save()
        audit_entry = record_audit_log(
            actor=actor,
            action='SHIFT_UPDATED',
            entity_type='Shift',
            entity_id=locked.id,
            previous_state=previous,
            new_state=_serialize_shift(locked),
        )

        # Synchronize notifications if shift zone or timing/title changed for PENDING signups
        pending_signups = list(
            Signup.objects.select_for_update(of=('self',))
            .filter(shift=locked, status=Signup.Status.PENDING)
            .order_by('id')
        )
        if pending_signups:
            if previous_zone_id != new_zone.id:
                resolve_signup_notifications(
                    signup_ids=[s.id for s in pending_signups],
                    reason='Shift reassigned to another zone',
                    now=now,
                )
            for pending in pending_signups:
                upsert_signup_notification(
                    signup=pending,
                    shift=locked,
                    zone=new_zone,
                    event=locked_event,
                    now=now,
                )

        schedule_changes = _collect_shift_schedule_changes(
            prev_start=prev_start,
            prev_end=prev_end,
            prev_zone_id=prev_zone.id,
            prev_zone_name=prev_zone.name,
            prev_capacity=prev_capacity,
            new_shift=locked,
        )
        if schedule_changes:
            dispatch_shift_schedule_change_notifications(
                locked_shift=locked,
                locked_event=locked_event,
                change_summary_lines=schedule_changes,
                audit_log=audit_entry,
                changed_at=now,
            )
            if locked.status == Shift.Status.PUBLISHED and locked_event.status == Event.Status.PUBLISHED:
                from shifts.notification_services import _create_dedup_notification

                zone_lead_ids: set[int] = set()
                if new_zone.zone_lead_id:
                    zone_lead_ids.add(new_zone.zone_lead_id)
                if prev_zone.zone_lead_id and prev_zone.id != new_zone.id:
                    zone_lead_ids.add(prev_zone.zone_lead_id)
                zone_lead_ids.discard(actor.id)
                if zone_lead_ids:
                    eligible_lead_ids = User.objects.filter(
                        id__in=zone_lead_ids,
                        is_active=True,
                        is_deleted=False,
                        role=User.Role.ZONE_LEAD,
                    ).values_list('id', flat=True)
                    changes_text = ' '.join(schedule_changes)
                    for lead_id in eligible_lead_ids:
                        _create_dedup_notification(
                            recipient_id=lead_id,
                            notification_type=Notification.Type.SHIFT_SCHEDULE_CHANGED,
                            title=f'Shift Schedule Updated: {locked.title}',
                            message=(
                                f'Event: "{locked_event.title}" · Shift: "{locked.title}" '
                                f'(Zone: "{new_zone.name}"). {changes_text}'
                            ),
                            event_id=locked_event.id,
                            shift_id=locked.id,
                            source_audit_log_id=audit_entry.id,
                            is_actionable=False,
                            now=now,
                        )

        return locked


def publish_shift(*, actor: User, shift: Shift) -> Shift:
    """Publish a DRAFT Shift atomically and sync any eligible notifications."""
    if not is_event_organizer(actor, shift.event):
        raise PermissionDenied('You do not have permission to publish this shift.')

    now = timezone.now()
    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=shift.event_id)
        current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=shift.pk)
        locked_zone = (
            Zone.objects.select_for_update(of=('self',))
            .select_related('zone_lead')
            .get(pk=current_zone_id)
        )
        locked = Shift.objects.select_for_update(of=('self',)).get(pk=shift.pk)
        if locked.status == Shift.Status.CANCELLED:
            raise ValidationError('Cancelled shifts cannot be published.')
        if locked.status == Shift.Status.PUBLISHED:
            return locked
        previous = _serialize_shift(locked)
        locked.status = Shift.Status.PUBLISHED
        locked.save()
        audit_entry = record_audit_log(
            actor=actor,
            action='SHIFT_PUBLISHED',
            entity_type='Shift',
            entity_id=locked.id,
            previous_state=previous,
            new_state=_serialize_shift(locked),
        )
        pending_signups = list(
            Signup.objects.select_for_update(of=('self',))
            .filter(shift=locked, status=Signup.Status.PENDING)
            .order_by('id')
        )
        for pending in pending_signups:
            upsert_signup_notification(
                signup=pending,
                shift=locked,
                zone=locked_zone,
                event=locked_event,
                now=now,
            )
        from shifts.notification_services import notify_shift_created

        notify_shift_created(
            locked_shift=locked,
            locked_zone=locked_zone,
            locked_event=locked_event,
            actor=actor,
            audit_log=audit_entry,
            now=now,
        )
        return locked


def cancel_shift(*, actor: User, shift: Shift, reason: str) -> Shift:
    """Cancel a Shift with mandatory reason, cascading active signups, resolving notifications, and creating an announcement.

    Lock order: Shift -> Signup(by id) -> Notification(by id).
    """
    if not is_event_organizer(actor, shift.event):
        raise PermissionDenied('You do not have permission to cancel this shift.')

    cleaned_reason = (reason or '').strip()
    if not cleaned_reason:
        raise ValidationError({'cancellation_reason': 'A non-empty cancellation reason is required.'})

    now = timezone.now()
    with maintenance_write_transaction():
        Event.objects.select_for_update().get(pk=shift.event_id)
        current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=shift.pk)
        Zone.objects.select_for_update(of=('self',)).get(pk=current_zone_id)
        locked = (
            Shift.objects.select_for_update(of=('self',))
            .select_related('event', 'zone')
            .get(pk=shift.pk)
        )
        if locked.status == Shift.Status.CANCELLED:
            raise ValidationError('This shift is already cancelled.')
        if Attendance.objects.filter(signup__shift=locked).exists():
            raise ValidationError('Shifts with recorded attendance cannot be cancelled.')

        active_signups = list(
            Signup.objects.select_for_update(of=('self',))
            .filter(
                shift=locked,
                status__in=[Signup.Status.PENDING, Signup.Status.CONFIRMED],
            )
            .order_by('id')
        )

        previous_shift = _serialize_shift(locked)
        locked.status = Shift.Status.CANCELLED
        locked.cancelled_by = actor
        locked.cancelled_at = now
        locked.cancellation_reason = cleaned_reason
        locked.save()
        shift_cancel_audit = record_audit_log(
            actor=actor,
            action='SHIFT_CANCELLED',
            entity_type='Shift',
            entity_id=locked.id,
            previous_state=previous_shift,
            new_state=_serialize_shift(locked),
            reason=cleaned_reason,
        )

        affected_volunteer_ids = [s.volunteer_id for s in active_signups]
        for signup in active_signups:
            previous_signup = _serialize_signup(signup)
            signup.status = Signup.Status.CANCELLED
            signup.cancelled_by = actor
            signup.cancelled_at = now
            signup.cancellation_reason = cleaned_reason
            signup.cancellation_type = Signup.CancellationType.SHIFT_CANCELLED
            signup.save()
            record_audit_log(
                actor=actor,
                action='SIGNUP_CANCELLED_BY_SHIFT',
                entity_type='Signup',
                entity_id=signup.id,
                previous_state=previous_signup,
                new_state=_serialize_signup(signup),
                reason=cleaned_reason,
            )

        if active_signups:
            resolve_signup_notifications(
                signup_ids=[s.id for s in active_signups],
                reason='Shift cancelled',
                now=now,
            )

        announcement = Announcement.objects.create(
            title=f'Shift Cancelled: {locked.title}',
            message=(
                f'The shift "{locked.title}" in zone "{locked.zone.name}" '
                f'({format_shift_moment(locked.start_time)} IST) for event "{locked.event.title}" '
                f'has been cancelled. Reason: {cleaned_reason}'
            ),
            event=locked.event,
            priority=Announcement.Priority.IMPORTANT,
            is_system_generated=True,
            created_by=actor,
            is_active=True,
        )
        record_audit_log(
            actor=actor,
            action='ANNOUNCEMENT_CREATED',
            entity_type='Announcement',
            entity_id=announcement.id,
            previous_state=None,
            new_state={
                'id': announcement.id,
                'event_id': announcement.event_id,
                'title': announcement.title,
                'is_system_generated': True,
            },
            reason=cleaned_reason,
        )
        from shifts.notification_services import notify_shift_cancelled

        notify_shift_cancelled(
            locked_shift=locked,
            locked_zone=locked.zone,
            locked_event=locked.event,
            affected_volunteer_ids=affected_volunteer_ids,
            actor=actor,
            audit_log=shift_cancel_audit,
            reason=cleaned_reason,
            now=now,
        )
        return locked


def _detach_volunteer_from_shift_tasks(
    *,
    locked_shift: Shift,
    locked_zone: Zone,
    volunteer: User,
    actor: User,
    reason: str,
    now=None,
) -> None:
    """Safely detach a cancelled CONFIRMED volunteer from ShiftTasks under caller locks."""
    current_ts = now or timezone.now()
    locked_tasks = list(
        ShiftTask.objects.select_for_update(of=('self',))
        .filter(shift=locked_shift)
        .order_by('id')
    )
    if not locked_tasks:
        return

    collab_links = list(
        ShiftTaskCollaborator.objects.select_for_update()
        .filter(task__in=locked_tasks, volunteer=volunteer)
        .order_by('id')
    )
    for link in collab_links:
        task_id = link.task_id
        link.delete()
        record_audit_log(
            actor=actor,
            action='TASK_COLLABORATOR_REMOVED_BY_SIGNUP_CANCEL',
            entity_type='ShiftTask',
            entity_id=task_id,
            previous_state={'removed_collaborator_id': volunteer.id},
            new_state={'removed_collaborator_id': None},
            reason=reason,
        )

    for task in locked_tasks:
        if task.primary_assignee_id == volunteer.id:
            previous_task = _serialize_task(task)
            pending_subs = list(
                TaskSubmission.objects.select_for_update()
                .filter(task=task, decision=TaskSubmission.Decision.PENDING_REVIEW)
                .order_by('id')
            )
            closed_sub_ids: list[int] = []
            cancel_note = (
                f'Primary volunteer signup cancelled before verification: {reason}'
                if reason
                else 'Primary volunteer signup cancelled before verification.'
            )
            for sub in pending_subs:
                # Finalize orphaned PENDING_REVIEW submission immutably as REJECTED without
                # altering author, submission_number, payload, or creation timestamp.
                sub.decision = TaskSubmission.Decision.REJECTED
                sub.reviewed_by = actor
                sub.reviewed_at = current_ts
                sub.decision_remarks = cancel_note
                sub.save()
                closed_sub_ids.append(sub.id)

            task.primary_assignee = None
            task.needs_reassignment = True
            if task.status == ShiftTask.Status.AWAITING_VERIFICATION:
                task.status = ShiftTask.Status.PENDING
            task.updated_by = actor
            task.save()
            new_task_state = _serialize_task(task)
            if closed_sub_ids:
                new_task_state['closed_pending_submission_ids'] = closed_sub_ids
            record_audit_log(
                actor=actor,
                action='TASK_PRIMARY_UNASSIGNED_BY_SIGNUP_CANCEL',
                entity_type='ShiftTask',
                entity_id=task.id,
                previous_state=previous_task,
                new_state=new_task_state,
                reason=reason,
            )
            Announcement.objects.create(
                title=f'Task Reassignment Needed: {task.title}',
                message=(
                    f'Primary volunteer @{volunteer.username} was removed from shift '
                    f'"{locked_shift.title}" in zone "{locked_zone.name}". '
                    f'Task "{task.title}" now requires primary assignee reassignment.'
                ),
                event=locked_shift.event,
                priority=Announcement.Priority.IMPORTANT,
                is_system_generated=True,
                created_by=actor,
                is_active=True,
            )


def _serialize_shift_application_restriction(
    restriction: ShiftApplicationRestriction,
) -> dict:
    return {
        'id': restriction.id,
        'volunteer_id': restriction.volunteer_id,
        'shift_id': restriction.shift_id,
        'signup_id': restriction.signup_id,
        'decision_maker_id': restriction.decision_maker_id,
        'rejection_reason': restriction.rejection_reason,
        'active': restriction.active,
        'created_at': restriction.created_at.isoformat() if restriction.created_at else None,
        'removed_at': restriction.removed_at.isoformat() if restriction.removed_at else None,
        'removed_by_id': restriction.removed_by_id,
        'reversal_reason': restriction.reversal_reason,
    }


def get_required_restriction_ack_recipient(
    *,
    restriction: ShiftApplicationRestriction,
) -> User | None:
    """Return the user required to acknowledge the given restriction decision.

    Admin decisions require the assigned Zone Lead to acknowledge.
    Zone Lead decisions require an Admin to acknowledge.
    """
    if is_admin(restriction.decision_maker):
        zone = restriction.shift.zone
        if zone is not None and zone.zone_lead_id:
            return zone.zone_lead
        return None
    admin = (
        User.objects.filter(role=User.Role.ADMIN, is_active=True, is_deleted=False)
        .order_by('id')
        .first()
    )
    return admin


def create_shift_application_restriction(
    *,
    actor: User,
    locked_signup: Signup,
    locked_shift: Shift,
    locked_event: Event,
    locked_zone: Zone,
) -> ShiftApplicationRestriction:
    """Create a shift-scoped application restriction for a REJECTED signup.

    Caller must hold upstream locks (Event -> Zone -> User -> Shift -> Signup).
    Creates the restriction, the required reciprocal acknowledgement record,
    an audit entry, and the counterpart/Organizer notifications.
    """
    now = timezone.now()
    restriction = ShiftApplicationRestriction.objects.create(
        volunteer=locked_signup.volunteer,
        shift=locked_shift,
        signup=locked_signup,
        decision_maker=actor,
        rejection_reason=locked_signup.rejection_reason,
        active=True,
    )
    required_recipient = get_required_restriction_ack_recipient(restriction=restriction)
    if required_recipient is not None:
        ShiftRestrictionAcknowledgement.objects.create(
            restriction=restriction,
            recipient=required_recipient,
            acknowledged=False,
        )
    restriction_audit = record_audit_log(
        actor=actor,
        action='SHIFT_APPLICATION_RESTRICTION_CREATED',
        entity_type='ShiftApplicationRestriction',
        entity_id=restriction.id,
        previous_state=None,
        new_state=_serialize_shift_application_restriction(restriction),
        reason=locked_signup.rejection_reason,
        details=(
            f'Shift application restriction created for volunteer '
            f'{locked_signup.volunteer.username} and shift "{locked_shift.title}"; '
            f'future applications for this shift are declined.'
        ),
    )
    if required_recipient is not None:
        from shifts.notification_services import notify_signup_decision

        notify_signup_decision(
            locked_signup=locked_signup,
            locked_shift=locked_shift,
            locked_event=locked_event,
            notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_ACKNOWLEDGEMENT_REQUIRED,
            title=f'Shift application restriction requires acknowledgement: {locked_shift.title}'[:200],
            message=(
                f'The volunteer {locked_signup.volunteer.username} was rejected for shift '
                f'"{locked_shift.title}" with a permanent rejection, so future applications by this '
                f'volunteer for this shift are declined until the restriction is removed. '
                f'Please acknowledge this application restriction.'
            ),
            recipient_id=required_recipient.id,
            audit_log=restriction_audit,
            use_signup_fk=True,
            now=now,
        )
    organizer = locked_event.organizer
    if organizer is not None and organizer.is_active and not getattr(organizer, 'is_deleted', False):
        from shifts.notification_services import notify_signup_decision

        notify_signup_decision(
            locked_signup=locked_signup,
            locked_shift=locked_shift,
            locked_event=locked_event,
            notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTED,
            title=f'Shift application restriction applied: {locked_shift.title}'[:200],
            message=(
                f'Future applications by {locked_signup.volunteer.username} for shift '
                f'"{locked_shift.title}" are declined because of a permanent rejection.'
            ),
            recipient_id=organizer.id,
            audit_log=restriction_audit,
            use_signup_fk=True,
            now=now,
        )
    return restriction


def reverse_application_restriction(
    *,
    actor: User,
    restriction: ShiftApplicationRestriction,
    reversal_reason: str = '',
) -> ShiftApplicationRestriction:
    """Remove (deactivate) an active application restriction.

    Authorization: Admin (cross-shift allowed) or the assigned Zone Lead of the
    restriction's shift zone. The original REJECTED signup is never modified.
    """
    if not restriction.active:
        raise ValidationError('This application restriction has already been removed.')
    if not is_admin(actor) and not (
        is_zone_lead(actor) and actor.id == restriction.shift.zone.zone_lead_id
    ):
        raise PermissionDenied(
            'Only an Admin or the assigned Zone Lead for this shift can remove an application restriction.'
        )
    now = timezone.now()
    previous_state = _serialize_shift_application_restriction(restriction)
    cleaned_reversal = (reversal_reason or '').strip()
    restriction.active = False
    restriction.removed_at = now
    restriction.removed_by = actor
    restriction.reversal_reason = cleaned_reversal
    restriction.save()

    audit_entry = record_audit_log(
        actor=actor,
        action='SHIFT_APPLICATION_RESTRICTION_REMOVED',
        entity_type='ShiftApplicationRestriction',
        entity_id=restriction.id,
        previous_state=previous_state,
        new_state=_serialize_shift_application_restriction(restriction),
        reason=cleaned_reversal or 'Application restriction removed',
        details=(
            f'Application restriction for volunteer {restriction.volunteer.username} and shift '
            f'"{restriction.shift.title}" removed by {actor.username}.'
            + (f' Reason: {cleaned_reversal}' if cleaned_reversal else '')
        ),
    )

    locked_signup = restriction.signup
    locked_shift = restriction.shift
    locked_event = locked_shift.event
    targets = set()
    zone = locked_shift.zone
    organizer = locked_event.organizer

    if is_admin(actor):
        # Admin reversal: notify the assigned Zone Lead and the Event Organizer.
        # The acting Admin is NOT notified merely for performing the reversal,
        # but IS included if they independently qualify (zone lead or organizer).
        if zone is not None and zone.zone_lead_id:
            zone_lead = zone.zone_lead
            if (
                zone_lead is not None
                and zone_lead.is_active
                and not getattr(zone_lead, 'is_deleted', False)
            ):
                targets.add(zone_lead)
        if (
            organizer is not None
            and organizer.is_active
            and not getattr(organizer, 'is_deleted', False)
        ):
            targets.add(organizer)
    elif is_zone_lead(actor):
        # Zone Lead reversal: notify an active Admin and the Event Organizer.
        # The acting Zone Lead is NOT notified merely for performing the reversal,
        # but IS included if they independently qualify (admin or organizer).
        admin = (
            User.objects.filter(role=User.Role.ADMIN, is_active=True, is_deleted=False)
            .order_by('id')
            .first()
        )
        if admin is not None:
            targets.add(admin)
        if (
            organizer is not None
            and organizer.is_active
            and not getattr(organizer, 'is_deleted', False)
        ):
            targets.add(organizer)
    for recipient in targets:
        from shifts.notification_services import notify_signup_decision

        notify_signup_decision(
            locked_signup=locked_signup,
            locked_shift=locked_shift,
            locked_event=locked_event,
            notification_type=Notification.Type.SHIFT_APPLICATION_RESTRICTION_REMOVED,
            title=f'Shift application restriction removed: {locked_shift.title}'[:200],
            message=(
                f'The application restriction for volunteer {restriction.volunteer.username} and shift '
                f'"{locked_shift.title}" has been removed.'
                + (f' Reason: {cleaned_reversal}' if cleaned_reversal else '')
            ),
            recipient_id=recipient.id,
            audit_log=audit_entry,
            use_signup_fk=True,
            now=now,
        )
    return restriction


def acknowledge_application_restriction(
    *,
    actor: User,
    restriction: ShiftApplicationRestriction,
) -> ShiftRestrictionAcknowledgement:
    required_recipient = get_required_restriction_ack_recipient(restriction=restriction)
    if required_recipient is None or actor.id != required_recipient.id:
        raise PermissionDenied(
            'Only the required acknowledgement recipient can acknowledge this application restriction.'
        )
    try:
        ack = ShiftRestrictionAcknowledgement.objects.select_for_update().get(
            restriction=restriction,
            recipient=actor,
        )
    except ShiftRestrictionAcknowledgement.DoesNotExist:
        raise ValidationError('No acknowledgement is required for this application restriction.')
    if ack.acknowledged:
        raise ValidationError('This application restriction acknowledgement has already been recorded.')
    now = timezone.now()
    ack.acknowledged = True
    ack.acknowledged_by = actor
    ack.acknowledged_at = now
    ack.save()
    record_audit_log(
        actor=actor,
        action='SHIFT_RESTRICTION_ACKNOWLEDGEMENT_RECORDED',
        entity_type='ShiftRestrictionAcknowledgement',
        entity_id=ack.id,
        previous_state={
            'restriction_id': restriction.id,
            'recipient_id': actor.id,
            'acknowledged': False,
        },
        new_state={
            'restriction_id': restriction.id,
            'recipient_id': actor.id,
            'acknowledged': True,
            'acknowledged_at': now.isoformat(),
        },
        reason='Application restriction acknowledgement recorded',
        details=(
            f'Application restriction for volunteer {restriction.volunteer.username} and shift '
            f'"{restriction.shift.title}" acknowledged by {actor.username}.'
        ),
    )
    return ack

def create_signup(*, actor: User, shift: Shift, notes: str = '') -> Signup:
    """Submit a PENDING signup request (initial or eligible reapplication) and notify Zone Lead.

    Follows canonical lock order: Event -> Zone -> User -> Shift -> Signup -> Notification.
    """
    if not is_volunteer(actor):
        raise PermissionDenied('Only users with the VOLUNTEER role can submit shift requests.')
    assert_verified_volunteer(actor)

    now = timezone.now()
    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=shift.event_id)
        current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=shift.pk)
        locked_zone = (
            Zone.objects.select_for_update(of=('self',))
            .select_related('zone_lead')
            .get(pk=current_zone_id)
        )
        locked_volunteer = User.objects.select_for_update().get(pk=actor.pk)
        if not locked_volunteer.is_active or locked_volunteer.is_deleted or locked_volunteer.role != User.Role.VOLUNTEER:
            raise PermissionDenied('Your account is not active or eligible to submit shift requests.')
        locked_shift = (
            Shift.objects.select_for_update(of=('self',))
            .select_related('event', 'zone', 'zone__zone_lead')
            .get(pk=shift.pk)
        )

        prior_signups = list(
            Signup.objects.select_for_update(of=('self',))
            .filter(volunteer=locked_volunteer, shift=locked_shift)
            .order_by('-created_at', '-id')
        )
        active_signup = next(
            (s for s in prior_signups if s.status in (Signup.Status.PENDING, Signup.Status.CONFIRMED)),
            None,
        )
        if active_signup is not None:
            raise ValidationError(
                f'You already have a {active_signup.get_status_display().lower()} signup for this shift.'
            )

        active_restriction = (
            ShiftApplicationRestriction.objects.select_for_update()
            .filter(volunteer=locked_volunteer, shift=locked_shift, active=True)
            .first()
        )
        if active_restriction is not None:
            raise ValidationError(
                'Reapplication is not permitted because this volunteer has an active application '
                'restriction for this shift.'
            )

        if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status != Event.Status.PUBLISHED:
            raise ValidationError('This shift is not currently published and open for participation.')

        if any(
            s.status == Signup.Status.CANCELLED
            and s.cancellation_type == Signup.CancellationType.SHIFT_CANCELLED
            for s in prior_signups
        ):
            raise ValidationError('Reapplication is not permitted because this shift was cancelled.')

        if now >= locked_shift.start_time:
            raise ValidationError('Applications and reapplications are only allowed before the shift start time.')

        assert_shift_can_confirm(locked_shift=locked_shift, locked_volunteer=locked_volunteer)

        try:
            with transaction.atomic():
                signup = Signup.objects.create(
                    volunteer=locked_volunteer,
                    shift=locked_shift,
                    status=Signup.Status.PENDING,
                    notes=(notes or '').strip(),
                )
        except IntegrityError as exc:
            raise ValidationError('You already have an active signup request for this shift.') from exc

        upsert_signup_notification(
            signup=signup,
            shift=locked_shift,
            zone=locked_zone,
            event=locked_event,
            now=now,
        )

        record_audit_log(
            actor=actor,
            action='SIGNUP_CREATED',
            entity_type='Signup',
            entity_id=signup.id,
            previous_state=None,
            new_state=_serialize_signup(
                signup,
                extra={
                    'is_reapplication': bool(prior_signups),
                    'attempt_number': len(prior_signups) + 1,
                    'previous_signup_id': prior_signups[0].id if prior_signups else None,
                },
            ),
        )
        return signup


def withdraw_pending_signup(*, actor: User, signup: Signup, reason: str = '') -> Signup:
    """Allow a Volunteer to withdraw their own PENDING signup at any time (even after shift start).

    Follows canonical lock order: Event -> Zone -> User -> Shift -> Signup -> Notification.
    """
    if not is_volunteer(actor) or signup.volunteer_id != actor.id:
        raise PermissionDenied('You do not have permission to withdraw this signup.')
    assert_verified_volunteer(actor)

    cleaned_reason = (reason or '').strip()
    now = timezone.now()
    with maintenance_write_transaction():
        Event.objects.select_for_update().get(pk=signup.shift.event_id)
        current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=signup.shift_id)
        Zone.objects.select_for_update(of=('self',)).get(pk=current_zone_id)
        User.objects.select_for_update().get(pk=signup.volunteer_id)
        Shift.objects.select_for_update(of=('self',)).get(pk=signup.shift_id)
        locked_signup = Signup.objects.select_for_update(of=('self',)).get(pk=signup.pk)

        if locked_signup.status != Signup.Status.PENDING:
            raise ValidationError('Only PENDING signup requests can be withdrawn.')

        previous = _serialize_signup(locked_signup)
        locked_signup.status = Signup.Status.CANCELLED
        locked_signup.cancelled_by = actor
        locked_signup.cancelled_at = now
        locked_signup.cancellation_reason = cleaned_reason
        locked_signup.cancellation_type = Signup.CancellationType.VOLUNTEER_WITHDRAWN
        locked_signup.save()

        resolve_signup_notifications(
            signup_ids=[locked_signup.id],
            reason='Withdrawn by volunteer',
            now=now,
        )

        record_audit_log(
            actor=actor,
            action='SIGNUP_WITHDRAWN',
            entity_type='Signup',
            entity_id=locked_signup.id,
            previous_state=previous,
            new_state=_serialize_signup(locked_signup),
            reason=cleaned_reason,
        )
        return locked_signup


def cancel_confirmed_signup(*, actor: User, signup: Signup, reason: str = '') -> Signup:
    """Allow a Volunteer to cancel their CONFIRMED signup only before shift start_time.

    Follows canonical lock order: Event -> Zone -> User -> Shift -> Signup -> ShiftTask -> Notification.
    """
    if not is_volunteer(actor) or signup.volunteer_id != actor.id:
        raise PermissionDenied('You do not have permission to cancel this signup.')
    assert_verified_volunteer(actor)

    cleaned_reason = (reason or '').strip()
    now = timezone.now()
    with maintenance_write_transaction():
        Event.objects.select_for_update().get(pk=signup.shift.event_id)
        current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=signup.shift_id)
        locked_zone = Zone.objects.select_related('event').select_for_update(of=('self',)).get(pk=current_zone_id)
        User.objects.select_for_update().get(pk=signup.volunteer_id)
        locked_shift = Shift.objects.select_for_update(of=('self',)).select_related('event').get(pk=signup.shift_id)
        locked_signup = Signup.objects.select_for_update(of=('self',)).get(pk=signup.pk)

        if locked_signup.status != Signup.Status.CONFIRMED:
            raise ValidationError('Only CONFIRMED signups can be cancelled with this action.')

        if now >= locked_shift.start_time:
            raise ValidationError('Confirmed signups can only be cancelled before the shift start time.')

        if Attendance.objects.filter(signup=locked_signup).exists():
            raise ValidationError('Cannot cancel a signup after attendance has been recorded.')

        previous = _serialize_signup(locked_signup)
        locked_signup.status = Signup.Status.CANCELLED
        locked_signup.cancelled_by = actor
        locked_signup.cancelled_at = now
        locked_signup.cancellation_reason = cleaned_reason
        locked_signup.cancellation_type = Signup.CancellationType.VOLUNTEER_CANCELLED
        locked_signup.save()

        resolve_signup_notifications(
            signup_ids=[locked_signup.id],
            reason='Cancelled by volunteer',
            now=now,
        )

        _detach_volunteer_from_shift_tasks(
            locked_shift=locked_shift,
            locked_zone=locked_zone,
            volunteer=actor,
            actor=actor,
            reason=cleaned_reason,
            now=now,
        )

        audit_entry = record_audit_log(
            actor=actor,
            action='SIGNUP_CANCELLED_BY_VOLUNTEER',
            entity_type='Signup',
            entity_id=locked_signup.id,
            previous_state=previous,
            new_state=_serialize_signup(locked_signup),
            reason=cleaned_reason,
        )
        if locked_zone.zone_lead_id and locked_zone.zone_lead_id != actor.id:
            from shifts.notification_services import notify_signup_decision

            notify_signup_decision(
                locked_signup=locked_signup,
                locked_shift=locked_shift,
                locked_event=locked_shift.event,
                notification_type=Notification.Type.SIGNUP_CANCELLED,
                title=f'Confirmed spot freed in {locked_shift.title}',
                message=(
                    f'A confirmed volunteer cancelled their spot in shift "{locked_shift.title}" '
                    f'({locked_shift.event.title}).'
                ),
                recipient_id=locked_zone.zone_lead_id,
                audit_log=audit_entry,
                use_signup_fk=False,
                now=now,
            )
        return locked_signup


def cancel_signup_by_zone_lead(
    *,
    actor: User,
    signup: Signup,
    reason: str,
    override_reason: str = '',
    require_confirmed: bool = False,
) -> Signup:
    """Cancel an active signup by the assigned Zone Lead (or Admin override) before shift start.

    ``require_confirmed=True`` additionally restricts the action to CONFIRMED signups and is
    used by the Admin-only emergency cancellation action; PENDING requests must be rejected
    through ``reject_signup`` instead. Defaults keep Zone Lead behaviour unchanged.

    Follows canonical lock order: Event -> Zone -> User -> Shift -> Signup -> ShiftTask -> Notification.
    """
    is_override, cleaned_override = _authorize_signup_reviewer_precheck(
        actor=actor,
        signup=signup,
        override_reason=override_reason,
    )
    cleaned_reason = (reason or '').strip()
    if not cleaned_reason:
        raise ValidationError({'cancellation_reason': 'A non-empty cancellation reason is required.'})

    action_name = 'ADMIN_OVERRIDE_SIGNUP_CANCELLED' if is_override else 'SIGNUP_CANCELLED_BY_ZONE_LEAD'
    now = timezone.now()

    with maintenance_write_transaction():
        Event.objects.select_for_update().get(pk=signup.shift.event_id)
        current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=signup.shift_id)
        locked_zone = (
            Zone.objects.select_for_update(of=('self',))
            .select_related('zone_lead', 'event')
            .get(pk=current_zone_id)
        )
        locked_volunteer = User.objects.select_for_update().get(pk=signup.volunteer_id)
        locked_shift = Shift.objects.select_for_update(of=('self',)).select_related('event').get(pk=signup.shift_id)
        locked_signup = Signup.objects.select_for_update(of=('self',)).get(pk=signup.pk)

        if not is_admin(actor) and not (is_zone_lead(actor) and locked_zone.zone_lead_id == actor.id):
            raise PermissionDenied('You are no longer assigned as the Zone Lead for this zone.')

        if locked_signup.status not in (Signup.Status.PENDING, Signup.Status.CONFIRMED):
            raise ValidationError(
                f'Cannot cancel signup because its current status is {locked_signup.get_status_display()}.'
            )

        if require_confirmed and locked_signup.status != Signup.Status.CONFIRMED:
            raise ValidationError(
                'Only confirmed signups can be cancelled with this action; '
                'reject the pending request instead.'
            )

        if now >= locked_shift.start_time:
            raise ValidationError('Zone Lead signup cancellations are only permitted before the shift start time.')

        if locked_signup.status == Signup.Status.CONFIRMED and Attendance.objects.filter(signup=locked_signup).exists():
            raise ValidationError('Cannot cancel a signup after attendance has been recorded.')

        was_confirmed = locked_signup.status == Signup.Status.CONFIRMED
        previous = _serialize_signup(locked_signup)
        locked_signup.status = Signup.Status.CANCELLED
        locked_signup.cancelled_by = actor
        locked_signup.cancelled_at = now
        locked_signup.cancellation_reason = cleaned_reason
        locked_signup.cancellation_type = Signup.CancellationType.ZONE_LEAD_CANCELLED
        locked_signup.save()

        resolve_signup_notifications(
            signup_ids=[locked_signup.id],
            reason='Cancelled by Admin override' if is_override else 'Cancelled by Zone Lead',
            mark_read_for_actor_id=actor.id,
            now=now,
        )

        if was_confirmed:
            _detach_volunteer_from_shift_tasks(
                locked_shift=locked_shift,
                locked_zone=locked_zone,
                volunteer=locked_volunteer,
                actor=actor,
                reason=cleaned_reason,
                now=now,
            )

        audit_entry = record_audit_log(
            actor=actor,
            action=action_name,
            entity_type='Signup',
            entity_id=locked_signup.id,
            previous_state=previous,
            new_state=_serialize_signup(locked_signup, extra={'is_admin_override': is_override}),
            reason=cleaned_override if is_override else cleaned_reason,
            details=f'Cancellation reason: {cleaned_reason}' if is_override else '',
        )
        if locked_volunteer.id != actor.id:
            from shifts.notification_services import notify_signup_decision

            notify_signup_decision(
                locked_signup=locked_signup,
                locked_shift=locked_shift,
                locked_event=locked_shift.event,
                notification_type=Notification.Type.SIGNUP_CANCELLED,
                title=f'Shift signup cancelled: {locked_shift.title}',
                message=(
                    f'Your signup for shift "{locked_shift.title}" ({locked_shift.event.title}) '
                    f'was cancelled. Reason: {cleaned_reason}'
                ),
                recipient_id=locked_volunteer.id,
                audit_log=audit_entry,
                use_signup_fk=True,
                now=now,
            )
        return locked_signup


def _authorize_signup_reviewer_precheck(
    *,
    actor: User,
    signup: Signup,
    override_reason: str = '',
) -> tuple[bool, str]:
    """Validate reviewer role/object permission and mandatory Admin override reason."""
    if is_admin(actor):
        cleaned_override = (override_reason or '').strip()
        if not cleaned_override:
            raise ValidationError(
                {'override_reason': 'A non-empty emergency override reason is required for Admin actions.'}
            )
        return True, cleaned_override

    if is_zone_lead(actor) and signup.shift.zone.zone_lead_id == actor.id:
        return False, ''

    raise PermissionDenied('You do not have permission to manage signups or attendance for this zone.')


def approve_signup(*, actor: User, signup: Signup, override_reason: str = '') -> Signup:
    """Approve a PENDING Signup (PENDING -> CONFIRMED) via shared Zone Lead / Admin override workflow.

    Follows canonical lock order: Event -> Zone -> User -> Shift -> Signup -> Notification.
    Enforces PUBLISHED status, pre-start approval window (now < shift.start_time),
    shift capacity, and non-overlapping confirmed assignments even for Admins.
    Validation failures roll back cleanly and persist a FAILURE AuditLog in an independent transaction.
    """
    is_override, cleaned_override = _authorize_signup_reviewer_precheck(
        actor=actor,
        signup=signup,
        override_reason=override_reason,
    )
    action_name = 'ADMIN_OVERRIDE_SIGNUP_APPROVED' if is_override else 'SIGNUP_APPROVED'
    now = timezone.now()

    try:
        with maintenance_write_transaction():
            locked_event = Event.objects.select_for_update().get(pk=signup.shift.event_id)
            current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=signup.shift_id)
            locked_zone = (
                Zone.objects.select_for_update(of=('self',))
                .select_related('zone_lead')
                .get(pk=current_zone_id)
            )
            locked_volunteer = User.objects.select_for_update().get(pk=signup.volunteer_id)
            if not locked_volunteer.is_active or locked_volunteer.is_deleted or locked_volunteer.role != User.Role.VOLUNTEER:
                raise ValidationError('Volunteer account is inactive or deleted and cannot be confirmed.')
            locked_shift = (
                Shift.objects.select_for_update(of=('self',))
                .select_related('event', 'zone')
                .get(pk=signup.shift_id)
            )
            locked_signup = Signup.objects.select_for_update(of=('self',)).get(pk=signup.pk)

            # Re-verify object-level authorization under Zone lock
            if not is_admin(actor) and not (is_zone_lead(actor) and locked_zone.zone_lead_id == actor.id):
                raise PermissionDenied('You are no longer assigned as the Zone Lead for this zone.')

            if locked_signup.status != Signup.Status.PENDING:
                raise ValidationError(
                    f'Cannot approve signup because its current status is {locked_signup.get_status_display()}.'
                )

            if now >= locked_shift.start_time:
                raise ValidationError(
                    'Pending applications can only be approved before the shift start time.'
                )

            assert_shift_can_confirm(locked_shift=locked_shift, locked_volunteer=locked_volunteer)

            previous = _serialize_signup(locked_signup)
            locked_signup.status = Signup.Status.CONFIRMED
            locked_signup.reviewed_by = actor
            locked_signup.reviewed_at = now
            locked_signup.save()

            resolve_signup_notifications(
                signup_ids=[locked_signup.id],
                reason='Confirmed by Admin override' if is_override else 'Confirmed',
                mark_read_for_actor_id=actor.id,
                now=now,
            )

            audit_entry = record_audit_log(
                actor=actor,
                action=action_name,
                entity_type='Signup',
                entity_id=locked_signup.id,
                previous_state=previous,
                new_state=_serialize_signup(locked_signup, extra={'is_admin_override': is_override}),
                reason=cleaned_override,
            )
            if locked_volunteer.id != actor.id:
                from shifts.notification_services import notify_signup_decision

                notify_signup_decision(
                    locked_signup=locked_signup,
                    locked_shift=locked_shift,
                    locked_event=locked_event,
                    notification_type=Notification.Type.SIGNUP_APPROVED,
                    title=f'Shift signup approved: {locked_shift.title}',
                    message=(
                        f'Your signup for shift "{locked_shift.title}" ({locked_event.title}) '
                        f'has been confirmed. Event Chat and Shift Chat are now unlocked.'
                    ),
                    recipient_id=locked_volunteer.id,
                    audit_log=audit_entry,
                    use_signup_fk=True,
                    now=now,
                )
            return locked_signup
    except ValidationError as exc:
        error_summary = '; '.join(exc.messages)
        record_failed_audit_log(
            actor=actor,
            action=action_name,
            entity_type='Signup',
            entity_id=signup.id,
            previous_state=_serialize_signup(signup),
            new_state={'attempted_status': Signup.Status.CONFIRMED, 'is_admin_override': is_override},
            reason=cleaned_override or error_summary,
            details=error_summary,
        )
        raise


def reject_signup(
    *,
    actor: User,
    signup: Signup,
    rejection_reason: str,
    override_reason: str = '',
    decline_future_applications: bool = False,
) -> Signup:
    """Reject a PENDING Signup (PENDING -> REJECTED) with mandatory rejection reason (and Admin override reason).

    Follows canonical lock order: Event -> Zone -> User -> Shift -> Signup -> Notification.
    """
    is_override, cleaned_override = _authorize_signup_reviewer_precheck(
        actor=actor,
        signup=signup,
        override_reason=override_reason,
    )
    cleaned_rejection = (rejection_reason or '').strip()
    if not cleaned_rejection:
        raise ValidationError({'rejection_reason': 'A non-empty rejection reason is required.'})

    decline = bool(decline_future_applications)

    action_name = 'ADMIN_OVERRIDE_SIGNUP_REJECTED' if is_override else 'SIGNUP_REJECTED'
    now = timezone.now()

    try:
        with maintenance_write_transaction():
            locked_event = Event.objects.select_for_update().get(pk=signup.shift.event_id)
            current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=signup.shift_id)
            locked_zone = (
                Zone.objects.select_for_update(of=('self',))
                .select_related('zone_lead')
                .get(pk=current_zone_id)
            )
            User.objects.select_for_update().get(pk=signup.volunteer_id)
            locked_shift = (
                Shift.objects.select_for_update(of=('self',))
                .select_related('event', 'zone')
                .get(pk=signup.shift_id)
            )
            locked_signup = Signup.objects.select_for_update(of=('self',)).get(pk=signup.pk)

            if not is_admin(actor) and not (is_zone_lead(actor) and locked_zone.zone_lead_id == actor.id):
                raise PermissionDenied('You are no longer assigned as the Zone Lead for this zone.')

            if locked_signup.status != Signup.Status.PENDING:
                raise ValidationError(
                    f'Cannot reject signup because its current status is {locked_signup.get_status_display()}.'
                )
            if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status != Event.Status.PUBLISHED:
                raise ValidationError('This shift is no longer published and open for signup review.')

            previous = _serialize_signup(locked_signup)
            locked_signup.status = Signup.Status.REJECTED
            locked_signup.rejection_reason = cleaned_rejection
            locked_signup.reviewed_by = actor
            locked_signup.reviewed_at = now
            locked_signup.save()

            resolve_signup_notifications(
                signup_ids=[locked_signup.id],
                reason='Rejected by Admin override' if is_override else 'Rejected',
                mark_read_for_actor_id=actor.id,
                now=now,
            )

            audit_entry = record_audit_log(
                actor=actor,
                action=action_name,
                entity_type='Signup',
                entity_id=locked_signup.id,
                previous_state=previous,
                new_state=_serialize_signup(locked_signup, extra={'is_admin_override': is_override}),
                reason=cleaned_override if is_override else cleaned_rejection,
                details=f'Rejection reason: {cleaned_rejection}' if is_override else '',
            )
            if locked_signup.volunteer_id != actor.id:
                from shifts.notification_services import notify_signup_decision

                notify_signup_decision(
                    locked_signup=locked_signup,
                    locked_shift=locked_shift,
                    locked_event=locked_event,
                    notification_type=Notification.Type.SIGNUP_REJECTED,
                    title=f'Shift signup not approved: {locked_shift.title}',
                    message=(
                        f'Your signup request for shift "{locked_shift.title}" ({locked_event.title}) '
                        f'was not approved. Reason: {cleaned_rejection}'
                    ),
                    recipient_id=locked_signup.volunteer_id,
                    audit_log=audit_entry,
                    use_signup_fk=True,
                    now=now,
                )

            if decline:
                existing_restriction = (
                    ShiftApplicationRestriction.objects.select_for_update()
                    .filter(volunteer=locked_signup.volunteer, shift=locked_shift, active=True)
                    .first()
                )
                if existing_restriction is not None:
                    raise ValidationError(
                        'This volunteer already has an active application restriction for this shift.'
                    )
                create_shift_application_restriction(
                    actor=actor,
                    locked_signup=locked_signup,
                    locked_shift=locked_shift,
                    locked_event=locked_event,
                    locked_zone=locked_zone,
                )
            return locked_signup
    except ValidationError as exc:
        error_summary = '; '.join(exc.messages)
        record_failed_audit_log(
            actor=actor,
            action=action_name,
            entity_type='Signup',
            entity_id=signup.id,
            previous_state=_serialize_signup(signup),
            new_state={
                'attempted_status': Signup.Status.REJECTED,
                'rejection_reason': cleaned_rejection,
                'is_admin_override': is_override,
            },
            reason=cleaned_override if is_override else (cleaned_rejection or error_summary),
            details=error_summary,
        )
        raise


def record_attendance(
    *,
    actor: User,
    signup: Signup,
    status: str,
    check_in_time=None,
    remarks: str = '',
    override_reason: str = '',
) -> Attendance:
    """Record a 1:1 Attendance record for a CONFIRMED Signup without modifying Signup.status.

    Follows canonical lock order: Event -> Zone -> User -> Shift -> Signup.
    Prevents duplicate Attendance records via lock + OneToOne IntegrityError savepoint.
    """
    is_override, cleaned_override = _authorize_signup_reviewer_precheck(
        actor=actor,
        signup=signup,
        override_reason=override_reason,
    )
    if status not in Attendance.Status.values:
        raise ValidationError({'status': 'Invalid attendance status selected.'})

    action_name = 'ADMIN_OVERRIDE_ATTENDANCE_RECORDED' if is_override else 'ATTENDANCE_RECORDED'
    cleaned_remarks = (remarks or '').strip()

    try:
        with maintenance_write_transaction():
            Event.objects.select_for_update().get(pk=signup.shift.event_id)
            current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=signup.shift_id)
            locked_zone = (
                Zone.objects.select_for_update(of=('self',))
                .select_related('zone_lead')
                .get(pk=current_zone_id)
            )
            User.objects.select_for_update().get(pk=signup.volunteer_id)
            Shift.objects.select_for_update(of=('self',)).get(pk=signup.shift_id)
            locked_signup = Signup.objects.select_for_update(of=('self',)).get(pk=signup.pk)

            if not is_admin(actor) and not (is_zone_lead(actor) and locked_zone.zone_lead_id == actor.id):
                raise PermissionDenied('You are no longer assigned as the Zone Lead for this zone.')

            if locked_signup.status != Signup.Status.CONFIRMED:
                raise ValidationError('Attendance can only be recorded for CONFIRMED signups.')

            if Attendance.objects.filter(signup=locked_signup).exists():
                raise ValidationError('Attendance has already been recorded for this signup.')

            try:
                with transaction.atomic():
                    attendance = Attendance.objects.create(
                        signup=locked_signup,
                        status=status,
                        check_in_time=check_in_time,
                        remarks=cleaned_remarks,
                        recorded_by=actor,
                    )
            except IntegrityError as exc:
                raise ValidationError('Attendance has already been recorded for this signup.') from exc

            record_audit_log(
                actor=actor,
                action=action_name,
                entity_type='Attendance',
                entity_id=attendance.id,
                previous_state=None,
                new_state=_serialize_attendance(attendance, is_override=is_override),
                reason=cleaned_override if is_override else cleaned_remarks,
                details=f'Remarks: {cleaned_remarks}' if (is_override and cleaned_remarks) else '',
            )
            return attendance
    except ValidationError as exc:
        error_summary = '; '.join(exc.messages)
        record_failed_audit_log(
            actor=actor,
            action=action_name,
            entity_type='Signup',
            entity_id=signup.id,
            previous_state=_serialize_signup(signup),
            new_state={
                'attempted_attendance_status': status,
                'is_admin_override': is_override,
            },
            reason=cleaned_override or error_summary,
            details=error_summary,
        )
        raise


def mark_notification_read(*, actor: User, notification: Notification) -> Notification:
    """Mark a single recipient-scoped notification as read (Zone Lead or Volunteer)."""
    if notification.recipient_id != actor.id:
        raise PermissionDenied('You do not have permission to update this notification.')

    if is_zone_lead(actor):
        if notification.notification_type != Notification.Type.SIGNUP_REQUESTED:
            raise PermissionDenied('You do not have permission to update this notification.')
    elif is_volunteer(actor):
        assert_verified_volunteer(actor)
        if notification.notification_type != Notification.Type.SHIFT_SCHEDULE_CHANGED:
            raise PermissionDenied('You do not have permission to update this notification.')
    else:
        raise PermissionDenied('You do not have permission to update this notification.')

    with maintenance_write_transaction():
        locked = Notification.objects.select_for_update().get(pk=notification.pk)
        if not locked.is_read:
            locked.is_read = True
            locked.read_at = timezone.now()
            locked.save(update_fields=['is_read', 'read_at', 'updated_at'])
        return locked


def mark_all_notifications_read(*, actor: User) -> int:
    """Mark all unread notifications belonging to the authenticated Zone Lead or Volunteer as read."""
    if is_zone_lead(actor):
        notif_type = Notification.Type.SIGNUP_REQUESTED
    elif is_volunteer(actor):
        assert_verified_volunteer(actor)
        notif_type = Notification.Type.SHIFT_SCHEDULE_CHANGED
    else:
        raise PermissionDenied('You do not have a notification inbox.')

    now = timezone.now()
    with maintenance_write_transaction():
        unread = list(
            Notification.objects.select_for_update()
            .filter(recipient=actor, notification_type=notif_type, is_read=False)
            .order_by('id')
        )
        for notif in unread:
            notif.is_read = True
            notif.read_at = now
            notif.save(update_fields=['is_read', 'read_at', 'updated_at'])
        return len(unread)


# --- Shift Task & Completion Management (P0) ---

def _validate_confirmed_task_assignees(
    *,
    locked_shift: Shift,
    primary_assignee: User | None,
    collaborators: list[User],
) -> tuple[User, list[User]]:
    """Ensure primary assignee and collaborators are distinct and CONFIRMED for locked_shift."""
    if primary_assignee is None:
        raise ValidationError({'primary_assignee': 'Exactly one primary volunteer must be assigned.'})

    collab_list = list(collaborators or [])
    candidate_ids = sorted({primary_assignee.id, *(u.id for u in collab_list)})
    confirmed_vol_ids = set(
        Signup.objects.filter(
            shift=locked_shift,
            volunteer_id__in=candidate_ids,
            volunteer__is_active=True,
            volunteer__is_deleted=False,
            volunteer__role=User.Role.VOLUNTEER,
            status=Signup.Status.CONFIRMED,
        ).values_list('volunteer_id', flat=True)
    )
    if primary_assignee.id not in confirmed_vol_ids:
        raise ValidationError(
            {'primary_assignee': 'Primary assignee must have a CONFIRMED signup for this shift.'}
        )

    deduped_collabs: list[User] = []
    seen_ids: set[int] = set()
    for user in collab_list:
        if user.id == primary_assignee.id:
            raise ValidationError(
                {'collaborators': 'The primary assignee cannot also be added as a collaborator.'}
            )
        if user.id not in confirmed_vol_ids:
            raise ValidationError(
                {'collaborators': f'Collaborator "{user.username}" does not have a CONFIRMED signup for this shift.'}
            )
        if user.id not in seen_ids:
            seen_ids.add(user.id)
            deduped_collabs.append(user)

    return primary_assignee, deduped_collabs


def create_shift_task(*, actor: User, shift: Shift, data: dict) -> ShiftTask:
    """Create a ShiftTask inside a PUBLISHED Shift belonging to the Zone Lead's assigned Zone.

    Lock order: Event -> Zone -> User(s) -> Shift -> ShiftTask.
    """
    if not is_zone_lead(actor) or shift.zone.zone_lead_id != actor.id:
        raise PermissionDenied('Only the Zone Lead assigned to this zone can create shift tasks.')

    primary_candidate: User | None = data.get('primary_assignee')
    collab_candidates: list[User] = list(data.get('collaborators') or [])
    candidate_user_ids = sorted({
        *( [primary_candidate.id] if primary_candidate else [] ),
        *(u.id for u in collab_candidates),
    })

    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=shift.event_id)
        current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=shift.pk)
        locked_zone = (
            Zone.objects.select_for_update(of=('self',))
            .select_related('zone_lead')
            .get(pk=current_zone_id)
        )
        if locked_zone.zone_lead_id != actor.id:
            raise PermissionDenied('You are no longer assigned as the Zone Lead for this zone.')

        if candidate_user_ids:
            list(User.objects.select_for_update().filter(pk__in=candidate_user_ids).order_by('id'))

        locked_shift = Shift.objects.select_for_update(of=('self',)).get(pk=shift.pk)
        if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status == Event.Status.CANCELLED:
            raise ValidationError('Tasks can only be created for active Published shifts.')

        primary_user, valid_collabs = _validate_confirmed_task_assignees(
            locked_shift=locked_shift,
            primary_assignee=primary_candidate,
            collaborators=collab_candidates,
        )

        title = (data.get('title') or '').strip()
        if not title:
            raise ValidationError({'title': 'Task title is required.'})

        task = ShiftTask.objects.create(
            shift=locked_shift,
            title=title,
            description=(data.get('description') or '').strip(),
            is_required=bool(data.get('is_required', True)),
            primary_assignee=primary_user,
            needs_reassignment=False,
            deadline=data.get('deadline'),
            status=ShiftTask.Status.PENDING,
            created_by=actor,
            updated_by=actor,
        )
        for collab in valid_collabs:
            ShiftTaskCollaborator.objects.create(
                task=task,
                volunteer=collab,
                added_by=actor,
            )

        record_audit_log(
            actor=actor,
            action='TASK_CREATED',
            entity_type='ShiftTask',
            entity_id=task.id,
            previous_state=None,
            new_state={
                **_serialize_task(task),
                'collaborator_ids': [u.id for u in valid_collabs],
            },
        )
        return task


def update_shift_task(*, actor: User, task: ShiftTask, data: dict) -> ShiftTask:
    """Edit task details or reassign primary/collaborator volunteers within the Zone Lead's zone.

    Lock order: Event -> Zone -> User(s) -> Shift -> ShiftTask.
    """
    if not is_zone_lead(actor) or task.shift.zone.zone_lead_id != actor.id:
        raise PermissionDenied('Only the assigned Zone Lead can update tasks in this zone.')

    primary_candidate: User | None = data.get('primary_assignee')
    collab_candidates: list[User] = list(data.get('collaborators') or [])
    candidate_user_ids = sorted({
        *( [primary_candidate.id] if primary_candidate else [] ),
        *(u.id for u in collab_candidates),
    })

    with maintenance_write_transaction():
        locked_event = Event.objects.select_for_update().get(pk=task.shift.event_id)
        current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=task.shift_id)
        locked_zone = (
            Zone.objects.select_for_update(of=('self',))
            .select_related('zone_lead')
            .get(pk=current_zone_id)
        )
        if locked_zone.zone_lead_id != actor.id:
            raise PermissionDenied('You are no longer assigned as the Zone Lead for this zone.')

        if candidate_user_ids:
            list(User.objects.select_for_update().filter(pk__in=candidate_user_ids).order_by('id'))

        locked_shift = Shift.objects.select_for_update(of=('self',)).get(pk=task.shift_id)
        locked_task = ShiftTask.objects.select_for_update(of=('self',)).get(pk=task.pk)

        if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status == Event.Status.CANCELLED:
            raise ValidationError('Tasks cannot be edited on cancelled or draft shifts.')

        if locked_task.status == ShiftTask.Status.VERIFIED and not locked_task.needs_reassignment:
            raise ValidationError('Verified tasks cannot be edited.')

        primary_user, valid_collabs = _validate_confirmed_task_assignees(
            locked_shift=locked_shift,
            primary_assignee=primary_candidate,
            collaborators=collab_candidates,
        )

        title = (data.get('title') or '').strip()
        if not title:
            raise ValidationError({'title': 'Task title is required.'})

        existing_collab_ids = set(
            ShiftTaskCollaborator.objects.filter(task=locked_task).values_list('volunteer_id', flat=True)
        )
        previous_state = {
            **_serialize_task(locked_task),
            'collaborator_ids': sorted(existing_collab_ids),
        }

        primary_changed = locked_task.primary_assignee_id != primary_user.id
        was_reassignment_needed = locked_task.needs_reassignment

        locked_task.title = title
        locked_task.description = (data.get('description') or '').strip()
        locked_task.is_required = bool(data.get('is_required', True))
        locked_task.deadline = data.get('deadline')
        locked_task.primary_assignee = primary_user
        locked_task.needs_reassignment = False
        locked_task.updated_by = actor

        if was_reassignment_needed and locked_task.status == ShiftTask.Status.VERIFIED:
            locked_task.status = ShiftTask.Status.PENDING
            locked_task.verified_by = None
            locked_task.verified_at = None
            locked_task.verification_method = ''
            locked_task.verification_remarks = ''
        elif primary_changed and locked_task.status == ShiftTask.Status.AWAITING_VERIFICATION:
            locked_task.status = ShiftTask.Status.PENDING

        locked_task.save()

        new_collab_ids = {u.id for u in valid_collabs}
        if existing_collab_ids - new_collab_ids:
            ShiftTaskCollaborator.objects.filter(
                task=locked_task,
                volunteer_id__in=(existing_collab_ids - new_collab_ids),
            ).delete()
        for collab in valid_collabs:
            if collab.id not in existing_collab_ids:
                ShiftTaskCollaborator.objects.create(
                    task=locked_task,
                    volunteer=collab,
                    added_by=actor,
                )

        assignees_changed = primary_changed or (existing_collab_ids != new_collab_ids) or was_reassignment_needed
        record_audit_log(
            actor=actor,
            action='TASK_ASSIGNEES_CHANGED' if assignees_changed else 'TASK_UPDATED',
            entity_type='ShiftTask',
            entity_id=locked_task.id,
            previous_state=previous_state,
            new_state={
                **_serialize_task(locked_task),
                'collaborator_ids': sorted(new_collab_ids),
            },
        )
        return locked_task


def start_task_progress(*, actor: User, task: ShiftTask) -> ShiftTask:
    """Allow primary assignee or confirmed collaborator to move task PENDING / REWORK_REQUIRED -> IN_PROGRESS."""
    if not is_volunteer(actor):
        raise PermissionDenied('Only Volunteers assigned to a task can update its progress.')
    assert_verified_volunteer(actor)

    try:
        with maintenance_write_transaction():
            locked_event = Event.objects.select_for_update().get(pk=task.shift.event_id)
            current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=task.shift_id)
            Zone.objects.select_for_update(of=('self',)).get(pk=current_zone_id)
            User.objects.select_for_update().get(pk=actor.pk)
            locked_shift = Shift.objects.select_for_update(of=('self',)).get(pk=task.shift_id)
            Signup.objects.select_for_update(of=('self',)).filter(
                shift=locked_shift,
                volunteer=actor,
            ).first()
            locked_task = ShiftTask.objects.select_for_update(of=('self',)).get(pk=task.pk)

            is_confirmed = Signup.objects.filter(
                shift=locked_shift,
                volunteer=actor,
                status=Signup.Status.CONFIRMED,
            ).exists()
            is_assigned = (
                locked_task.primary_assignee_id == actor.id
                or ShiftTaskCollaborator.objects.filter(task=locked_task, volunteer=actor).exists()
            )
            if not is_confirmed or not is_assigned:
                raise PermissionDenied('You are not actively assigned as a confirmed volunteer on this task.')

            if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status == Event.Status.CANCELLED:
                raise ValidationError('Cannot update task progress for a cancelled or unpublished shift.')

            if locked_task.status not in (ShiftTask.Status.PENDING, ShiftTask.Status.REWORK_REQUIRED):
                raise ValidationError(
                    f'Cannot mark task in progress from status {locked_task.get_status_display()}.'
                )

            previous = _serialize_task(locked_task)
            locked_task.status = ShiftTask.Status.IN_PROGRESS
            locked_task.updated_by = actor
            locked_task.save()

            record_audit_log(
                actor=actor,
                action='TASK_PROGRESS_UPDATED',
                entity_type='ShiftTask',
                entity_id=locked_task.id,
                previous_state=previous,
                new_state=_serialize_task(locked_task),
            )
            return locked_task
    except ValidationError as exc:
        error_summary = '; '.join(exc.messages)
        record_failed_audit_log(
            actor=actor,
            action='TASK_PROGRESS_UPDATED',
            entity_type='ShiftTask',
            entity_id=task.id,
            previous_state=_serialize_task(task),
            new_state={'attempted_status': ShiftTask.Status.IN_PROGRESS},
            reason=error_summary,
            details=error_summary,
        )
        raise


def submit_task_completion(*, actor: User, task: ShiftTask, completion_notes: str = '') -> TaskSubmission:
    """Submit or resubmit task completion strictly by the primary assignee (never collaborators).

    Creates an immutable TaskSubmission row and transitions task -> AWAITING_VERIFICATION.
    Lock order: Event -> Zone -> User -> Shift -> Signup -> ShiftTask -> TaskSubmission.
    """
    if not is_volunteer(actor):
        raise PermissionDenied('Only the assigned primary Volunteer can submit task completion.')
    assert_verified_volunteer(actor)

    cleaned_notes = (completion_notes or '').strip()
    action_name = 'TASK_COMPLETION_SUBMITTED'

    try:
        with maintenance_write_transaction():
            locked_event = Event.objects.select_for_update().get(pk=task.shift.event_id)
            current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=task.shift_id)
            Zone.objects.select_for_update(of=('self',)).get(pk=current_zone_id)
            User.objects.select_for_update().get(pk=actor.pk)
            locked_shift = Shift.objects.select_for_update(of=('self',)).get(pk=task.shift_id)
            locked_task = ShiftTask.objects.select_for_update(of=('self',)).get(pk=task.pk)

            is_confirmed = Signup.objects.filter(
                shift=locked_shift,
                volunteer=actor,
                status=Signup.Status.CONFIRMED,
            ).exists()
            if locked_task.primary_assignee_id != actor.id or not is_confirmed:
                raise PermissionDenied('Only the confirmed primary assignee can submit completion for this task.')

            if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status == Event.Status.CANCELLED:
                raise ValidationError('Cannot submit task completion for an unpublished or cancelled shift.')

            if locked_task.needs_reassignment:
                raise ValidationError('This task requires primary assignee reassignment before submission.')

            if locked_task.status not in (
                ShiftTask.Status.PENDING,
                ShiftTask.Status.IN_PROGRESS,
                ShiftTask.Status.REWORK_REQUIRED,
            ):
                raise ValidationError(
                    f'Cannot submit completion when task status is {locked_task.get_status_display()}.'
                )

            existing_subs = list(
                TaskSubmission.objects.select_for_update()
                .filter(task=locked_task)
                .order_by('-submission_number', '-id')
            )
            next_num = (existing_subs[0].submission_number + 1) if existing_subs else 1
            action_name = 'TASK_COMPLETION_RESUBMITTED' if next_num > 1 else 'TASK_COMPLETION_SUBMITTED'

            previous_task = _serialize_task(locked_task)
            try:
                with transaction.atomic():
                    submission = TaskSubmission.objects.create(
                        task=locked_task,
                        submission_number=next_num,
                        submitted_by=actor,
                        completion_notes=cleaned_notes,
                        decision=TaskSubmission.Decision.PENDING_REVIEW,
                    )
            except IntegrityError as exc:
                raise ValidationError('A concurrent submission already occurred for this task. Please refresh.') from exc

            locked_task.status = ShiftTask.Status.AWAITING_VERIFICATION
            locked_task.updated_by = actor
            locked_task.save()

            record_audit_log(
                actor=actor,
                action=action_name,
                entity_type='ShiftTask',
                entity_id=locked_task.id,
                previous_state=previous_task,
                new_state={
                    **_serialize_task(locked_task),
                    'submission_id': submission.id,
                    'submission_number': submission.submission_number,
                },
                reason=cleaned_notes,
            )
            return submission
    except ValidationError as exc:
        error_summary = '; '.join(exc.messages)
        record_failed_audit_log(
            actor=actor,
            action=action_name,
            entity_type='ShiftTask',
            entity_id=task.id,
            previous_state=_serialize_task(task),
            new_state={'attempted_status': ShiftTask.Status.AWAITING_VERIFICATION},
            reason=error_summary,
            details=error_summary,
        )
        raise


def approve_task_submission(
    *,
    actor: User,
    task: ShiftTask,
    submission: TaskSubmission,
    remarks: str = '',
) -> ShiftTask:
    """Zone Lead approves a volunteer's PENDING_REVIEW submission -> task VERIFIED."""
    if not is_zone_lead(actor) or task.shift.zone.zone_lead_id != actor.id:
        raise PermissionDenied('Only the assigned Zone Lead can verify task submissions.')

    cleaned_remarks = (remarks or '').strip()
    now = timezone.now()

    try:
        with maintenance_write_transaction():
            locked_event = Event.objects.select_for_update().get(pk=task.shift.event_id)
            current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=task.shift_id)
            locked_zone = (
                Zone.objects.select_for_update(of=('self',))
                .select_related('zone_lead')
                .get(pk=current_zone_id)
            )
            if locked_zone.zone_lead_id != actor.id:
                raise PermissionDenied('You are no longer assigned as the Zone Lead for this zone.')

            locked_shift = Shift.objects.select_for_update(of=('self',)).get(pk=task.shift_id)
            locked_task = ShiftTask.objects.select_for_update(of=('self',)).get(pk=task.pk)
            locked_sub = TaskSubmission.objects.select_for_update().get(pk=submission.pk)

            if locked_sub.task_id != locked_task.id:
                raise ValidationError('Submission does not belong to the specified task.')
            if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status == Event.Status.CANCELLED:
                raise ValidationError('Cannot verify tasks on an unpublished or cancelled shift.')
            if locked_task.needs_reassignment or locked_task.primary_assignee_id is None:
                raise ValidationError('Reassign a confirmed primary volunteer before verifying this task.')
            if locked_sub.submitted_by_id != locked_task.primary_assignee_id:
                raise ValidationError('This submission belongs to a previous assignee and cannot be reviewed for the current assignment.')
            if locked_task.status != ShiftTask.Status.AWAITING_VERIFICATION or locked_sub.decision != TaskSubmission.Decision.PENDING_REVIEW:
                raise ValidationError('Only submissions awaiting verification can be approved.')

            previous_task = _serialize_task(locked_task)
            locked_sub.decision = TaskSubmission.Decision.APPROVED
            locked_sub.reviewed_by = actor
            locked_sub.reviewed_at = now
            locked_sub.decision_remarks = cleaned_remarks
            locked_sub.save()

            locked_task.status = ShiftTask.Status.VERIFIED
            locked_task.verified_by = actor
            locked_task.verified_at = now
            locked_task.verification_method = ShiftTask.VerificationMethod.VOLUNTEER_SUBMISSION
            locked_task.verification_remarks = cleaned_remarks
            locked_task.rework_reason = ''
            locked_task.updated_by = actor
            locked_task.save()

            record_audit_log(
                actor=actor,
                action='TASK_VERIFIED_SUBMISSION',
                entity_type='ShiftTask',
                entity_id=locked_task.id,
                previous_state=previous_task,
                new_state={
                    **_serialize_task(locked_task),
                    'submission_id': locked_sub.id,
                    'submission_number': locked_sub.submission_number,
                },
                reason=cleaned_remarks,
            )
            return locked_task
    except ValidationError as exc:
        error_summary = '; '.join(exc.messages)
        record_failed_audit_log(
            actor=actor,
            action='TASK_VERIFIED_SUBMISSION',
            entity_type='ShiftTask',
            entity_id=task.id,
            previous_state=_serialize_task(task),
            new_state={'attempted_status': ShiftTask.Status.VERIFIED, 'submission_id': submission.id},
            reason=error_summary,
            details=error_summary,
        )
        raise


def reject_task_submission(
    *,
    actor: User,
    task: ShiftTask,
    submission: TaskSubmission,
    reason: str,
) -> ShiftTask:
    """Zone Lead rejects a volunteer submission with mandatory reason -> task REWORK_REQUIRED."""
    if not is_zone_lead(actor) or task.shift.zone.zone_lead_id != actor.id:
        raise PermissionDenied('Only the assigned Zone Lead can reject task submissions.')

    cleaned_reason = (reason or '').strip()
    if not cleaned_reason:
        raise ValidationError({'reason': 'A non-empty rework reason is required when rejecting a submission.'})

    now = timezone.now()
    try:
        with maintenance_write_transaction():
            locked_event = Event.objects.select_for_update().get(pk=task.shift.event_id)
            current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=task.shift_id)
            locked_zone = (
                Zone.objects.select_for_update(of=('self',))
                .select_related('zone_lead')
                .get(pk=current_zone_id)
            )
            if locked_zone.zone_lead_id != actor.id:
                raise PermissionDenied('You are no longer assigned as the Zone Lead for this zone.')

            locked_shift = Shift.objects.select_for_update(of=('self',)).get(pk=task.shift_id)
            locked_task = ShiftTask.objects.select_for_update(of=('self',)).get(pk=task.pk)
            locked_sub = TaskSubmission.objects.select_for_update().get(pk=submission.pk)

            if locked_sub.task_id != locked_task.id:
                raise ValidationError('Submission does not belong to the specified task.')
            if locked_sub.submitted_by_id != locked_task.primary_assignee_id:
                raise ValidationError('This submission belongs to a previous assignee and cannot be reviewed for the current assignment.')
            if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status == Event.Status.CANCELLED:
                raise ValidationError('Cannot reject tasks on an unpublished or cancelled shift.')
            if locked_task.status != ShiftTask.Status.AWAITING_VERIFICATION or locked_sub.decision != TaskSubmission.Decision.PENDING_REVIEW:
                raise ValidationError('Only pending submissions awaiting verification can be rejected.')

            previous_task = _serialize_task(locked_task)
            locked_sub.decision = TaskSubmission.Decision.REJECTED
            locked_sub.reviewed_by = actor
            locked_sub.reviewed_at = now
            locked_sub.decision_remarks = cleaned_reason
            locked_sub.save()

            locked_task.status = ShiftTask.Status.REWORK_REQUIRED
            locked_task.rework_reason = cleaned_reason
            locked_task.updated_by = actor
            locked_task.save()

            record_audit_log(
                actor=actor,
                action='TASK_REJECTED',
                entity_type='ShiftTask',
                entity_id=locked_task.id,
                previous_state=previous_task,
                new_state={
                    **_serialize_task(locked_task),
                    'submission_id': locked_sub.id,
                    'submission_number': locked_sub.submission_number,
                },
                reason=cleaned_reason,
            )
            return locked_task
    except ValidationError as exc:
        error_summary = '; '.join(exc.messages)
        record_failed_audit_log(
            actor=actor,
            action='TASK_REJECTED',
            entity_type='ShiftTask',
            entity_id=task.id,
            previous_state=_serialize_task(task),
            new_state={'attempted_status': ShiftTask.Status.REWORK_REQUIRED, 'submission_id': submission.id},
            reason=cleaned_reason or error_summary,
            details=error_summary,
        )
        raise


def direct_verify_task(*, actor: User, task: ShiftTask, remarks: str = '') -> ShiftTask:
    """Directly verify completed task by Zone Lead without creating a fake TaskSubmission.

    Supports PENDING / IN_PROGRESS / REWORK_REQUIRED -> VERIFIED with verification_method=DIRECT.
    """
    if not is_zone_lead(actor) or task.shift.zone.zone_lead_id != actor.id:
        raise PermissionDenied('Only the assigned Zone Lead can directly verify tasks.')

    cleaned_remarks = (remarks or '').strip()
    now = timezone.now()

    try:
        with maintenance_write_transaction():
            locked_event = Event.objects.select_for_update().get(pk=task.shift.event_id)
            current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=task.shift_id)
            locked_zone = (
                Zone.objects.select_for_update(of=('self',))
                .select_related('zone_lead')
                .get(pk=current_zone_id)
            )
            if locked_zone.zone_lead_id != actor.id:
                raise PermissionDenied('You are no longer assigned as the Zone Lead for this zone.')

            locked_shift = Shift.objects.select_for_update(of=('self',)).get(pk=task.shift_id)
            locked_task = ShiftTask.objects.select_for_update(of=('self',)).get(pk=task.pk)

            if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status == Event.Status.CANCELLED:
                raise ValidationError('Cannot verify tasks on an unpublished or cancelled shift.')

            if locked_task.needs_reassignment or locked_task.primary_assignee_id is None:
                raise ValidationError('Reassign a confirmed primary volunteer before verifying this task.')

            if locked_task.status not in (
                ShiftTask.Status.PENDING,
                ShiftTask.Status.IN_PROGRESS,
                ShiftTask.Status.REWORK_REQUIRED,
            ):
                raise ValidationError(
                    f'Direct verification is only allowed from Pending, In Progress, or Rework Required (current: {locked_task.get_status_display()}).'
                )

            previous_task = _serialize_task(locked_task)
            locked_task.status = ShiftTask.Status.VERIFIED
            locked_task.verified_by = actor
            locked_task.verified_at = now
            locked_task.verification_method = ShiftTask.VerificationMethod.DIRECT
            locked_task.verification_remarks = cleaned_remarks
            locked_task.rework_reason = ''
            locked_task.updated_by = actor
            locked_task.save()

            record_audit_log(
                actor=actor,
                action='TASK_VERIFIED_DIRECT',
                entity_type='ShiftTask',
                entity_id=locked_task.id,
                previous_state=previous_task,
                new_state=_serialize_task(locked_task),
                reason=cleaned_remarks,
            )
            return locked_task
    except ValidationError as exc:
        error_summary = '; '.join(exc.messages)
        record_failed_audit_log(
            actor=actor,
            action='TASK_VERIFIED_DIRECT',
            entity_type='ShiftTask',
            entity_id=task.id,
            previous_state=_serialize_task(task),
            new_state={'attempted_status': ShiftTask.Status.VERIFIED, 'verification_method': 'DIRECT'},
            reason=error_summary,
            details=error_summary,
        )
        raise


def _build_report_task_snapshot(locked_tasks: list[ShiftTask]) -> list[dict]:
    """Capture an immutable JSON snapshot of all tasks, assignees, and verifications on a Shift."""
    task_ids = [t.id for t in locked_tasks]
    collabs_by_task: dict[int, list[str]] = {}
    for tid, uname in (
        ShiftTaskCollaborator.objects.filter(task_id__in=task_ids)
        .select_related('volunteer')
        .values_list('task_id', 'volunteer__username')
        .order_by('volunteer__username')
    ):
        collabs_by_task.setdefault(tid, []).append(uname)

    sub_counts = {}
    for sub in TaskSubmission.objects.filter(task_id__in=task_ids).values('task_id'):
        sub_counts[sub['task_id']] = sub_counts.get(sub['task_id'], 0) + 1

    snapshot = []
    for t in locked_tasks:
        snapshot.append({
            'task_id': t.id,
            'title': t.title,
            'description': t.description,
            'is_required': t.is_required,
            'status': t.status,
            'needs_reassignment': t.needs_reassignment,
            'primary_assignee': t.primary_assignee.username if t.primary_assignee_id else None,
            'collaborators': collabs_by_task.get(t.id, []),
            'deadline': t.deadline.isoformat() if t.deadline else None,
            'verification_method': t.verification_method,
            'verified_by': t.verified_by.username if t.verified_by_id else None,
            'verified_at': t.verified_at.isoformat() if t.verified_at else None,
            'verification_remarks': t.verification_remarks,
            'rework_reason': t.rework_reason,
            'submission_count': sub_counts.get(t.id, 0),
        })
    return snapshot


def submit_shift_completion_report(
    *,
    actor: User,
    shift: Shift,
    outcome: str,
    summary_remarks: str = '',
    optional_tasks_notes: str = '',
) -> ShiftCompletionReport:
    """Submit or revise (when REVISION_REQUESTED) an immutable ShiftCompletionReportRevision.

    Lock order: Event -> Zone -> Shift -> ShiftTask (by id) -> ShiftCompletionReport.
    """
    if not is_zone_lead(actor) or shift.zone.zone_lead_id != actor.id:
        raise PermissionDenied('Only the assigned Zone Lead can submit a completion report for this shift.')

    if outcome not in ShiftCompletionReport.Outcome.values:
        raise ValidationError({'outcome': 'Invalid shift completion outcome.'})

    cleaned_summary = (summary_remarks or '').strip()
    cleaned_optional = (optional_tasks_notes or '').strip()
    action_name = 'SHIFT_REPORT_SUBMITTED'

    try:
        with maintenance_write_transaction():
            locked_event = Event.objects.select_for_update().get(pk=shift.event_id)
            current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=shift.pk)
            locked_zone = (
                Zone.objects.select_for_update(of=('self',))
                .select_related('zone_lead')
                .get(pk=current_zone_id)
            )
            if locked_zone.zone_lead_id != actor.id:
                raise PermissionDenied('You are no longer assigned as the Zone Lead for this zone.')

            locked_shift = Shift.objects.select_for_update(of=('self',)).get(pk=shift.pk)
            if locked_shift.status != Shift.Status.PUBLISHED or locked_event.status == Event.Status.CANCELLED:
                raise ValidationError('Completion reports can only be submitted for active Published shifts.')

            locked_tasks = list(
                ShiftTask.objects.select_for_update(of=('self',))
                .select_related('primary_assignee', 'verified_by')
                .filter(shift=locked_shift)
                .order_by('id')
            )

            existing_report = (
                ShiftCompletionReport.objects.select_for_update(of=('self',))
                .filter(shift=locked_shift)
                .first()
            )
            if existing_report is not None:
                if existing_report.review_status != ShiftCompletionReport.ReviewStatus.REVISION_REQUESTED:
                    raise ValidationError(
                        'A completion report has already been submitted and cannot be modified unless the Organizer requests a revision.'
                    )
                action_name = 'SHIFT_REPORT_REVISED'

            incomplete_required = [
                t for t in locked_tasks
                if t.is_required and (
                    t.status != ShiftTask.Status.VERIFIED
                    or t.needs_reassignment
                    or t.primary_assignee_id is None
                )
            ]
            incomplete_optional = [
                t for t in locked_tasks
                if not t.is_required and (
                    t.status != ShiftTask.Status.VERIFIED
                    or t.needs_reassignment
                    or t.primary_assignee_id is None
                )
            ]

            if outcome == ShiftCompletionReport.Outcome.COMPLETED:
                if incomplete_required:
                    titles = ', '.join(t.title for t in incomplete_required)
                    raise ValidationError(
                        f'Cannot submit Completed outcome while required tasks remain unverified or unassigned: {titles}.'
                    )
                if incomplete_optional and not cleaned_optional:
                    raise ValidationError(
                        {'optional_tasks_notes': 'Incomplete optional tasks must be documented before submitting a Completed report.'}
                    )
            else:
                if not cleaned_summary:
                    raise ValidationError(
                        {'summary_remarks': 'A non-empty explanation of outstanding work or delays is required.'}
                    )
                if incomplete_optional and not cleaned_optional:
                    cleaned_optional = 'Incomplete optional tasks: ' + ', '.join(
                        f'{t.title} ({t.get_status_display()})' for t in incomplete_optional
                    )

            snapshot = _build_report_task_snapshot(locked_tasks)

            if existing_report is None:
                report = ShiftCompletionReport.objects.create(
                    shift=locked_shift,
                    outcome=outcome,
                    review_status=ShiftCompletionReport.ReviewStatus.PENDING_REVIEW,
                    submitted_by=actor,
                )
                next_version = 1
                previous_state = None
            else:
                report = existing_report
                previous_state = {
                    'report_id': report.id,
                    'outcome': report.outcome,
                    'review_status': report.review_status,
                    'version': report.current_revision.version_number if report.current_revision_id else 0,
                }
                latest_rev = (
                    ShiftCompletionReportRevision.objects.filter(report=report)
                    .order_by('-version_number')
                    .first()
                )
                next_version = (latest_rev.version_number + 1) if latest_rev else 1

            revision = ShiftCompletionReportRevision.objects.create(
                report=report,
                version_number=next_version,
                outcome=outcome,
                summary_remarks=cleaned_summary,
                optional_tasks_notes=cleaned_optional,
                task_snapshot=snapshot,
                submitted_by=actor,
            )
            report.current_revision = revision
            report.outcome = outcome
            report.review_status = ShiftCompletionReport.ReviewStatus.PENDING_REVIEW
            report.submitted_by = actor
            report.save()

            record_audit_log(
                actor=actor,
                action=action_name,
                entity_type='ShiftCompletionReport',
                entity_id=report.id,
                previous_state=previous_state,
                new_state={
                    'report_id': report.id,
                    'revision_id': revision.id,
                    'version_number': revision.version_number,
                    'shift_id': locked_shift.id,
                    'outcome': outcome,
                    'review_status': report.review_status,
                },
                reason=cleaned_summary or cleaned_optional,
            )
            return report
    except ValidationError as exc:
        error_summary = '; '.join(exc.messages)
        record_failed_audit_log(
            actor=actor,
            action=action_name,
            entity_type='Shift',
            entity_id=shift.id,
            previous_state=_serialize_shift(shift),
            new_state={'attempted_outcome': outcome},
            reason=cleaned_summary or error_summary,
            details=error_summary,
        )
        raise


def review_shift_completion_report(
    *,
    actor: User,
    report: ShiftCompletionReport,
    decision: str,
    review_notes: str = '',
) -> ShiftCompletionReportReview:
    """Organizer (event owner) or Admin acknowledges or requests revision on the current immutable report revision."""
    if not is_event_organizer(actor, report.shift.event):
        raise PermissionDenied('Only the Event Organizer or Admin can review shift completion reports.')

    if decision not in ShiftCompletionReportReview.Decision.values:
        raise ValidationError({'decision': 'Invalid report review decision.'})

    cleaned_notes = (review_notes or '').strip()
    if decision == ShiftCompletionReportReview.Decision.REVISION_REQUESTED and not cleaned_notes:
        raise ValidationError(
            {'review_notes': 'A non-empty explanation is required when requesting a report revision.'}
        )

    try:
        with maintenance_write_transaction():
            Event.objects.select_for_update().get(pk=report.shift.event_id)
            current_zone_id = Shift.objects.values_list('zone_id', flat=True).get(pk=report.shift_id)
            Zone.objects.select_for_update(of=('self',)).get(pk=current_zone_id)
            Shift.objects.select_for_update(of=('self',)).get(pk=report.shift_id)
            locked_report = (
                ShiftCompletionReport.objects.select_for_update(of=('self',))
                .select_related('current_revision')
                .get(pk=report.pk)
            )

            if locked_report.review_status != ShiftCompletionReport.ReviewStatus.PENDING_REVIEW:
                raise ValidationError(
                    'Only reports currently pending review can be acknowledged or sent back for revision.'
                )
            if locked_report.current_revision is None:
                raise ValidationError('No submitted report snapshot exists to review.')

            previous_state = {
                'report_id': locked_report.id,
                'review_status': locked_report.review_status,
                'version_number': locked_report.current_revision.version_number,
            }
            review = ShiftCompletionReportReview.objects.create(
                revision=locked_report.current_revision,
                decision=decision,
                reviewed_by=actor,
                review_notes=cleaned_notes,
            )
            locked_report.review_status = decision
            locked_report.save(update_fields=['review_status', 'updated_at'])

            record_audit_log(
                actor=actor,
                action='SHIFT_REPORT_REVIEWED',
                entity_type='ShiftCompletionReport',
                entity_id=locked_report.id,
                previous_state=previous_state,
                new_state={
                    'report_id': locked_report.id,
                    'revision_id': locked_report.current_revision_id,
                    'version_number': locked_report.current_revision.version_number,
                    'review_status': locked_report.review_status,
                    'review_id': review.id,
                },
                reason=cleaned_notes,
            )
            return review
    except ValidationError as exc:
        error_summary = '; '.join(exc.messages)
        record_failed_audit_log(
            actor=actor,
            action='SHIFT_REPORT_REVIEWED',
            entity_type='ShiftCompletionReport',
            entity_id=report.id,
            previous_state={'review_status': report.review_status},
            new_state={'attempted_decision': decision},
            reason=cleaned_notes or error_summary,
            details=error_summary,
        )
        raise
