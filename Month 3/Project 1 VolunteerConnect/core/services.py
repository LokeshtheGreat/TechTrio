"""Transactional system data reset services for Admin-only System Management."""
from django.contrib.admin.models import LogEntry
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from audit.services import (
    OPERATIONAL_AUDIT_ENTITY_TYPES,
    SYSTEM_RESET_ENTITY_TYPE,
    purge_non_reset_audit_logs_for_complete_reset,
    purge_operational_audit_logs,
    record_audit_log,
    record_failed_audit_log,
)
from chat.models import ChatMessage, ChatReadCursor, ChatRoom
from core.locks import acquire_maintenance_exclusive_lock
from core.permissions import is_admin
from events.models import Announcement, Event, EventRegistration, Zone
from shifts.models import (
    Attendance,
    Notification,
    Shift,
    ShiftCompletionReport,
    ShiftCompletionReportReview,
    ShiftCompletionReportRevision,
    ShiftTask,
    ShiftTaskCollaborator,
    Signup,
    TaskSubmission,
)

OPERATIONAL_RESET_PHRASE = 'RESET OPERATIONAL DATA'
COMPLETE_RESET_PHRASE = 'DELETE ALL NON-ADMIN DATA'


def _maintenance_lock_checkpoint() -> None:
    """No-op checkpoint inside atomic reset after acquiring exclusive lock (hook for tests)."""


def _post_delete_checkpoint() -> None:
    """No-op checkpoint inside atomic reset after deletions before commit (hook for tests)."""


def _deleted_count_for(delete_result: tuple[int, dict[str, int]], model) -> int:
    _, per_model = delete_result
    return int(per_model.get(model._meta.label, 0))


def _assert_reset_authorized(actor: User) -> None:
    if not is_admin(actor):
        raise PermissionDenied('Only authenticated active Administrators can perform system data resets.')


def _validate_confirmation_inputs(
    *,
    actor: User,
    expected_phrase: str,
    confirmation_phrase: str,
    password: str,
    confirmed: bool,
    action_name: str,
) -> None:
    if not confirmed:
        record_failed_audit_log(
            actor=actor,
            action=action_name,
            entity_type=SYSTEM_RESET_ENTITY_TYPE,
            entity_id=actor.pk,
            reason='Explicit irreversible confirmation checkbox was not checked.',
        )
        raise ValidationError('You must explicitly confirm that you understand this operation cannot be undone.')

    if (confirmation_phrase or '').strip() != expected_phrase:
        record_failed_audit_log(
            actor=actor,
            action=action_name,
            entity_type=SYSTEM_RESET_ENTITY_TYPE,
            entity_id=actor.pk,
            reason='Invalid confirmation phrase provided for system reset.',
        )
        raise ValidationError(
            {'confirmation_phrase': f'Confirmation phrase must match "{expected_phrase}" exactly.'}
        )

    if not password or not actor.check_password(password):
        record_failed_audit_log(
            actor=actor,
            action=action_name,
            entity_type=SYSTEM_RESET_ENTITY_TYPE,
            entity_id=actor.pk,
            reason='Admin password verification failed for system reset.',
        )
        raise ValidationError({'password': 'Incorrect Administrator password.'})


