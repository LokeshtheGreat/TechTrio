"""Shift, Signup, Attendance, and Notification models for VolunteerConnect."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from accounts.models import User


class Shift(models.Model):
    """Time-bound volunteer shift linked to an Event and an Event-scoped Zone."""

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Draft'
        PUBLISHED = 'PUBLISHED', 'Published'
        CANCELLED = 'CANCELLED', 'Cancelled'

    event = models.ForeignKey(
        'events.Event',
        on_delete=models.PROTECT,
        related_name='shifts',
    )
    zone = models.ForeignKey(
        'events.Zone',
        on_delete=models.PROTECT,
        related_name='shifts',
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    capacity = models.PositiveIntegerField()
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cancelled_shifts',
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_shifts',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(end_time__gt=F('start_time')),
                name='shift_end_time_gt_start_time',
            ),
            models.CheckConstraint(
                condition=Q(capacity__gte=1),
                name='shift_capacity_gte_1',
            ),
        ]
        indexes = [
            models.Index(fields=['status', 'start_time', 'end_time'], name='shifts_shift_status_time_idx'),
            models.Index(fields=['zone', 'status'], name='shifts_shift_zone_status_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError({'end_time': 'Shift end time must be after start time.'})
        if self.capacity is not None and self.capacity < 1:
            raise ValidationError({'capacity': 'Shift capacity must be at least 1.'})
        # Cross-table invariant: PostgreSQL/Django single-column FKs cannot enforce
        # zone.event_id == event_id via a normal CheckConstraint, so it is enforced
        # in model validation (and forms/services).
        if self.event_id and self.zone_id and self.zone.event_id != self.event_id:
            raise ValidationError(
                {'zone': 'Shift zone must belong to the same event as the shift.'}
            )
        if self.status == self.Status.CANCELLED and not self.cancellation_reason.strip():
            raise ValidationError(
                {'cancellation_reason': 'A non-empty cancellation reason is required when cancelling a shift.'}
            )
        if self.pk and not self._state.adding:
            original = (
                Shift.objects.filter(pk=self.pk)
                .values('zone_id', 'start_time', 'end_time', 'status')
                .first()
            )
            if original is not None:
                has_attendance = Attendance.objects.filter(signup__shift_id=self.pk).exists()
                has_ended = original['end_time'] is not None and timezone.now() >= original['end_time']
                if has_attendance or has_ended:
                    reason = (
                        'once attendance has been recorded for this shift'
                        if has_attendance
                        else 'after the shift has ended'
                    )
                    field_errors = {}
                    if self.zone_id != original['zone_id']:
                        field_errors['zone'] = f'Shift zone cannot be changed {reason}.'
                    if self.start_time != original['start_time']:
                        field_errors['start_time'] = f'Shift start time cannot be changed {reason}.'
                    if self.end_time != original['end_time']:
                        field_errors['end_time'] = f'Shift end time cannot be changed {reason}.'
                    if field_errors:
                        raise ValidationError(field_errors)
                if (
                    original['status'] != self.Status.CANCELLED
                    and self.status == self.Status.CANCELLED
                    and has_attendance
                ):
                    raise ValidationError(
                        'Shifts with recorded attendance cannot be cancelled.'
                    )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f'{self.title} ({self.zone.name})'


class Signup(models.Model):
    """Volunteer shift participation request/attempt and its lifecycle state."""

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        CONFIRMED = 'CONFIRMED', 'Confirmed'
        REJECTED = 'REJECTED', 'Rejected'
        CANCELLED = 'CANCELLED', 'Cancelled'

    class CancellationType(models.TextChoices):
        VOLUNTEER_WITHDRAWN = 'VOLUNTEER_WITHDRAWN', 'Withdrawn by Volunteer'
        VOLUNTEER_CANCELLED = 'VOLUNTEER_CANCELLED', 'Cancelled by Volunteer'
        ZONE_LEAD_CANCELLED = 'ZONE_LEAD_CANCELLED', 'Cancelled by Zone Lead'
        SHIFT_CANCELLED = 'SHIFT_CANCELLED', 'Shift Cancelled'

    ALLOWED_STATUS_TRANSITIONS: dict[str, frozenset[str]] = {
        Status.PENDING: frozenset({Status.CONFIRMED, Status.REJECTED, Status.CANCELLED}),
        Status.CONFIRMED: frozenset({Status.CANCELLED}),
        Status.REJECTED: frozenset(),
        Status.CANCELLED: frozenset(),
    }

    volunteer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='signups',
    )
    shift = models.ForeignKey(
        Shift,
        on_delete=models.PROTECT,
        related_name='signups',
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    notes = models.TextField(blank=True)
    rejection_reason = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_signups',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cancelled_signups',
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(blank=True)
    cancellation_type = models.CharField(
        max_length=30,
        choices=CancellationType.choices,
        blank=True,
        default='',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['volunteer', 'shift'],
                condition=Q(status__in=['PENDING', 'CONFIRMED']),
                name='unique_active_volunteer_shift_signup',
            ),
        ]
        indexes = [
            models.Index(fields=['shift', 'status'], name='shifts_signup_shift_status_idx'),
            models.Index(fields=['volunteer', 'status'], name='shifts_signup_vol_status_idx'),
            models.Index(fields=['volunteer', 'shift', '-created_at'], name='shifts_signup_vol_shift_cr_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if self.volunteer_id and self.volunteer.role != User.Role.VOLUNTEER:
            raise ValidationError(
                {'volunteer': 'Only users with the VOLUNTEER role can submit shift signups.'}
            )
        if self.pk and not self._state.adding:
            original = (
                Signup.objects.filter(pk=self.pk)
                .values('status', 'volunteer_id', 'shift_id')
                .first()
            )
            if original is not None:
                if self.volunteer_id != original['volunteer_id']:
                    raise ValidationError({'volunteer': 'Signup volunteer cannot be changed after creation.'})
                if self.shift_id != original['shift_id']:
                    raise ValidationError({'shift': 'Signup shift cannot be changed after creation.'})
                if self.status != original['status']:
                    allowed_next = self.ALLOWED_STATUS_TRANSITIONS.get(original['status'], frozenset())
                    if self.status not in allowed_next:
                        raise ValidationError(
                            {
                                'status': (
                                    f'Invalid signup status transition from '
                                    f'{original["status"]} to {self.status}.'
                                )
                            }
                        )
        if self.status == self.Status.REJECTED and not self.rejection_reason.strip():
            raise ValidationError(
                {'rejection_reason': 'A rejection reason is required when rejecting a signup.'}
            )
        if self.status == self.Status.CANCELLED:
            if not self.cancelled_by_id or self.cancelled_at is None:
                raise ValidationError(
                    'Cancelled signups require both cancelled_by and cancelled_at.'
                )
            if not self.cancellation_type:
                if self.cancelled_by_id == self.volunteer_id:
                    self.cancellation_type = self.CancellationType.VOLUNTEER_CANCELLED
                elif self.shift_id and self.shift.status == Shift.Status.CANCELLED:
                    self.cancellation_type = self.CancellationType.SHIFT_CANCELLED
                else:
                    self.cancellation_type = self.CancellationType.ZONE_LEAD_CANCELLED

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f'{self.volunteer.username} -> {self.shift.title} [{self.status}]'


class Attendance(models.Model):
    """Attendance record associated 1:1 with a CONFIRMED Signup."""

    class Status(models.TextChoices):
        PRESENT = 'PRESENT', 'Present'
        ABSENT = 'ABSENT', 'Absent'
        LATE = 'LATE', 'Late'
        EXCUSED = 'EXCUSED', 'Excused'

    signup = models.OneToOneField(
        Signup,
        on_delete=models.PROTECT,
        related_name='attendance',
    )
    status = models.CharField(max_length=20, choices=Status.choices)
    check_in_time = models.DateTimeField(null=True, blank=True)
    remarks = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='recorded_attendances',
    )
    recorded_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self) -> None:
        super().clean()
        if self.signup_id and self.signup.status != Signup.Status.CONFIRMED:
            raise ValidationError(
                {'signup': 'Attendance can only be recorded for CONFIRMED signups.'}
            )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f'{self.signup.volunteer.username} - {self.status}'


class Notification(models.Model):
    """Recipient-scoped in-app notification linked to operational workflow objects."""

    class Type(models.TextChoices):
        SIGNUP_REQUESTED = 'SIGNUP_REQUESTED', 'Signup Requested'
        SIGNUP_APPROVED = 'SIGNUP_APPROVED', 'Signup Approved'
        SIGNUP_REJECTED = 'SIGNUP_REJECTED', 'Signup Rejected'
        SIGNUP_CANCELLED = 'SIGNUP_CANCELLED', 'Signup Cancelled'
        EVENT_UPDATED = 'EVENT_UPDATED', 'Event Updated'
        SHIFT_CREATED = 'SHIFT_CREATED', 'Shift Created'
        SHIFT_SCHEDULE_CHANGED = 'SHIFT_SCHEDULE_CHANGED', 'Shift Schedule Changed'
        SHIFT_CANCELLED = 'SHIFT_CANCELLED', 'Shift Cancelled'
        CHAT_EVENT_MESSAGE = 'CHAT_EVENT_MESSAGE', 'Event Chat Message'
        CHAT_SHIFT_MESSAGE = 'CHAT_SHIFT_MESSAGE', 'Shift Chat Message'
        ANNOUNCEMENT_PUBLISHED = 'ANNOUNCEMENT_PUBLISHED', 'Announcement Published'
        SECURITY_ALERT = 'SECURITY_ALERT', 'Account Security Alert'
        SHIFT_APPLICATION_RESTRICTED = 'SHIFT_APPLICATION_RESTRICTED', 'Shift Application Restricted'
        SHIFT_APPLICATION_RESTRICTION_ACKNOWLEDGEMENT_REQUIRED = 'SHIFT_APPLICATION_RESTRICTION_ACKNOWLEDGEMENT_REQUIRED', 'Shift Application Restriction Acknowledgement Required'
        SHIFT_APPLICATION_RESTRICTION_REMOVED = 'SHIFT_APPLICATION_RESTRICTION_REMOVED', 'Shift Application Restriction Removed'

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications',
    )
    signup = models.ForeignKey(
        Signup,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='notifications',
    )
    shift = models.ForeignKey(
        Shift,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notifications',
    )
    event = models.ForeignKey(
        'events.Event',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notifications',
    )
    announcement = models.ForeignKey(
        'events.Announcement',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notifications',
    )
    chat_room = models.ForeignKey(
        'chat.ChatRoom',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notifications',
    )
    chat_message = models.ForeignKey(
        'chat.ChatMessage',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notifications',
    )
    source_audit_log = models.ForeignKey(
        'audit.AuditLog',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notifications',
    )
    notification_type = models.CharField(
        max_length=80,
        choices=Type.choices,
        default=Type.SIGNUP_REQUESTED,
    )
    title = models.CharField(max_length=200)
    message = models.TextField()
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    is_actionable = models.BooleanField(default=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_reason = models.CharField(max_length=255, blank=True)
    last_notified_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-last_notified_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['recipient', 'signup', 'notification_type'],
                condition=Q(signup__isnull=False),
                name='unique_notif_recip_signup_type',
            ),
            models.UniqueConstraint(
                fields=['signup', 'notification_type'],
                condition=Q(signup__isnull=False, is_actionable=True),
                name='unique_active_notif_per_signup_type',
            ),
            models.UniqueConstraint(
                fields=['recipient', 'shift', 'source_audit_log'],
                condition=Q(source_audit_log__isnull=False),
                name='unique_notif_recip_shift_audit_log',
            ),
            models.UniqueConstraint(
                fields=['recipient', 'event', 'source_audit_log'],
                condition=Q(source_audit_log__isnull=False, event__isnull=False, shift__isnull=True),
                name='unique_notif_recip_event_audit_log',
            ),
            models.UniqueConstraint(
                fields=['recipient', 'source_audit_log'],
                condition=Q(source_audit_log__isnull=False, shift__isnull=True, event__isnull=True),
                name='unique_notif_recip_null_obj_audit_log',
            ),
            models.UniqueConstraint(
                fields=['recipient', 'announcement', 'notification_type'],
                condition=Q(announcement__isnull=False),
                name='unique_notif_recip_ann_type',
            ),
            models.UniqueConstraint(
                fields=['recipient', 'chat_message'],
                condition=Q(chat_message__isnull=False),
                name='unique_notif_recip_chat_msg',
            ),
        ]
        indexes = [
            models.Index(
                fields=['recipient', 'is_read', '-last_notified_at'],
                name='shifts_notif_recip_read_idx',
            ),
            models.Index(
                fields=['recipient', 'notification_type', 'is_read', '-last_notified_at'],
                name='shifts_notif_recip_type_idx',
            ),
            models.Index(
                fields=['signup', 'is_actionable'],
                name='shifts_notif_signup_act_idx',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.title} -> {self.recipient_id}'


class ShiftTask(models.Model):
    """Operational task within a Shift assigned to CONFIRMED volunteers."""

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        IN_PROGRESS = 'IN_PROGRESS', 'In Progress'
        AWAITING_VERIFICATION = 'AWAITING_VERIFICATION', 'Awaiting Verification'
        VERIFIED = 'VERIFIED', 'Verified'
        REWORK_REQUIRED = 'REWORK_REQUIRED', 'Rework Required'

    class VerificationMethod(models.TextChoices):
        DIRECT = 'DIRECT', 'Direct Zone Lead Verification'
        VOLUNTEER_SUBMISSION = 'VOLUNTEER_SUBMISSION', 'Volunteer Submission Verified'

    shift = models.ForeignKey(
        Shift,
        on_delete=models.PROTECT,
        related_name='tasks',
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    is_required = models.BooleanField(default=True)
    primary_assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='primary_shift_tasks',
    )
    collaborators = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through='ShiftTaskCollaborator',
        through_fields=('task', 'volunteer'),
        related_name='collaborating_shift_tasks',
    )
    needs_reassignment = models.BooleanField(default=False)
    deadline = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=30,
        choices=Status.choices,
        default=Status.PENDING,
    )
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_shift_tasks',
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    verification_method = models.CharField(
        max_length=30,
        choices=VerificationMethod.choices,
        blank=True,
    )
    verification_remarks = models.TextField(blank=True)
    rework_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_shift_tasks',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_shift_tasks',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['shift__start_time', 'created_at', 'id']
        constraints = [
            models.CheckConstraint(
                condition=(
                    ~Q(status='VERIFIED')
                    | (Q(verified_at__isnull=False) & ~Q(verification_method=''))
                ),
                name='shift_task_verified_metadata_required',
            ),
        ]
        indexes = [
            models.Index(fields=['shift', 'status'], name='shifts_task_shift_status_idx'),
            models.Index(fields=['primary_assignee', 'status'], name='shifts_task_prim_status_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if not self.title or not self.title.strip():
            raise ValidationError({'title': 'Task title is required.'})
        if self.primary_assignee_id and self.shift_id:
            if not Signup.objects.filter(
                shift_id=self.shift_id,
                volunteer_id=self.primary_assignee_id,
                status=Signup.Status.CONFIRMED,
            ).exists():
                raise ValidationError(
                    {'primary_assignee': 'Primary assignee must have a CONFIRMED signup for this shift.'}
                )
        if self.status == self.Status.VERIFIED:
            if not self.verified_at or not self.verification_method:
                raise ValidationError('Verified tasks require verification timestamp and method.')

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f'{self.title} ({self.shift.title}) [{self.status}]'


class ShiftTaskCollaborator(models.Model):
    """Explicit M2M link associating CONFIRMED collaborating volunteers to a ShiftTask."""

    task = models.ForeignKey(
        ShiftTask,
        on_delete=models.CASCADE,
        related_name='collaborator_links',
    )
    volunteer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='collaborative_task_links',
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='added_task_collaborators',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['task', 'volunteer'],
                name='unique_collaborator_per_task',
            ),
        ]
        indexes = [
            models.Index(fields=['volunteer', 'task'], name='shifts_collab_vol_task_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if self.task_id and self.volunteer_id:
            if self.task.primary_assignee_id == self.volunteer_id:
                raise ValidationError(
                    {'volunteer': 'The primary assignee cannot also be listed as a collaborator.'}
                )
            if not Signup.objects.filter(
                shift_id=self.task.shift_id,
                volunteer_id=self.volunteer_id,
                status=Signup.Status.CONFIRMED,
            ).exists():
                raise ValidationError(
                    {'volunteer': 'Collaborators must have a CONFIRMED signup for this shift.'}
                )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f'{self.volunteer.username} collaborating on {self.task.title}'


class TaskSubmission(models.Model):
    """Immutable historical record of a primary volunteer's completion submission and Zone Lead decision."""

    class Decision(models.TextChoices):
        PENDING_REVIEW = 'PENDING_REVIEW', 'Pending Review'
        APPROVED = 'APPROVED', 'Approved'
        REJECTED = 'REJECTED', 'Rejected'

    task = models.ForeignKey(
        ShiftTask,
        on_delete=models.PROTECT,
        related_name='submissions',
    )
    submission_number = models.PositiveIntegerField()
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='task_submissions',
    )
    submitted_at = models.DateTimeField(auto_now_add=True)
    completion_notes = models.TextField(blank=True)
    decision = models.CharField(
        max_length=20,
        choices=Decision.choices,
        default=Decision.PENDING_REVIEW,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_task_submissions',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    decision_remarks = models.TextField(blank=True)

    class Meta:
        ordering = ['-submission_number', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['task', 'submission_number'],
                name='unique_submission_seq_per_task',
            ),
        ]
        indexes = [
            models.Index(fields=['task', '-submission_number'], name='shifts_sub_task_seq_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if self.decision == self.Decision.REJECTED and not self.decision_remarks.strip():
            raise ValidationError(
                {'decision_remarks': 'A non-empty reason is required when rejecting a submission.'}
            )
        if not self._state.adding and self.pk:
            original = TaskSubmission.objects.filter(pk=self.pk).values('decision', 'submitted_by_id', 'submission_number', 'completion_notes').first()
            if original is not None:
                if original['decision'] != self.Decision.PENDING_REVIEW:
                    raise ValidationError('Finalized task submissions and decisions are immutable.')
                if (
                    original['submitted_by_id'] != self.submitted_by_id
                    or original['submission_number'] != self.submission_number
                    or original['completion_notes'] != self.completion_notes
                ):
                    raise ValidationError('Submitted completion payload cannot be modified.')

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f'{self.task.title} Submission #{self.submission_number} [{self.decision}]'


class ShiftCompletionReport(models.Model):
    """Per-Shift work completion report wrapper pointing to immutable versioned snapshots."""

    class Outcome(models.TextChoices):
        COMPLETED = 'COMPLETED', 'Completed'
        PARTIALLY_COMPLETED = 'PARTIALLY_COMPLETED', 'Partially Completed'
        NOT_COMPLETED = 'NOT_COMPLETED', 'Not Completed'

    class ReviewStatus(models.TextChoices):
        PENDING_REVIEW = 'PENDING_REVIEW', 'Pending Organizer Review'
        ACKNOWLEDGED = 'ACKNOWLEDGED', 'Acknowledged'
        REVISION_REQUESTED = 'REVISION_REQUESTED', 'Revision Requested'

    shift = models.OneToOneField(
        Shift,
        on_delete=models.PROTECT,
        related_name='completion_report',
    )
    current_revision = models.ForeignKey(
        'ShiftCompletionReportRevision',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='+',
    )
    outcome = models.CharField(max_length=25, choices=Outcome.choices)
    review_status = models.CharField(
        max_length=25,
        choices=ReviewStatus.choices,
        default=ReviewStatus.PENDING_REVIEW,
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='submitted_shift_reports',
    )
    submitted_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f'Report: {self.shift.title} [{self.outcome} / {self.review_status}]'


class ShiftCompletionReportRevision(models.Model):
    """Immutable snapshot of a Zone Lead Shift Completion Report at submission time."""

    report = models.ForeignKey(
        ShiftCompletionReport,
        on_delete=models.PROTECT,
        related_name='revisions',
    )
    version_number = models.PositiveIntegerField()
    outcome = models.CharField(max_length=25, choices=ShiftCompletionReport.Outcome.choices)
    summary_remarks = models.TextField(blank=True)
    optional_tasks_notes = models.TextField(blank=True)
    task_snapshot = models.JSONField()
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='submitted_report_revisions',
    )
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-version_number', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['report', 'version_number'],
                name='unique_report_revision_version',
            ),
            models.CheckConstraint(
                condition=Q(outcome='COMPLETED') | ~Q(summary_remarks=''),
                name='report_rev_non_completed_requires_remarks',
            ),
        ]

    def clean(self) -> None:
        super().clean()
        if not self._state.adding:
            raise ValidationError('Shift completion report snapshots are immutable.')
        if self.outcome in (
            ShiftCompletionReport.Outcome.PARTIALLY_COMPLETED,
            ShiftCompletionReport.Outcome.NOT_COMPLETED,
        ) and not self.summary_remarks.strip():
            raise ValidationError(
                {'summary_remarks': 'An explanation is required for partially completed or not completed reports.'}
            )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f'{self.report.shift.title} v{self.version_number} [{self.outcome}]'


