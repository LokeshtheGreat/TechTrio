"""Isolated QA-only fixture setup, baseline verification, and teardown for Phase 4 E2E tests.

Strictly operates under ``config.settings_qa`` and ``assert_qa_database_safe()``.
Never modifies or deletes any existing QA seed data (``QA-*`` / ``qa_*``).
"""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings_qa'

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db.models import Q  # noqa: E402
from django.utils import timezone  # noqa: E402

from accounts.models import User  # noqa: E402
from audit.models import AuditLog  # noqa: E402
from core.locks import maintenance_write_transaction  # noqa: E402
from core.qa_safety import assert_qa_database_safe  # noqa: E402
from events.models import Announcement, Event, Zone  # noqa: E402
from shifts import selectors as shift_selectors  # noqa: E402
from shifts.models import (  # noqa: E402
    Attendance,
    Notification,
    Shift,
    ShiftCompletionReport,
    Signup,
)


def _require_safe_qa_db() -> dict[str, str]:
    if getattr(settings, 'SETTINGS_MODULE', '') != 'config.settings_qa':
        raise RuntimeError(
            f'Refusing to execute Phase 4 QA guard under {settings.SETTINGS_MODULE!r}.'
        )
    return assert_qa_database_safe()


def snapshot_counts() -> dict[str, int]:
    return {
        'users': User.objects.count(),
        'events': Event.objects.count(),
        'zones': Zone.objects.count(),
        'shifts': Shift.objects.count(),
        'signups': Signup.objects.count(),
        'attendances': Attendance.objects.count(),
        'notifications': Notification.objects.count(),
        'announcements': Announcement.objects.count(),
        # A4 login/logout session audit entries for qa_* accounts are swept at session teardown.
        'audit_logs': AuditLog.objects.exclude(
            action__in=('USER_SESSION_CREATED', 'USER_SESSION_REVOKED')
        ).count(),
        'completion_reports': ShiftCompletionReport.objects.count(),
    }


def setup_phase4_sandbox(run_tag: str) -> dict[str, object]:
    """Create [E2E-P4-<tag>] events, zones, shifts, completion report, and signups on QA."""
    _require_safe_qa_db()
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum() or len(tag) < 6:
        raise ValueError(f'Invalid run_tag: {run_tag!r}')

    baseline_counts = snapshot_counts()
    org1 = User.objects.get(username='qa_organizer', role=User.Role.ORGANIZER)
    org2 = User.objects.get(username='qa_organizer_other', role=User.Role.ORGANIZER)
    lead_north = User.objects.get(username='qa_lead_north', role=User.Role.ZONE_LEAD)
    vol_alex = User.objects.get(username='qa_vol_alex', role=User.Role.VOLUNTEER)
    vol_maya = User.objects.get(username='qa_vol_maya', role=User.Role.VOLUNTEER)

    baseline_org1_metrics = shift_selectors.get_organizer_dashboard_metrics(org1)

    prefix = f'[E2E-P4-{tag}]'
    today = timezone.now().date()
    now = timezone.now()

    with maintenance_write_transaction():
        org1_pub_event = Event.objects.create(
            title=f'{prefix} Harbor Command Summit',
            description='Published Phase 4 test event',
            location='Pier 4 Terminal',
            start_date=today - timedelta(days=2),
            end_date=today + timedelta(days=15),
            status=Event.Status.PUBLISHED,
            organizer=org1,
        )
        org1_draft_event = Event.objects.create(
            title=f'{prefix} Winter Staging Draft',
            description='Draft Phase 4 test event',
            location='Depot 2',
            start_date=today + timedelta(days=20),
            end_date=today + timedelta(days=21),
            status=Event.Status.DRAFT,
            organizer=org1,
        )
        zone_beacon = Zone.objects.create(
            event=org1_pub_event,
            name=f'{prefix} Beacon Sector',
            description='Beacon staging zone',
            created_by=org1,
        )
        zone_logistics = Zone.objects.create(
            event=org1_pub_event,
            name=f'{prefix} Logistics Dock',
            description='Supply logistics zone',
            created_by=org1,
        )

        shift_upcoming = Shift(
            event=org1_pub_event,
            zone=zone_beacon,
            title=f'{prefix} Signal Tower Watch',
            description='Upcoming dispatch oversight shift',
            start_time=now + timedelta(days=4),
            end_time=now + timedelta(days=4, hours=3),
            capacity=6,
            status=Shift.Status.PUBLISHED,
            created_by=org1,
        )
        shift_active = Shift(
            event=org1_pub_event,
            zone=zone_logistics,
            title=f'{prefix} Live Harbor Supply',
            description='Active shift currently underway',
            start_time=now - timedelta(hours=1),
            end_time=now + timedelta(hours=3),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=org1,
        )
        shift_completed = Shift(
            event=org1_pub_event,
            zone=zone_beacon,
            title=f'{prefix} Completed Intake Shift',
            description='Shift with COMPLETED report',
            start_time=now - timedelta(days=2),
            end_time=now - timedelta(days=2) + timedelta(hours=3),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=org1,
        )

        paged_shifts = [
            Shift(
                event=org1_pub_event,
                zone=zone_beacon,
                title=f'{prefix} Paged Crew {idx:02d}',
                description='Bulk shift for pagination search verification',
                start_time=now + timedelta(days=5, hours=idx),
                end_time=now + timedelta(days=5, hours=idx + 1),
                capacity=4,
                status=Shift.Status.PUBLISHED,
                created_by=org1,
            )
            for idx in range(1, 25)
        ]

        created_shifts = Shift.objects.bulk_create(
            [shift_upcoming, shift_active, shift_completed, *paged_shifts]
        )
        upcoming_obj, _active_obj, completed_obj = created_shifts[0], created_shifts[1], created_shifts[2]

        ShiftCompletionReport.objects.create(
            shift=completed_obj,
            outcome=ShiftCompletionReport.Outcome.COMPLETED,
            submitted_by=lead_north,
        )

        Signup.objects.create(
            volunteer=vol_alex,
            shift=upcoming_obj,
            status=Signup.Status.CONFIRMED,
            notes='Phase 4 confirmed fixture',
        )
        Signup.objects.create(
            volunteer=vol_maya,
            shift=upcoming_obj,
            status=Signup.Status.PENDING,
            notes='Phase 4 pending fixture',
        )

        # Cross-organizer records (org2) that must remain invisible on org1's dashboard and search
        org2_event = Event.objects.create(
            title=f'{prefix} Org2 Private Event',
            description='Isolated event for second organizer',
            location='Vault Hall',
            start_date=today + timedelta(days=6),
            end_date=today + timedelta(days=7),
            status=Event.Status.PUBLISHED,
            organizer=org2,
        )
        org2_zone = Zone.objects.create(
            event=org2_event,
            name=f'{prefix} Org2 Zone',
            description='Private zone',
            created_by=org2,
        )
        org2_shift = Shift.objects.create(
            event=org2_event,
            zone=org2_zone,
            title=f'{prefix} Confidential Alpha Shift',
            description='Should only be visible to org2 and Admin',
            start_time=now + timedelta(days=6, hours=2),
            end_time=now + timedelta(days=6, hours=5),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=org2,
        )
        Signup.objects.create(
            volunteer=vol_alex,
            shift=org2_shift,
            status=Signup.Status.PENDING,
            notes='Org2 pending fixture',
        )

    expected_org1_metrics = {
        'total_events_count': baseline_org1_metrics['total_events_count'] + 2,
        'published_events_count': baseline_org1_metrics['published_events_count'] + 1,
        'upcoming_shifts_count': baseline_org1_metrics['upcoming_shifts_count'] + 25,
        'active_shifts_count': baseline_org1_metrics['active_shifts_count'] + 1,
        'completed_shifts_count': baseline_org1_metrics['completed_shifts_count'] + 1,
        'confirmed_signups_count': baseline_org1_metrics['confirmed_signups_count'] + 1,
        'pending_signups_count': baseline_org1_metrics['pending_signups_count'] + 1,
    }

    return {
        'run_tag': tag,
        'prefix': prefix,
        'org1_pub_event_id': org1_pub_event.id,
        'org1_draft_event_id': org1_draft_event.id,
        'expected_org1_metrics': expected_org1_metrics,
        'baseline_counts': baseline_counts,
    }