def get_system_reset_preview_counts(*, actor: User) -> dict:
    """Return live record and account counts affected by Operational and Complete resets."""
    _assert_reset_authorized(actor)

    events_count = Event.objects.count()
    event_registrations_count = EventRegistration.objects.count()
    zones_count = Zone.objects.count()
    shifts_count = Shift.objects.count()
    signups_count = Signup.objects.count()
    attendances_count = Attendance.objects.count()
    notifications_count = Notification.objects.count()
    announcements_count = Announcement.objects.count()
    platform_announcements_count = Announcement.objects.filter(event__isnull=True).count()
    shift_tasks_count = ShiftTask.objects.count()
    task_collaborators_count = ShiftTaskCollaborator.objects.count()
    task_submissions_count = TaskSubmission.objects.count()
    completion_reports_count = ShiftCompletionReport.objects.count()
    completion_report_revisions_count = ShiftCompletionReportRevision.objects.count()
    completion_report_reviews_count = ShiftCompletionReportReview.objects.count()
    chat_rooms_count = ChatRoom.objects.count()
    chat_messages_count = ChatMessage.objects.count()
    chat_read_cursors_count = ChatReadCursor.objects.count()
    operational_audit_logs_count = AuditLog.objects.filter(
        entity_type__in=OPERATIONAL_AUDIT_ENTITY_TYPES
    ).count()

    total_operational_records = (
        events_count
        + event_registrations_count
        + zones_count
        + shifts_count
        + signups_count
        + attendances_count
        + notifications_count
        + announcements_count
        + shift_tasks_count
        + task_collaborators_count
        + task_submissions_count
        + completion_reports_count
        + completion_report_revisions_count
        + completion_report_reviews_count
        + chat_rooms_count
        + chat_messages_count
        + chat_read_cursors_count
        + operational_audit_logs_count
    )

    non_retained_users = User.objects.exclude(pk=actor.pk)
    organizers_count = non_retained_users.filter(role=User.Role.ORGANIZER).count()
    zone_leads_count = non_retained_users.filter(role=User.Role.ZONE_LEAD).count()
    volunteers_count = non_retained_users.filter(role=User.Role.VOLUNTEER).count()
    other_admins_count = non_retained_users.filter(role=User.Role.ADMIN).count()
    total_users_to_delete = non_retained_users.count()
    total_users_preserved = User.objects.count()

    non_reset_audit_logs_count = AuditLog.objects.exclude(entity_type=SYSTEM_RESET_ENTITY_TYPE).count()
    user_governance_audit_logs_count = AuditLog.objects.filter(entity_type='User').count()
    system_reset_audit_logs_count = AuditLog.objects.filter(entity_type=SYSTEM_RESET_ENTITY_TYPE).count()

    admin_log_entries_to_delete = LogEntry.objects.exclude(user_id=actor.pk).count()
    user_group_links_to_delete = User.groups.through.objects.exclude(user_id=actor.pk).count()
    user_permission_links_to_delete = User.user_permissions.through.objects.exclude(user_id=actor.pk).count()

    return {
        'events': events_count,
        'event_registrations': event_registrations_count,
        'zones': zones_count,
        'shifts': shifts_count,
        'signups': signups_count,
        'attendances': attendances_count,
        'notifications': notifications_count,
        'announcements': announcements_count,
        'platform_announcements': platform_announcements_count,
        'shift_tasks': shift_tasks_count,
        'task_collaborators': task_collaborators_count,
        'task_submissions': task_submissions_count,
        'completion_reports': completion_reports_count,
        'completion_report_revisions': completion_report_revisions_count,
        'completion_report_reviews': completion_report_reviews_count,
        'chat_rooms': chat_rooms_count,
        'chat_messages': chat_messages_count,
        'chat_read_cursors': chat_read_cursors_count,
        'operational_audit_logs': operational_audit_logs_count,
        'total_operational_records': total_operational_records,
        'total_users_preserved': total_users_preserved,
        'organizers_to_delete': organizers_count,
        'zone_leads_to_delete': zone_leads_count,
        'volunteers_to_delete': volunteers_count,
        'other_admins_to_delete': other_admins_count,
        'total_users_to_delete': total_users_to_delete,
        'non_reset_audit_logs_to_delete': non_reset_audit_logs_count,
        'user_governance_audit_logs': user_governance_audit_logs_count,
        'system_reset_audit_logs': system_reset_audit_logs_count,
        'admin_log_entries_to_delete': admin_log_entries_to_delete,
        'user_group_links_to_delete': user_group_links_to_delete,
        'user_permission_links_to_delete': user_permission_links_to_delete,
    }


def _lock_operational_roots() -> None:
    """Acquire row locks in canonical order before bulk deletion."""
    list(Event.objects.select_for_update().order_by('id').values_list('id', flat=True))
    list(EventRegistration.objects.select_for_update().order_by('id').values_list('id', flat=True))
    list(Zone.objects.select_for_update().order_by('id').values_list('id', flat=True))
    list(Shift.objects.select_for_update().order_by('id').values_list('id', flat=True))
    list(Signup.objects.select_for_update().order_by('id').values_list('id', flat=True))
    list(ChatRoom.objects.select_for_update().order_by('id').values_list('id', flat=True))


