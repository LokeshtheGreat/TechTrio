"""Read-only selectors for the Admin Governance Command Centre dashboard."""
from __future__ import annotations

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
# Display labels and safe entity descriptions come exclusively from audit.presentation.
APPROVED_ADMIN_ACTIONS = frozenset({
    'EVENT_CREATED',
    'EVENT_UPDATED',
    'EVENT_STATUS_CHANGED',
    'EVENT_ORGANIZER_REASSIGNED',
    'ZONE_CREATED',
    'ZONE_UPDATED',
    'ZONE_LEAD_ASSIGNED',
    'ZONE_LEAD_CHANGED',
    'ZONE_LEAD_REMOVED',
    'SHIFT_CREATED',
    'SHIFT_UPDATED',
    'SHIFT_PUBLISHED',
    'SHIFT_CANCELLED',
    'SIGNUP_CREATED',
    'SIGNUP_APPROVED',
    'SIGNUP_REJECTED',
    'SIGNUP_WITHDRAWN',
    'SIGNUP_CANCELLED_BY_VOLUNTEER',
    'SIGNUP_CANCELLED_BY_ZONE_LEAD',
    'SIGNUP_CANCELLED_BY_SHIFT',
    'ADMIN_OVERRIDE_SIGNUP_APPROVED',
    'ADMIN_OVERRIDE_SIGNUP_REJECTED',
    'ADMIN_OVERRIDE_SIGNUP_CANCELLED',
    'ADMIN_OVERRIDE_ATTENDANCE_RECORDED',
    'ANNOUNCEMENT_CREATED',
    'ANNOUNCEMENT_UPDATED',
    'ANNOUNCEMENT_DEACTIVATED',
    'USER_ROLE_CHANGED',
    'USER_EMAIL_VERIFIED',
    'USER_ACCOUNT_DELETION_REQUESTED',
    'USER_ACCOUNT_DELETION_APPROVED',
    'USER_ACCOUNT_DELETION_REJECTED',
    'USER_ACCOUNT_DELETED',
    'USER_ACCOUNT_DELETE_BLOCKED',
    'SYSTEM_OPERATIONAL_RESET',
    'SYSTEM_COMPLETE_RESET',
})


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

    activities: list[dict] = []
    for entry in sanitized_entries:
        activities.append({
            'entry': entry,
            'action_label': entry.display_action,
            'entity_label': entry.display_entity_type,
            'resource_name': entry.display_entity,
            'result_badge_class': entry.result_badge_class,
            'result_label': entry.display_result or '—',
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
