"""Isolated QA-only fixture setup, baseline verification, and teardown for Phase 2 Announcements E2E tests.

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
from django.db.models import Q  # noqa: E402
from django.utils import timezone  # noqa: E402

from accounts.models import User  # noqa: E402
from audit.models import AuditLog  # noqa: E402
from core.locks import maintenance_write_transaction  # noqa: E402
from core.qa_safety import assert_qa_database_safe  # noqa: E402
from events.models import Announcement, Event, Zone  # noqa: E402
from shifts.models import Attendance, Notification, Shift, Signup  # noqa: E402


def _require_safe_qa_db() -> dict[str, str]:
    if getattr(settings, 'SETTINGS_MODULE', '') != 'config.settings_qa':
        raise RuntimeError(
            f'Refusing to execute Phase 2 QA guard under {settings.SETTINGS_MODULE!r}.'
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
    }


def setup_phase2_sandbox(run_tag: str) -> dict[str, object]:
    """Create isolated [E2E-P2-<tag>] events and users in volunteerconnect_qa."""
    _require_safe_qa_db()
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum() or len(tag) < 6:
        raise ValueError(f'Invalid run_tag: {run_tag!r}')

    baseline_counts = snapshot_counts()
    org1 = User.objects.get(username='qa_organizer', role=User.Role.ORGANIZER)
    org2 = User.objects.get(username='qa_organizer_other', role=User.Role.ORGANIZER)
    title_prefix = f'[E2E-P2-{tag}]'
    today = timezone.now().date()

    with maintenance_write_transaction():
        org1_pub = Event.objects.create(
            title=f'{title_prefix} Org1 Published Event',
            description='Owned by qa_organizer',
            location='Pier East',
            start_date=today + timedelta(days=5),
            end_date=today + timedelta(days=7),
            status=Event.Status.PUBLISHED,
            organizer=org1,
        )
        org1_draft = Event.objects.create(
            title=f'{title_prefix} Org1 Draft Event',
            description='Unpublished draft event',
            location='Hidden Storage',
            start_date=today + timedelta(days=5),
            end_date=today + timedelta(days=7),
            status=Event.Status.DRAFT,
            organizer=org1,
        )
        org2_pub = Event.objects.create(
            title=f'{title_prefix} Org2 Published Event',
            description='Owned by qa_organizer_other',
            location='Pier West',
            start_date=today + timedelta(days=5),
            end_date=today + timedelta(days=7),
            status=Event.Status.PUBLISHED,
            organizer=org2,
        )
        draft_ann = Announcement.objects.create(
            title=f'{title_prefix} Hidden Draft Notice',
            message='Must remain hidden from Volunteers because its Event is Draft.',
            event=org1_draft,
            priority=Announcement.Priority.NORMAL,
            created_by=org1,
            is_active=True,
        )
        org2_ann = Announcement.objects.create(
            title=f'{title_prefix} Org2 Event Notice',
            message='Owned strictly by qa_organizer_other.',
            event=org2_pub,
            priority=Announcement.Priority.IMPORTANT,
            created_by=org2,
            is_active=True,
        )

    return {
        'run_tag': tag,
        'title_prefix': title_prefix,
        'org1_pub_id': org1_pub.id,
        'org1_pub_title': org1_pub.title,
        'org1_draft_id': org1_draft.id,
        'org2_pub_id': org2_pub.id,
        'org2_pub_title': org2_pub.title,
        'draft_ann_title': draft_ann.title,
        'org2_ann_id': org2_ann.id,
        'org2_ann_title': org2_ann.title,
        'baseline_counts': baseline_counts,
    }


def teardown_phase2_sandbox(run_tag: str, baseline_counts: dict[str, int] | None = None) -> dict[str, object]:
    """Delete only [E2E-P2-<tag>] announcements, events, and corresponding audit rows."""
    _require_safe_qa_db()
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum() or len(tag) < 6:
        raise ValueError(f'Invalid run_tag: {run_tag!r}')
    title_prefix = f'[E2E-P2-{tag}]'

    with maintenance_write_transaction():
        event_ids = list(Event.objects.filter(title__startswith=title_prefix).values_list('id', flat=True))
        ann_ids = list(
            Announcement.objects.filter(
                Q(event_id__in=event_ids) | Q(title__startswith=title_prefix)
            ).values_list('id', flat=True)
        )
        if ann_ids or event_ids:
            notif_filter = Q()
            if ann_ids:
                notif_filter |= Q(announcement_id__in=ann_ids)
            if event_ids:
                notif_filter |= Q(event_id__in=event_ids)
            Notification.objects.filter(notif_filter).delete()
        if ann_ids:
            Announcement.objects.filter(id__in=ann_ids).delete()
        if event_ids:
            Event.objects.filter(id__in=event_ids).delete()

        conn = connections['default']
        table = conn.ops.quote_name(AuditLog._meta.db_table)
        with conn.cursor() as cursor:
            for etype, eids in (('Announcement', ann_ids), ('Event', event_ids)):
                if eids:
                    placeholders = ', '.join(['%s'] * len(eids))
                    cursor.execute(
                        f'DELETE FROM {table} WHERE entity_type = %s AND entity_id IN ({placeholders})',
                        [etype] + [str(eid) for eid in eids],
                    )

    after = snapshot_counts()
    if baseline_counts is not None and after != baseline_counts:
        raise RuntimeError(
            f'Phase 2 E2E cleanup mismatch: expected {baseline_counts}, found {after}'
        )
    return {'run_tag': tag, 'post_counts': after}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Phase 2 QA E2E guard CLI')
    subparsers = parser.add_subparsers(dest='command', required=True)

    setup_p = subparsers.add_parser('setup')
    setup_p.add_argument('--run-tag', required=True)

    teardown_p = subparsers.add_parser('teardown')
    teardown_p.add_argument('--run-tag', required=True)
    teardown_p.add_argument('--baseline-file', required=False)

    args = parser.parse_args(argv)
    if args.command == 'setup':
        print(json.dumps(setup_phase2_sandbox(args.run_tag)))
        return 0
    if args.command == 'teardown':
        baseline = None
        if args.baseline_file:
            baseline = json.loads(Path(args.baseline_file).read_text(encoding='utf-8'))
        print(json.dumps(teardown_phase2_sandbox(args.run_tag, baseline)))
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