class ShiftCompletionReportReview(models.Model):
    """Immutable Organizer review decision anchored to a specific ShiftCompletionReportRevision."""

    class Decision(models.TextChoices):
        ACKNOWLEDGED = 'ACKNOWLEDGED', 'Acknowledged'
        REVISION_REQUESTED = 'REVISION_REQUESTED', 'Revision Requested'

    revision = models.ForeignKey(
        ShiftCompletionReportRevision,
        on_delete=models.PROTECT,
        related_name='reviews',
    )
    decision = models.CharField(max_length=25, choices=Decision.choices)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='reviewed_shift_reports',
    )
    reviewed_at = models.DateTimeField(auto_now_add=True)
    review_notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-reviewed_at', '-id']
        indexes = [
            models.Index(fields=['revision', '-reviewed_at'], name='shifts_rev_review_idx'),
        ]

    def clean(self) -> None:
        super().clean()
        if not self._state.adding:
            raise ValidationError('Shift report review decisions are immutable.')
        if self.decision == self.Decision.REVISION_REQUESTED and not self.review_notes.strip():
            raise ValidationError(
                {'review_notes': 'A non-empty explanation is required when requesting a report revision.'}
            )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f'Review ({self.decision}) on {self.revision}'


class ShiftApplicationRestriction(models.Model):
    """Shift-scoped restriction that declines future applications by a volunteer for a shift.

    Created when a rejection is marked as declining future applications for the
    (volunteer, shift) pair. Restrictions are scoped to a single shift only;
    there is no global volunteer blacklist. Reversing a restriction never
    modifies the original REJECTED signup.
    """

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['volunteer', 'shift'],
                condition=models.Q(active=True),
                name='unique_active_shift_application_restriction',
            ),
        ]
        indexes = [
            models.Index(fields=['volunteer', 'shift', 'active'], name='shifts_ar_vol_shift_active_idx'),
        ]

    volunteer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='shift_application_restrictions',
    )
    shift = models.ForeignKey(
        Shift,
        on_delete=models.PROTECT,
        related_name='shift_application_restrictions',
    )
    signup = models.ForeignKey(
        Signup,
        on_delete=models.PROTECT,
        related_name='application_restriction',
    )
    decision_maker = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='shift_application_restriction_decisions',
    )
    rejection_reason = models.TextField()
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='shift_application_restriction_removals',
    )
    reversal_reason = models.TextField(blank=True)

    def clean(self) -> None:
        super().clean()
        if not self.rejection_reason.strip():
            raise ValidationError({'rejection_reason': 'A rejection reason is required for an application restriction.'})
        if not self.active and (self.removed_at is None or self.removed_by is None):
            raise ValidationError(
                'An inactive application restriction requires removed_at and removed_by.'
            )

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        state = 'active' if self.active else 'removed'
        return f'{self.volunteer} -> "{self.shift.title}" [{state}]'


class ShiftRestrictionAcknowledgement(models.Model):
    """Required acknowledgement for a ShiftApplicationRestriction decision.

    Tracked independently of the restriction lifecycle: acknowledgement rows
    are created when the restriction is created and persist even after the
    restriction is reversed.
    """

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['restriction', 'recipient'],
                name='unique_restriction_ack_per_recipient',
            ),
        ]
        indexes = [
            models.Index(fields=['restriction', 'recipient'], name='shifts_ra_restr_recip_idx'),
        ]

    restriction = models.ForeignKey(
        ShiftApplicationRestriction,
        on_delete=models.CASCADE,
        related_name='acknowledgements',
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='shift_restriction_acknowledgements',
    )
    acknowledged = models.BooleanField(default=False)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='shift_restriction_ack_actors',
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        state = 'acknowledged' if self.acknowledged else 'pending'
        return f'{self.recipient} acknowledged={state}'
