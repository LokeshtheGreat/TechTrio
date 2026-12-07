"""Read-only selectors for the Admin Governance Command Centre dashboard."""
from __future__ import annotations

from collections import defaultdict

from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import AccountDeletionRequest, User
from audit.models import AuditLog
from audit.selectors import prepare_audit_entries_for_display
from events.models import Announcement, Event, Zone
from shifts.models import Shift, ShiftCompletionReport, Signup

# Routine session/account lifecycle actions excluded from the Governance Activity feed.
EXCLUDED_SESSION_ACTIONS = {
    'USER_SESSION_CREATED',
    'USER_SESSION_KEY_ROTATED',
    'USER_SESSION_REVOKED',
    'USER_SESSIONS_BULK_REVOKED',
}

EXCLUDED_ACCOUNT_ACTIONS = {
    'USER_REGISTERED',
    'USER_EMAIL_CHANGED',
    'USER_PASSWORD_CHANGED',
}

# Substantive governance, operational lifecycle, and override actions surfaced on the Admin Dashboard.
GOVERNANCE_ACTION_LABELS: dict[str, str] = {
    'EVENT_CREATED': 'Event Created',
    'EVENT_UPDATED': 'Event Updated',
    'EVENT_STATUS_CHANGED': 'Event Status Changed',
    'EVENT_PUBLISHED': 'Event Published',
    'EVENT_COMPLETED': 'Event Completed',
    'EVENT_CANCELLED': 'Event Cancelled',
    'EVENT_ORGANIZER_REASSIGNED': 'Event Organizer Reassigned',
    'ZONE_CREATED': 'Zone Created',
    'ZONE_UPDATED': 'Zone Updated',
    'ZONE_LEAD_ASSIGNED': 'Zone Lead Assigned',
    'ZONE_LEAD_CHANGED': 'Zone Lead Changed',
    'ZONE_LEAD_REMOVED': 'Zone Lead Removed',
    'SHIFT_CREATED': 'Shift Created',
    'SHIFT_UPDATED': 'Shift Updated',
    'SHIFT_PUBLISHED': 'Shift Published',
    'SHIFT_CANCELLED': 'Shift Cancelled',
    'SIGNUP_CREATED': 'Signup Submitted',
    'SIGNUP_APPROVED': 'Signup Approved',
    'SIGNUP_REJECTED': 'Signup Rejected',
    'SIGNUP_WITHDRAWN': 'Signup Withdrawn',
    'SIGNUP_CANCELLED_BY_VOLUNTEER': 'Signup Cancelled (Volunteer)',
    'SIGNUP_CANCELLED_BY_ZONE_LEAD': 'Signup Cancelled (Zone Lead)',
    'SIGNUP_CANCELLED_BY_SHIFT': 'Signup Cancelled (Shift)',
    'ADMIN_OVERRIDE_SIGNUP_APPROVED': 'Admin Override: Signup Approved',
    'ADMIN_OVERRIDE_SIGNUP_REJECTED': 'Admin Override: Signup Rejected',
    'ADMIN_OVERRIDE_SIGNUP_CANCELLED': 'Admin Override: Signup Cancelled',
    'ADMIN_OVERRIDE_ATTENDANCE_RECORDED': 'Admin Override: Attendance Recorded',
    'ANNOUNCEMENT_CREATED': 'Announcement Published',
    'ANNOUNCEMENT_UPDATED': 'Announcement Updated',
    'ANNOUNCEMENT_DEACTIVATED': 'Announcement Deactivated',
    'USER_ROLE_CHANGED': 'User Role Changed',
    'USER_EMAIL_VERIFIED': 'User Email Verified',
    'ACCOUNT_DELETION_REQUESTED': 'Deletion Request Submitted',
    'ACCOUNT_DELETION_APPROVED': 'Deletion Request Approved',
    'ACCOUNT_DELETION_REJECTED': 'Deletion Request Rejected',
    'USER_ACCOUNT_DELETED': 'Account Permanently Deleted',
    'USER_ACCOUNT_DELETE_BLOCKED': 'Account Deletion Blocked',
    'SYSTEM_OPERATIONAL_RESET': 'Operational Data Reset',
    'SYSTEM_COMPLETE_RESET': 'Complete System Reset',
}

APPROVED_ADMIN_ACTIONS = set(GOVERNANCE_ACTION_LABELS.keys())

_ENTITY_TYPE_LABELS: dict[str, str] = {
    'Event': 'Event',
    'Shift': 'Shift',
    'Zone': 'Zone',
    'User': 'Account',
    'Announcement': 'Announcement',
    'Signup': 'Signup',
    'AccountDeletionRequest': 'Deletion Request',
    'SystemReset': 'System',
}


def _parse_int_id(raw_id: str | None) -> int | None:
    if not raw_id:
        return None
    text = str(raw_id).strip()
    return int(text) if text.isdigit() else None


