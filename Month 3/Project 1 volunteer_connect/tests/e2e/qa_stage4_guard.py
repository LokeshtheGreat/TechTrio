"""Isolated QA-only fixture setup, DB verification, and teardown for Stage 4 E2E tests.

Operates strictly under ``config.settings_qa`` and ``assert_qa_database_safe()``.
Never modifies or deletes any existing QA seed data (``QA-*`` / ``qa_*``).
"""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import secrets
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connections  # noqa: E402
from django.db.models import Q  # noqa: E402
from django.utils import timezone  # noqa: E402

from accounts.models import User  # noqa: E402
from audit.models import AuditLog  # noqa: E402
from core.locks import maintenance_write_transaction  # noqa: E402
from core.qa_catalog import QA_ACCOUNTS, QA_EVENT_DRAFT, QA_EVENT_LIVE  # noqa: E402
from core.qa_safety import assert_qa_database_safe  # noqa: E402
from events.models import Announcement, Event, Zone  # noqa: E402
from shifts.models import (  # noqa: E402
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


def _require_safe_qa_db() -> dict[str, str]:
    if getattr(settings, 'SETTINGS_MODULE', '') != 'config.settings_qa':
        raise RuntimeError(f'Refusing to execute Stage 4 QA guard under {settings.SETTINGS_MODULE!r}.')
    return assert_qa_database_safe()


def _validate_run_tag(run_tag: str) -> str:
    cleaned = (run_tag or '').strip()
    if not cleaned or not cleaned.isalnum() or len(cleaned) < 6:
        raise ValueError(f'Invalid Stage 4 run_tag: {run_tag!r}')
    return cleaned


def _snapshot_counts() -> dict[str, int]:
    return {
        'users': User.objects.count(),
        'events': Event.objects.count(),
        'zones': Zone.objects.count(),
        'shifts': Shift.objects.count(),
        'signups': Signup.objects.count(),
        'attendances': Attendance.objects.count(),
        'tasks': ShiftTask.objects.count(),
        'task_collaborators': ShiftTaskCollaborator.objects.count(),
        'task_submissions': TaskSubmission.objects.count(),
        'reports': ShiftCompletionReport.objects.count(),
        'report_revisions': ShiftCompletionReportRevision.objects.count(),
        'report_reviews': ShiftCompletionReportReview.objects.count(),
        'notifications': Notification.objects.count(),
        'announcements': Announcement.objects.count(),
    }


def setup_stage4_sandbox(run_tag: str) -> dict[str, object]:
    qa_info = _require_safe_qa_db()
    tag = _validate_run_tag(run_tag)
    baseline_counts = _snapshot_counts()

    organizer = User.objects.get(username='qa_organizer', role=User.Role.ORGANIZER)
    password = f'E2eS4Pass!{secrets.token_hex(6)}'
    user_prefix = f'e2e_s4_{tag}_'
    title_prefix = f'[E2E-S4-{tag}]'
    now = timezone.now()

    with maintenance_write_transaction():
        lead = User.objects.create_user(
            username=f'{user_prefix}lead',
            email=f'{user_prefix}lead@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.ZONE_LEAD,
            first_name='Stage4',
            last_name='Lead',
        )
        vol1 = User.objects.create_user(
            username=f'{user_prefix}vol1',
            email=f'{user_prefix}vol1@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.VOLUNTEER,
            first_name='Stage4',
            last_name='VolOne',
        )
        vol2 = User.objects.create_user(
            username=f'{user_prefix}vol2',
            email=f'{user_prefix}vol2@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.VOLUNTEER,
            first_name='Stage4',
            last_name='VolTwo',
        )
        vol3 = User.objects.create_user(
            username=f'{user_prefix}vol3',
            email=f'{user_prefix}vol3@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.VOLUNTEER,
            first_name='Stage4',
            last_name='VolThree',
        )
        vol_pend = User.objects.create_user(
            username=f'{user_prefix}volpend',
            email=f'{user_prefix}volpend@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.VOLUNTEER,
            first_name='Stage4',
            last_name='VolPend',
        )

        event = Event.objects.create(
            title=f'{title_prefix} Operations Event',
            description='Isolated ephemeral Stage 4 E2E operational event.',
            location='QA E2E Terminal 4',
            start_date=(now - timedelta(days=1)).date(),
            end_date=(now + timedelta(days=10)).date(),
            status=Event.Status.PUBLISHED,
            organizer=organizer,
        )
        zone = Zone.objects.create(
            event=event,
            name=f'{title_prefix} Ops Zone',
            description='Ephemeral 1:1 zone for Stage 4 browser QA.',
            zone_lead=lead,
            created_by=organizer,
        )

        def make_shift(suffix: str, start, end, capacity: int = 4) -> Shift:
            return Shift.objects.create(
                event=event,
                zone=zone,
                title=f'{title_prefix} {suffix}',
                description=f'Stage 4 isolated shift: {suffix}',
                start_time=start,
                end_time=end,
                capacity=capacity,
                status=Shift.Status.PUBLISHED,
                created_by=organizer,
            )

        def confirm(vol: User, shift: Shift) -> Signup:
            return Signup.objects.create(
                volunteer=vol,
                shift=shift,
                status=Signup.Status.CONFIRMED,
                reviewed_by=lead,
                reviewed_at=now - timedelta(hours=2),
            )

        s_tasks = make_shift('Task Ops Shift', now + timedelta(days=2), now + timedelta(days=2, hours=3), capacity=4)
        confirm(vol1, s_tasks)
        confirm(vol2, s_tasks)
        confirm(vol3, s_tasks)
        Signup.objects.create(volunteer=vol_pend, shift=s_tasks, status=Signup.Status.PENDING, notes='Not confirmed yet')

        s_lifecycle = make_shift('Task Lifecycle Shift', now + timedelta(days=2, hours=4), now + timedelta(days=2, hours=7), capacity=4)
        confirm(vol1, s_lifecycle)
        confirm(vol2, s_lifecycle)
        t_lifecycle = ShiftTask.objects.create(
            shift=s_lifecycle,
            title=f'{title_prefix} Lifecycle Cable Setup',
            description='Verify primary submission, rework, resubmission, and collaborator restriction.',
            is_required=True,
            primary_assignee=vol1,
            created_by=lead,
            updated_by=lead,
        )
        ShiftTaskCollaborator.objects.create(task=t_lifecycle, volunteer=vol2, added_by=lead)
        t_direct = ShiftTask.objects.create(
            shift=s_lifecycle,
            title=f'{title_prefix} Direct Check Task',
            description='Verify direct Zone Lead verification creates zero TaskSubmission rows.',
            is_required=True,
            primary_assignee=vol1,
            created_by=lead,
            updated_by=lead,
        )

        s_attendance = make_shift('Attendance Shift', now + timedelta(days=3), now + timedelta(days=3, hours=3), capacity=3)
        sig_att_vol1 = confirm(vol1, s_attendance)
        sig_att_vol2 = confirm(vol2, s_attendance)

        s_rep_completed = make_shift('Report Completed Shift', now - timedelta(hours=4), now - timedelta(hours=1), capacity=3)
        confirm(vol1, s_rep_completed)
        t_rep_req = ShiftTask.objects.create(
            shift=s_rep_completed,
            title=f'{title_prefix} Required Gate Lockup',
            is_required=True,
            primary_assignee=vol1,
            created_by=lead,
            updated_by=lead,
        )
        t_rep_opt = ShiftTask.objects.create(
            shift=s_rep_completed,
            title=f'{title_prefix} Optional Photo Sweep',
            is_required=False,
            primary_assignee=vol1,
            created_by=lead,
            updated_by=lead,
        )

        s_rep_partial = make_shift('Report Partial Shift', now - timedelta(hours=5), now - timedelta(hours=2), capacity=2)
        confirm(vol1, s_rep_partial)
        ShiftTask.objects.create(
            shift=s_rep_partial,
            title=f'{title_prefix} Partial Required Task',
            is_required=True,
            primary_assignee=vol1,
            created_by=lead,
            updated_by=lead,
        )

        s_rep_not = make_shift('Report Not Completed Shift', now - timedelta(hours=6), now - timedelta(hours=3), capacity=2)
        confirm(vol1, s_rep_not)
        ShiftTask.objects.create(
            shift=s_rep_not,
            title=f'{title_prefix} Halted Required Task',
            is_required=True,
            primary_assignee=vol1,
            created_by=lead,
            updated_by=lead,
        )

        s_cancel_reassign = make_shift('Cancel Reassign Shift', now + timedelta(days=4), now + timedelta(days=4, hours=3), capacity=3)
        sig_cancel_vol1 = confirm(vol1, s_cancel_reassign)
        confirm(vol2, s_cancel_reassign)
        t_crit = ShiftTask.objects.create(
            shift=s_cancel_reassign,
            title=f'{title_prefix} Critical Key Handoff',
            description='Primary volunteer cancels before shift start after submitting completion.',
            is_required=True,
            primary_assignee=vol1,
            created_by=lead,
            updated_by=lead,
        )
        ShiftTaskCollaborator.objects.create(task=t_crit, volunteer=vol2, added_by=lead)
        t_collab = ShiftTask.objects.create(
            shift=s_cancel_reassign,
            title=f'{title_prefix} Support Signage Task',
            is_required=False,
            primary_assignee=vol2,
            created_by=lead,
            updated_by=lead,
        )
        ShiftTaskCollaborator.objects.create(task=t_collab, volunteer=vol1, added_by=lead)

    return {
        'qa_db': qa_info,
        'run_tag': tag,
        'title_prefix': title_prefix,
        'password': password,
        'baseline_counts': baseline_counts,
        'users': {
            'lead': {'id': lead.id, 'username': lead.username},
            'vol1': {'id': vol1.id, 'username': vol1.username},
            'vol2': {'id': vol2.id, 'username': vol2.username},
            'vol3': {'id': vol3.id, 'username': vol3.username},
            'vol_pend': {'id': vol_pend.id, 'username': vol_pend.username},
        },
        'event_id': event.id,
        'zone_id': zone.id,
        'shifts': {
            'tasks': s_tasks.id,
            'lifecycle': s_lifecycle.id,
            'attendance': s_attendance.id,
            'report_completed': s_rep_completed.id,
            'report_partial': s_rep_partial.id,
            'report_not_completed': s_rep_not.id,
            'cancel_reassign': s_cancel_reassign.id,
        },
        'tasks': {
            'lifecycle': t_lifecycle.id,
            'direct': t_direct.id,
            'report_required': t_rep_req.id,
            'report_optional': t_rep_opt.id,
            'critical_reassign': t_crit.id,
            'support_collab': t_collab.id,
        },
        'signups': {
            'att_vol1': sig_att_vol1.id,
            'att_vol2': sig_att_vol2.id,
            'cancel_vol1': sig_cancel_vol1.id,
        },
    }


def inspect_shift_operations(*, run_tag: str, shift_id: int) -> dict[str, object]:
    _require_safe_qa_db()
    tag = _validate_run_tag(run_tag)
    title_prefix = f'[E2E-S4-{tag}]'

    shift = Shift.objects.select_related('event', 'zone').get(pk=shift_id)
    if not shift.title.startswith(title_prefix):
        raise ValueError(f'Refusing inspect on non-Stage4 shift {shift.title!r}.')

    signups = []
    for s in Signup.objects.filter(shift=shift).select_related('volunteer', 'attendance', 'attendance__recorded_by').order_by('id'):
        att = getattr(s, 'attendance', None)
        signups.append({
            'id': s.id,
            'volunteer': s.volunteer.username,
            'status': s.status,
            'attendance': {
                'id': att.id,
                'status': att.status,
                'remarks': att.remarks,
                'recorded_by': att.recorded_by.username,
            } if att is not None else None,
        })

    tasks = []
    for t in ShiftTask.objects.filter(shift=shift).select_related('primary_assignee', 'verified_by').order_by('id'):
        collabs = list(
            ShiftTaskCollaborator.objects.filter(task=t)
            .select_related('volunteer')
            .order_by('volunteer__username')
            .values_list('volunteer__username', flat=True)
        )
        subs = [
            {
                'id': sub.id,
                'submission_number': sub.submission_number,
                'submitted_by': sub.submitted_by.username,
                'completion_notes': sub.completion_notes,
                'decision': sub.decision,
                'reviewed_by': sub.reviewed_by.username if sub.reviewed_by_id else None,
                'decision_remarks': sub.decision_remarks,
            }
            for sub in TaskSubmission.objects.filter(task=t).select_related('submitted_by', 'reviewed_by').order_by('submission_number')
        ]
        audits = list(
            AuditLog.objects.filter(entity_type='ShiftTask', entity_id=str(t.id))
            .order_by('-id')
            .values('action', 'result', 'actor_username_snapshot')
        )
        tasks.append({
            'id': t.id,
            'title': t.title,
            'is_required': t.is_required,
            'status': t.status,
            'needs_reassignment': t.needs_reassignment,
            'primary_assignee': t.primary_assignee.username if t.primary_assignee_id else None,
            'collaborators': collabs,
            'verification_method': t.verification_method,
            'verified_by': t.verified_by.username if t.verified_by_id else None,
            'verification_remarks': t.verification_remarks,
            'rework_reason': t.rework_reason,
            'submissions': subs,
            'audits': audits,
        })

    report_data = None
    report = ShiftCompletionReport.objects.filter(shift=shift).select_related('current_revision', 'submitted_by').first()
    if report is not None:
        revisions = []
        for rev in ShiftCompletionReportRevision.objects.filter(report=report).select_related('submitted_by').order_by('version_number'):
            reviews = [
                {
                    'decision': rv.decision,
                    'reviewed_by': rv.reviewed_by.username,
                    'review_notes': rv.review_notes,
                }
                for rv in ShiftCompletionReportReview.objects.filter(revision=rev).select_related('reviewed_by').order_by('id')
            ]
            revisions.append({
                'version_number': rev.version_number,
                'outcome': rev.outcome,
                'summary_remarks': rev.summary_remarks,
                'optional_tasks_notes': rev.optional_tasks_notes,
                'task_snapshot': rev.task_snapshot,
                'reviews': reviews,
            })
        report_data = {
            'id': report.id,
            'outcome': report.outcome,
            'review_status': report.review_status,
            'current_version': report.current_revision.version_number if report.current_revision_id else None,
            'revisions': revisions,
        }

    reassignment_announcements = Announcement.objects.filter(
        event=shift.event,
        is_system_generated=True,
        title__icontains='Reassignment Needed',
    ).count()

    shift_failure_audits = list(
        AuditLog.objects.filter(entity_type='Shift', entity_id=str(shift.id), result='FAILURE')
        .order_by('-id')
        .values('action', 'reason', 'details')
    )

    return {
        'shift_id': shift.id,
        'title': shift.title,
        'signups': signups,
        'tasks': tasks,
        'report': report_data,
        'reassignment_announcements': reassignment_announcements,
        'shift_failure_audits': shift_failure_audits,
    }


def teardown_stage4_sandbox(*, run_tag: str, baseline_counts: dict[str, int] | None = None) -> dict[str, object]:
    qa_info = _require_safe_qa_db()
    tag = _validate_run_tag(run_tag)
    user_prefix = f'e2e_s4_{tag}_'
    title_prefix = f'[E2E-S4-{tag}]'
    protected_usernames = {acc.username for acc in QA_ACCOUNTS}

    with maintenance_write_transaction():
        events = list(Event.objects.filter(title__startswith=title_prefix).values_list('id', flat=True))
        for ev_title in Event.objects.filter(id__in=events).values_list('title', flat=True):
            assert ev_title not in (QA_EVENT_LIVE, QA_EVENT_DRAFT)

        zones = list(Zone.objects.filter(event_id__in=events).values_list('id', flat=True))
        shifts = list(Shift.objects.filter(event_id__in=events).values_list('id', flat=True))
        signups = list(Signup.objects.filter(shift_id__in=shifts).values_list('id', flat=True))
        attendances = list(Attendance.objects.filter(signup_id__in=signups).values_list('id', flat=True))
        tasks = list(ShiftTask.objects.filter(shift_id__in=shifts).values_list('id', flat=True))
        reports = list(ShiftCompletionReport.objects.filter(shift_id__in=shifts).values_list('id', flat=True))
        users = list(
            User.objects.filter(username__startswith=user_prefix)
            .exclude(username__in=protected_usernames)
            .values_list('id', flat=True)
        )

        # Delete bottom-up honoring all PROTECT foreign keys
        Notification.objects.filter(
            Q(signup_id__in=signups) | Q(shift_id__in=shifts) | Q(event_id__in=events)
        ).delete()
        if users:
            Notification.objects.filter(recipient_id__in=users).delete()
        Attendance.objects.filter(id__in=attendances).delete()
        ShiftCompletionReportReview.objects.filter(revision__report_id__in=reports).delete()
        ShiftCompletionReport.objects.filter(id__in=reports).update(current_revision=None)
        ShiftCompletionReportRevision.objects.filter(report_id__in=reports).delete()
        ShiftCompletionReport.objects.filter(id__in=reports).delete()
        TaskSubmission.objects.filter(task_id__in=tasks).delete()
        ShiftTaskCollaborator.objects.filter(task_id__in=tasks).delete()
        ShiftTask.objects.filter(id__in=tasks).delete()
        Signup.objects.filter(id__in=signups).delete()
        Shift.objects.filter(id__in=shifts).delete()
        Announcement.objects.filter(event_id__in=events).delete()
        Zone.objects.filter(id__in=zones).delete()
        Event.objects.filter(id__in=events).delete()

        # Scoped AuditLog removal strictly for deleted Stage 4 entities & synthetic actors
        conn = connections['default']
        table = conn.ops.quote_name(AuditLog._meta.db_table)
        actor_col = conn.ops.quote_name('actor_id')
        with conn.cursor() as cursor:
            if users:
                ph = ', '.join(['%s'] * len(users))
                cursor.execute(f'DELETE FROM {table} WHERE {actor_col} IN ({ph})', users)
            for etype, eids in (
                ('ShiftCompletionReport', reports),
                ('ShiftTask', tasks),
                ('Attendance', attendances),
                ('Signup', signups),
                ('Shift', shifts),
                ('Zone', zones),
                ('Event', events),
            ):
                if eids:
                    ph = ', '.join(['%s'] * len(eids))
                    cursor.execute(
                        f'DELETE FROM {table} WHERE entity_type = %s AND entity_id IN ({ph})',
                        [etype] + [str(eid) for eid in eids],
                    )

        if users:
            User.objects.filter(id__in=users).delete()

    post_counts = _snapshot_counts()
    if baseline_counts is not None:
        assert post_counts == baseline_counts, (
            f'Stage 4 teardown count mismatch! baseline={baseline_counts}, after={post_counts}'
        )

    return {
        'qa_db': qa_info,
        'run_tag': tag,
        'deleted': {
            'events': len(events),
            'zones': len(zones),
            'shifts': len(shifts),
            'tasks': len(tasks),
            'reports': len(reports),
            'signups': len(signups),
            'attendances': len(attendances),
            'users': len(users),
        },
        'post_counts': post_counts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Stage 4 isolated QA fixture & verification helper.')
    subparsers = parser.add_subparsers(dest='command', required=True)

    setup_p = subparsers.add_parser('setup')
    setup_p.add_argument('--run-tag', required=True)

    insp_p = subparsers.add_parser('inspect')
    insp_p.add_argument('--run-tag', required=True)
    insp_p.add_argument('--shift-id', type=int, required=True)

    td_p = subparsers.add_parser('teardown')
    td_p.add_argument('--run-tag', required=True)
    td_p.add_argument('--baseline-file', default=None)

    args = parser.parse_args(argv)
    if args.command == 'setup':
        print(json.dumps(setup_stage4_sandbox(args.run_tag)))
    elif args.command == 'inspect':
        print(json.dumps(inspect_shift_operations(run_tag=args.run_tag, shift_id=args.shift_id)))
    elif args.command == 'teardown':
        baseline = None
        if args.baseline_file:
            baseline = json.loads(Path(args.baseline_file).read_text(encoding='utf-8'))
        print(json.dumps(teardown_stage4_sandbox(run_tag=args.run_tag, baseline_counts=baseline)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
