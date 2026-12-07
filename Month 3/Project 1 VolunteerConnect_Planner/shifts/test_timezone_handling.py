"""Regression tests for IST (Asia/Kolkata) input/display with UTC database storage."""
from datetime import datetime, time, timedelta
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from events.models import Event, Zone
from shifts.models import Shift
from shifts.selectors import get_discoverable_shifts_context
from shifts.services import _build_signup_notification_copy, _format_local_window

IST = ZoneInfo('Asia/Kolkata')


class ShiftTimezoneHandlingTests(TestCase):
    """Verify IST form input is stored as the correct UTC instant and rendered back as IST."""

    def setUp(self):
        self.organizer = User.objects.create_user(
            username='tz_organizer',
            email='tz_organizer@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.volunteer = User.objects.create_user(
            username='tz_volunteer',
            email='tz_volunteer@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )
        self.today = timezone.localdate()
        self.day = self.today + timedelta(days=7)
        self.event = Event.objects.create(
            title='Timezone Event',
            description='IST scheduling',
            location='Chennai',
            start_date=self.today,
            end_date=self.today + timedelta(days=30),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone = Zone.objects.create(
            event=self.event,
            name='Zone IST',
            created_by=self.organizer,
        )

    # --- helpers ---------------------------------------------------------

    def _utc(self, day, hour, minute=0, second=0, microsecond=0) -> datetime:
        return datetime(
            day.year, day.month, day.day, hour, minute, second, microsecond,
            tzinfo=dt_timezone.utc,
        )

    def _payload(self, start: str, end: str, *, title: str = 'Timezone Shift', capacity: int = 5) -> dict:
        return {
            'zone': str(self.zone.id),
            'title': title,
            'description': '',
            'start_time': start,
            'end_time': end,
            'capacity': str(capacity),
            'status': Shift.Status.PUBLISHED,
        }

    def _create_token(self) -> str:
        """Render the create form and return its single-use submission token."""
        response = self.client.get(reverse('shifts:shift_create', args=[self.event.id]))
        self.assertEqual(response.status_code, 200)
        return response.context['submission_token']

    def _create_shift_via_view(self, start: str, end: str, *, title: str = 'Timezone Shift') -> Shift:
        self.client.force_login(self.organizer)
        payload = self._payload(start, end, title=title)
        # Every rendered Create Shift form issues its own single-use token.
        payload['submission_token'] = self._create_token()
        response = self.client.post(
            reverse('shifts:shift_create', args=[self.event.id]),
            payload,
        )
        self.assertEqual(response.status_code, 302)
        return Shift.objects.get(title=title)

    # --- tests -----------------------------------------------------------

    def test_application_timezone_is_kolkata_and_storage_stays_utc(self):
        self.assertEqual(settings.TIME_ZONE, 'Asia/Kolkata')
        self.assertTrue(settings.USE_TZ)
        self.assertEqual(timezone.get_current_timezone().key, 'Asia/Kolkata')

    def test_shift_created_at_10_ist_is_stored_as_0430_utc(self):
        shift = self._create_shift_via_view(
            f'{self.day.isoformat()}T10:00',
            f'{self.day.isoformat()}T12:00',
        )
        expected_start = self._utc(self.day, 4, 30)
        self.assertEqual(shift.start_time, expected_start)
        self.assertEqual(shift.end_time, expected_start + timedelta(hours=2))
        self.assertEqual(shift.start_time.utcoffset(), timedelta(0))

    def test_edit_form_displays_stored_utc_timestamp_as_ist(self):
        shift = self._create_shift_via_view(
            f'{self.day.isoformat()}T10:00',
            f'{self.day.isoformat()}T12:00',
        )
        response = self.client.get(reverse('shifts:shift_edit', args=[shift.id]))
        self.assertEqual(response.status_code, 200)
        start_field = response.context['form']['start_time']
        end_field = response.context['form']['end_time']
        # BoundField.value() runs DateTimeField.prepare_value() -> to_current_timezone(),
        # which returns a NAIVE datetime in the current timezone (Asia/Kolkata) for display.
        # The datetime-local string the Organizer sees is produced separately by the widget.
        self.assertEqual(
            start_field.value(),
            datetime(self.day.year, self.day.month, self.day.day, 10, 0),
        )
        self.assertEqual(
            end_field.value(),
            datetime(self.day.year, self.day.month, self.day.day, 12, 0),
        )
        self.assertIn(f'value="{self.day.isoformat()}T10:00"', start_field.as_widget())
        self.assertIn(f'value="{self.day.isoformat()}T12:00"', end_field.as_widget())

    def test_resaving_edited_shift_does_not_add_another_offset(self):
        shift = self._create_shift_via_view(
            f'{self.day.isoformat()}T10:00',
            f'{self.day.isoformat()}T12:00',
        )
        original_start = shift.start_time
        original_end = shift.end_time

        for _ in range(2):
            response = self.client.post(
                reverse('shifts:shift_edit', args=[shift.id]),
                self._payload(
                    f'{self.day.isoformat()}T10:00',
                    f'{self.day.isoformat()}T12:00',
                    title=shift.title,
                ),
            )
            self.assertEqual(response.status_code, 302)
            shift.refresh_from_db()
            self.assertEqual(shift.start_time, original_start)
            self.assertEqual(shift.end_time, original_end)

    def test_end_before_start_is_rejected_using_ist_input(self):
        self.client.force_login(self.organizer)
        response = self.client.post(
            reverse('shifts:shift_create', args=[self.event.id]),
            self._payload(
                f'{self.day.isoformat()}T10:00',
                f'{self.day.isoformat()}T09:00',
                title='Invalid Window',
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Shift end time must be after start time.')
        self.assertFalse(Shift.objects.filter(title='Invalid Window').exists())

    def test_cross_midnight_ist_window_keeps_duration_and_ist_calendar_day(self):
        shift = self._create_shift_via_view(
            f'{self.day.isoformat()}T23:00',
            f'{(self.day + timedelta(days=1)).isoformat()}T01:00',
            title='Cross Midnight',
        )
        self.assertEqual(shift.end_time - shift.start_time, timedelta(hours=2))
        self.assertEqual(shift.start_time, self._utc(self.day, 17, 30))
        # 23:00 IST on day -> 17:30 UTC on the same UTC date; 01:00 IST the next IST day
        # -> 19:30 UTC on that same UTC date, i.e. this.day, not this.day + 1.
        self.assertEqual(shift.end_time, self._utc(self.day, 19, 30))
        # The IST calendar day is preserved across the midnight boundary.
        self.assertEqual(timezone.localdate(shift.start_time), self.day)
        self.assertEqual(timezone.localdate(shift.end_time), self.day + timedelta(days=1))

        self.client.force_login(self.volunteer)
        listing = self.client.get(reverse('shifts:volunteer_shift_list'))
        next_day = self.day + timedelta(days=1)
        self.assertContains(listing, '11:00 PM')
        self.assertContains(listing, '01:00 AM')
        self.assertContains(listing, f'{self.day:%b} {self.day.day}, {self.day.year}')
        self.assertContains(listing, f'{next_day:%b} {next_day.day}, {next_day.year}')
        # Neither converted UTC instant may leak into the Volunteer-facing schedule.
        self.assertNotContains(listing, '05:30')
        self.assertNotContains(listing, '07:30')

    def test_midnight_ist_start_belongs_to_the_ist_date_for_filters(self):
        shift = self._create_shift_via_view(
            f'{self.day.isoformat()}T00:30',
            f'{self.day.isoformat()}T02:30',
            title='Midnight Start',
        )
        self.assertEqual(shift.start_time, self._utc(self.day - timedelta(days=1), 19, 0))
        self.assertEqual(timezone.localdate(shift.start_time), self.day)

        same_day = get_discoverable_shifts_context(
            self.volunteer, {'date': self.day.isoformat()}
        )
        self.assertEqual([s.id for s in same_day['shifts']], [shift.id])

        previous_day = get_discoverable_shifts_context(
            self.volunteer, {'date': (self.day - timedelta(days=1)).isoformat()}
        )
        self.assertEqual(previous_day['shifts'], [])

    def test_templates_and_live_api_render_ist_consistently(self):
        self._create_shift_via_view(
            f'{self.day.isoformat()}T10:00',
            f'{self.day.isoformat()}T12:00',
            title='Display Shift',
        )
        self.client.force_login(self.volunteer)

        page = self.client.get(reverse('shifts:volunteer_shift_list'))
        self.assertContains(page, '10:00')
        self.assertNotContains(page, '04:30')

        api = self.client.get(reverse('shifts:live_volunteer_shift_list'))
        payload = api.json()
        self.assertIn('10:00', payload['html'])
        self.assertNotIn('04:30', payload['html'])

    def test_existing_utc_record_displays_ist_and_is_unchanged_by_resave(self):
        original_start = self._utc(self.day, 4, 30, 17, 500000)
        original_end = original_start + timedelta(hours=2)
        shift = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Legacy UTC Shift',
            description='',
            start_time=original_start,
            end_time=original_end,
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )

        self.client.force_login(self.organizer)
        form_page = self.client.get(reverse('shifts:shift_edit', args=[shift.id]))
        start_field = form_page.context['form']['start_time']
        # The stored UTC instant must render back as 10:00 IST in the edit form, even
        # though the underlying record carries seconds/microseconds. value() is naive
        # local (Asia/Kolkata) wall time, so it is formatted at the displayed precision.
        self.assertEqual(
            start_field.value().strftime('%Y-%m-%dT%H:%M'),
            f'{self.day.isoformat()}T10:00',
        )
        self.assertIn(f'value="{self.day.isoformat()}T10:00"', start_field.as_widget())

        response = self.client.post(
            reverse('shifts:shift_edit', args=[shift.id]),
            self._payload(
                f'{self.day.isoformat()}T10:00',
                f'{self.day.isoformat()}T12:00',
                title=shift.title,
            ),
        )
        self.assertEqual(response.status_code, 302)
        shift.refresh_from_db()
        self.assertEqual(shift.start_time, original_start)
        self.assertEqual(shift.end_time, original_end)

    def test_notification_and_schedule_copy_use_ist(self):
        shift = self._create_shift_via_view(
            f'{self.day.isoformat()}T10:00',
            f'{self.day.isoformat()}T12:00',
            title='Notification Shift',
        )
        _, message = _build_signup_notification_copy(
            event=self.event, zone=self.zone, shift=shift
        )
        self.assertIn('10:00 AM IST', message)
        self.assertNotIn('04:30', message)

        window = _format_local_window(shift.start_time, shift.end_time)
        expected = f'{self.day:%b} {self.day.day}, {self.day.year} \u00b7 10:00 AM \u2013 12:00 PM'
        self.assertEqual(window, expected)

    def test_started_shift_is_excluded_from_discovery_after_ist_conversion(self):
        now = timezone.now()
        started = Shift.objects.create(
            event=self.event,
            zone=self.zone,
            title='Already Started',
            description='',
            start_time=now - timedelta(hours=1),
            end_time=now + timedelta(hours=1),
            capacity=5,
            status=Shift.Status.PUBLISHED,
            created_by=self.organizer,
        )
        context = get_discoverable_shifts_context(self.volunteer, {})
        self.assertNotIn(started.id, [s.id for s in context['shifts']])