def _bulk_resolve_entity_names(entries: list[AuditLog]) -> dict[tuple[str, str], str]:
    """Resolve display names for referenced AuditLog entities in bounded batch queries."""
    ids_by_type: dict[str, set[int]] = defaultdict(set)
    for entry in entries:
        pk = _parse_int_id(entry.entity_id)
        if pk is not None and entry.entity_type in {
            'Event',
            'Shift',
            'Zone',
            'User',
            'Announcement',
            'Signup',
            'AccountDeletionRequest',
        }:
            ids_by_type[entry.entity_type].add(pk)

    resolved: dict[tuple[str, str], str] = {}

    if ids_by_type['Event']:
        for obj in Event.objects.filter(pk__in=ids_by_type['Event']).only('id', 'title'):
            resolved[('Event', str(obj.pk))] = obj.title

    if ids_by_type['Shift']:
        for obj in Shift.objects.filter(pk__in=ids_by_type['Shift']).only('id', 'title'):
            resolved[('Shift', str(obj.pk))] = obj.title

    if ids_by_type['Zone']:
        for obj in Zone.objects.select_related('event').filter(pk__in=ids_by_type['Zone']).only(
            'id', 'name', 'event__title'
        ):
            resolved[('Zone', str(obj.pk))] = f'{obj.name} ({obj.event.title})'

    if ids_by_type['User']:
        for obj in User.objects.filter(pk__in=ids_by_type['User']).only(
            'id', 'username', 'is_deleted'
        ):
            resolved[('User', str(obj.pk))] = obj.display_username

    if ids_by_type['Announcement']:
        for obj in Announcement.objects.filter(pk__in=ids_by_type['Announcement']).only('id', 'title'):
            resolved[('Announcement', str(obj.pk))] = obj.title

    if ids_by_type['Signup']:
        for obj in Signup.objects.select_related('shift', 'volunteer').filter(
            pk__in=ids_by_type['Signup']
        ).only('id', 'shift__title', 'volunteer__username', 'volunteer__is_deleted'):
            resolved[('Signup', str(obj.pk))] = (
                f'{obj.shift.title} ({obj.volunteer.display_username})'
            )

    if ids_by_type['AccountDeletionRequest']:
        for obj in AccountDeletionRequest.objects.select_related('requester').filter(
            pk__in=ids_by_type['AccountDeletionRequest']
        ).only('id', 'requester__username', 'requester__first_name', 'requester__last_name', 'requester__is_deleted'):
            resolved[('AccountDeletionRequest', str(obj.pk))] = (
                f'#{obj.pk} ({obj.requester.display_name})'
            )

    return resolved


def _get_priority_action_counts() -> dict[str, int]:
    pending_deletion_requests_count = AccountDeletionRequest.objects.filter(
        status=AccountDeletionRequest.Status.PENDING,
    ).count()

    signup_counts = Signup.objects.filter(status=Signup.Status.PENDING).aggregate(
        pending_requests_count=Count('id'),
        unassigned_pending_count=Count(
            'id',
            filter=Q(
                shift__zone__zone_lead__isnull=True,
                shift__status=Shift.Status.PUBLISHED,
                shift__event__status=Event.Status.PUBLISHED,
            ),
        ),
    )

    zone_counts = Zone.objects.filter(zone_lead__isnull=True).aggregate(
        published_unassigned_zones_count=Count('id', filter=Q(event__status=Event.Status.PUBLISHED)),
        draft_unassigned_zones_count=Count('id', filter=Q(event__status=Event.Status.DRAFT)),
    )

    total_unassigned_zones_count = (
        (zone_counts['published_unassigned_zones_count'] or 0)
        + (zone_counts['draft_unassigned_zones_count'] or 0)
    )

    return {
        'pending_deletion_requests_count': pending_deletion_requests_count,
        'pending_requests_count': signup_counts['pending_requests_count'] or 0,
        'unassigned_pending_count': signup_counts['unassigned_pending_count'] or 0,
        'published_unassigned_zones_count': zone_counts['published_unassigned_zones_count'] or 0,
        'draft_unassigned_zones_count': zone_counts['draft_unassigned_zones_count'] or 0,
        'total_unassigned_zones_count': total_unassigned_zones_count,
    }


