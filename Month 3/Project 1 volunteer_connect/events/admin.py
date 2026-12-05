from django import forms
from django.contrib import admin

from core.locks import MaintenanceLockedAdminMixin
from shifts.models import Attendance

from .models import Announcement, Event, EventRegistration, Zone


class EventAdminForm(forms.ModelForm):
    """Admin form for Events whose status is limited to DRAFT and PUBLISHED.

    Terminal stages (COMPLETED, CANCELLED) are reached only through the event
    lifecycle actions, never by assigning them in the Admin create/edit forms.
    A terminal Event keeps its status as a display-only field.
    """

    status = forms.ChoiceField(
        choices=Event.LIFECYCLE_SELECTABLE_STATUS_CHOICES,
        initial=Event.Status.DRAFT,
        required=True,
        label='Status',
        help_text=(
            'Create or edit as Draft or Published. Use the Publish, Complete, or '
            'Cancel lifecycle actions for stage transitions.'
        ),
        error_messages={
            'invalid_choice': (
                'Choose Draft or Published. Completing or cancelling an event is '
                'done through the lifecycle actions, not through Admin status editing.'
            )
        },
    )

    class Meta:
        model = Event
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.status in Event.TERMINAL_STATUSES:
            status_field = self.fields.get('status')
            if status_field is not None:
                status_field.choices = [
                    (self.instance.status, self.instance.get_status_display())
                ]
                status_field.disabled = True
                status_field.help_text = (
                    'Completed and Cancelled events keep their terminal status; '
                    'lifecycle transitions are closed.'
                )

    def clean(self):
        cleaned = super().clean()
        posted_status = (self.data.get('status') or '').strip()
        if not (
            self.instance.pk
            and posted_status
            and posted_status != self.instance.status
        ):
            return cleaned

        if self.instance.status in Event.TERMINAL_STATUSES:
            if (
                self.instance.status == Event.Status.COMPLETED
                and posted_status == Event.Status.CANCELLED
                and Attendance.objects.filter(
                    signup__shift__event=self.instance
                ).exists()
            ):
                raise forms.ValidationError(
                    'Completed events with recorded volunteer attendance cannot be cancelled.'
                )
            raise forms.ValidationError(
                'Completed and Cancelled events cannot be reopened or changed '
                'through Admin status editing.'
            )
        return cleaned


@admin.register(Event)
class EventAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    form = EventAdminForm
    list_display = ('title', 'location', 'start_date', 'end_date', 'status', 'organizer')
    list_filter = ('status', 'start_date')


@admin.register(Zone)
class ZoneAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'event', 'zone_lead', 'created_by')
    list_filter = ('event',)


@admin.register(Announcement)
class AnnouncementAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    list_display = ('title', 'event', 'priority', 'is_system_generated', 'is_active', 'created_at')
    list_filter = ('priority', 'is_system_generated', 'is_active')


@admin.register(EventRegistration)
class EventRegistrationAdmin(MaintenanceLockedAdminMixin, admin.ModelAdmin):
    """Read-only historical archive view for legacy EventRegistration records."""

    list_display = ('event', 'safe_volunteer', 'status', 'safe_reviewed_by', 'reviewed_at', 'created_at')
    list_filter = ('status', 'event')
    readonly_fields = (
        'event',
        'volunteer',
        'status',
        'reviewed_by',
        'reviewed_at',
        'rejection_reason',
        'created_at',
        'updated_at',
    )

    @admin.display(description='Volunteer', ordering='volunteer__username')
    def safe_volunteer(self, obj: EventRegistration) -> str:
        return obj.volunteer.display_username if obj.volunteer_id else 'Deleted User'

    @admin.display(description='Reviewed by', ordering='reviewed_by__username')
    def safe_reviewed_by(self, obj: EventRegistration) -> str:
        if not obj.reviewed_by_id:
            return '-'
        return obj.reviewed_by.display_username

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
