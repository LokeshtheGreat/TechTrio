"""List seeded QA scenarios, accounts, statuses, and testing purposes (QA database only)."""
from collections import defaultdict

from django.core.management.base import BaseCommand

from core.formatting import format_shift_moment
from core.qa_catalog import QA_ACCOUNTS, QA_SCENARIOS
from core.qa_safety import assert_qa_database_safe
from shifts.models import Shift, Signup


class Command(BaseCommand):
    help = 'Display all configured QA scenarios and current database states (never displays passwords).'

    def handle(self, *args, **options):
        qa_info = assert_qa_database_safe()
        self.stdout.write(
            self.style.SUCCESS(
                f'VolunteerConnect QA Scenarios (DB: {qa_info["name"]} @ {qa_info["host"]}:{qa_info["port"]})'
            )
        )
        self.stdout.write('')
        self.stdout.write('QA Accounts (synthetic test users; passwords omitted):')
        for acc in QA_ACCOUNTS:
            self.stdout.write(f'  - {acc.username:<20} [{acc.role:<10}] {acc.intended_use}')

        shift_titles = [sc.shift_title for sc in QA_SCENARIOS]
        shifts_by_title = {
            s.title: s
            for s in Shift.objects.filter(title__in=shift_titles).select_related('event', 'zone')
        }
        signups_by_shift: dict[int, list[Signup]] = defaultdict(list)
        if shifts_by_title:
            for sup in (
                Signup.objects.filter(shift_id__in=[s.id for s in shifts_by_title.values()])
                .select_related('volunteer')
                .order_by('shift_id', '-created_at', '-id')
            ):
                signups_by_shift[sup.shift_id].append(sup)

        self.stdout.write('')
        self.stdout.write('Seeded Scenarios:')
        for sc in QA_SCENARIOS:
            shift = shifts_by_title.get(sc.shift_title)
            if shift is None:
                start_label = 'NOT SEEDED YET (run python manage.py seed_qa_data)'
                status_summary = 'none'
            else:
                start_label = f'{format_shift_moment(shift.start_time)} IST [{shift.status}]'
                signups = signups_by_shift.get(shift.id, [])
                if signups:
                    status_summary = ', '.join(
                        f'{sup.volunteer.username}:{sup.status}'
                        + (f'({sup.cancellation_type})' if sup.status == Signup.Status.CANCELLED and sup.cancellation_type else '')
                        for sup in signups
                    )
                else:
                    status_summary = 'none (open capacity)'

            self.stdout.write('-' * 78)
            self.stdout.write(f'Scenario : {sc.code}')
            self.stdout.write(f'Event    : {sc.event_title} | Zone: {sc.zone_name}')
            self.stdout.write(f'Shift    : {sc.shift_title}')
            self.stdout.write(f'Start    : {start_label}')
            self.stdout.write(f'Accounts : {", ".join(sc.accounts)}')
            self.stdout.write(f'Signups  : {status_summary}')
            self.stdout.write(f'Tests    : {sc.purpose}')
