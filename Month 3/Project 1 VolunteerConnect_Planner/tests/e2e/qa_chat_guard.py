"""Isolated QA-only fixture setup, baseline verification, and teardown for Stage A7 E2E tests.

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

from accounts.models import User, UserSession  # noqa: E402
from audit.models import AuditLog  # noqa: E402
from chat.models import ChatMessage, ChatReadCursor, ChatRoom  # noqa: E402
from core.locks import maintenance_write_transaction  # noqa: E402
from core.qa_safety import assert_qa_database_safe  # noqa: E402
from events.models import Announcement, Event, EventRegistration, Zone  # noqa: E402
from shifts.models import Attendance, Notification, Shift, Signup  # noqa: E402


def _require_safe_qa_db() -> dict[str, str]:
    if getattr(settings, 'SETTINGS_MODULE', '') != 'config.settings_qa':
        raise RuntimeError(f'Refusing to execute A7 QA guard under {settings.SETTINGS_MODULE!r}.')
    return assert_qa_database_safe()


def snapshot_counts() -> dict[str, int]:
    return {
        'users': User.objects.count(),
        'user_sessions': UserSession.objects.count(),
        'events': Event.objects.count(),
        'event_registrations': EventRegistration.objects.count(),
        'zones': Zone.objects.count(),
        'shifts': Shift.objects.count(),
        'signups': Signup.objects.count(),
        'attendances': Attendance.objects.count(),
        'notifications': Notification.objects.count(),
        'announcements': Announcement.objects.count(),
        'chat_rooms': ChatRoom.objects.count(),
        'chat_messages': ChatMessage.objects.count(),
        'chat_read_cursors': ChatReadCursor.objects.count(),
    }


def setup_chat_sandbox(run_tag: str) -> dict[str, object]:
    """Provision isolated [E2E-A7-<tag>] users, multi-zone events, shifts, signups, and closed archive rooms."""
    _require_safe_qa_db()
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum() or len(tag) < 6:
        raise ValueError(f'Invalid run_tag: {run_tag!r}')

    baseline_counts = snapshot_counts()
    password = f'E2eA7Pass!{secrets.token_hex(6)}'
    user_prefix = f'e2e_a7_{tag}_'
    title_prefix = f'[E2E-A7-{tag}]'

    now = timezone.now().replace(second=0, microsecond=0)
    today = timezone.localdate()

    with maintenance_write_transaction():
        admin = User.objects.create_user(
            username=f'{user_prefix}admin',
            email=f'{user_prefix}admin@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.ADMIN,
            is_email_verified=True,
        )
        org1 = User.objects.create_user(
            username=f'{user_prefix}org1',
            email=f'{user_prefix}org1@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        org2 = User.objects.create_user(
            username=f'{user_prefix}org2',
            email=f'{user_prefix}org2@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        lead = User.objects.create_user(
            username=f'{user_prefix}lead',
            email=f'{user_prefix}lead@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        lead2 = User.objects.create_user(
            username=f'{user_prefix}lead2',
            email=f'{user_prefix}lead2@e2e.volunteerconnect.local',
            password=password,
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        vol1 = User.objects.create_user(
            username=f'{user_prefix}vol1',
            email=f'{user_prefix}vol1@e2e.volunteerconnect.local',
            password=password,
            first_name='E2E',
            last_name='VolOne',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        vol2 = User.objects.create_user(
            username=f'{user_prefix}vol2',
            email=f'{user_prefix}vol2@e2e.volunteerconnect.local',
            password=password,
            first_name='E2E',
            last_name='VolTwo',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        event1 = Event.objects.create(
            title=f'{title_prefix} Active Harbor Drive',
            location='Harbor Pier 2',
            start_date=today,
            end_date=today + timedelta(days=3),
            status=Event.Status.PUBLISHED,
            organizer=org1,
        )
        zone1 = Zone.objects.create(
            event=event1,
            name=f'{title_prefix} Pier Zone',
            zone_lead=lead,
            created_by=org1,
        )
        zone2 = Zone.objects.create(
            event=event1,
            name=f'{title_prefix} Gate Zone',
            zone_lead=lead2,
            created_by=org1,
        )
        shift1 = Shift.objects.create(
            event=event1,
            zone=zone1,
            title=f'{title_prefix} Pier Shift',
            start_time=now + timedelta(hours=2),
            end_time=now + timedelta(hours=5),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=org1,
        )
        shift2 = Shift.objects.create(
            event=event1,
            zone=zone2,
            title=f'{title_prefix} Gate Shift',
            start_time=now + timedelta(hours=6),
            end_time=now + timedelta(hours=9),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=org1,
        )

        # vol2 starts CONFIRMED on zone2/shift2 to verify cross-zone shared Event Chat + isolated Shift Chat
        Signup.objects.create(
            volunteer=vol2,
            shift=shift2,
            status=Signup.Status.CONFIRMED,
            reviewed_by=lead2,
            reviewed_at=now,
        )

        # Closed historical event + shift with pre-existing messages to verify read-only schedule access
        closed_event = Event.objects.create(
            title=f'{title_prefix} Completed Archive',
            location='Old Dock',
            start_date=today - timedelta(days=4),
            end_date=today - timedelta(days=2),
            status=Event.Status.COMPLETED,
            organizer=org1,
        )
        closed_zone = Zone.objects.create(
            event=closed_event,
            name=f'{title_prefix} Closed Zone',
            created_by=org1,
        )
        closed_shift = Shift.objects.create(
            event=closed_event,
            zone=closed_zone,
            title=f'{title_prefix} Ended Shift',
            start_time=now - timedelta(hours=4),
            end_time=now - timedelta(hours=1),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=org1,
        )
        Signup.objects.create(
            volunteer=vol2,
            shift=closed_shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=org1,
            reviewed_at=now - timedelta(hours=5),
        )
        closed_ev_room = ChatRoom.objects.create(room_type=ChatRoom.RoomType.EVENT, event=closed_event)
        ChatMessage.objects.create(
            room=closed_ev_room,
            sender=org1,
            sender_role_snapshot=org1.role,
            body='Archived event history message',
        )
        closed_sh_room = ChatRoom.objects.create(room_type=ChatRoom.RoomType.SHIFT, shift=closed_shift)
        ChatMessage.objects.create(
            room=closed_sh_room,
            sender=vol2,
            sender_role_snapshot=vol2.role,
            body='Archived shift history message',
        )

    return {
        'run_tag': tag,
        'password': password,
        'baseline_counts': baseline_counts,
        'users': {
            'admin': admin.username,
            'org1': org1.username,
            'org2': org2.username,
            'lead': lead.username,
            'lead2': lead2.username,
            'vol1': vol1.username,
            'vol2': vol2.username,
        },
        'event1_id': event1.id,
        'event1_title': event1.title,
        'shift1_id': shift1.id,
        'shift1_title': shift1.title,
        'shift2_id': shift2.id,
        'closed_event_id': closed_event.id,
        'closed_shift_id': closed_shift.id,
    }


def teardown_chat_sandbox(run_tag: str, baseline_counts: dict[str, int] | None = None) -> dict[str, object]:
    """Delete ONLY synthetic [E2E-A7-<tag>] records cleanly and assert exact baseline restoration."""
    _require_safe_qa_db()
    tag = (run_tag or '').strip()
    if not tag or not tag.isalnum():
        raise ValueError(f'Invalid run_tag: {run_tag!r}')

    user_prefix = f'e2e_a7_{tag}_'
    title_prefix = f'[E2E-A7-{tag}]'

    with maintenance_write_transaction():
        user_ids = list(User.objects.filter(username__startswith=user_prefix).values_list('id', flat=True))
        event_ids = list(Event.objects.filter(title__startswith=title_prefix).values_list('id', flat=True))
        zone_ids = list(Zone.objects.filter(event_id__in=event_ids).values_list('id', flat=True))
        shift_ids = list(Shift.objects.filter(event_id__in=event_ids).values_list('id', flat=True))
        signup_ids = list(Signup.objects.filter(shift_id__in=shift_ids).values_list('id', flat=True))
        reg_ids = list(EventRegistration.objects.filter(event_id__in=event_ids).values_list('id', flat=True))
        room_ids = list(
            ChatRoom.objects.filter(
                Q(event_id__in=event_ids) | Q(shift_id__in=shift_ids)
            ).values_list('id', flat=True)
        )
        session_ids = [
            str(sid) for sid in UserSession.objects.filter(user_id__in=user_ids).values_list('id', flat=True)
        ]

        Notification.objects.filter(
            Q(signup_id__in=signup_ids)
            | Q(shift_id__in=shift_ids)
            | Q(event_id__in=event_ids)
            | Q(chat_room_id__in=room_ids)
            | Q(recipient_id__in=user_ids)
        ).delete()
        ChatReadCursor.objects.filter(Q(room_id__in=room_ids) | Q(user_id__in=user_ids)).delete()
        ChatMessage.objects.filter(room_id__in=room_ids).delete()
        ChatRoom.objects.filter(id__in=room_ids).delete()
        EventRegistration.objects.filter(id__in=reg_ids).delete()
        Attendance.objects.filter(signup_id__in=signup_ids).delete()
        Signup.objects.filter(id__in=signup_ids).delete()
        Shift.objects.filter(id__in=shift_ids).delete()
        Announcement.objects.filter(event_id__in=event_ids).delete()
        Zone.objects.filter(id__in=zone_ids).delete()
        Event.objects.filter(id__in=event_ids).delete()
        UserSession.objects.filter(user_id__in=user_ids).delete()

        conn = connections['default']
        table = conn.ops.quote_name(AuditLog._meta.db_table)
        actor_col = conn.ops.quote_name('actor_id')
        with conn.cursor() as cursor:
            if user_ids:
                placeholders = ', '.join(['%s'] * len(user_ids))
                cursor.execute(f'DELETE FROM {table} WHERE {actor_col} IN ({placeholders})', user_ids)
            for etype, eids in (
                ('Event', event_ids),
                ('EventRegistration', reg_ids),
                ('Zone', zone_ids),
                ('Shift', shift_ids),
                ('Signup', signup_ids),
                ('UserSession', session_ids),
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
        raise RuntimeError(f'A7 E2E cleanup mismatch: expected {baseline_counts}, found {after}')
    return {'run_tag': tag, 'post_counts': after}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Isolated QA fixture manager for Stage A7 E2E tests.')
    subparsers = parser.add_subparsers(dest='command', required=True)

    setup_p = subparsers.add_parser('setup', help='Provision isolated A7 E2E sandbox data.')
    setup_p.add_argument('--run-tag', required=True)

    teardown_p = subparsers.add_parser('teardown', help='Clean up A7 E2E sandbox data.')
    teardown_p.add_argument('--run-tag', required=True)
    teardown_p.add_argument('--baseline-file', default='')

    args = parser.parse_args(argv)
    if args.command == 'setup':
        print(json.dumps(setup_chat_sandbox(args.run_tag)))
    elif args.command == 'teardown':
        baseline = (
            json.loads(Path(args.baseline_file).read_text(encoding='utf-8'))
            if args.baseline_file
            else None
        )
        print(json.dumps(teardown_chat_sandbox(args.run_tag, baseline_counts=baseline)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
