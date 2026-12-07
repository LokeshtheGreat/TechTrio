"""Forms for Admin-only System Data Reset confirmation workflows."""
from django import forms


class SystemResetConfirmForm(forms.Form):
    """Collect explicit phrase confirmation, re-authentication password, and acknowledgement."""

    confirmation_phrase = forms.CharField(
        required=True,
        strip=True,
        label='Confirmation Phrase',
        widget=forms.TextInput(
            attrs={
                'class': 'form-input',
                'autocomplete': 'off',
                'spellcheck': 'false',
            }
        ),
    )
    password = forms.CharField(
        required=True,
        strip=False,
        label='Your Administrator Password',
        widget=forms.PasswordInput(
            attrs={
                'class': 'form-input',
                'autocomplete': 'current-password',
            }
        ),
    )
    confirm_irreversible = forms.BooleanField(
        required=True,
        label='I understand this operation is permanent and cannot be undone through the application.',
    )

    def __init__(self, *args, expected_phrase: str = '', **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['confirmation_phrase'].widget.attrs['placeholder'] = expected_phrase
