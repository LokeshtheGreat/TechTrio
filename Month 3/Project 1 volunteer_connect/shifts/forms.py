"""Django forms for Shift management, Volunteer Signups, Attendance, Tasks, and Completion Reports."""
from django import forms
from django.utils import timezone

from accounts.models import User
from events.models import Event, Zone
from shifts.models import (
    Attendance,
    Shift,
    ShiftCompletionReport,
    ShiftCompletionReportReview,
    Signup,
)


def preserve_unchanged_truncated_datetimes(
    cleaned: dict,
    instance: Shift,
    *,
    clear_seconds: bool,
) -> None:
    """Restore exact stored datetimes when HTML widgets truncate seconds or microseconds."""
    if not (instance and instance.pk):
        return
    for field_name in ('start_time', 'end_time'):
        submitted = cleaned.get(field_name)
        original = getattr(instance, field_name, None)
        if not (submitted and original):
            continue
        truncated_original = timezone.localtime(original).replace(
            second=0 if clear_seconds else timezone.localtime(original).second,
            microsecond=0,
        )
        if timezone.localtime(submitted) == truncated_original:
            cleaned[field_name] = original


class ShiftForm(forms.ModelForm):
    """Form for creating and editing Shifts scoped strictly to one Event's Zones."""

    class Meta:
        model = Shift
        fields = ('zone', 'title', 'description', 'start_time', 'end_time', 'capacity', 'status')
        widgets = {
            'zone': forms.Select(attrs={'class': 'form-input'}),
            'title': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'e.g. Morning Check-In Desk'}),
            'description': forms.Textarea(attrs={'class': 'form-input', 'rows': 3, 'placeholder': 'Role duties and meeting instructions'}),
            'start_time': forms.DateTimeInput(
                attrs={'class': 'form-input', 'type': 'datetime-local'},
                format='%Y-%m-%dT%H:%M',
            ),
            'end_time': forms.DateTimeInput(
                attrs={'class': 'form-input', 'type': 'datetime-local'},
                format='%Y-%m-%dT%H:%M',
            ),
            'capacity': forms.NumberInput(attrs={'class': 'form-input', 'min': 1}),
            'status': forms.Select(attrs={'class': 'form-input'}),
        }

    def __init__(self, *args, event: Event, is_edit: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.event = event
        self.is_edit = is_edit
        self.fields['zone'].queryset = Zone.objects.filter(event=event).order_by('name')
        self.fields['start_time'].input_formats = ['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M']
        self.fields['end_time'].input_formats = ['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M']
        self.fields['start_time'].help_text = 'Indian Standard Time (IST)'
        self.fields['end_time'].help_text = 'Indian Standard Time (IST)'
        if is_edit:
            self.fields.pop('status', None)
        else:
            self.fields['status'].choices = [
                (Shift.Status.DRAFT, 'Draft'),
                (Shift.Status.PUBLISHED, 'Published'),
            ]

    def clean_zone(self) -> Zone:
        zone = self.cleaned_data['zone']
        if zone.event_id != self.event.id:
            raise forms.ValidationError('Shift zone must belong to the same event as the shift.')
        return zone

    def clean_capacity(self) -> int:
        capacity = self.cleaned_data['capacity']
        if capacity is None or capacity < 1:
            raise forms.ValidationError('Shift capacity must be at least 1.')
        return capacity

    def clean(self):
        cleaned = super().clean()
        if self.is_edit:
            preserve_unchanged_truncated_datetimes(
                cleaned,
                self.instance,
                clear_seconds=True,
            )
        start_time = cleaned.get('start_time')
        end_time = cleaned.get('end_time')
        if start_time and end_time and end_time <= start_time:
            self.add_error('end_time', 'Shift end time must be after start time.')
        return cleaned


class ShiftCancelForm(forms.Form):
    """Confirmation form requiring a non-empty cancellation reason."""

    cancellation_reason = forms.CharField(
        required=True,
        label='Cancellation Reason',
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 3,
            'placeholder': 'Explain why this shift is being cancelled (required)',
        }),
    )

    def clean_cancellation_reason(self) -> str:
        reason = self.cleaned_data['cancellation_reason'].strip()
        if not reason:
            raise forms.ValidationError('A non-empty cancellation reason is required.')
        return reason


