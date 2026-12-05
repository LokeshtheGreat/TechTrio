"""Isolated QA-only fixture setup, baseline verification, and teardown for Phase 3 Audit History E2E tests.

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
from django.db import connections  # noqa: E402
from django.utils import timezone  # noqa: E402

from accounts.models import User  # noqa: E402
from audit.models import AuditLog  # noqa: E402
from audit.services import record_audit_log  # noqa: E402
from core.locks import maintenance_write_transaction  # noqa: E402
from core.qa_safety import assert_qa_database_safe  # noqa: E402
from events import services as event_services  # noqa: E402
from events.models import Announcement, Event, Zone  # noqa: E402
from shifts import services as shift_services  # noqa: E402
from shifts.models import Attendance, Notification, Shift, Signup  # noqa: E402


def _require_safe_qa_db() -> dict[str, str]:
    if getattr(settings, 'SETTINGS_MODULE', '') != 'config.settings_qa':
        raise RuntimeError(
            f'Refusing to execute Phase 3 QA guard under {settings.SETTINGS_MODULE!r}.'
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
        'audit_logs': AuditLog.objects.count(),
    }


def setup_phase3_sandbox(run_tag: str) -> dict[str, object]:
    """Create minimal [E2E-P3-<tag>] events and real AuditLog entries to verify pagination & scoping."""
    _require_safe_qa_db()
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum() or len(tag) < 6:
        raise ValueError(f'Invalid run_tag: {run_tag!r}')

    baseline_counts = snapshot_counts()
    org1 = User.objects.get(username='qa_organizer', role=User.Role.ORGANIZER)
    org2 = User.objects.get(username='qa_organizer_other', role=User.Role.ORGANIZER)
    title_prefix = f'[E2E-P3-{tag}]'
    today = timezone.now().date()
    start = timezone.now() + timedelta(days=8)

    org1_event = event_services.create_event(
        actor=org1,
        data={
            'title': f'{title_prefix} Org1 Audited Event',
            'description': 'Audited event owned by qa_organizer',
            'location': f'{title_prefix} Main Plaza',
            'start_date': today + timedelta(days=7),
            'end_date': today + timedelta(days=9),
            'status': Event.Status.PUBLISHED,
        },
    )
    org1_event = event_services.update_event(
        actor=org1,
        event=org1_event,
        data={
            'title': f'{title_prefix} Org1 Audited Event',
            'description': 'Audited event owned by qa_organizer',
            'location': f'{title_prefix} Harbor Pavilion',
            'start_date': today + timedelta(days=7),
            'end_date': today + timedelta(days=9),
            'status': Event.Status.PUBLISHED,
        },
    )
    org1_zone = event_services.create_zone(
        actor=org1,
        event=org1_event,
        data={'name': f'{title_prefix} Zone Alpha', 'description': ''},
    )
    org1_shift = shift_services.create_shift(
        actor=org1,
        event=org1_event,
        data={
            'zone': org1_zone,
            'title': f'{title_prefix} Morning Shift',
            'description': '',
            'start_time': start,
            'end_time': start + timedelta(hours=2),
            'capacity': 5,
            'status': Shift.Status.PUBLISHED,
        },
    )

    org2_event = event_services.create_event(
        actor=org2,
        data={
            'title': f'{title_prefix} Org2 Private Event',
            'description': 'Owned by qa_organizer_other',
            'location': f'{title_prefix} West Annex',
            'start_date': today + timedelta(days=7),
            'end_date': today + timedelta(days=9),
            'status': Event.Status.PUBLISHED,
        },
    )

    # Ensure >= 26 total AuditLog rows for real Admin 25-row pagination verification
    existing_total = AuditLog.objects.count()
    needed = max(0, 27 - existing_total)
    created_extra_audit_ids: list[int] = []
    if needed > 0:
        with maintenance_write_transaction():
            for idx in range(needed):
                entry = record_audit_log(
                    actor=org1,
                    action='EVENT_UPDATED',
                    entity_type='Event',
                    entity_id=org1_event.id,
                    previous_state={'location': f'{title_prefix} Step {idx}'},
                    new_state={'location': f'{title_prefix} Step {idx + 1}'},
                )
                created_extra_audit_ids.append(entry.id)

    qa_alpha_shift = Shift.objects.filter(
        title='[QA-A] Open Capacity Greeter Shift',
        zone__zone_lead__username='qa_lead_north',
    ).first()

    return {
        'run_tag': tag,
        'title_prefix': title_prefix,
        'org1_event_id': org1_event.id,
        'org1_event_title': org1_event.title,
        'org1_shift_id': org1_shift.id,
        'org1_shift_title': org1_shift.title,
        'qa_alpha_shift_id': qa_alpha_shift.id if qa_alpha_shift else org1_shift.id,
        'org2_event_id': org2_event.id,
        'org2_event_title': org2_event.title,
        'extra_audit_ids': created_extra_audit_ids,
        'baseline_counts': baseline_counts,
    }


def teardown_phase3_sandbox(
    run_tag: str,
    *,
    baseline_counts: dict[str, int] | None = None,
    extra_audit_ids: list[int] | None = None,
) -> dict[str, object]:
    """Delete only [E2E-P3-<tag>] events/zones/shifts and their exact AuditLog rows."""
    _require_safe_qa_db()
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum() or len(tag) < 6:
        raise ValueError(f'Invalid run_tag: {run_tag!r}')
    title_prefix = f'[E2E-P3-{tag}]'

    with maintenance_write_transaction():
        event_ids = list(Event.objects.filter(title__startswith=title_prefix).values_list('id', flat=True))
        zone_ids = list(Zone.objects.filter(event_id__in=event_ids).values_list('id', flat=True))
        shift_ids = list(Shift.objects.filter(event_id__in=event_ids).values_list('id', flat=True))

        if shift_ids:
            Shift.objects.filter(id__in=shift_ids).delete()
        if zone_ids:
            Zone.objects.filter(id__in=zone_ids).delete()
        if event_ids:
            Event.objects.filter(id__in=event_ids).delete()

        conn = connections['default']
        table = conn.ops.quote_name(AuditLog._meta.db_table)
        with conn.cursor() as cursor:
            if extra_audit_ids:
                placeholders = ', '.join(['%s'] * len(extra_audit_ids))
                cursor.execute(f'DELETE FROM {table} WHERE id IN ({placeholders})', extra_audit_ids)
            for etype, eids in (('Shift', shift_ids), ('Zone', zone_ids), ('Event', event_ids)):
                if eids:
                    placeholders = ', '.join(['%s'] * len(eids))
                    cursor.execute(
                        f'DELETE FROM {table} WHERE entity_type = %s AND entity_id IN ({placeholders})',
                        [etype] + [str(eid) for eid in eids],
                    )

    after = snapshot_counts()
    if baseline_counts is not None and after != baseline_counts:
        raise RuntimeError(
            f'Phase 3 E2E cleanup mismatch: expected {baseline_counts}, found {after}'
        )
    return {'run_tag': tag, 'post_counts': after}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Phase 3 QA E2E guard CLI')
    subparsers = parser.add_subparsers(dest='command', required=True)

    setup_p = subparsers.add_parser('setup')
    setup_p.add_argument('--run-tag', required=True)

    teardown_p = subparsers.add_parser('teardown')
    teardown_p.add_argument('--run-tag', required=True)
    teardown_p.add_argument('--baseline-file', required=False)
    teardown_p.add_argument('--extra-audit-ids', required=False, default='')

    args = parser.parse_args(argv)
    if args.command == 'setup':
        print(json.dumps(setup_phase3_sandbox(args.run_tag)))
        return 0
    if args.command == 'teardown':
        baseline = None
        if args.baseline_file:
            baseline = json.loads(Path(args.baseline_file).read_text(encoding='utf-8'))
        extra_ids = [int(x) for x in args.extra_audit_ids.split(',') if x.strip()]
        print(json.dumps(teardown_phase3_sandbox(args.run_tag, baseline_counts=baseline, extra_audit_ids=extra_ids)))
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
