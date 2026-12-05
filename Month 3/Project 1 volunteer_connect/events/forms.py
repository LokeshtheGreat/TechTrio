"""Django forms for Event and Zone management."""
from django import forms
from django.db.models import Q

from accounts.models import User
from events.models import Announcement, Event, Zone


class EventForm(forms.ModelForm):
    """Form for creating and editing Events.

    Admin users must explicitly select an active ORGANIZER as the owner.
    Organizer users do not see an owner field; ownership is assigned server-side.

    Status is limited to DRAFT/PUBLISHED: COMPLETED and CANCELLED are terminal stages
    reached only through the authorized lifecycle actions. A terminal Event keeps its
    status out of the form entirely (``status_locked``).
    """

    status = forms.ChoiceField(
        choices=Event.LIFECYCLE_SELECTABLE_STATUS_CHOICES,
        initial=Event.Status.DRAFT,
        required=True,
        label='Status',
        widget=forms.Select(attrs={'class': 'form-input'}),
        help_text=(
            'Events are created and edited as Draft or Published. Use the Publish, '
            'Complete, or Cancel lifecycle actions on the event page for stage transitions.'
        ),
        error_messages={
            'invalid_choice': (
                'Choose Draft or Published. Completing or cancelling an event is done '
                'through its lifecycle actions, not through ordinary event editing.'
            )
        },
    )

    class Meta:
        model = Event
        fields = ('title', 'description', 'location', 'start_date', 'end_date', 'status')
        widgets = {
            'title': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'e.g. City Food Drive 2026'}),
            'description': forms.Textarea(attrs={'class': 'form-input', 'rows': 3, 'placeholder': 'Event purpose and coordination notes'}),
            'location': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Venue or address'}),
            'start_date': forms.DateInput(attrs={'class': 'form-input', 'type': 'date'}),
            'end_date': forms.DateInput(attrs={'class': 'form-input', 'type': 'date'}),
            'status': forms.Select(attrs={'class': 'form-input'}),
        }

    def __init__(self, *args, actor: User | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.actor = actor
        self.status_locked = bool(
            self.instance.pk and self.instance.status in Event.TERMINAL_STATUSES
        )
        if self.status_locked:
            self.fields.pop('status', None)
        if actor is not None and actor.role == User.Role.ADMIN:
            self.fields['organizer'] = forms.ModelChoiceField(
                queryset=User.objects.filter(
                    role=User.Role.ORGANIZER,
                    is_active=True,
                ).order_by('username'),
                required=True,
                empty_label='-- Select Organizer --',
                initial=self.instance.organizer_id if self.instance.pk else None,
                widget=forms.Select(attrs={'class': 'form-input'}),
                help_text='Select an active user with the ORGANIZER role as the event owner.',
            )

    def clean_organizer(self):
        organizer = self.cleaned_data.get('organizer')
        if organizer is None:
            raise forms.ValidationError('An active Organizer must be selected.')
        if not organizer.is_active:
            raise forms.ValidationError('Inactive users cannot be assigned as Event Organizer.')
        if organizer.role != User.Role.ORGANIZER:
            raise forms.ValidationError('Only users with the ORGANIZER role can own an event.')
        return organizer

    def clean(self):
        cleaned = super().clean()
        start_date = cleaned.get('start_date')
        end_date = cleaned.get('end_date')
        if start_date and end_date and end_date < start_date:
            self.add_error('end_date', 'Event end date cannot precede start date.')
        return cleaned


class EventStatusForm(forms.Form):
    """Form for quick Event status transitions using strictly PRD-defined statuses."""

    status = forms.ChoiceField(
        choices=Event.Status.choices,
        widget=forms.Select(attrs={'class': 'form-input'}),
    )


class ZoneForm(forms.ModelForm):
    """Form for creating and editing Event-scoped Zones."""

    class Meta:
        model = Zone
        fields = ('name', 'description')
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'e.g. Registration Desk'}),
            'description': forms.Textarea(attrs={'class': 'form-input', 'rows': 3, 'placeholder': 'Operational scope and check-in instructions'}),
        }

    def __init__(self, *args, event: Event, **kwargs):
        super().__init__(*args, **kwargs)
        self.event = event

    def clean_name(self) -> str:
        name = self.cleaned_data['name'].strip()
        qs = Zone.objects.filter(event=self.event, name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError(
                'A zone with this name already exists in this event.'
            )
        return name


class ZoneLeadAssignmentForm(forms.Form):
    """Form for Admin or event-owning Organizer to assign, reassign, or unassign a Zone Lead."""

    zone_lead = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        empty_label='-- Unassigned --',
        widget=forms.Select(attrs={'class': 'form-input'}),
        help_text='Only active users with the ZONE_LEAD role who are not leading another active event can be assigned.',
    )
    reason = forms.CharField(
        required=False,
        label='Assignment / Reassignment Note (Optional)',
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'Optional note for the audit log',
        }),
    )

    def __init__(self, *args, zone: Zone, **kwargs):
        super().__init__(*args, **kwargs)
        self.zone = zone
        # A Zone Lead holds at most one active assignment. Assignments belonging to a
        # finished (COMPLETED / CANCELLED) event are historical and never block a new
        # assignment, so those leads stay selectable.
        available_leads = User.objects.filter(
            role=User.Role.ZONE_LEAD,
            is_active=True,
        ).filter(
            Q(assigned_zone__isnull=True)
            | Q(assigned_zone=zone)
            | Q(assigned_zone__event__status__in=Event.TERMINAL_STATUSES)
        ).order_by('username')
        self.fields['zone_lead'].queryset = available_leads
        if zone.zone_lead_id:
            self.fields['zone_lead'].initial = zone.zone_lead_id