class SignupCreateForm(forms.Form):
    """Volunteer signup submission form (status is always forced to PENDING server-side)."""

    notes = forms.CharField(
        required=False,
        label='Notes for Zone Lead (Optional)',
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Relevant experience or arrival notes (optional)',
        }),
    )


class VolunteerSignupCancelForm(forms.Form):
    """Form for volunteer PENDING withdrawal or CONFIRMED cancellation (reason optional)."""

    cancellation_reason = forms.CharField(
        required=False,
        label='Reason (Optional)',
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'Optional note for withdrawal/cancellation',
        }),
    )


class ZoneLeadRejectForm(forms.Form):
    """Form for Zone Lead signup rejection requiring a mandatory non-empty reason."""

    rejection_reason = forms.CharField(
        required=True,
        label='Rejection Reason',
        error_messages={'required': 'A non-empty rejection reason is required.'},
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 3,
            'placeholder': 'Provide a clear reason for rejecting this signup request (required)',
        }),
    )
    decline_future_applications = forms.BooleanField(
        required=False,
        label='Decline future applications from this volunteer for this shift',
    )

    def clean_rejection_reason(self) -> str:
        reason = self.cleaned_data['rejection_reason'].strip()
        if not reason:
            raise forms.ValidationError('A non-empty rejection reason is required.')
        return reason


class ZoneLeadCancelSignupForm(forms.Form):
    """Form for Zone Lead cancelling an active volunteer signup with mandatory reason."""

    cancellation_reason = forms.CharField(
        required=True,
        label='Cancellation Reason',
        error_messages={'required': 'A non-empty cancellation reason is required.'},
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Explain why this volunteer signup is being cancelled (required)',
        }),
    )

    def clean_cancellation_reason(self) -> str:
        reason = self.cleaned_data['cancellation_reason'].strip()
        if not reason:
            raise forms.ValidationError('A non-empty cancellation reason is required.')
        return reason


class AdminOverrideApproveForm(forms.Form):
    """Form for Admin emergency approval requiring a mandatory non-empty override reason."""

    override_reason = forms.CharField(
        required=True,
        label='Emergency Override Reason',
        error_messages={'required': 'A non-empty emergency override reason is required.'},
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Explain why an Admin emergency override is being used (required)',
        }),
    )

    def clean_override_reason(self) -> str:
        reason = self.cleaned_data['override_reason'].strip()
        if not reason:
            raise forms.ValidationError('A non-empty emergency override reason is required.')
        return reason


class AdminOverrideRejectForm(forms.Form):
    """Form for Admin emergency rejection requiring both override reason and rejection reason."""

    override_reason = forms.CharField(
        required=True,
        label='Emergency Override Reason',
        error_messages={'required': 'A non-empty emergency override reason is required.'},
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Explain why an Admin emergency override is being used (required)',
        }),
    )
    rejection_reason = forms.CharField(
        required=True,
        label='Rejection Reason (shown to volunteer)',
        error_messages={'required': 'A non-empty rejection reason is required.'},
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Explain why the volunteer request is being rejected (required)',
        }),
    )
    decline_future_applications = forms.BooleanField(
        required=False,
        label='Decline future applications from this volunteer for this shift',
    )

    def clean_override_reason(self) -> str:
        reason = self.cleaned_data['override_reason'].strip()
        if not reason:
            raise forms.ValidationError('A non-empty emergency override reason is required.')
        return reason

    def clean_rejection_reason(self) -> str:
        reason = self.cleaned_data['rejection_reason'].strip()
        if not reason:
            raise forms.ValidationError('A non-empty rejection reason is required.')
        return reason


