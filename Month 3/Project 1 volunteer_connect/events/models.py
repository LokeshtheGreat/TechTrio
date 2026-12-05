"""Event, Zone, and Announcement models for VolunteerConnect."""
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q

from accounts.models import User


class Event(models.Model):
    """Scheduled volunteer event managed by an Organizer."""

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Draft'
        PUBLISHED = 'PUBLISHED', 'Published'
        COMPLETED = 'COMPLETED', 'Completed'
        CANCELLED = 'CANCELLED', 'Cancelled'

    # Ordinary event creation/editing may only use these statuses. COMPLETED and
    # CANCELLED are terminal lifecycle stages reached exclusively through the
    # authorized Publish / Complete / Cancel lifecycle actions.
    LIFECYCLE_SELECTABLE_STATUSES = (Status.DRAFT, Status.PUBLISHED)
    LIFECYCLE_SELECTABLE_STATUS_CHOICES = (
        (Status.DRAFT, 'Draft'),
        (Status.PUBLISHED, 'Published'),
    )
    TERMINAL_STATUSES = (Status.COMPLETED, Status.CANCELLED)

    # Authorized lifecycle transition map. Terminal stages are closed: no transition
    # may leave COMPLETED or CANCELLED.
    ALLOWED_STATUS_TRANSITIONS: dict[str, frozenset[str]] = {
        Status.DRAFT: frozenset({Status.PUBLISHED, Status.CANCELLED}),
        Status.PUBLISHED: frozenset({Status.COMPLETED, Status.CANCELLED}),
        Status.COMPLETED: frozenset(),
        Status.CANCELLED: frozenset(),
    }

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    location = models.CharField(max_length=255)
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    organizer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='organized_events',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(end_date__gte=F('start_date')),
                name='event_end_date_gte_start_date',
            ),
        ]
        indexes = [
            models.Index(fields=['status', 'start_date'], name='events_event_status_start_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({'end_date': 'Event end date cannot precede start date.'})
        if self.pk and not self._state.adding:
            original = Event.objects.filter(pk=self.pk).values('status').first()
            if (
                original is not None
                and original['status'] == self.Status.COMPLETED
                and self.status == self.Status.CANCELLED
            ):
                Attendance = apps.get_model('shifts', 'Attendance')
                if Attendance.objects.filter(signup__shift__event_id=self.pk).exists():
                    raise ValidationError(
                        {
                            'status': (
                                'Completed events with recorded volunteer attendance '
                                'cannot be cancelled.'
                            )
                        }
                    )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.title


class Zone(models.Model):
    """Operational zone belonging to exactly one Event, with at most one Zone Lead."""

    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name='zones',
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    zone_lead = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_zone',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_zones',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['event', 'name'],
                name='unique_zone_name_per_event',
            ),
        ]

    def clean(self) -> None:
        super().clean()
        if self.zone_lead_id is not None:
            if self.zone_lead.role != User.Role.ZONE_LEAD:
                raise ValidationError(
                    {'zone_lead': 'Choose a user who has the Zone Lead role.'}
                )
            if not self.zone_lead.is_active:
                raise ValidationError(
                    {'zone_lead': "Inactive accounts can't be assigned as a Zone Lead."}
                )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f'{self.name} ({self.event.title})'


class Announcement(models.Model):
    """Operational announcement (platform-wide or scoped to an Event)."""

    class Priority(models.TextChoices):
        NORMAL = 'NORMAL', 'Normal'
        IMPORTANT = 'IMPORTANT', 'Important'
        URGENT = 'URGENT', 'Urgent'

    title = models.CharField(max_length=200)
    message = models.TextField()
    event = models.ForeignKey(
        Event,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='announcements',
    )
    priority = models.CharField(
        max_length=20,
        choices=Priority.choices,
        default=Priority.NORMAL,
    )
    is_system_generated = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='announcements',
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.title


class EventRegistration(models.Model):
    """Event-level Volunteer registration request and approval state."""

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'
        CANCELLED = 'CANCELLED', 'Cancelled'

    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        related_name='registrations',
    )
    volunteer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='event_registrations',
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_event_registrations',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['event', 'volunteer'],
                condition=Q(status__in=['PENDING', 'APPROVED']),
                name='unique_active_event_registration',
            ),
        ]
        indexes = [
            models.Index(fields=['event', 'status'], name='events_reg_event_status_idx'),
            models.Index(fields=['volunteer', 'status'], name='events_reg_vol_status_idx'),
            models.Index(fields=['volunteer', 'event', '-created_at'], name='events_reg_vol_ev_cr_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if self.volunteer_id and self.volunteer.role != User.Role.VOLUNTEER:
            raise ValidationError(
                {'volunteer': 'Only users with the VOLUNTEER role can submit event registrations.'}
            )
        if self.reviewed_by_id:
            reviewer_is_admin = self.reviewed_by.role == User.Role.ADMIN
            reviewer_is_owner = (
                self.reviewed_by.role == User.Role.ORGANIZER
                and self.event_id is not None
                and self.reviewed_by_id == self.event.organizer_id
            )
            if not (reviewer_is_admin or reviewer_is_owner):
                raise ValidationError(
                    {'reviewed_by': 'Only Administrators or the owning Event Organizer can review registrations.'}
                )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        volunteer_label = self.volunteer.display_username if self.volunteer_id else 'Deleted User'
        return f'{volunteer_label} -> {self.event.title} [{self.status}]'
