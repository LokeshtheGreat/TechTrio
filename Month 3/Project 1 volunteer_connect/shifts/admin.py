from django import forms
from django.contrib import admin

from core.locks import MaintenanceLockedAdminMixin
from shifts.forms import preserve_unchanged_truncated_datetimes

from .models import (
    Attendance,
    Notification,
    Shift,
    ShiftApplicationRestriction,
    ShiftRestrictionAcknowledgement,
    ShiftCompletionReport,
    ShiftCompletionReportReview,
    ShiftCompletionReportRevision,
    ShiftTask,
    ShiftTaskCollaborator,
    Signup,
    TaskSubmission,
)


class ShiftAdminForm(forms.ModelForm):
    """Preserve microsecond precision on unchanged Shift datetimes in Django Admin."""

    class Meta:
        model = Shift
        fields = '__all__'

    def clean(self):
        cleaned = super().clean()
        preserve_unchanged_truncated_datetimes(
            cleaned,
            self.instance,
            clear_seconds=False,
        )
        return cleaned


@admin.register(Shift)
class ShiftAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    form = ShiftAdminForm
    list_display = ('title', 'event', 'zone', 'start_time', 'end_time', 'capacity', 'status')
    list_filter = ('status', 'event', 'zone')


@admin.register(Signup)
class SignupAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('volunteer', 'shift', 'status', 'reviewed_by', 'cancelled_by', 'created_at')
    list_filter = ('status',)

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj=obj))
        if obj is not None:
            for field in ('volunteer', 'shift'):
                if field not in readonly:
                    readonly.append(field)
        return tuple(readonly)


@admin.register(Attendance)
class AttendanceAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('signup', 'status', 'recorded_by', 'recorded_at')
    list_filter = ('status',)


@admin.register(Notification)
class NotificationAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('title', 'recipient', 'notification_type', 'is_read', 'is_actionable', 'last_notified_at')
    list_filter = ('notification_type', 'is_read', 'is_actionable')


@admin.register(ShiftTask)
class ShiftTaskAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('title', 'shift', 'primary_assignee', 'is_required', 'status', 'needs_reassignment')
    list_filter = ('status', 'is_required', 'needs_reassignment')


@admin.register(ShiftTaskCollaborator)
class ShiftTaskCollaboratorAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('task', 'volunteer', 'added_by', 'created_at')


@admin.register(TaskSubmission)
class TaskSubmissionAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('task', 'submission_number', 'submitted_by', 'decision', 'reviewed_by', 'submitted_at')
    list_filter = ('decision',)


@admin.register(ShiftCompletionReport)
class ShiftCompletionReportAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('shift', 'outcome', 'review_status', 'submitted_by', 'submitted_at')
    list_filter = ('outcome', 'review_status')


@admin.register(ShiftCompletionReportRevision)
class ShiftCompletionReportRevisionAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('report', 'version_number', 'outcome', 'submitted_by', 'submitted_at')


@admin.register(ShiftCompletionReportReview)
class ShiftCompletionReportReviewAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('revision', 'decision', 'reviewed_by', 'reviewed_at')


@admin.register(ShiftApplicationRestriction)
class ShiftApplicationRestrictionAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('volunteer', 'shift', 'active', 'decision_maker', 'created_at', 'removed_by', 'removed_at')
    list_filter = ('active',)


@admin.register(ShiftRestrictionAcknowledgement)
class ShiftRestrictionAcknowledgementAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('restriction', 'recipient', 'acknowledged', 'acknowledged_by', 'acknowledged_at', 'created_at')
    list_filter = ('acknowledged',)