def _delete_operational_records_in_order() -> dict[str, int]:
    """Delete all operational records bottom-up honoring all PROTECT constraints."""
    chat_read_cursors_deleted = _deleted_count_for(
        ChatReadCursor.objects.all().delete(),
        ChatReadCursor,
    )
    chat_messages_deleted = _deleted_count_for(
        ChatMessage.objects.all().delete(),
        ChatMessage,
    )
    chat_rooms_deleted = _deleted_count_for(
        ChatRoom.objects.all().delete(),
        ChatRoom,
    )
    reviews_deleted = _deleted_count_for(
        ShiftCompletionReportReview.objects.all().delete(),
        ShiftCompletionReportReview,
    )
    # Break mutual PROTECT reference between ShiftCompletionReport.current_revision
    # and ShiftCompletionReportRevision.report before deleting revisions or reports.
    ShiftCompletionReport.objects.exclude(current_revision__isnull=True).update(current_revision=None)

    revisions_deleted = _deleted_count_for(
        ShiftCompletionReportRevision.objects.all().delete(),
        ShiftCompletionReportRevision,
    )
    reports_deleted = _deleted_count_for(
        ShiftCompletionReport.objects.all().delete(),
        ShiftCompletionReport,
    )
    submissions_deleted = _deleted_count_for(
        TaskSubmission.objects.all().delete(),
        TaskSubmission,
    )
    collaborators_deleted = _deleted_count_for(
        ShiftTaskCollaborator.objects.all().delete(),
        ShiftTaskCollaborator,
    )
    tasks_deleted = _deleted_count_for(
        ShiftTask.objects.all().delete(),
        ShiftTask,
    )
    notifications_deleted = _deleted_count_for(
        Notification.objects.all().delete(),
        Notification,
    )
    attendances_deleted = _deleted_count_for(
        Attendance.objects.all().delete(),
        Attendance,
    )
    signups_deleted = _deleted_count_for(
        Signup.objects.all().delete(),
        Signup,
    )
    shifts_deleted = _deleted_count_for(
        Shift.objects.all().delete(),
        Shift,
    )
    # Includes both event-scoped and platform-wide (event IS NULL) announcements.
    announcements_deleted = _deleted_count_for(
        Announcement.objects.all().delete(),
        Announcement,
    )
    event_registrations_deleted = _deleted_count_for(
        EventRegistration.objects.all().delete(),
        EventRegistration,
    )
    zones_deleted = _deleted_count_for(
        Zone.objects.all().delete(),
        Zone,
    )
    events_deleted = _deleted_count_for(
        Event.objects.all().delete(),
        Event,
    )

    return {
        'chat_read_cursors': chat_read_cursors_deleted,
        'chat_messages': chat_messages_deleted,
        'chat_rooms': chat_rooms_deleted,
        'completion_report_reviews': reviews_deleted,
        'completion_report_revisions': revisions_deleted,
        'completion_reports': reports_deleted,
        'task_submissions': submissions_deleted,
        'task_collaborators': collaborators_deleted,
        'shift_tasks': tasks_deleted,
        'notifications': notifications_deleted,
        'attendances': attendances_deleted,
        'signups': signups_deleted,
        'shifts': shifts_deleted,
        'announcements': announcements_deleted,
        'event_registrations': event_registrations_deleted,
        'zones': zones_deleted,
        'events': events_deleted,
    }


def _assert_zero_operational_records() -> None:
    remaining = [
        model.__name__
        for model in (
            ChatReadCursor,
            ChatMessage,
            ChatRoom,
            ShiftCompletionReportReview,
            ShiftCompletionReportRevision,
            ShiftCompletionReport,
            TaskSubmission,
            ShiftTaskCollaborator,
            ShiftTask,
            Notification,
            Attendance,
            Signup,
            Shift,
            Announcement,
            EventRegistration,
            Zone,
            Event,
        )
        if model.objects.exists()
    ]
    if remaining:
        raise RuntimeError(f'Operational records remained after reset: {", ".join(remaining)}')


def execute_operational_data_reset(
    *,
    actor: User,
    confirmation_phrase: str,
    password: str,
    confirmed: bool = True,
) -> dict:
    """Delete all operational data while preserving every user account and role."""
    _assert_reset_authorized(actor)
    _validate_confirmation_inputs(
        actor=actor,
        expected_phrase=OPERATIONAL_RESET_PHRASE,
        confirmation_phrase=confirmation_phrase,
        password=password,
        confirmed=confirmed,
        action_name='SYSTEM_OPERATIONAL_RESET',
    )

    with transaction.atomic():
        acquire_maintenance_exclusive_lock()
        locked_admin = User.objects.select_for_update().get(pk=actor.pk)
        if not locked_admin.is_active or locked_admin.role != User.Role.ADMIN:
            raise PermissionDenied('Only active Administrators can perform system data resets.')
        if not locked_admin.check_password(password):
            raise ValidationError({'password': 'Incorrect Administrator password.'})

        _lock_operational_roots()
        _maintenance_lock_checkpoint()

        deleted_counts = _delete_operational_records_in_order()
        deleted_counts['operational_audit_logs'] = purge_operational_audit_logs()

        _post_delete_checkpoint()
        _assert_zero_operational_records()

        executed_at = timezone.now()
        audit_entry = record_audit_log(
            actor=locked_admin,
            action='SYSTEM_OPERATIONAL_RESET',
            entity_type=SYSTEM_RESET_ENTITY_TYPE,
            entity_id=locked_admin.pk,
            previous_state=None,
            new_state={
                'operation': 'OPERATIONAL_DATA_RESET',
                'executed_at': executed_at.isoformat(),
                'deleted_counts': deleted_counts,
                'preserved_user_count': User.objects.count(),
            },
            reason='Admin-initiated Operational Data Reset.',
            details=(
                f'Deleted {sum(deleted_counts.values())} operational/audit records; '
                f'preserved {User.objects.count()} user accounts.'
            ),
        )
        return {
            'operation': 'OPERATIONAL_DATA_RESET',
            'executed_at': executed_at,
            'deleted_counts': deleted_counts,
            'preserved_user_count': User.objects.count(),
            'audit_log_id': audit_entry.id,
        }