class AdminOverrideCancelSignupForm(forms.Form):
    """Form for Admin emergency cancellation of a CONFIRMED signup (both reasons mandatory)."""

    override_reason = forms.CharField(
        required=True,
        label='Emergency Override Reason',
        error_messages={'required': 'A non-empty emergency override reason is required.'},
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Explain why an Admin emergency override is being used (required)',
        }),
    )
    cancellation_reason = forms.CharField(
        required=True,
        label='Cancellation Reason (shown to volunteer)',
        error_messages={'required': 'A non-empty cancellation reason is required.'},
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Explain why the confirmed signup is being cancelled (required)',
        }),
    )

    def clean_override_reason(self) -> str:
        reason = self.cleaned_data['override_reason'].strip()
        if not reason:
            raise forms.ValidationError('A non-empty emergency override reason is required.')
        return reason

    def clean_cancellation_reason(self) -> str:
        reason = self.cleaned_data['cancellation_reason'].strip()
        if not reason:
            raise forms.ValidationError('A non-empty cancellation reason is required.')
        return reason


class AttendanceRecordForm(forms.Form):
    """Form for recording 1:1 Attendance for a CONFIRMED signup."""

    status = forms.ChoiceField(
        choices=Attendance.Status.choices,
        label='Attendance Status',
        widget=forms.Select(attrs={'class': 'form-input'}),
    )
    check_in_time = forms.DateTimeField(
        required=False,
        label='Check-In Time (Optional, IST)',
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'],
        widget=forms.DateTimeInput(
            attrs={'class': 'form-input', 'type': 'datetime-local'},
            format='%Y-%m-%dT%H:%M',
        ),
    )
    remarks = forms.CharField(
        required=False,
        label='Remarks (Optional)',
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'Optional attendance notes',
        }),
    )


class AdminOverrideAttendanceForm(AttendanceRecordForm):
    """Form for Admin emergency attendance recording requiring an override reason."""

    override_reason = forms.CharField(
        required=True,
        label='Emergency Override Reason',
        error_messages={'required': 'A non-empty emergency override reason is required.'},
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Explain why Admin is recording attendance on behalf of the Zone Lead (required)',
        }),
    )

    def clean_override_reason(self) -> str:
        reason = self.cleaned_data['override_reason'].strip()
        if not reason:
            raise forms.ValidationError('A non-empty emergency override reason is required.')
        return reason


def eligible_task_assignees(shift: Shift):
    """Return the Volunteers who may be assigned a task on ``shift``.

    Mirrors ``shifts.services._validate_confirmed_task_assignees``: the volunteer needs
    a CONFIRMED signup for this Shift and an active, non-deleted Volunteer account.
    Both volunteer fields on ``ShiftTaskForm`` use this single queryset so the options a
    Zone Lead can pick can never drift from what the service accepts.
    """
    return (
        User.objects.filter(
            role=User.Role.VOLUNTEER,
            is_active=True,
            is_deleted=False,
            signups__shift=shift,
            signups__status=Signup.Status.CONFIRMED,
        )
        .distinct()
        .order_by('username')
    )


class ShiftTaskForm(forms.Form):
    """Form for Zone Lead to create, edit, or reassign ShiftTasks scoped to CONFIRMED volunteers."""

    title = forms.CharField(
        max_length=200,
        label='Task Title',
        widget=forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'e.g. Set up registration banners'}),
    )
    description = forms.CharField(
        required=False,
        label='Instructions / Description',
        widget=forms.Textarea(attrs={'class': 'form-input', 'rows': 3, 'placeholder': 'Step-by-step instructions (optional)'}),
    )
    is_required = forms.BooleanField(
        required=False,
        initial=True,
        label='Required Task (must be verified before shift can be marked Completed)',
    )
    primary_assignee = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=True,
        label='Primary Volunteer (responsible for completion submission)',
        empty_label='-- Select Confirmed Primary Volunteer --',
        widget=forms.Select(attrs={'class': 'form-input'}),
    )
    collaborators = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(),
        required=False,
        label='Collaborating Volunteers (Optional)',
        widget=forms.CheckboxSelectMultiple(),
    )
    deadline = forms.DateTimeField(
        required=False,
        label='Optional Deadline (IST)',
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'],
        widget=forms.DateTimeInput(
            attrs={'class': 'form-input', 'type': 'datetime-local'},
            format='%Y-%m-%dT%H:%M',
        ),
    )

    def __init__(self, *args, shift: Shift, **kwargs):
        super().__init__(*args, **kwargs)
        self.shift = shift
        eligible_assignees = eligible_task_assignees(shift)
        self.fields['primary_assignee'].queryset = eligible_assignees
        self.fields['collaborators'].queryset = eligible_assignees
        # Remember the submitted/initial selection so checkboxes stay checked after
        # a validation error and on the edit page.
        if self.is_bound:
            data = self.data
            if hasattr(data, 'getlist'):
                selected = data.getlist('collaborators')
            else:
                raw = data.get('collaborators')
                selected = raw if isinstance(raw, (list, tuple)) else ([raw] if raw else [])
        else:
            selected = self.initial.get('collaborators') or []
        self.selected_collaborator_ids = {str(value) for value in selected}

    @property
    def collaborator_choices(self) -> list[User]:
        """Eligible collaborator options, evaluated once per rendered form.

        Kept as a cached property so a valid POST (which never renders the field)
        does not pay for an extra query, while the template renders a single
        evaluation of the queryset.
        """
        cached = getattr(self, '_collaborator_choices', None)
        if cached is None:
            cached = list(self.fields['collaborators'].queryset)
            self._collaborator_choices = cached
        return cached

    def clean_title(self) -> str:
        title = self.cleaned_data['title'].strip()
        if not title:
            raise forms.ValidationError('Task title is required.')
        return title

    def clean(self):
        cleaned = super().clean()
        primary = cleaned.get('primary_assignee')
        collaborators = cleaned.get('collaborators')
        if primary and collaborators and primary in collaborators:
            self.add_error('collaborators', 'The primary assignee cannot also be selected as a collaborator.')
        return cleaned