def teardown_phase4_sandbox(
    run_tag: str,
    *,
    baseline_counts: dict[str, int] | None = None,
) -> dict[str, object]:
    """Delete only [E2E-P4-<tag>] records in FK-safe order and confirm baseline equality."""
    _require_safe_qa_db()
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum() or len(tag) < 6:
        raise ValueError(f'Invalid run_tag: {run_tag!r}')
    prefix = f'[E2E-P4-{tag}]'

    with maintenance_write_transaction():
        event_ids = list(Event.objects.filter(title__startswith=prefix).values_list('id', flat=True))
        zone_ids = list(Zone.objects.filter(event_id__in=event_ids).values_list('id', flat=True))
        shift_ids = list(Shift.objects.filter(event_id__in=event_ids).values_list('id', flat=True))

        Notification.objects.filter(
            Q(shift_id__in=shift_ids) | Q(event_id__in=event_ids)
        ).delete()
        if shift_ids:
            ShiftCompletionReport.objects.filter(shift_id__in=shift_ids).delete()
            Signup.objects.filter(shift_id__in=shift_ids).delete()
            Shift.objects.filter(id__in=shift_ids).delete()
        if zone_ids:
            Zone.objects.filter(id__in=zone_ids).delete()
        if event_ids:
            Event.objects.filter(id__in=event_ids).delete()

    after = snapshot_counts()
    if baseline_counts is not None and after != baseline_counts:
        raise RuntimeError(
            f'Phase 4 E2E cleanup mismatch: expected {baseline_counts}, found {after}'
        )
    return {'run_tag': tag, 'post_counts': after}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Phase 4 QA E2E guard CLI')
    subparsers = parser.add_subparsers(dest='command', required=True)

    setup_p = subparsers.add_parser('setup')
    setup_p.add_argument('--run-tag', required=True)

    teardown_p = subparsers.add_parser('teardown')
    teardown_p.add_argument('--run-tag', required=True)
    teardown_p.add_argument('--baseline-file', required=False)

    args = parser.parse_args(argv)
    if args.command == 'setup':
        print(json.dumps(setup_phase4_sandbox(args.run_tag)))
        return 0
    if args.command == 'teardown':
        baseline = None
        if args.baseline_file:
            baseline = json.loads(Path(args.baseline_file).read_text(encoding='utf-8'))
        print(json.dumps(teardown_phase4_sandbox(args.run_tag, baseline_counts=baseline)))
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
