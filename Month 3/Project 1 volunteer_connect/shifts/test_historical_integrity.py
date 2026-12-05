"""Regression tests for Stage A5 historical integrity safeguards."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from events import services as event_services
from events.models import Event, Zone
from shifts import services as shift_services
from shifts.models import Attendance, Shift, Signup
from shifts.performance_selectors import get_volunteer_performance_profile


class HistoricalIntegritySafeguardsTests(TestCase):
    """Verify shift, attendance, and event historical integrity across services, views, models, and Admin."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username='hist_superadmin',
            email='hist_superadmin@example.com',
            password='StrongPassword123!',
            role=User.Role.ADMIN,
        )
        self.superuser.is_email_verified = True
        self.superuser.save(update_fields=['is_email_verified'])

        self.organizer = User.objects.create_user(
            username='hist_organizer',
            email='hist_organizer@example.com',
            password='StrongPassword123!',
            role=User.Role.ORGANIZER,
            is_email_verified=True,
        )
        self.lead = User.objects.create_user(
            username='hist_lead',
            email='hist_lead@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.lead_b = User.objects.create_user(
            username='hist_lead_b',
            email='hist_lead_b@example.com',
            password='StrongPassword123!',
            role=User.Role.ZONE_LEAD,
            is_email_verified=True,
        )
        self.vol = User.objects.create_user(
            username='hist_vol',
            email='hist_vol@example.com',
            password='StrongPassword123!',
            role=User.Role.VOLUNTEER,
            is_email_verified=True,
        )

        today = timezone.localdate()
        self.event = Event.objects.create(
            title='Harbor Restoration',
            description='Coastal cleanup',
            location='Pier 4',
            start_date=today - timedelta(days=2),
            end_date=today + timedelta(days=10),
            status=Event.Status.PUBLISHED,
            organizer=self.organizer,
        )
        self.zone_a = Zone.objects.create(
            event=self.event,
            name='Zone Alpha',
            zone_lead=self.lead,
            created_by=self.organizer,
        )
        self.zone_b = Zone.objects.create(
            event=self.event,
            name='Zone Beta',
            zone_lead=self.lead_b,
            created_by=self.organizer,
        )

    def _make_shift(
        self,
        *,
        zone=None,
        title='Dock Check-in',
        start_offset_hours=24,
        duration_hours=2,
        capacity=5,
        status=Shift.Status.PUBLISHED,
        with_subseconds=False,
    ) -> Shift:
        base = timezone.now() + timedelta(hours=start_offset_hours)
        if not with_subseconds:
            base = base.replace(second=0, microsecond=0)
        return Shift.objects.create(
            event=self.event,
            zone=zone or self.zone_a,
            title=title,
            description='Initial description',
            start_time=base,
            end_time=base + timedelta(hours=duration_hours),
            capacity=capacity,
            status=status,
            created_by=self.organizer,
        )

    def _record_confirmed_attendance(
        self,
        shift: Shift,
        attendance_status: str = Attendance.Status.PRESENT,
    ) -> Attendance:
        signup = Signup.objects.create(
            volunteer=self.vol,
            shift=shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )
        return Attendance.objects.create(
            signup=signup,
            status=attendance_status,
            recorded_by=self.lead,
        )

    def _shift_form_payload(self, shift: Shift, **overrides) -> dict:
        local_start = timezone.localtime(shift.start_time).strftime('%Y-%m-%dT%H:%M')
        local_end = timezone.localtime(shift.end_time).strftime('%Y-%m-%dT%H:%M')
        payload = {
            'zone': str(shift.zone_id),
            'title': shift.title,
            'description': shift.description,
            'start_time': local_start,
            'end_time': local_end,
            'capacity': str(shift.capacity),
        }
        payload.update({k: str(v) for k, v in overrides.items()})
        return payload

    def _shift_admin_payload(self, shift: Shift, **overrides) -> dict:
        local_start = timezone.localtime(shift.start_time)
        local_end = timezone.localtime(shift.end_time)
        payload = {
            'event': str(shift.event_id),
            'zone': str(shift.zone_id),
            'title': shift.title,
            'description': shift.description,
            'start_time_0': local_start.strftime('%Y-%m-%d'),
            'start_time_1': local_start.strftime('%H:%M:%S'),
            'end_time_0': local_end.strftime('%Y-%m-%d'),
            'end_time_1': local_end.strftime('%H:%M:%S'),
            'capacity': str(shift.capacity),
            'status': shift.status,
            'cancelled_by': str(shift.cancelled_by_id or ''),
            'cancelled_at_0': '',
            'cancelled_at_1': '',
            'cancellation_reason': shift.cancellation_reason,
            'created_by': str(shift.created_by_id),
        }
        payload.update({k: str(v) for k, v in overrides.items()})
        return payload

    def test_1_editable_before_attendance_and_before_shift_end(self):
        shift = self._make_shift(start_offset_hours=24, duration_hours=2)
        new_start = shift.start_time + timedelta(hours=2)
        new_end = new_start + timedelta(hours=3)

        updated = shift_services.update_shift(
            actor=self.organizer,
            shift=shift,
            data={
                'zone': self.zone_b,
                'title': 'Relocated Shift',
                'description': 'Updated notes',
                'start_time': new_start,
                'end_time': new_end,
                'capacity': 8,
            },
        )
        self.assertEqual(updated.zone, self.zone_b)
        self.assertEqual(updated.start_time, new_start)
        self.assertEqual(updated.end_time, new_end)
        self.assertEqual(updated.title, 'Relocated Shift')

        self.client.force_login(self.organizer)
        later_start = timezone.localtime(new_start + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M')
        later_end = timezone.localtime(new_end + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M')
        resp = self.client.post(
            reverse('shifts:shift_edit', args=[shift.id]),
            data=self._shift_form_payload(
                updated,
                zone=self.zone_a.id,
                start_time=later_start,
                end_time=later_end,
                title='View Relocated Shift',
            ),
        )
        self.assertEqual(resp.status_code, 302)
        updated.refresh_from_db()
        self.assertEqual(updated.zone, self.zone_a)
        self.assertEqual(updated.title, 'View Relocated Shift')

    def test_2_historical_fields_blocked_when_attendance_exists(self):
        shift = self._make_shift(start_offset_hours=24, duration_hours=2)
        self._record_confirmed_attendance(shift, Attendance.Status.PRESENT)
        orig_zone_id = shift.zone_id
        orig_start = shift.start_time
        orig_end = shift.end_time

        for field_key, kwargs in [
            ('zone', {'zone': self.zone_b}),
            ('start_time', {'start_time': orig_start + timedelta(hours=1)}),
            ('end_time', {'end_time': orig_end + timedelta(hours=1)}),
        ]:
            payload = {
                'zone': self.zone_a,
                'title': shift.title,
                'description': shift.description,
                'start_time': orig_start,
                'end_time': orig_end,
                'capacity': shift.capacity,
            }
            payload.update(kwargs)
            with self.assertRaises(ValidationError) as ctx:
                shift_services.update_shift(actor=self.organizer, shift=shift, data=payload)
            self.assertIn(field_key, ctx.exception.message_dict)

        self.client.force_login(self.organizer)
        resp = self.client.post(
            reverse('shifts:shift_edit', args=[shift.id]),
            data=self._shift_form_payload(
                shift,
                zone=self.zone_b.id,
                start_time=timezone.localtime(orig_start + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M'),
                end_time=timezone.localtime(orig_end + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M'),
            ),
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'once attendance has been recorded for this shift')

        shift.refresh_from_db()
        self.assertEqual(shift.zone_id, orig_zone_id)
        self.assertEqual(shift.start_time, orig_start)
        self.assertEqual(shift.end_time, orig_end)

    def test_3_historical_fields_blocked_after_shift_end_without_attendance(self):
        shift = self._make_shift(start_offset_hours=-6, duration_hours=2)
        orig_zone_id = shift.zone_id
        orig_start = shift.start_time
        orig_end = shift.end_time

        with self.assertRaises(ValidationError) as ctx:
            shift_services.update_shift(
                actor=self.organizer,
                shift=shift,
                data={
                    'zone': self.zone_b,
                    'title': shift.title,
                    'description': shift.description,
                    'start_time': orig_start - timedelta(hours=1),
                    'end_time': orig_end - timedelta(hours=1),
                    'capacity': shift.capacity,
                },
            )
        self.assertIn('zone', ctx.exception.message_dict)
        self.assertIn('start_time', ctx.exception.message_dict)
        self.assertIn('end_time', ctx.exception.message_dict)

        self.client.force_login(self.organizer)
        resp = self.client.post(
            reverse('shifts:shift_edit', args=[shift.id]),
            data=self._shift_form_payload(shift, zone=self.zone_b.id),
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'after the shift has ended')

        shift.refresh_from_db()
        self.assertEqual(shift.zone_id, orig_zone_id)
        self.assertEqual(shift.start_time, orig_start)
        self.assertEqual(shift.end_time, orig_end)

    def test_4_permitted_fields_still_editable_when_historical_fields_locked(self):
        # Include non-zero seconds/microseconds to verify datetime-local minute precision compatibility
        shift = self._make_shift(start_offset_hours=-6, duration_hours=2, capacity=4, with_subseconds=True)
        self._record_confirmed_attendance(shift, Attendance.Status.LATE)
        orig_start = shift.start_time
        orig_end = shift.end_time

        self.client.force_login(self.organizer)
        get_resp = self.client.get(reverse('shifts:shift_edit', args=[shift.id]))
        self.assertEqual(get_resp.status_code, 200)
        self.assertContains(get_resp, 'Zone, start time, and end time cannot be changed')

        resp = self.client.post(
            reverse('shifts:shift_edit', args=[shift.id]),
            data=self._shift_form_payload(
                shift,
                title='Updated Operational Title',
                description='Post-shift documentation note',
                capacity=10,
            ),
        )
        self.assertEqual(resp.status_code, 302)
        shift.refresh_from_db()
        self.assertEqual(shift.title, 'Updated Operational Title')
        self.assertEqual(shift.description, 'Post-shift documentation note')
        self.assertEqual(shift.capacity, 10)
        self.assertEqual(shift.zone_id, self.zone_a.id)
        self.assertEqual(shift.start_time, orig_start)
        self.assertEqual(shift.end_time, orig_end)

    def test_5_prevent_shift_cancellation_with_recorded_attendance(self):
        shift = self._make_shift(start_offset_hours=24, duration_hours=2)
        attendance = self._record_confirmed_attendance(shift, Attendance.Status.PRESENT)

        with self.assertRaises(ValidationError) as ctx:
            shift_services.cancel_shift(
                actor=self.organizer,
                shift=shift,
                reason='Attempted cancellation',
            )
        self.assertIn('Shifts with recorded attendance cannot be cancelled.', ctx.exception.messages)

        self.client.force_login(self.organizer)
        cancel_get = self.client.get(reverse('shifts:shift_cancel', args=[shift.id]))
        self.assertEqual(cancel_get.status_code, 200)
        self.assertContains(cancel_get, 'cannot be cancelled')

        cancel_post = self.client.post(
            reverse('shifts:shift_cancel', args=[shift.id]),
            data={'cancellation_reason': 'Attempted UI cancellation'},
        )
        self.assertEqual(cancel_post.status_code, 200)
        self.assertContains(cancel_post, 'Shifts with recorded attendance cannot be cancelled.')

        shift.refresh_from_db()
        attendance.refresh_from_db()
        self.assertEqual(shift.status, Shift.Status.PUBLISHED)
        self.assertEqual(attendance.status, Attendance.Status.PRESENT)

    def test_6_allow_shift_cancellation_without_recorded_attendance(self):
        shift = self._make_shift(start_offset_hours=24, duration_hours=2)
        Signup.objects.create(
            volunteer=self.vol,
            shift=shift,
            status=Signup.Status.CONFIRMED,
            reviewed_by=self.lead,
        )
        cancelled = shift_services.cancel_shift(
            actor=self.organizer,
            shift=shift,
            reason='Weather advisory',
        )
        self.assertEqual(cancelled.status, Shift.Status.CANCELLED)

    def test_7_prevent_cancelling_completed_event_with_recorded_attendance(self):
        self.event.status = Event.Status.COMPLETED
        self.event.save()
        shift = self._make_shift(start_offset_hours=-6, duration_hours=2)
        attendance = self._record_confirmed_attendance(shift, Attendance.Status.PRESENT)

        with self.assertRaises(ValidationError) as ctx:
            event_services.update_event_status(
                actor=self.organizer,
                event=self.event,
                new_status=Event.Status.CANCELLED,
            )
        self.assertIn('status', ctx.exception.message_dict)

        with self.assertRaises(ValidationError) as ctx2:
            event_services.update_event(
                actor=self.organizer,
                event=self.event,
                data={
                    'title': self.event.title,
                    'description': self.event.description,
                    'location': self.event.location,
                    'start_date': self.event.start_date,
                    'end_date': self.event.end_date,
                    'status': Event.Status.CANCELLED,
                },
            )
        self.assertIn('status', ctx2.exception.message_dict)

        self.client.force_login(self.organizer)
        status_resp = self.client.post(
            reverse('events:event_cancel', args=[self.event.id]),
            follow=True,
        )
        self.assertEqual(status_resp.status_code, 200)
        self.assertContains(status_resp, 'Completed events with recorded volunteer attendance cannot be cancelled.')

        # Ordinary event editing can no longer reach a terminal status at all.
        edit_resp = self.client.post(
            reverse('events:event_edit', args=[self.event.id]),
            data={
                'title': self.event.title,
                'description': 'Still completed',
                'location': self.event.location,
                'start_date': self.event.start_date.isoformat(),
                'end_date': self.event.end_date.isoformat(),
                'status': Event.Status.CANCELLED,
            },
        )
        self.assertRedirects(edit_resp, reverse('events:event_detail', args=[self.event.id]))

        self.event.refresh_from_db()
        attendance.refresh_from_db()
        self.assertEqual(self.event.status, Event.Status.COMPLETED)
        self.assertEqual(attendance.status, Attendance.Status.PRESENT)

    def test_8_completed_event_without_attendance_is_still_terminal(self):
        self.event.status = Event.Status.COMPLETED
        self.event.save()
        self._make_shift(start_offset_hours=-6, duration_hours=2)

        with self.assertRaises(ValidationError) as ctx:
            event_services.update_event_status(
                actor=self.organizer,
                event=self.event,
                new_status=Event.Status.CANCELLED,
            )
        self.assertIn('status', ctx.exception.message_dict)

        self.event.refresh_from_db()
        self.assertEqual(self.event.status, Event.Status.COMPLETED)

    def test_9_django_admin_protects_historical_data_while_allowing_valid_edits(self):
        self.event.status = Event.Status.COMPLETED
        self.event.save()
        shift = self._make_shift(start_offset_hours=24, duration_hours=2, with_subseconds=True)
        self._record_confirmed_attendance(shift, Attendance.Status.PRESENT)
        ended_no_att_shift = self._make_shift(title='Ended Empty Shift', start_offset_hours=-8, duration_hours=2)

        self.client.force_login(self.superuser)

        # Admin cannot change zone, start_time, end_time, or cancel a shift with attendance
        bad_shift_resp = self.client.post(
            reverse('admin:shifts_shift_change', args=[shift.id]),
            data=self._shift_admin_payload(
                shift,
                zone=self.zone_b.id,
                start_time_0=timezone.localtime(shift.start_time + timedelta(days=1)).strftime('%Y-%m-%d'),
                end_time_0=timezone.localtime(shift.end_time + timedelta(days=1)).strftime('%Y-%m-%d'),
            ),
        )
        self.assertEqual(bad_shift_resp.status_code, 200)
        self.assertContains(bad_shift_resp, 'once attendance has been recorded for this shift')

        bad_cancel_resp = self.client.post(
            reverse('admin:shifts_shift_change', args=[shift.id]),
            data=self._shift_admin_payload(
                shift,
                status=Shift.Status.CANCELLED,
                cancellation_reason='Admin cancel test',
            ),
        )
        self.assertEqual(bad_cancel_resp.status_code, 200)
        self.assertContains(bad_cancel_resp, 'Shifts with recorded attendance cannot be cancelled.')

        bad_ended_resp = self.client.post(
            reverse('admin:shifts_shift_change', args=[ended_no_att_shift.id]),
            data=self._shift_admin_payload(ended_no_att_shift, zone=self.zone_b.id),
        )
        self.assertEqual(bad_ended_resp.status_code, 200)
        self.assertContains(bad_ended_resp, 'after the shift has ended')

        # Valid Admin edit (title/description/capacity) STILL succeeds even with microseconds in DB
        orig_start = shift.start_time
        orig_end = shift.end_time
        good_shift_resp = self.client.post(
            reverse('admin:shifts_shift_change', args=[shift.id]),
            data=self._shift_admin_payload(
                shift,
                title='Admin Edited Shift Title',
                description='Updated by admin',
                capacity=9,
            ),
        )
        self.assertEqual(good_shift_resp.status_code, 302)
        shift.refresh_from_db()
        self.assertEqual(shift.title, 'Admin Edited Shift Title')
        self.assertEqual(shift.zone_id, self.zone_a.id)
        self.assertEqual(shift.start_time, orig_start)
        self.assertEqual(shift.end_time, orig_end)

        # Admin cannot cancel a COMPLETED event with recorded attendance
        bad_event_resp = self.client.post(
            reverse('admin:events_event_change', args=[self.event.id]),
            data={
                'title': self.event.title,
                'description': self.event.description,
                'location': self.event.location,
                'start_date': self.event.start_date.isoformat(),
                'end_date': self.event.end_date.isoformat(),
                'status': Event.Status.CANCELLED,
                'organizer': str(self.event.organizer_id),
            },
        )
        self.assertEqual(bad_event_resp.status_code, 200)
        self.assertContains(bad_event_resp, 'Completed events with recorded volunteer attendance cannot be cancelled.')

        # Valid Admin edit on COMPLETED event (description) STILL succeeds
        good_event_resp = self.client.post(
            reverse('admin:events_event_change', args=[self.event.id]),
            data={
                'title': self.event.title,
                'description': 'Post-event archive summary',
                'location': self.event.location,
                'start_date': self.event.start_date.isoformat(),
                'end_date': self.event.end_date.isoformat(),
                'status': Event.Status.COMPLETED,
                'organizer': str(self.event.organizer_id),
            },
        )
        self.assertEqual(good_event_resp.status_code, 302)
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, Event.Status.COMPLETED)
        self.assertEqual(self.event.description, 'Post-event archive summary')

        # Deleting a Shift with attendance via Admin is blocked by PROTECT
        del_resp = self.client.get(reverse('admin:shifts_shift_delete', args=[shift.id]))
        self.assertEqual(del_resp.status_code, 200)
        self.assertContains(del_resp, 'Cannot delete')

    def test_10_a5_performance_profile_unchanged_after_blocked_modifications(self):
        self.event.status = Event.Status.COMPLETED
        self.event.save()
        shift = self._make_shift(start_offset_hours=-6, duration_hours=3)
        self._record_confirmed_attendance(shift, Attendance.Status.PRESENT)

        before = get_volunteer_performance_profile(self.vol)
        self.assertEqual(before['verified_shifts_attended'], 1)
        self.assertEqual(before['scheduled_participation_hours'], 3.0)

        with self.assertRaises(ValidationError):
            shift_services.cancel_shift(actor=self.organizer, shift=shift, reason='Blocked')
        with self.assertRaises(ValidationError):
            event_services.update_event_status(
                actor=self.organizer,
                event=self.event,
                new_status=Event.Status.CANCELLED,
            )

        after = get_volunteer_performance_profile(self.vol)
        self.assertEqual(after, before)
