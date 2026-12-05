"""Explicit cleanup command for QA-seeded data (QA database only, requires confirmation)."""
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.db.models import Q

from accounts.models import User
from audit.models import AuditLog
from core.locks import maintenance_write_transaction
from core.qa_catalog import QA_ACCOUNTS, QA_ANNOUNCEMENT_TITLES, QA_EVENT_DRAFT, QA_EVENT_LIVE
from core.qa_safety import assert_qa_database_safe
from events.models import Announcement, Event, Zone
from shifts.models import (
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

QA_CLEANUP_PHRASE = 'CLEANUP QA DATA'


class Command(BaseCommand):
    help = 'Safely remove QA-seeded events, scenarios, and synthetic QA accounts from the QA database.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--confirm',
            type=str,
            default='',
            help=f'Required confirmation phrase: "{QA_CLEANUP_PHRASE}"',
        )

    def handle(self, *args, **options):
        qa_info = assert_qa_database_safe()
        if (options.get('confirm') or '').strip() != QA_CLEANUP_PHRASE:
            raise CommandError(
                f'Cleanup refused. Pass --confirm "{QA_CLEANUP_PHRASE}" to remove QA-seeded data.'
            )

        qa_event_titles = [QA_EVENT_LIVE, QA_EVENT_DRAFT]
        qa_usernames = [acc.username for acc in QA_ACCOUNTS]

        with maintenance_write_transaction():
            qa_user_ids = list(User.objects.filter(username__in=qa_usernames).values_list('id', flat=True))
            qa_events = list(
                Event.objects.filter(title__in=qa_event_titles).values_list('id', flat=True)
            )
            if qa_user_ids:
                extra_events = list(
                    Event.objects.filter(organizer_id__in=qa_user_ids)
                    .exclude(id__in=qa_events)
                    .values_list('id', flat=True)
                )
                qa_events.extend(extra_events)
            qa_zones = list(Zone.objects.filter(event_id__in=qa_events).values_list('id', flat=True))
            qa_shifts = list(Shift.objects.filter(event_id__in=qa_events).values_list('id', flat=True))
            qa_signups = list(Signup.objects.filter(shift_id__in=qa_shifts).values_list('id', flat=True))
            qa_tasks = list(ShiftTask.objects.filter(shift_id__in=qa_shifts).values_list('id', flat=True))
            qa_reports = list(ShiftCompletionReport.objects.filter(shift_id__in=qa_shifts).values_list('id', flat=True))

            # Bottom-up operational deletion scoped strictly to QA events
            ShiftCompletionReportReview.objects.filter(revision__report_id__in=qa_reports).delete()
            ShiftCompletionReport.objects.filter(id__in=qa_reports).update(current_revision=None)
            ShiftCompletionReportRevision.objects.filter(report_id__in=qa_reports).delete()
            ShiftCompletionReport.objects.filter(id__in=qa_reports).delete()
            TaskSubmission.objects.filter(task_id__in=qa_tasks).delete()
            ShiftTaskCollaborator.objects.filter(task_id__in=qa_tasks).delete()
            ShiftTask.objects.filter(id__in=qa_tasks).delete()
            Notification.objects.filter(
                Q(signup_id__in=qa_signups) | Q(shift_id__in=qa_shifts)
            ).delete()
            Attendance.objects.filter(signup_id__in=qa_signups).delete()
            Signup.objects.filter(id__in=qa_signups).delete()
            Shift.objects.filter(id__in=qa_shifts).delete()
            Announcement.objects.filter(event_id__in=qa_events).delete()
            Announcement.objects.filter(title__in=QA_ANNOUNCEMENT_TITLES, event__isnull=True).delete()
            Zone.objects.filter(id__in=qa_zones).delete()
            Event.objects.filter(id__in=qa_events).delete()

            # Remove AuditLog rows attached only to deleted QA entities/actors via scoped SQL
            if qa_user_ids or qa_shifts or qa_events:
                conn = connections['default']
                table = conn.ops.quote_name(AuditLog._meta.db_table)
                actor_col = conn.ops.quote_name('actor_id')
                with conn.cursor() as cursor:
                    if qa_user_ids:
                        placeholders = ', '.join(['%s'] * len(qa_user_ids))
                        cursor.execute(f'DELETE FROM {table} WHERE {actor_col} IN ({placeholders})', qa_user_ids)
                    for etype, eids in (('Shift', qa_shifts), ('Event', qa_events), ('Zone', qa_zones), ('Signup', qa_signups)):
                        if eids:
                            placeholders = ', '.join(['%s'] * len(eids))
                            cursor.execute(
                                f'DELETE FROM {table} WHERE entity_type = %s AND entity_id IN ({placeholders})',
                                [etype] + [str(eid) for eid in eids],
                            )

            if qa_user_ids:
                User.objects.filter(id__in=qa_user_ids).delete()

        self.stdout.write(
            self.style.SUCCESS(
                f'Cleaned up QA events ({len(qa_events)}), shifts ({len(qa_shifts)}), signups ({len(qa_signups)}), '
                f'and QA synthetic accounts ({len(qa_user_ids)}) on "{qa_info["name"]}".'
            )
        )