class TaskCompletionSubmitForm(forms.Form):
    """Primary volunteer completion submission / resubmission form."""

    completion_notes = forms.CharField(
        required=False,
        label='Completion Notes',
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 3,
            'placeholder': 'Summarize completed work or fixes addressed (optional)',
        }),
    )


class TaskRejectSubmissionForm(forms.Form):
    """Zone Lead rework request form requiring a mandatory reason."""

    reason = forms.CharField(
        required=True,
        label='Rework Reason',
        error_messages={'required': 'A non-empty rework reason is required when rejecting a submission.'},
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Explain what needs to be fixed or resubmitted (required)',
        }),
    )

    def clean_reason(self) -> str:
        reason = self.cleaned_data['reason'].strip()
        if not reason:
            raise forms.ValidationError('A non-empty rework reason is required when rejecting a submission.')
        return reason


class TaskDirectVerifyForm(forms.Form):
    """Zone Lead direct verification form (no fake volunteer submission created)."""

    remarks = forms.CharField(
        required=False,
        label='Verification Remarks (Optional)',
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'Optional verification remarks',
        }),
    )


class ShiftCompletionReportForm(forms.Form):
    """Zone Lead Shift Completion Report submission / revision form."""

    outcome = forms.ChoiceField(
        choices=ShiftCompletionReport.Outcome.choices,
        label='Shift Completion Outcome',
        widget=forms.Select(attrs={'class': 'form-input'}),
    )
    summary_remarks = forms.CharField(
        required=False,
        label='Explanation & Outstanding Work Remarks',
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 3,
            'placeholder': 'Required for Partially Completed or Not Completed outcomes; explain remaining work or delays',
        }),
    )
    optional_tasks_notes = forms.CharField(
        required=False,
        label='Incomplete Optional Tasks Documentation',
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Document any optional tasks left unverified or incomplete',
        }),
    )


class ShiftReportReviewForm(forms.Form):
    """Organizer review form for acknowledging or requesting revision on a Shift Completion Report."""

    decision = forms.ChoiceField(
        choices=ShiftCompletionReportReview.Decision.choices,
        label='Review Decision',
        widget=forms.Select(attrs={'class': 'form-input'}),
    )
    review_notes = forms.CharField(
        required=False,
        label='Review Notes / Revision Explanation',
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 3,
            'placeholder': 'Required when requesting a revision; optional when acknowledging',
        }),
    )

    def clean(self):
        cleaned = super().clean()
        decision = cleaned.get('decision')
        notes = (cleaned.get('review_notes') or '').strip()
        if decision == ShiftCompletionReportReview.Decision.REVISION_REQUESTED and not notes:
            self.add_error('review_notes', 'A non-empty explanation is required when requesting a report revision.')
        cleaned['review_notes'] = notes
        return cleaned
