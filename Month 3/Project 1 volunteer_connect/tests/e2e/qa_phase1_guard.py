"""Isolated QA-only fixture setup, baseline verification, and teardown for Phase 1 E2E tests.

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
            f'Refusing to execute Phase 1 QA guard under {settings.SETTINGS_MODULE!r}.'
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


def setup_phase1_sandbox(run_tag: str) -> dict[str, object]:
    """Create isolated [E2E-P1-<tag>] users/event/zones/shifts in volunteerconnect_qa."""
    _require_safe_qa_db()
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum() or len(tag) < 6:
        raise ValueError(f'Invalid run_tag: {run_tag!r}')

    baseline_counts = snapshot_counts()
    organizer = User.objects.get(username='qa_organizer', role=User.Role.ORGANIZER)
    password = f'E2eP1Pass!{secrets.token_hex(6)}'
    user_prefix = f'e2e_p1_{tag}_'
    title_prefix = f'[E2E-P1-{tag}]'

    now = timezone.now()
    base_start = (now + timedelta(days=11)).replace(hour=9, minute=0, second=0, microsecond=0)

    with maintenance_write_transaction():
        lead = User.objects.create_user(
            username=f'{user_prefix}lead',
            email=f'{user_prefix}lead@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.ZONE_LEAD,
            first_name='Phase1',
            last_name='ZoneLead',
            is_email_verified=True,
        )
        vol = User.objects.create_user(
            username=f'{user_prefix}vol',
            email=f'{user_prefix}vol@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.VOLUNTEER,
            first_name='Phase1',
            last_name='Volunteer',
            is_email_verified=True,
        )
        event = Event.objects.create(
            title=f'{title_prefix} Event',
            description='Phase 1 isolated live polling and notifications event',
            location=f'{title_prefix} Original Pier',
            start_date=(base_start - timedelta(days=1)).date(),
            end_date=(base_start + timedelta(days=2)).date(),
            status=Event.Status.PUBLISHED,
            organizer=organizer,
        )
        zone_a = Zone.objects.create(
            event=event,
            name=f'{title_prefix} North Gate',
            description='Primary test zone',
            zone_lead=lead,
            created_by=organizer,
        )
        zone_b = Zone.objects.create(
            event=event,
            name=f'{title_prefix} South Pier',
            description='Secondary test zone',
            zone_lead=None,
            created_by=organizer,
        )
        shift_confirmed = Shift.objects.create(
            event=event,
            zone=zone_a,
            title=f'{title_prefix} Confirmed Desk',
            description='Used for live schedule-change notifications',
            start_time=base_start,
            end_time=base_start + timedelta(hours=2),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=organizer,
        )
        shift_pending = Shift.objects.create(
            event=event,
            zone=zone_a,
            title=f'{title_prefix} Pending Desk',
            description='Used for two-context live approval polling',
            start_time=base_start + timedelta(hours=4),
            end_time=base_start + timedelta(hours=6),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=organizer,
        )
        shift_open = Shift.objects.create(
            event=event,
            zone=zone_a,
            title=f'{title_prefix} Open Badge Shift',
            description='Used for Zone Lead unread badge 0 -> 1 transition',
            start_time=base_start + timedelta(days=1),
            end_time=base_start + timedelta(days=1, hours=2),
            capacity=4,
            status=Shift.Status.PUBLISHED,
            created_by=organizer,
        )
        signup_confirmed = Signup.objects.create(
            volunteer=vol,
            shift=shift_confirmed,
            status=Signup.Status.CONFIRMED,
            reviewed_by=lead,
            reviewed_at=now,
        )
        signup_pending = Signup.objects.create(
            volunteer=vol,
            shift=shift_pending,
            status=Signup.Status.PENDING,
            notes='Phase 1 initial pending signup without unread inbox noise',
        )

    return {
        'run_tag': tag,
        'title_prefix': title_prefix,
        'password': password,
        'lead_username': lead.username,
        'vol_username': vol.username,
        'event_id': event.id,
        'zone_a_id': zone_a.id,
        'zone_b_id': zone_b.id,
        'shift_confirmed_id': shift_confirmed.id,
        'shift_confirmed_title': shift_confirmed.title,
        'shift_pending_id': shift_pending.id,
        'shift_pending_title': shift_pending.title,
        'shift_open_id': shift_open.id,
        'shift_open_title': shift_open.title,
        'signup_confirmed_id': signup_confirmed.id,
        'signup_pending_id': signup_pending.id,
        'baseline_counts': baseline_counts,
    }


def teardown_phase1_sandbox(run_tag: str, baseline_counts: dict[str, int] | None = None) -> dict[str, object]:
    """Remove all rows created by setup_phase1_sandbox and assert QA baseline restored."""
    _require_safe_qa_db()
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum() or len(tag) < 6:
        raise ValueError(f'Invalid run_tag: {run_tag!r}')
    user_prefix = f'e2e_p1_{tag}_'
    title_prefix = f'[E2E-P1-{tag}]'

    with maintenance_write_transaction():
        user_ids = list(User.objects.filter(username__startswith=user_prefix).values_list('id', flat=True))
        event_ids = list(Event.objects.filter(title__startswith=title_prefix).values_list('id', flat=True))
        zone_ids = list(Zone.objects.filter(event_id__in=event_ids).values_list('id', flat=True))
        shift_ids = list(Shift.objects.filter(event_id__in=event_ids).values_list('id', flat=True))
        signup_ids = list(Signup.objects.filter(shift_id__in=shift_ids).values_list('id', flat=True))

        Notification.objects.filter(
            Q(signup_id__in=signup_ids)
            | Q(shift_id__in=shift_ids)
            | Q(event_id__in=event_ids)
            | Q(recipient_id__in=user_ids)
        ).delete()
        Attendance.objects.filter(signup_id__in=signup_ids).delete()
        Signup.objects.filter(id__in=signup_ids).delete()
        Shift.objects.filter(id__in=shift_ids).delete()
        Announcement.objects.filter(event_id__in=event_ids).delete()
        Zone.objects.filter(id__in=zone_ids).delete()
        Event.objects.filter(id__in=event_ids).delete()

        conn = connections['default']
        table = conn.ops.quote_name(AuditLog._meta.db_table)
        actor_col = conn.ops.quote_name('actor_id')
        with conn.cursor() as cursor:
            if user_ids:
                placeholders = ', '.join(['%s'] * len(user_ids))
                cursor.execute(f'DELETE FROM {table} WHERE {actor_col} IN ({placeholders})', user_ids)
            for etype, eids in (
                ('Shift', shift_ids),
                ('Event', event_ids),
                ('Zone', zone_ids),
                ('Signup', signup_ids),
            ):
                if eids:
                    placeholders = ', '.join(['%s'] * len(eids))
                    cursor.execute(
                        f'DELETE FROM {table} WHERE entity_type = %s AND entity_id IN ({placeholders})',
                        [etype] + [str(eid) for eid in eids],
                    )

        if user_ids:
            User.objects.filter(id__in=user_ids).delete()

    after = snapshot_counts()
    if baseline_counts is not None and after != baseline_counts:
        raise RuntimeError(
            f'Phase 1 E2E cleanup mismatch: expected {baseline_counts}, found {after}'
        )
    return {'run_tag': tag, 'post_counts': after}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Phase 1 QA E2E guard CLI')
    subparsers = parser.add_subparsers(dest='command', required=True)

    setup_p = subparsers.add_parser('setup')
    setup_p.add_argument('--run-tag', required=True)

    teardown_p = subparsers.add_parser('teardown')
    teardown_p.add_argument('--run-tag', required=True)
    teardown_p.add_argument('--baseline-file', required=False)

    args = parser.parse_args(argv)
    if args.command == 'setup':
        print(json.dumps(setup_phase1_sandbox(args.run_tag)))
        return 0
    if args.command == 'teardown':
        baseline = None
        if args.baseline_file:
            baseline = json.loads(Path(args.baseline_file).read_text(encoding='utf-8'))
        print(json.dumps(teardown_phase1_sandbox(args.run_tag, baseline)))
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
