"""Read-only account deletion eligibility evaluation services (Stage A6.2).

Evaluates role-based governance rules and active operational obligations without
modifying any database records. Designed to be called both for UI pre-flight
checks and inside a locked deletion transaction in later stages.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
from typing import Any

from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.db.models import Q
from django.utils import timezone

from accounts.models import (
    AccountDeletionRequest,
    EmailVerificationToken,
    SocialAccount,
    TwoFactorChallenge,
    TwoFactorRecoveryCode,
    User,
    UserSession,
)
from audit.models import AuditLog
from audit.services import (
    record_audit_log,
    redact_audit_logs_for_deleted_user,
    redact_exact_user_text,
)
from chat.models import ChatReadCursor
from core.locks import maintenance_write_transaction
from core.permissions import is_admin
from events.models import Announcement, Event, Zone
from shifts.models import (
    Notification,
    Shift,
    ShiftCompletionReport,
    ShiftCompletionReportRevision,
    ShiftTask,
    Signup,
)

DELETE_ACCOUNT_CONFIRMATION_PHRASE = 'DELETE MY ACCOUNT'


class DeletionBlockerCode:
    """Stable machine-readable codes explaining why an account cannot be deleted."""

    ACCOUNT_ALREADY_DELETED = 'ACCOUNT_ALREADY_DELETED'
    LAST_ACTIVE_ADMIN = 'LAST_ACTIVE_ADMIN'
    ADMIN_DEMOTION_REQUIRED = 'ADMIN_DEMOTION_REQUIRED'
    ORGANIZER_ACTIVE_EVENTS = 'ORGANIZER_ACTIVE_EVENTS'
    ORGANIZER_OUTSTANDING_COMPLETION_REPORTS = 'ORGANIZER_OUTSTANDING_COMPLETION_REPORTS'
    ZONE_LEAD_ACTIVE_ASSIGNMENTS = 'ZONE_LEAD_ACTIVE_ASSIGNMENTS'
    VOLUNTEER_ACTIVE_SHIFT_PARTICIPATION = 'VOLUNTEER_ACTIVE_SHIFT_PARTICIPATION'
    VOLUNTEER_UPCOMING_CONFIRMED_SIGNUPS = 'VOLUNTEER_UPCOMING_CONFIRMED_SIGNUPS'
    VOLUNTEER_PENDING_SIGNUPS = 'VOLUNTEER_PENDING_SIGNUPS'
    VOLUNTEER_OPEN_LIVE_SHIFT_TASKS = 'VOLUNTEER_OPEN_LIVE_SHIFT_TASKS'


@dataclass(frozen=True)
class DeletionBlocker:
    """Structured explanation of a single deletion blocker and its offending records."""

    code: str
    category: str
    title: str
    message: str
    records: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            'code': self.code,
            'category': self.category,
            'title': self.title,
            'message': self.message,
            'records': list(self.records),
        }


@dataclass(frozen=True)
class AccountDeletionEligibility:
    """Complete read-only eligibility evaluation result for a User account."""

    user_id: int
    role: str
    is_active: bool
    is_deleted: bool
    eligible: bool
    blockers: tuple[DeletionBlocker, ...]
    checked_at: datetime

    @property
    def blocker_codes(self) -> list[str]:
        return [blocker.code for blocker in self.blockers]

    def to_dict(self) -> dict[str, Any]:
        return {
            'user_id': self.user_id,
            'role': self.role,
            'is_active': self.is_active,
            'is_deleted': self.is_deleted,
            'eligible': self.eligible,
            'blocker_codes': self.blocker_codes,
            'blockers': [blocker.to_dict() for blocker in self.blockers],
            'checked_at': self.checked_at.isoformat(),
        }


ACTIVE_EVENT_STATUSES = (Event.Status.DRAFT, Event.Status.PUBLISHED)
OUTSTANDING_REPORT_STATUSES = (
    ShiftCompletionReport.ReviewStatus.PENDING_REVIEW,
    ShiftCompletionReport.ReviewStatus.REVISION_REQUESTED,
)


def _evaluate_admin_blockers(*, user_id: int, is_active: bool) -> list[DeletionBlocker]:
    active_admin_count = User.objects.filter(
        role=User.Role.ADMIN,
        is_active=True,
        is_deleted=False,
    ).count()
    admin_record = ({'model': 'User', 'id': user_id},)
    if is_active and active_admin_count <= 1:
        return [
            DeletionBlocker(
                code=DeletionBlockerCode.LAST_ACTIVE_ADMIN,
                category='ADMIN',
                title='Last active Administrator',
                message=(
                    'The last active Administrator account cannot be deleted. '
                    'Another active Administrator must be designated first.'
                ),
                records=admin_record,
            )
        ]
    return [
        DeletionBlocker(
            code=DeletionBlockerCode.ADMIN_DEMOTION_REQUIRED,
            category='ADMIN',
            title='Administrator role must be removed first',
            message=(
                'Administrator accounts must be demoted to a non-admin role by another '
                'Administrator before deletion.'
            ),
            records=admin_record,
        )
    ]


def _evaluate_organizer_blockers(*, user_id: int) -> list[DeletionBlocker]:
    blockers: list[DeletionBlocker] = []

    active_events = list(
        Event.objects.filter(
            organizer_id=user_id,
            status__in=ACTIVE_EVENT_STATUSES,
        )
        .order_by('start_date', 'id')
        .values('id', 'title', 'status', 'start_date', 'end_date')
    )
    if active_events:
        blockers.append(
            DeletionBlocker(
                code=DeletionBlockerCode.ORGANIZER_ACTIVE_EVENTS,
                category='ORGANIZER',
                title='Active or draft events owned',
                message=(
                    f'You still own {len(active_events)} Draft or Published event(s). '
                    'Transfer event ownership or complete/cancel those events before deleting your account.'
                ),
                records=tuple(
                    {
                        'model': 'Event',
                        'id': row['id'],
                        'title': row['title'],
                        'status': row['status'],
                        'start_date': row['start_date'].isoformat() if row['start_date'] else None,
                        'end_date': row['end_date'].isoformat() if row['end_date'] else None,
                    }
                    for row in active_events
                ),
            )
        )

    outstanding_reports = list(
        ShiftCompletionReport.objects.filter(
            shift__event__organizer_id=user_id,
            shift__event__status=Event.Status.COMPLETED,
            review_status__in=OUTSTANDING_REPORT_STATUSES,
        )
        .order_by('shift__event_id', 'shift_id', 'id')
        .values(
            'id',
            'review_status',
            'shift_id',
            'shift__title',
            'shift__event_id',
            'shift__event__title',
        )
    )
    if outstanding_reports:
        blockers.append(
            DeletionBlocker(
                code=DeletionBlockerCode.ORGANIZER_OUTSTANDING_COMPLETION_REPORTS,
                category='ORGANIZER',
                title='Unresolved completion reports on completed events',
                message=(
                    f'{len(outstanding_reports)} shift completion report(s) on your Completed events '
                    'still require review or acknowledgment before deletion.'
                ),
                records=tuple(
                    {
                        'model': 'ShiftCompletionReport',
                        'id': row['id'],
                        'review_status': row['review_status'],
                        'shift_id': row['shift_id'],
                        'shift_title': row['shift__title'],
                        'event_id': row['shift__event_id'],
                        'event_title': row['shift__event__title'],
                    }
                    for row in outstanding_reports
                ),
            )
        )

    return blockers


def _evaluate_zone_lead_blockers(*, user_id: int) -> list[DeletionBlocker]:
    active_zones = list(
        Zone.objects.filter(
            zone_lead_id=user_id,
            event__status__in=ACTIVE_EVENT_STATUSES,
        )
        .order_by('event_id', 'id')
        .values('id', 'name', 'event_id', 'event__title', 'event__status')
    )
    if not active_zones:
        return []

    return [
        DeletionBlocker(
            code=DeletionBlockerCode.ZONE_LEAD_ACTIVE_ASSIGNMENTS,
            category='ZONE_LEAD',
            title='Active Zone Lead assignment',
            message=(
                f'You are currently assigned as Zone Lead for {len(active_zones)} zone(s) '
                'belonging to Draft or Published events. Transfer or remove these assignments first.'
            ),
            records=tuple(
                {
                    'model': 'Zone',
                    'id': row['id'],
                    'name': row['name'],
                    'event_id': row['event_id'],
                    'event_title': row['event__title'],
                    'event_status': row['event__status'],
                }
                for row in active_zones
            ),
        )
    ]


def _evaluate_volunteer_blockers(*, user_id: int, check_ts: datetime) -> list[DeletionBlocker]:
    blockers: list[DeletionBlocker] = []

    live_signups = list(
        Signup.objects.filter(
            volunteer_id=user_id,
            status__in=[Signup.Status.PENDING, Signup.Status.CONFIRMED],
            shift__status=Shift.Status.PUBLISHED,
            shift__event__status__in=ACTIVE_EVENT_STATUSES,
            shift__end_time__gt=check_ts,
        )
        .order_by('shift__start_time', 'id')
        .values(
            'id',
            'status',
            'shift_id',
            'shift__title',
            'shift__start_time',
            'shift__end_time',
            'shift__event_id',
            'shift__event__title',
        )
    )

    in_progress_confirmed = []
    upcoming_confirmed = []
    pending_live = []

    for row in live_signups:
        record = {
            'model': 'Signup',
            'id': row['id'],
            'status': row['status'],
            'shift_id': row['shift_id'],
            'shift_title': row['shift__title'],
            'start_time': row['shift__start_time'].isoformat() if row['shift__start_time'] else None,
            'end_time': row['shift__end_time'].isoformat() if row['shift__end_time'] else None,
            'event_id': row['shift__event_id'],
            'event_title': row['shift__event__title'],
        }
        if row['status'] == Signup.Status.PENDING:
            pending_live.append(record)
        elif row['shift__start_time'] <= check_ts:
            in_progress_confirmed.append(record)
        else:
            upcoming_confirmed.append(record)

    if in_progress_confirmed:
        blockers.append(
            DeletionBlocker(
                code=DeletionBlockerCode.VOLUNTEER_ACTIVE_SHIFT_PARTICIPATION,
                category='VOLUNTEER',
                title='Active or in-progress shift participation',
                message=(
                    f'You have {len(in_progress_confirmed)} confirmed shift(s) currently in progress. '
                    'Wait until active shifts end or are resolved by a Zone Lead before deleting your account.'
                ),
                records=tuple(in_progress_confirmed),
            )
        )

    if upcoming_confirmed:
        blockers.append(
            DeletionBlocker(
                code=DeletionBlockerCode.VOLUNTEER_UPCOMING_CONFIRMED_SIGNUPS,
                category='VOLUNTEER',
                title='Upcoming confirmed shift signups',
                message=(
                    f'You have {len(upcoming_confirmed)} upcoming confirmed shift signup(s). '
                    'Cancel your upcoming confirmed signups in My Schedule before deleting your account.'
                ),
                records=tuple(upcoming_confirmed),
            )
        )

    if pending_live:
        blockers.append(
            DeletionBlocker(
                code=DeletionBlockerCode.VOLUNTEER_PENDING_SIGNUPS,
                category='VOLUNTEER',
                title='Pending shift signup requests',
                message=(
                    f'You have {len(pending_live)} pending shift signup request(s). '
                    'Withdraw your pending requests before deleting your account.'
                ),
                records=tuple(pending_live),
            )
        )

    open_live_tasks = list(
        ShiftTask.objects.filter(
            Q(primary_assignee_id=user_id) | Q(collaborator_links__volunteer_id=user_id),
            shift__status=Shift.Status.PUBLISHED,
            shift__event__status__in=ACTIVE_EVENT_STATUSES,
            shift__end_time__gt=check_ts,
            needs_reassignment=False,
        )
        .exclude(status=ShiftTask.Status.VERIFIED)
        .distinct()
        .order_by('shift__start_time', 'id')
        .values(
            'id',
            'title',
            'status',
            'primary_assignee_id',
            'shift_id',
            'shift__title',
            'shift__event_id',
            'shift__event__title',
        )
    )
    if open_live_tasks:
        blockers.append(
            DeletionBlocker(
                code=DeletionBlockerCode.VOLUNTEER_OPEN_LIVE_SHIFT_TASKS,
                category='VOLUNTEER',
                title='Open assigned tasks on live shifts',
                message=(
                    f'You are assigned to {len(open_live_tasks)} open task(s) on live shifts. '
                    'Complete or have those tasks reassigned before deleting your account.'
                ),
                records=tuple(
                    {
                        'model': 'ShiftTask',
                        'id': row['id'],
                        'title': row['title'],
                        'status': row['status'],
                        'assignment_role': (
                            'PRIMARY' if row['primary_assignee_id'] == user_id else 'COLLABORATOR'
                        ),
                        'shift_id': row['shift_id'],
                        'shift_title': row['shift__title'],
                        'event_id': row['shift__event_id'],
                        'event_title': row['shift__event__title'],
                    }
                    for row in open_live_tasks
                ),
            )
        )

    return blockers


def evaluate_account_deletion_eligibility(
    user: User,
    *,
    now: datetime | None = None,
) -> AccountDeletionEligibility:
    """Evaluate strictly read-only whether ``user`` is eligible for account deletion.

    Safe for pre-flight UI inspection and for re-checking inside a locked
    anonymization transaction on a ``select_for_update()`` User row.
    """
    if user is None or getattr(user, 'pk', None) is None:
        raise ValueError('A persisted User instance is required.')

    check_ts = now or timezone.now()
    user_snapshot = (
        User.objects.filter(pk=user.pk)
        .values('id', 'role', 'is_active', 'is_deleted')
        .first()
    )
    if user_snapshot is None:
        raise ValueError(f'User(pk={user.pk}) does not exist.')

    user_id = int(user_snapshot['id'])
    role = str(user_snapshot['role'])
    is_active = bool(user_snapshot['is_active'])
    is_deleted = bool(user_snapshot['is_deleted'])

    if is_deleted:
        blocker = DeletionBlocker(
            code=DeletionBlockerCode.ACCOUNT_ALREADY_DELETED,
            category='ACCOUNT',
            title='Account already deleted',
            message='This account has already been deleted and cannot enter the deletion workflow.',
            records=({'model': 'User', 'id': user_id},),
        )
        return AccountDeletionEligibility(
            user_id=user_id,
            role=role,
            is_active=is_active,
            is_deleted=True,
            eligible=False,
            blockers=(blocker,),
            checked_at=check_ts,
        )

    blockers: list[DeletionBlocker] = []
    if role == User.Role.ADMIN:
        blockers.extend(_evaluate_admin_blockers(user_id=user_id, is_active=is_active))

    blockers.extend(_evaluate_organizer_blockers(user_id=user_id))
    blockers.extend(_evaluate_zone_lead_blockers(user_id=user_id))
    blockers.extend(_evaluate_volunteer_blockers(user_id=user_id, check_ts=check_ts))

    return AccountDeletionEligibility(
        user_id=user_id,
        role=role,
        is_active=is_active,
        is_deleted=False,
        eligible=not blockers,
        blockers=tuple(blockers),
        checked_at=check_ts,
    )


class AccountDeletionBlockedError(ValidationError):
    """ValidationError carrying structured Stage A6.2 eligibility blockers."""

    def __init__(self, eligibility: AccountDeletionEligibility):
        self.eligibility = eligibility
        messages = [blocker.message for blocker in eligibility.blockers] or [
            'Account cannot be deleted while active responsibilities remain.'
        ]
        super().__init__(messages)


def _anonymization_checkpoint() -> None:
    """No-op checkpoint inside delete_and_anonymize_user_account for rollback/concurrency tests."""


def _redact_completion_report_snapshots_for_deleted_user(
    *,
    original_username: str,
    replacement_label: str = 'Deleted User',
    using: str | None = None,
) -> int:
    """Redact exact username strings inside immutable ShiftCompletionReportRevision task snapshots."""
    clean_user = (original_username or '').strip()
    if not clean_user:
        return 0

    conn = connections[using or 'default']
    if not conn.in_atomic_block:
        raise RuntimeError('Report snapshot redaction must run inside an atomic transaction.')

    table = conn.ops.quote_name(ShiftCompletionReportRevision._meta.db_table)
    escaped = clean_user.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    like_pattern = f'%{escaped}%'
    updated_count = 0

    with conn.cursor() as cursor:
        cursor.execute(
            f'SELECT id, task_snapshot FROM {table} WHERE task_snapshot::text LIKE %s ORDER BY id FOR UPDATE',
            [like_pattern],
        )
        rows = cursor.fetchall()
        for row_id, raw_snapshot in rows:
            snapshot = (
                json.loads(raw_snapshot)
                if isinstance(raw_snapshot, (str, bytes, bytearray))
                else raw_snapshot
            )
            if not isinstance(snapshot, list):
                continue

            changed = False
            updated_snapshot = []
            for item in snapshot:
                if not isinstance(item, dict):
                    updated_snapshot.append(item)
                    continue
                new_item = dict(item)
                for key in ('primary_assignee', 'verified_by'):
                    if new_item.get(key) == clean_user:
                        new_item[key] = replacement_label
                        changed = True
                collabs = new_item.get('collaborators')
                if isinstance(collabs, list):
                    new_collabs = [
                        replacement_label if c == clean_user else c
                        for c in collabs
                    ]
                    if new_collabs != collabs:
                        new_item['collaborators'] = new_collabs
                        changed = True
                updated_snapshot.append(new_item)

            if changed:
                cursor.execute(
                    f'UPDATE {table} SET task_snapshot = %s WHERE id = %s',
                    [json.dumps(updated_snapshot, ensure_ascii=False), row_id],
                )
                updated_count += int(cursor.rowcount or 0)

    return updated_count


def _redact_announcements_for_deleted_user(
    *,
    original_username: str,
    original_email: str,
    replacement_label: str = 'Deleted User',
) -> int:
    """Redact exact @username and email references in Announcements (e.g., task detachment alerts)."""
    clean_user = (original_username or '').strip()
    clean_email = (original_email or '').strip().lower()
    if not clean_user and not clean_email:
        return 0

    filter_q = Q()
    if clean_user:
        filter_q |= Q(title__contains=clean_user) | Q(message__contains=clean_user)
    if clean_email:
        filter_q |= Q(title__icontains=clean_email) | Q(message__icontains=clean_email)

    updated_count = 0
    for ann in Announcement.objects.select_for_update().filter(filter_q).order_by('id'):
        new_title = redact_exact_user_text(
            ann.title,
            original_username=clean_user,
            original_email=clean_email,
            replacement_label=replacement_label,
        )
        new_message = redact_exact_user_text(
            ann.message,
            original_username=clean_user,
            original_email=clean_email,
            replacement_label=replacement_label,
        )
        update_fields: list[str] = []
        if new_title != ann.title:
            ann.title = new_title[:200]
            update_fields.append('title')
        if new_message != ann.message:
            ann.message = new_message
            update_fields.append('message')
        if update_fields:
            update_fields.append('updated_at')
            ann.save(update_fields=update_fields)
            updated_count += 1
    return updated_count


def _redact_admin_log_entries_for_deleted_user(
    *,
    user_id: int,
    former_role_display: str,
) -> int:
    """Scrub Django Admin LogEntry object_repr strings for the deleted User record."""
    user_ct = ContentType.objects.get_for_model(User)
    return int(
        LogEntry.objects.filter(
            content_type=user_ct,
            object_id=str(user_id),
        ).update(object_repr=f'Deleted User ({former_role_display})')
        or 0
    )


def verify_delete_account_password(
    *,
    user: User,
    raw_password: str,
    now: datetime | None = None,
) -> None:
    """Rate-limited current-password verification for account deletion reauthentication.

    Never stores or logs the submitted password. Records sanitized AuditLog failures
    and enforces rate-limiting across a sliding 15-minute window.
    """
    current_ts = now or timezone.now()
    window_seconds = max(60, int(getattr(settings, 'ACCOUNT_DELETE_REAUTH_WINDOW_SECONDS', 900)))
    max_failed = max(1, int(getattr(settings, 'ACCOUNT_DELETE_REAUTH_MAX_ATTEMPTS', 5)))
    window_start = current_ts - timedelta(seconds=window_seconds)
    error_message = ''

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().filter(pk=user.pk).first()
        if locked_user is None or not locked_user.is_active or locked_user.is_deleted:
            raise ValidationError('This account is not active or has already been deleted.')
        if not locked_user.has_usable_password():
            raise ValidationError('This account uses email verification instead of a local password.')

        recent_failures = AuditLog.objects.filter(
            actor=locked_user,
            action='USER_ACCOUNT_DELETE_REAUTH_FAILED',
            result=AuditLog.Result.FAILURE,
            timestamp__gte=window_start,
        ).count()
        if recent_failures >= max_failed:
            record_audit_log(
                actor=locked_user,
                action='USER_ACCOUNT_DELETE_RATE_LIMITED',
                entity_type='User',
                entity_id=locked_user.id,
                new_state={'window_seconds': window_seconds, 'recent_failures': recent_failures},
                result=AuditLog.Result.FAILURE,
            )
            error_message = (
                'Too many failed password confirmation attempts. '
                'Please wait 15 minutes before trying again.'
            )
        elif not raw_password or not locked_user.check_password(raw_password):
            record_audit_log(
                actor=locked_user,
                action='USER_ACCOUNT_DELETE_REAUTH_FAILED',
                entity_type='User',
                entity_id=locked_user.id,
                result=AuditLog.Result.FAILURE,
            )
            error_message = 'Incorrect current password.'

    if error_message:
        raise ValidationError({'current_password': error_message})


def summarize_blockers_for_display(eligibility: AccountDeletionEligibility) -> list[dict[str, Any]]:
    """Build UI-safe blocker summaries omitting raw internal database primary keys."""
    summaries: list[dict[str, Any]] = []
    for blocker in eligibility.blockers:
        items: list[str] = []
        for rec in blocker.records:
            model = rec.get('model')
            if model == 'Event':
                items.append(f"{rec.get('title')} ({rec.get('status')})")
            elif model == 'Zone':
                items.append(f"{rec.get('name')} in {rec.get('event_title')} ({rec.get('event_status')})")
            elif model == 'ShiftCompletionReport':
                items.append(
                    f"{rec.get('shift_title')} ({rec.get('event_title')}) — {rec.get('review_status')}"
                )
            elif model == 'Signup':
                items.append(f"{rec.get('shift_title')} ({rec.get('event_title')}) — {rec.get('status')}")
            elif model == 'ShiftTask':
                items.append(
                    f"{rec.get('title')} on {rec.get('shift_title')} — {rec.get('status')}"
                )
        summaries.append({
            'code': blocker.code,
            'title': blocker.title,
            'message': blocker.message,
            'items': items,
        })
    return summaries


def delete_and_anonymize_user_account(
    user: User,
    *,
    actor: User | None = None,
    now: datetime | None = None,
) -> User:
    """Transactionally anonymize an eligible User tombstone while preserving history.

    Locking strategy (canonical ``Event -> Zone -> User`` order inside
    ``maintenance_write_transaction()``):
      1. Lock existing Events owned by ``user`` and Zones (plus their Events)
         where ``user`` is currently assigned as ``zone_lead``.
      2. Lock the target ``User`` row with ``select_for_update()``.
      3. Detect any concurrent Event ownership or Zone assignment committed
         between steps 1 and 2 and abort cleanly if responsibilities changed.
      4. Re-evaluate ``evaluate_account_deletion_eligibility()`` inside the
         locked transaction and raise ``AccountDeletionBlockedError`` if any
         blocker exists.
      5. Detach historical (COMPLETED/CANCELLED) ``Zone.zone_lead`` references,
         purge auth/OAuth/2FA/session/notification records, clear groups and
         permissions, anonymize User PII in place, and append one sanitized
         ``USER_ACCOUNT_DELETED`` AuditLog entry.
    """
    if user is None or getattr(user, 'pk', None) is None:
        raise ValueError('A persisted User instance is required.')

    current_ts = now or timezone.now()

    with maintenance_write_transaction():
        zone_rows = list(
            Zone.objects.filter(zone_lead_id=user.pk)
            .values_list('id', 'event_id')
            .order_by('event_id', 'id')
        )
        owned_event_ids = list(
            Event.objects.filter(organizer_id=user.pk)
            .values_list('id', flat=True)
            .order_by('id')
        )
        lock_event_ids = sorted(set(owned_event_ids) | {event_id for _, event_id in zone_rows})
        lock_zone_ids = sorted({zone_id for zone_id, _ in zone_rows})

        if lock_event_ids:
            list(
                Event.objects.select_for_update()
                .filter(pk__in=lock_event_ids)
                .order_by('id')
            )
        locked_zones = (
            list(
                Zone.objects.select_for_update(of=('self',))
                .filter(pk__in=lock_zone_ids)
                .order_by('id')
            )
            if lock_zone_ids
            else []
        )

        locked_user = User.objects.select_for_update().filter(pk=user.pk).first()
        if locked_user is None:
            raise ValidationError('Target account could not be found.')

        # Guard against concurrent Event ownership or Zone assignment created
        # right before the User row lock was acquired.
        concurrent_new_events = Event.objects.filter(organizer_id=locked_user.id).exclude(
            pk__in=lock_event_ids
        )
        concurrent_new_zones = Zone.objects.filter(zone_lead_id=locked_user.id).exclude(
            pk__in=lock_zone_ids
        )
        if concurrent_new_events.exists() or concurrent_new_zones.exists():
            raise ValidationError(
                'Account responsibilities changed concurrently. Please re-check eligibility and try again.'
            )

        eligibility = evaluate_account_deletion_eligibility(locked_user, now=current_ts)
        if not eligibility.eligible:
            raise AccountDeletionBlockedError(eligibility)

        # Detach any remaining historical COMPLETED/CANCELLED zone lead links so
        # Zone.clean() does not reject future Zone updates for inactive leads.
        for locked_zone in locked_zones:
            if locked_zone.zone_lead_id == locked_user.id:
                locked_zone.zone_lead = None
                locked_zone.save(update_fields=['zone_lead', 'updated_at'])

        # Remove linked authentication, OAuth, verification, 2FA, session, and
        # recipient notification PII records.
        SocialAccount.objects.filter(user=locked_user).delete()
        EmailVerificationToken.objects.filter(user=locked_user).delete()
        TwoFactorChallenge.objects.filter(user=locked_user).delete()
        TwoFactorRecoveryCode.objects.filter(user=locked_user).delete()
        UserSession.objects.filter(user=locked_user).delete()
        Notification.objects.filter(recipient=locked_user).delete()
        ChatReadCursor.objects.filter(user=locked_user).delete()

        locked_user.groups.clear()
        locked_user.user_permissions.clear()

        original_username = (locked_user.username or '').strip()
        original_email = (locked_user.email or '').strip().lower()
        original_phone = (locked_user.phone or '').strip()
        former_role = locked_user.role
        former_role_display = locked_user.get_role_display()

        locked_user.username = f'deleted_user_{locked_user.id}'
        locked_user.email = f'deleted+{locked_user.id}@anonymized.invalid'
        locked_user.first_name = ''
        locked_user.last_name = ''
        locked_user.phone = ''
        locked_user.skills_bio = ''
        locked_user.set_unusable_password()
        locked_user.is_active = False
        locked_user.is_deleted = True
        locked_user.deleted_at = current_ts
        locked_user.is_email_verified = False
        locked_user.email_verified_at = None
        locked_user.is_legacy_email_exempt = False
        locked_user.is_two_factor_enabled = False
        locked_user.two_factor_enabled_at = None
        locked_user.is_staff = False
        locked_user.is_superuser = False
        locked_user.save()

        # Redact historical PII across AuditLogs, completion report snapshots,
        # Announcements, and Django Admin LogEntry representations atomically.
        redact_audit_logs_for_deleted_user(
            user_id=locked_user.id,
            original_username=original_username,
            original_email=original_email,
            original_phone=original_phone,
        )
        _redact_completion_report_snapshots_for_deleted_user(
            original_username=original_username,
        )
        _redact_announcements_for_deleted_user(
            original_username=original_username,
            original_email=original_email,
        )
        _redact_admin_log_entries_for_deleted_user(
            user_id=locked_user.id,
            former_role_display=former_role_display,
        )

        _anonymization_checkpoint()

        # Pass locked_user only after username is anonymized, or a distinct non-self
        # governance actor; never record original username/email/phone/IP in this event.
        audit_actor = locked_user if (actor is None or actor.pk == locked_user.pk) else actor
        record_audit_log(
            actor=audit_actor,
            action='USER_ACCOUNT_DELETED',
            entity_type='User',
            entity_id=locked_user.id,
            previous_state=None,
            new_state={
                'user_id': locked_user.id,
                'deleted_at': current_ts.isoformat(),
                'former_role': former_role,
            },
        )
        return locked_user


# --- Admin-reviewed account deletion requests (Issue #19) -------------------


def _assert_non_admin_requester(user: User) -> None:
    """Reject Administrator targets: Admin accounts are never deleted by this workflow.

    This also protects the last active Administrator, because an Admin account can
    never become the target of an approved request. A user promoted to Admin after
    submitting a request is caught by this guard and by the locked eligibility
    re-check inside ``delete_and_anonymize_user_account``.
    """
    if user is not None and user.role == User.Role.ADMIN:
        raise ValidationError(
            'Administrator accounts cannot be deleted through the account deletion request workflow.'
        )


def submit_account_deletion_request(
    *,
    actor: User,
    reason: str = '',
    now: datetime | None = None,
) -> AccountDeletionRequest:
    """Create one PENDING Admin-reviewed deletion request for an eligible account.

    Eligibility is evaluated read-only here so the requester is told immediately why
    the request cannot be filed; approval re-checks it again inside the anonymization
    transaction.
    """
    if actor is None or not getattr(actor, 'is_authenticated', False):
        raise PermissionDenied('You must be signed in to request account deletion.')

    current_ts = now or timezone.now()

    with maintenance_write_transaction():
        locked_user = User.objects.select_for_update().filter(pk=actor.pk).first()
        if locked_user is None or not locked_user.is_active or getattr(locked_user, 'is_deleted', False):
            raise ValidationError('This account is no longer active.')
        _assert_non_admin_requester(locked_user)

        if AccountDeletionRequest.objects.filter(
            requester_id=locked_user.id,
            status=AccountDeletionRequest.Status.PENDING,
        ).exists():
            raise ValidationError(
                'A deletion request for this account is already awaiting Administrator review.'
            )

        eligibility = evaluate_account_deletion_eligibility(locked_user, now=current_ts)
        if not eligibility.eligible:
            raise AccountDeletionBlockedError(eligibility)

        deletion_request = AccountDeletionRequest.objects.create(
            requester=locked_user,
            reason=(reason or '').strip(),
        )
        record_audit_log(
            actor=locked_user,
            action='USER_ACCOUNT_DELETION_REQUESTED',
            entity_type='AccountDeletionRequest',
            entity_id=deletion_request.id,
            new_state={
                'request_id': deletion_request.id,
                'status': deletion_request.status,
                'former_role': locked_user.role,
            },
            reason='Account holder requested Admin-reviewed deletion.',
        )
        return deletion_request


def _locked_pending_request(*, actor: User, request_id: int) -> AccountDeletionRequest:
    """Lock and validate one pending request for an Admin decision.

    Shared by approve and reject so self-review, terminal-state and authorization
    rules cannot drift between the two decisions.
    """
    if not is_admin(actor):
        raise PermissionDenied('Only Administrators can review account deletion requests.')

    locked_request = (
        AccountDeletionRequest.objects.select_for_update()
        .select_related('requester')
        .filter(pk=request_id)
        .first()
    )
    if locked_request is None:
        raise ValidationError('Account deletion request could not be found.')
    if locked_request.requester_id == actor.id:
        raise PermissionDenied('You cannot review your own account deletion request.')
    if locked_request.status != AccountDeletionRequest.Status.PENDING:
        raise ValidationError(
            'This deletion request has already been decided and cannot be reviewed again.'
        )
    return locked_request


def approve_account_deletion_request(
    *,
    actor: User,
    request_id: int,
    decision_reason: str = '',
    now: datetime | None = None,
) -> AccountDeletionRequest:
    """Approve a pending request and anonymize the requester through the existing service.

    Order inside the transaction: lock the request row, record the decision, then run
    ``delete_and_anonymize_user_account`` (which locks Event -> Zone -> User and
    re-evaluates eligibility under lock). Any validation failure rolls the whole
    transaction back, leaving the request PENDING and the account untouched.
    """
    current_ts = now or timezone.now()

    with maintenance_write_transaction():
        locked_request = _locked_pending_request(actor=actor, request_id=request_id)
        requester = locked_request.requester
        _assert_non_admin_requester(requester)

        locked_request.status = AccountDeletionRequest.Status.APPROVED
        locked_request.reviewed_by = actor
        locked_request.reviewed_at = current_ts
        locked_request.decision_reason = (decision_reason or '').strip()
        locked_request.save(
            update_fields=['status', 'reviewed_by', 'reviewed_at', 'decision_reason']
        )

        former_role = requester.role
        deleted_user = delete_and_anonymize_user_account(
            requester,
            actor=actor,
            now=current_ts,
        )

        record_audit_log(
            actor=actor,
            action='USER_ACCOUNT_DELETION_APPROVED',
            entity_type='AccountDeletionRequest',
            entity_id=locked_request.id,
            previous_state={'status': AccountDeletionRequest.Status.PENDING},
            new_state={
                'request_id': locked_request.id,
                'status': AccountDeletionRequest.Status.APPROVED,
                'user_id': deleted_user.id,
                'former_role': former_role,
            },
            reason=locked_request.decision_reason,
        )
        return locked_request


def reject_account_deletion_request(
    *,
    actor: User,
    request_id: int,
    decision_reason: str,
    now: datetime | None = None,
) -> AccountDeletionRequest:
    """Reject a pending request, keep the account intact, and notify the requester."""
    current_ts = now or timezone.now()
    reason = (decision_reason or '').strip()
    if not reason:
        raise ValidationError({'decision_reason': 'A rejection reason is required.'})

    with maintenance_write_transaction():
        locked_request = _locked_pending_request(actor=actor, request_id=request_id)
        requester = locked_request.requester

        locked_request.status = AccountDeletionRequest.Status.REJECTED
        locked_request.reviewed_by = actor
        locked_request.reviewed_at = current_ts
        locked_request.decision_reason = reason
        locked_request.save(
            update_fields=['status', 'reviewed_by', 'reviewed_at', 'decision_reason']
        )

        audit_entry = record_audit_log(
            actor=actor,
            action='USER_ACCOUNT_DELETION_REJECTED',
            entity_type='AccountDeletionRequest',
            entity_id=locked_request.id,
            previous_state={'status': AccountDeletionRequest.Status.PENDING},
            new_state={
                'request_id': locked_request.id,
                'status': AccountDeletionRequest.Status.REJECTED,
                'former_role': requester.role,
            },
            reason=reason,
        )

        # The requester keeps their account, so this outcome notice is delivered.
        # An approved request needs no notice: approval anonymizes the account and
        # removes its notification records as part of that anonymization.
        from shifts.notification_services import notify_security_event

        notify_security_event(
            user=requester,
            title='Account deletion request declined',
            message=(
                'An Administrator reviewed your request to delete your account and '
                'declined it. Your account remains active. Reason: '
                f'{reason}'
            ),
            target_kind='account_deletion_rejected',
            audit_log=audit_entry,
            now=current_ts,
        )
        return locked_request