def _get_platform_overview_metrics(current_ts) -> dict[str, int]:
    user_stats = User.objects.aggregate(
        active_users_count=Count('id', filter=Q(is_active=True, is_deleted=False)),
        inactive_users_count=Count('id', filter=Q(is_active=False, is_deleted=False)),
        deleted_users_count=Count('id', filter=Q(is_deleted=True)),
        admin_count=Count('id', filter=Q(role=User.Role.ADMIN, is_active=True, is_deleted=False)),
        organizer_count=Count(
            'id', filter=Q(role=User.Role.ORGANIZER, is_active=True, is_deleted=False)
        ),
        zone_lead_count=Count(
            'id', filter=Q(role=User.Role.ZONE_LEAD, is_active=True, is_deleted=False)
        ),
        volunteer_count=Count(
            'id', filter=Q(role=User.Role.VOLUNTEER, is_active=True, is_deleted=False)
        ),
        unverified_volunteers_count=Count(
            'id',
            filter=Q(
                role=User.Role.VOLUNTEER,
                is_active=True,
                is_deleted=False,
                is_email_verified=False,
                is_legacy_email_exempt=False,
            ),
        ),
        two_factor_enabled_count=Count(
            'id',
            filter=Q(is_active=True, is_deleted=False, is_two_factor_enabled=True),
        ),
    )

    event_stats = Event.objects.aggregate(
        total_events_count=Count('id'),
        published_events_count=Count('id', filter=Q(status=Event.Status.PUBLISHED)),
        draft_events_count=Count('id', filter=Q(status=Event.Status.DRAFT)),
        completed_events_count=Count('id', filter=Q(status=Event.Status.COMPLETED)),
        cancelled_events_count=Count('id', filter=Q(status=Event.Status.CANCELLED)),
    )

    shift_stats = Shift.objects.aggregate(
        total_shifts_count=Count('id'),
        upcoming_shifts_count=Count(
            'id',
            filter=Q(
                status=Shift.Status.PUBLISHED,
                event__status=Event.Status.PUBLISHED,
                start_time__gt=current_ts,
            ),
        ),
        active_shifts_count=Count(
            'id',
            filter=Q(
                status=Shift.Status.PUBLISHED,
                event__status=Event.Status.PUBLISHED,
                start_time__lte=current_ts,
                end_time__gt=current_ts,
            ),
        ),
        draft_shifts_count=Count('id', filter=Q(status=Shift.Status.DRAFT)),
    )

    report_stats = ShiftCompletionReport.objects.aggregate(
        reports_pending_review_count=Count(
            'id',
            filter=Q(review_status=ShiftCompletionReport.ReviewStatus.PENDING_REVIEW),
        ),
        reports_revision_requested_count=Count(
            'id',
            filter=Q(review_status=ShiftCompletionReport.ReviewStatus.REVISION_REQUESTED),
        ),
    )

    active_announcements_count = Announcement.objects.filter(is_active=True).count()

    return {
        **user_stats,
        **event_stats,
        **shift_stats,
        **report_stats,
        'active_announcements_count': active_announcements_count,
    }


def _get_admin_work_queues() -> dict[str, list]:
    pending_deletion_queue = list(
        AccountDeletionRequest.objects.filter(status=AccountDeletionRequest.Status.PENDING)
        .select_related('requester')
        .order_by('requested_at', 'id')[:5]
    )

    unassigned_signup_queue = list(
        Signup.objects.filter(
            status=Signup.Status.PENDING,
            shift__zone__zone_lead__isnull=True,
            shift__status=Shift.Status.PUBLISHED,
            shift__event__status=Event.Status.PUBLISHED,
        )
        .select_related('volunteer', 'shift', 'shift__zone', 'shift__event')
        .order_by('shift__start_time', 'created_at', 'id')[:5]
    )

    return {
        'pending_deletion_queue': pending_deletion_queue,
        'unassigned_signup_queue': unassigned_signup_queue,
    }


def _get_recent_governance_activity(*, limit: int = 8) -> list[dict]:
    raw_entries = list(
        AuditLog.objects.select_related('actor')
        .exclude(action__in=EXCLUDED_SESSION_ACTIONS)
        .exclude(action__in=EXCLUDED_ACCOUNT_ACTIONS)
        .filter(action__in=APPROVED_ADMIN_ACTIONS)
        .order_by('-timestamp', '-id')[:limit]
    )
    sanitized_entries = prepare_audit_entries_for_display(raw_entries)
    resolved_names = _bulk_resolve_entity_names(sanitized_entries)

    activities: list[dict] = []
    for entry in sanitized_entries:
        is_failure = entry.result == AuditLog.Result.FAILURE
        activities.append({
            'entry': entry,
            'action_label': GOVERNANCE_ACTION_LABELS.get(
                entry.action, entry.action.replace('_', ' ').title()
            ),
            'entity_label': _ENTITY_TYPE_LABELS.get(entry.entity_type, entry.entity_type),
            'resource_name': resolved_names.get((entry.entity_type, str(entry.entity_id)), ''),
            'result_badge_class': 'badge-cancelled' if is_failure else 'badge-published',
            'result_label': entry.get_result_display(),
        })
    return activities


def get_admin_dashboard_context(*, now=None) -> dict:
    """Return complete, N+1-free context for the Admin Governance Command Centre."""
    current_ts = now or timezone.now()
    return {
        **_get_priority_action_counts(),
        **_get_platform_overview_metrics(current_ts),
        **_get_admin_work_queues(),
        'activities': _get_recent_governance_activity(limit=8),
    }