def execute_complete_system_reset(
    *,
    actor: User,
    confirmation_phrase: str,
    password: str,
    confirmed: bool = True,
    session_key: str | None = None,
) -> dict:
    """Delete all operational data and every user account except the initiating Admin."""
    _assert_reset_authorized(actor)
    _validate_confirmation_inputs(
        actor=actor,
        expected_phrase=COMPLETE_RESET_PHRASE,
        confirmation_phrase=confirmation_phrase,
        password=password,
        confirmed=confirmed,
        action_name='SYSTEM_COMPLETE_RESET',
    )

    with transaction.atomic():
        acquire_maintenance_exclusive_lock()
        locked_admin = User.objects.select_for_update().get(pk=actor.pk)
        original_password_hash = locked_admin.password
        if not locked_admin.is_active or locked_admin.role != User.Role.ADMIN:
            raise PermissionDenied('Only active Administrators can perform system data resets.')
        if not locked_admin.check_password(password):
            raise ValidationError({'password': 'Incorrect Administrator password.'})

        _lock_operational_roots()
        list(
            User.objects.select_for_update()
            .exclude(pk=locked_admin.pk)
            .order_by('pk')
            .values_list('pk', flat=True)
        )
        _maintenance_lock_checkpoint()

        deleted_counts = _delete_operational_records_in_order()
        deleted_counts['non_reset_audit_logs'] = purge_non_reset_audit_logs_for_complete_reset(
            preserved_admin_id=locked_admin.pk,
        )

        group_link_model = User.groups.through
        perm_link_model = User.user_permissions.through
        deleted_counts['user_group_links'] = _deleted_count_for(
            group_link_model.objects.exclude(user_id=locked_admin.pk).delete(),
            group_link_model,
        )
        deleted_counts['user_permission_links'] = _deleted_count_for(
            perm_link_model.objects.exclude(user_id=locked_admin.pk).delete(),
            perm_link_model,
        )
        deleted_counts['django_admin_logs'] = _deleted_count_for(
            LogEntry.objects.exclude(user_id=locked_admin.pk).delete(),
            LogEntry,
        )
        deleted_counts['users'] = _deleted_count_for(
            User.objects.exclude(pk=locked_admin.pk).delete(),
            User,
        )

        _post_delete_checkpoint()
        _assert_zero_operational_records()

        # Mandatory pre-commit safeguards for Complete System Reset
        remaining_users = list(User.objects.all())
        if len(remaining_users) != 1 or remaining_users[0].pk != locked_admin.pk:
            raise RuntimeError('Complete System Reset safeguard failed: unexpected user count remaining.')
        preserved_admin = remaining_users[0]
        if preserved_admin.role != User.Role.ADMIN or not preserved_admin.is_active:
            raise RuntimeError('Complete System Reset safeguard failed: preserved account is not an active ADMIN.')
        if preserved_admin.password != original_password_hash:
            raise RuntimeError('Complete System Reset safeguard failed: preserved Admin password hash changed.')
        if session_key:
            session_valid = Session.objects.filter(
                session_key=session_key,
                expire_date__gt=timezone.now(),
            ).exists()
            if not session_valid:
                raise RuntimeError('Complete System Reset safeguard failed: initiating Admin session was invalidated.')

        executed_at = timezone.now()
        audit_entry = record_audit_log(
            actor=preserved_admin,
            action='SYSTEM_COMPLETE_RESET',
            entity_type=SYSTEM_RESET_ENTITY_TYPE,
            entity_id=preserved_admin.pk,
            previous_state=None,
            new_state={
                'operation': 'COMPLETE_SYSTEM_RESET',
                'executed_at': executed_at.isoformat(),
                'deleted_counts': deleted_counts,
                'preserved_admin_id': preserved_admin.pk,
            },
            reason='Admin-initiated Complete System Reset.',
            details=(
                f'Deleted {sum(deleted_counts.values())} operational/account/audit records; '
                f'preserved only Admin id={preserved_admin.pk} ({preserved_admin.username}).'
            ),
        )
        return {
            'operation': 'COMPLETE_SYSTEM_RESET',
            'executed_at': executed_at,
            'deleted_counts': deleted_counts,
            'preserved_admin_id': preserved_admin.pk,
            'audit_log_id': audit_entry.id,
        }
