"""Django forms for authentication, volunteer registration, password reset, and verification."""
from django import forms
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordResetForm,
    SetPasswordForm,
    UserCreationForm,
)

from accounts.deletion_services import DELETE_ACCOUNT_CONFIRMATION_PHRASE
from .models import User


class LoginForm(AuthenticationForm):
    """Styled authentication form using Django's built-in credential checks."""

    username = forms.CharField(
        max_length=150,
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'Enter your username',
            'autocomplete': 'username',
        }),
    )
    password = forms.CharField(
        strip=False,
        widget=forms.PasswordInput(attrs={
            'class': 'form-input',
            'placeholder': 'Enter your password',
            'autocomplete': 'current-password',
        }),
    )


class VolunteerRegistrationForm(UserCreationForm):
    """Public registration form strictly locked to the VOLUNTEER role."""

    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={
            'class': 'form-input',
            'placeholder': 'you@example.com',
            'autocomplete': 'email',
        }),
    )
    first_name = forms.CharField(
        max_length=150,
        required=True,
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'First name',
        }),
    )
    last_name = forms.CharField(
        max_length=150,
        required=True,
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'Last name',
        }),
    )
    phone = forms.CharField(
        max_length=20,
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': '+1 555 0100 (optional)',
        }),
    )
    skills_bio = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 3,
            'placeholder': 'Relevant volunteer skills or availability notes (optional)',
        }),
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('username', 'email', 'first_name', 'last_name', 'phone', 'skills_bio')
        widgets = {
            'username': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Choose a username',
                'autocomplete': 'username',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['password1'].widget.attrs.update({
            'class': 'form-input',
            'placeholder': 'Create a strong password',
            'autocomplete': 'new-password',
        })
        self.fields['password2'].widget.attrs.update({
            'class': 'form-input',
            'placeholder': 'Confirm your password',
            'autocomplete': 'new-password',
        })

    def clean_email(self) -> str:
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account with this email address already exists.')
        return email

    def save(self, commit: bool = True) -> User:
        user = super().save(commit=False)
        # Enforce non-privileged, unverified VOLUNTEER creation regardless of request payload
        user.role = User.Role.VOLUNTEER
        user.is_staff = False
        user.is_superuser = False
        user.is_email_verified = False
        user.email_verified_at = None
        user.is_legacy_email_exempt = False
        if commit:
            user.save()
        return user


class ProfileUpdateForm(forms.ModelForm):
    """Profile update form; deliberately excludes role and privilege flags."""

    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'email', 'phone', 'skills_bio')
        widgets = {
            'first_name': forms.TextInput(attrs={'class': 'form-input'}),
            'last_name': forms.TextInput(attrs={'class': 'form-input'}),
            'email': forms.EmailInput(attrs={'class': 'form-input'}),
            'phone': forms.TextInput(attrs={'class': 'form-input'}),
            'skills_bio': forms.Textarea(attrs={'class': 'form-input', 'rows': 3}),
        }

    def clean_email(self) -> str:
        email = self.cleaned_data['email'].strip().lower()
        qs = User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError('Another account is already using this email address.')
        return email


class AdminRoleChangeForm(forms.Form):
    """Admin-only form allowing role transitions among VOLUNTEER, ORGANIZER, and ZONE_LEAD."""

    ASSIGNABLE_ROLE_CHOICES = [
        (User.Role.VOLUNTEER, 'Volunteer'),
        (User.Role.ORGANIZER, 'Organizer'),
        (User.Role.ZONE_LEAD, 'Zone Lead'),
    ]

    role = forms.ChoiceField(
        choices=ASSIGNABLE_ROLE_CHOICES,
        label='New Role',
        widget=forms.Select(attrs={'class': 'form-input'}),
        help_text=(
            "Choosing Zone Lead here doesn't assign a zone. "
            'Use Zone Lead Assignment to choose the zone they will oversee.'
        ),
    )

    def __init__(self, *args, target_user: User, **kwargs):
        super().__init__(*args, **kwargs)
        self.target_user = target_user
        if target_user.role in dict(self.ASSIGNABLE_ROLE_CHOICES):
            self.fields['role'].initial = target_user.role