class AnnouncementForm(forms.ModelForm):
    """Form for creating and editing manual Announcements (role- and event-scoped)."""

    class Meta:
        model = Announcement
        fields = ('title', 'event', 'priority', 'message')
        widgets = {
            'title': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'e.g. Check-In Gate Relocation Notice',
                'maxlength': 200,
            }),
            'event': forms.Select(attrs={'class': 'form-input'}),
            'priority': forms.Select(attrs={'class': 'form-input'}),
            'message': forms.Textarea(attrs={
                'class': 'form-input',
                'rows': 4,
                'placeholder': 'Enter clear operational guidance for volunteers...',
            }),
        }

    def __init__(self, *args, actor: User, **kwargs):
        super().__init__(*args, **kwargs)
        self.actor = actor
        self.is_admin_actor = actor.role == User.Role.ADMIN
        published_events = Event.objects.filter(status=Event.Status.PUBLISHED).order_by('title')
        if self.is_admin_actor:
            self.fields['event'].queryset = published_events
            self.fields['event'].required = False
            self.fields['event'].empty_label = 'Platform-Wide (All Users)'
            self.fields['event'].help_text = (
                'Leave blank for a platform-wide announcement, or select a Published event.'
            )
        else:
            self.fields['event'].queryset = published_events.filter(organizer=actor)
            self.fields['event'].required = True
            self.fields['event'].empty_label = '-- Select Owned Published Event --'
            self.fields['event'].help_text = (
                'Organizers may publish announcements only for Published events they own.'
            )

    def clean_title(self) -> str:
        title = (self.cleaned_data.get('title') or '').strip()
        if not title:
            raise forms.ValidationError('Announcement title is required.')
        return title

    def clean_message(self) -> str:
        message = (self.cleaned_data.get('message') or '').strip()
        if not message:
            raise forms.ValidationError('Announcement content is required.')
        return message

    def clean_event(self):
        event = self.cleaned_data.get('event')
        if event is None:
            if not self.is_admin_actor:
                raise forms.ValidationError('Organizers must select an owned Published event.')
            return None
        if not self.is_admin_actor and event.organizer_id != self.actor.id:
            raise forms.ValidationError('You can only announce for events you own.')
        if event.status != Event.Status.PUBLISHED:
            raise forms.ValidationError('Announcements can only be published for Published events.')
        return event
