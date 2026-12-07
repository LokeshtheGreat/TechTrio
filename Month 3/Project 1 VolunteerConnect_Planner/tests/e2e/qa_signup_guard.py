"""Isolated QA-only fixture setup, DB verification, and teardown for Stage 3 Signup Lifecycle E2E tests.

Strictly operates under ``config.settings_qa`` and ``assert_qa_database_safe()``.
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
from django.utils import timezone  # noqa: E402

from accounts.models import User  # noqa: E402
from audit.models import AuditLog  # noqa: E402
from core.locks import maintenance_write_transaction  # noqa: E402
from core.qa_catalog import QA_ACCOUNTS, QA_EVENT_DRAFT, QA_EVENT_LIVE  # noqa: E402
from core.qa_safety import assert_qa_database_safe  # noqa: E402
from events.models import Announcement, Event, Zone  # noqa: E402
from shifts.models import Attendance, Notification, Shift, Signup  # noqa: E402


def _require_safe_qa_db() -> dict[str, str]:
    if getattr(settings, 'SETTINGS_MODULE', '') != 'config.settings_qa':
        raise RuntimeError(
            f'Refusing to execute Stage 3 QA guard under {settings.SETTINGS_MODULE!r}.'
        )
    return assert_qa_database_safe()


def _validate_run_tag(run_tag: str) -> str:
    cleaned = (run_tag or '').strip()
    if not cleaned or not cleaned.isalnum() or len(cleaned) < 6:
        raise ValueError(f'Invalid Stage 3 run_tag: {run_tag!r}')
    return cleaned


def _snapshot_counts() -> dict[str, int]:
    return {
        'users': User.objects.count(),
        'events': Event.objects.count(),
        'zones': Zone.objects.count(),
        'shifts': Shift.objects.count(),
        'signups': Signup.objects.count(),
        'attendances': Attendance.objects.count(),
        'notifications': Notification.objects.count(),
        'announcements': Announcement.objects.count(),
    }


def setup_stage3_sandbox(run_tag: str) -> dict[str, object]:
    qa_info = _require_safe_qa_db()
    tag = _validate_run_tag(run_tag)
    baseline_counts = _snapshot_counts()

    organizer = User.objects.get(username='qa_organizer', role=User.Role.ORGANIZER)
    password = f'E2eS3Pass!{secrets.token_hex(6)}'
    user_prefix = f'e2e_s3_{tag}_'
    title_prefix = f'[E2E-S3-{tag}]'

    now = timezone.now()
    anchor_start = now + timedelta(days=9)
    anchor_end = anchor_start + timedelta(hours=3)

    with maintenance_write_transaction():
        lead = User.objects.create_user(
            username=f'{user_prefix}lead',
            email=f'{user_prefix}lead@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.ZONE_LEAD,
            first_name='Stage3',
            last_name='ZoneLead',
        )
        vol1 = User.objects.create_user(
            username=f'{user_prefix}vol1',
            email=f'{user_prefix}vol1@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.VOLUNTEER,
            first_name='Stage3',
            last_name='VolOne',
        )
        vol2 = User.objects.create_user(
            username=f'{user_prefix}vol2',
            email=f'{user_prefix}vol2@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.VOLUNTEER,
            first_name='Stage3',
            last_name='VolTwo',
        )

        event = Event.objects.create(
            title=f'{title_prefix} Harbor Lifecycle Event',
            description='Isolated ephemeral Stage 3 E2E signup lifecycle event.',
            location='QA E2E Pier 9',
            start_date=(now + timedelta(days=1)).date(),
            end_date=(now + timedelta(days=12)).date(),
            status=Event.Status.PUBLISHED,
            organizer=organizer,
        )
        zone = Zone.objects.create(
            event=event,
            name=f'{title_prefix} Lifecycle Zone',
            description='Ephemeral 1:1 zone for Stage 3 browser QA.',
            zone_lead=lead,
            created_by=organizer,
        )

        def make_shift(
            suffix: str,
            start,
            end,
            capacity: int = 2,
            status: str = Shift.Status.PUBLISHED,
            reason: str = '',
        ) -> Shift:
            return Shift.objects.create(
                event=event,
                zone=zone,
                title=f'{title_prefix} {suffix}',
                description=f'Isolated Stage 3 test shift: {suffix}',
                start_time=start,
                end_time=end,
                capacity=capacity,
                status=status,
                cancellation_reason=reason,
                cancelled_by=organizer if status == Shift.Status.CANCELLED else None,
                cancelled_at=now if status == Shift.Status.CANCELLED else None,
                created_by=organizer,
            )

        s_upcoming = make_shift('Upcoming Open', now + timedelta(days=2), now + timedelta(days=2, hours=3), capacity=2)
        s_draft = make_shift('Draft Shift', now + timedelta(days=2), now + timedelta(days=2, hours=3), capacity=2, status=Shift.Status.DRAFT)
        s_cancelled = make_shift(
            'Cancelled Shift',
            now + timedelta(days=2),
            now + timedelta(days=2, hours=3),
            capacity=2,
            status=Shift.Status.CANCELLED,
            reason='Weather advisory',
        )
        s_past_open = make_shift('Past-Start Open', now - timedelta(minutes=30), now + timedelta(hours=2), capacity=2)
        s_pre_pend = make_shift('Pre-Start Pending', now + timedelta(days=2, hours=4), now + timedelta(days=2, hours=7), capacity=2)
        s_past_pend = make_shift('Past-Start Pending', now - timedelta(minutes=30), now + timedelta(hours=2), capacity=2)
        s_decision = make_shift('Decision Shift', now + timedelta(days=3), now + timedelta(days=3, hours=3), capacity=2)
        s_past_dec = make_shift('Past-Start Decision', now - timedelta(minutes=20), now + timedelta(hours=2), capacity=2)
        s_pre_conf_cancel = make_shift('Pre-Start Confirm Cancel', now + timedelta(days=3, hours=4), now + timedelta(days=3, hours=7), capacity=2)
        s_past_conf = make_shift('Past-Start Confirmed', now - timedelta(minutes=30), now + timedelta(hours=2), capacity=2)
        s_att_conf = make_shift('Pre-Start Attendance', now + timedelta(days=1), now + timedelta(days=1, hours=3), capacity=2)
        s_reapply = make_shift('Reapply Shift', now + timedelta(days=4), now + timedelta(days=4, hours=3), capacity=2)
        s_full = make_shift('Full Shift', now + timedelta(days=6), now + timedelta(days=6, hours=3), capacity=1)
        s_cap_guard = make_shift('Capacity Guard Shift', now + timedelta(days=7), now + timedelta(days=7, hours=3), capacity=2)
        s_anchor = make_shift('Anchor 09-12', anchor_start, anchor_end, capacity=3)
        s_overlap = make_shift('Overlap 10-13', anchor_start + timedelta(hours=1), anchor_end + timedelta(hours=1), capacity=3)
        s_adjacent = make_shift('Adjacent 12-14', anchor_end, anchor_end + timedelta(hours=2), capacity=3)

        # Pre-seeded isolated signups for time-sensitive / attendance / capacity / overlap checks
        sig_pre_pend = Signup.objects.create(
            volunteer=vol1,
            shift=s_pre_pend,
            status=Signup.Status.PENDING,
            notes='Pending before start for withdrawal test',
        )
        Notification.objects.create(
            recipient=lead,
            signup=sig_pre_pend,
            notification_type=Notification.Type.SIGNUP_REQUESTED,
            title=f'Pending Signup Request: {s_pre_pend.title}'[:200],
            message='Pending request before shift start.',
            is_actionable=True,
        )

        sig_past_pend = Signup.objects.create(
            volunteer=vol1,
            shift=s_past_pend,
            status=Signup.Status.PENDING,
            notes='Submitted prior to shift start',
        )
        Notification.objects.create(
            recipient=lead,
            signup=sig_past_pend,
            notification_type=Notification.Type.SIGNUP_REQUESTED,
            title=f'Pending Signup Request: {s_past_pend.title}'[:200],
            message='Pending request before shift start.',
            is_actionable=True,
        )

        sig_past_dec = Signup.objects.create(
            volunteer=vol2,
            shift=s_past_dec,
            status=Signup.Status.PENDING,
            notes='Pending when shift started',
        )
        Notification.objects.create(
            recipient=lead,
            signup=sig_past_dec,
            notification_type=Notification.Type.SIGNUP_REQUESTED,
            title=f'Pending Signup Request: {s_past_dec.title}'[:200],
            message='Pending request for past-start decision check.',
            is_actionable=True,
        )

        sig_pre_conf_cancel = Signup.objects.create(
            volunteer=vol2,
            shift=s_pre_conf_cancel,
            status=Signup.Status.CONFIRMED,
            reviewed_by=lead,
            reviewed_at=now - timedelta(hours=2),
        )
        sig_past_conf = Signup.objects.create(
            volunteer=vol1,
            shift=s_past_conf,
            status=Signup.Status.CONFIRMED,
            reviewed_by=lead,
            reviewed_at=now - timedelta(hours=2),
        )
        sig_att_conf = Signup.objects.create(
            volunteer=vol1,
            shift=s_att_conf,
            status=Signup.Status.CONFIRMED,
            reviewed_by=lead,
            reviewed_at=now - timedelta(hours=2),
        )
        Attendance.objects.create(
            signup=sig_att_conf,
            status=Attendance.Status.PRESENT,
            remarks='Early check-in recorded',
            recorded_by=lead,
        )

        Signup.objects.create(
            volunteer=vol2,
            shift=s_full,
            status=Signup.Status.CONFIRMED,
            reviewed_by=lead,
            reviewed_at=now - timedelta(hours=1),
        )
        Signup.objects.create(
            volunteer=vol1,
            shift=s_cap_guard,
            status=Signup.Status.CONFIRMED,
            reviewed_by=lead,
            reviewed_at=now - timedelta(hours=1),
        )
        Signup.objects.create(
            volunteer=vol2,
            shift=s_cap_guard,
            status=Signup.Status.CONFIRMED,
            reviewed_by=lead,
            reviewed_at=now - timedelta(hours=1),
        )
        Signup.objects.create(
            volunteer=vol1,
            shift=s_anchor,
            status=Signup.Status.CONFIRMED,
            reviewed_by=lead,
            reviewed_at=now - timedelta(hours=1),
        )

    return {
        'qa_db': qa_info,
        'run_tag': tag,
        'title_prefix': title_prefix,
        'password': password,
        'baseline_counts': baseline_counts,
        'users': {
            'lead': lead.username,
            'vol1': vol1.username,
            'vol2': vol2.username,
        },
        'event_id': event.id,
        'zone_id': zone.id,
        'shifts': {
            'upcoming_open': s_upcoming.id,
            'draft': s_draft.id,
            'cancelled': s_cancelled.id,
            'past_open': s_past_open.id,
            'pre_pending': s_pre_pend.id,
            'past_pending': s_past_pend.id,
            'decision': s_decision.id,
            'past_decision': s_past_dec.id,
            'pre_confirmed_cancel': s_pre_conf_cancel.id,
            'past_confirmed': s_past_conf.id,
            'pre_start_attendance': s_att_conf.id,
            'reapply': s_reapply.id,
            'full': s_full.id,
            'capacity_guard': s_cap_guard.id,
            'anchor': s_anchor.id,
            'overlap': s_overlap.id,
            'adjacent': s_adjacent.id,
        },
        'signups': {
            'past_pending_vol1': sig_past_pend.id,
            'past_decision_vol2': sig_past_dec.id,
            'past_confirmed_vol1': sig_past_conf.id,
            'attendance_confirmed_vol1': sig_att_conf.id,
        },
    }


def inspect_shift_state(*, run_tag: str, shift_id: int, volunteer_username: str | None = None) -> dict[str, object]:
    _require_safe_qa_db()
    tag = _validate_run_tag(run_tag)
    title_prefix = f'[E2E-S3-{tag}]'

    shift = Shift.objects.select_related('event', 'zone').get(pk=shift_id)
    if not shift.title.startswith(title_prefix):
        raise ValueError(f'Refusing inspect on non-Stage3 shift {shift.title!r}.')

    qs = Signup.objects.filter(shift=shift).select_related('volunteer', 'reviewed_by', 'cancelled_by').order_by('id')
    if volunteer_username:
        qs = qs.filter(volunteer__username=volunteer_username)

    signups = []
    for s in qs:
        actionable_notifs = Notification.objects.filter(signup=s, is_actionable=True).count()
        audit_rows = list(
            AuditLog.objects.filter(entity_type='Signup', entity_id=str(s.id))
            .order_by('-id')
            .values('action', 'result', 'actor_username_snapshot', 'reason')
        )
        signups.append({
            'id': s.id,
            'volunteer': s.volunteer.username,
            'status': s.status,
            'notes': s.notes,
            'rejection_reason': s.rejection_reason,
            'reviewed_by': s.reviewed_by.username if s.reviewed_by_id else None,
            'reviewed_at': s.reviewed_at.isoformat() if s.reviewed_at else None,
            'cancelled_by': s.cancelled_by.username if s.cancelled_by_id else None,
            'cancelled_at': s.cancelled_at.isoformat() if s.cancelled_at else None,
            'cancellation_reason': s.cancellation_reason,
            'cancellation_type': s.cancellation_type,
            'actionable_notifications': actionable_notifs,
            'audit_logs': audit_rows,
        })

    confirmed_count = Signup.objects.filter(shift=shift, status=Signup.Status.CONFIRMED).count()
    return {
        'shift_id': shift.id,
        'title': shift.title,
        'capacity': shift.capacity,
        'confirmed_count': confirmed_count,
        'remaining_seats': max(shift.capacity - confirmed_count, 0),
        'signups': signups,
    }


def teardown_stage3_sandbox(*, run_tag: str, baseline_counts: dict[str, int] | None = None) -> dict[str, object]:
    qa_info = _require_safe_qa_db()
    tag = _validate_run_tag(run_tag)
    user_prefix = f'e2e_s3_{tag}_'
    title_prefix = f'[E2E-S3-{tag}]'
    protected_usernames = {acc.username for acc in QA_ACCOUNTS}

    with maintenance_write_transaction():
        events = list(Event.objects.filter(title__startswith=title_prefix).values_list('id', flat=True))
        for ev_title in Event.objects.filter(id__in=events).values_list('title', flat=True):
            assert ev_title not in (QA_EVENT_LIVE, QA_EVENT_DRAFT)

        zones = list(Zone.objects.filter(event_id__in=events).values_list('id', flat=True))
        shifts = list(Shift.objects.filter(event_id__in=events).values_list('id', flat=True))
        signups = list(Signup.objects.filter(shift_id__in=shifts).values_list('id', flat=True))
        attendances = list(Attendance.objects.filter(signup_id__in=signups).values_list('id', flat=True))
        users = list(
            User.objects.filter(username__startswith=user_prefix)
            .exclude(username__in=protected_usernames)
            .values_list('id', flat=True)
        )

        # Delete bottom-up strictly for this Stage 3 run_tag
        Notification.objects.filter(
            Q(signup_id__in=signups) | Q(shift_id__in=shifts) | Q(event_id__in=events)
        ).delete()
        if users:
            Notification.objects.filter(recipient_id__in=users).delete()
        Attendance.objects.filter(id__in=attendances).delete()
        Signup.objects.filter(id__in=signups).delete()
        Shift.objects.filter(id__in=shifts).delete()
        Announcement.objects.filter(event_id__in=events).delete()
        Zone.objects.filter(id__in=zones).delete()
        Event.objects.filter(id__in=events).delete()

        # Remove AuditLog rows scoped strictly to the deleted synthetic entities/actors
        conn = connections['default']
        table = conn.ops.quote_name(AuditLog._meta.db_table)
        actor_col = conn.ops.quote_name('actor_id')
        with conn.cursor() as cursor:
            if users:
                ph = ', '.join(['%s'] * len(users))
                cursor.execute(f'DELETE FROM {table} WHERE {actor_col} IN ({ph})', users)
            for etype, eids in (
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
            f'Stage 3 teardown count mismatch! baseline={baseline_counts}, after={post_counts}'
        )

    return {
        'qa_db': qa_info,
        'run_tag': tag,
        'deleted': {
            'events': len(events),
            'zones': len(zones),
            'shifts': len(shifts),
            'signups': len(signups),
            'attendances': len(attendances),
            'users': len(users),
        },
        'post_counts': post_counts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Stage 3 isolated QA fixture & verification helper.')
    subparsers = parser.add_subparsers(dest='command', required=True)

    setup_p = subparsers.add_parser('setup')
    setup_p.add_argument('--run-tag', required=True)

    insp_p = subparsers.add_parser('inspect')
    insp_p.add_argument('--run-tag', required=True)
    insp_p.add_argument('--shift-id', type=int, required=True)
    insp_p.add_argument('--volunteer', default=None)

    td_p = subparsers.add_parser('teardown')
    td_p.add_argument('--run-tag', required=True)
    td_p.add_argument('--baseline-file', default=None)

    args = parser.parse_args(argv)
    if args.command == 'setup':
        print(json.dumps(setup_stage3_sandbox(args.run_tag)))
    elif args.command == 'inspect':
        print(json.dumps(inspect_shift_state(run_tag=args.run_tag, shift_id=args.shift_id, volunteer_username=args.volunteer)))
    elif args.command == 'teardown':
        baseline = None
        if args.baseline_file:
            baseline = json.loads(Path(args.baseline_file).read_text(encoding='utf-8'))
        print(json.dumps(teardown_stage3_sandbox(run_tag=args.run_tag, baseline_counts=baseline)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