class ResendVerificationEmailForm(forms.Form):
    """Email-based resend form for unauthenticated visitors (zero enumeration in view)."""

    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={
            'class': 'form-input',
            'placeholder': 'you@example.com',
            'autocomplete': 'email',
        }),
    )

    def clean_email(self) -> str:
        return self.cleaned_data['email'].strip().lower()


class StyledPasswordResetForm(PasswordResetForm):
    """Styled password-reset request form inheriting Django's anti-enumeration lookup."""

    email = forms.EmailField(
        label='Email address',
        max_length=254,
        widget=forms.EmailInput(attrs={
            'class': 'form-input',
            'placeholder': 'you@example.com',
            'autocomplete': 'email',
        }),
    )


class StyledSetPasswordForm(SetPasswordForm):
    """Styled new-password form enforcing Django's configured AUTH_PASSWORD_VALIDATORS."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['new_password1'].widget.attrs.update({
            'class': 'form-input',
            'placeholder': 'Create a strong password',
            'autocomplete': 'new-password',
        })
        self.fields['new_password2'].widget.attrs.update({
            'class': 'form-input',
            'placeholder': 'Confirm your new password',
            'autocomplete': 'new-password',
        })


class GoogleUsernameForm(forms.Form):
    """Username creation step completing Google Volunteer registration."""

    username = forms.CharField(
        max_length=150,
        validators=User._meta.get_field('username').validators,
        help_text=User._meta.get_field('username').help_text,
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'Choose a unique username',
            'autocomplete': 'username',
        }),
    )
    first_name = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'First name (optional)',
        }),
    )
    last_name = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'Last name (optional)',
        }),
    )

    def clean_username(self) -> str:
        username = self.cleaned_data['username'].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError('A user with that username already exists.')
        return username


class GoogleLinkReauthForm(forms.Form):
    """Explicit confirmation / password reauthentication before connecting Google."""

    current_password = forms.CharField(
        required=False,
        strip=False,
        label='Current VolunteerConnect Password',
        widget=forms.PasswordInput(attrs={
            'class': 'form-input',
            'placeholder': 'Enter your current password to confirm',
            'autocomplete': 'current-password',
        }),
    )
    confirm_link = forms.BooleanField(
        required=True,
        label='I confirm I want to connect my Google account to this VolunteerConnect account.',
    )

    def __init__(self, *args, user: User, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if not user.has_usable_password():
            self.fields.pop('current_password')

    def clean_current_password(self) -> str:
        password = self.cleaned_data.get('current_password', '')
        if not password or not self.user.check_password(password):
            raise forms.ValidationError('Incorrect current password. Please verify your password before connecting Google.')
        return password


class GoogleDisconnectReauthForm(forms.Form):
    """Explicit password reauthentication before disconnecting Google."""

    current_password = forms.CharField(
        required=True,
        strip=False,
        label='Current VolunteerConnect Password',
        widget=forms.PasswordInput(attrs={
            'class': 'form-input',
            'placeholder': 'Confirm your password to disconnect Google',
            'autocomplete': 'current-password',
        }),
    )

    def __init__(self, *args, user: User, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean(self):
        cleaned = super().clean()
        if not self.user.has_usable_password():
            raise forms.ValidationError(
                'You must set a VolunteerConnect password before disconnecting your Google sign-in method.'
            )
        return cleaned

    def clean_current_password(self) -> str:
        password = self.cleaned_data.get('current_password', '')
        if not self.user.check_password(password):
            raise forms.ValidationError('Incorrect current password.')
        return password


class TwoFactorOtpForm(forms.Form):
    """Form for verifying a 6-digit Email OTP challenge."""

    otp_code = forms.CharField(
        max_length=12,
        required=True,
        label='6-Digit Verification Code',
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'Enter 6-digit code',
            'inputmode': 'numeric',
            'autocomplete': 'one-time-code',
            'maxlength': '12',
        }),
    )

    def clean_otp_code(self) -> str:
        cleaned = (self.cleaned_data.get('otp_code') or '').strip()
        if len(cleaned) != 6 or not cleaned.isdigit():
            raise forms.ValidationError('Please enter a valid 6-digit numeric verification code.')
        return cleaned


class TwoFactorRecoveryForm(forms.Form):
    """Form for authenticating with a single-use backup recovery code."""

    recovery_code = forms.CharField(
        max_length=32,
        required=True,
        label='Backup Recovery Code',
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'e.g. ABCD-EFGH',
            'autocomplete': 'off',
            'maxlength': '32',
        }),
    )

    def clean_recovery_code(self) -> str:
        cleaned = (self.cleaned_data.get('recovery_code') or '').strip()
        if not cleaned:
            raise forms.ValidationError('Please enter one of your backup recovery codes.')
        return cleaned


class SecurityPasswordReauthForm(forms.Form):
    """Require current password reauthentication for password-enabled users on security actions."""

    current_password = forms.CharField(
        required=True,
        strip=False,
        label='Current VolunteerConnect Password',
        widget=forms.PasswordInput(attrs={
            'class': 'form-input',
            'placeholder': 'Confirm your current password',
            'autocomplete': 'current-password',
        }),
    )

    def __init__(self, *args, user: User, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if not user.has_usable_password():
            self.fields.pop('current_password')

    def clean_current_password(self) -> str:
        password = self.cleaned_data.get('current_password', '')
        if not password or not self.user.check_password(password):
            raise forms.ValidationError('Incorrect current password.')
        return password


class AccountDeleteConfirmForm(forms.Form):
    """Explicit final confirmation and identity reauthentication for permanent account deletion."""

    current_password = forms.CharField(
        required=True,
        strip=False,
        label='Current VolunteerConnect Password',
        widget=forms.PasswordInput(attrs={
            'class': 'form-input',
            'placeholder': 'Enter your current password',
            'autocomplete': 'current-password',
        }),
    )
    otp_code = forms.CharField(
        max_length=12,
        required=True,
        label='6-Digit Email Verification Code',
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': 'Enter 6-digit code sent to your verified email',
            'inputmode': 'numeric',
            'autocomplete': 'one-time-code',
            'maxlength': '12',
        }),
    )
    confirmation_phrase = forms.CharField(
        required=True,
        strip=True,
        label=f'Type "{DELETE_ACCOUNT_CONFIRMATION_PHRASE}" to confirm',
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'placeholder': DELETE_ACCOUNT_CONFIRMATION_PHRASE,
            'autocomplete': 'off',
        }),
    )
    confirm_permanent_deletion = forms.BooleanField(
        required=True,
        label=(
            'I understand that this submits my account for Administrator review and that '
            'approval permanently deletes and anonymizes my account, which cannot be undone.'
        ),
    )
    reason = forms.CharField(
        required=False,
        label='Reason for deleting your account (Optional)',
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 3,
            'maxlength': 1000,
            'placeholder': 'Optional context for the reviewing Administrator',
        }),
    )

    def __init__(self, *args, user: User, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.uses_password = bool(user and user.has_usable_password())
        if self.uses_password:
            self.fields.pop('otp_code', None)
        else:
            self.fields.pop('current_password', None)

    def clean_otp_code(self) -> str:
        cleaned = (self.cleaned_data.get('otp_code') or '').strip()
        if len(cleaned) != 6 or not cleaned.isdigit():
            raise forms.ValidationError('Please enter a valid 6-digit numeric verification code.')
        return cleaned

    def clean_confirmation_phrase(self) -> str:
        phrase = (self.cleaned_data.get('confirmation_phrase') or '').strip()
        if phrase != DELETE_ACCOUNT_CONFIRMATION_PHRASE:
            raise forms.ValidationError(
                f'Please type "{DELETE_ACCOUNT_CONFIRMATION_PHRASE}" exactly to confirm.'
            )
        return phrase

    def clean_reason(self) -> str:
        return (self.cleaned_data.get('reason') or '').strip()


class AccountDeletionDecisionForm(forms.Form):
    """Administrator decision note for approving or rejecting a deletion request."""

    decision_reason = forms.CharField(
        required=False,
        label='Decision Note',
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 3,
            'maxlength': 1000,
            'placeholder': 'Explain the decision (required when declining)',
        }),
    )

    def clean_decision_reason(self) -> str:
        return (self.cleaned_data.get('decision_reason') or '').strip()
