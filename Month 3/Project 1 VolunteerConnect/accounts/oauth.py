"""Google OpenID Connect (OIDC) client integration and strict claim validation via Authlib."""
import time

from authlib.integrations.django_client import OAuth
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.urls import reverse

VALID_GOOGLE_ISSUERS = ('https://accounts.google.com', 'accounts.google.com')


def is_google_oauth_enabled() -> bool:
    """Return True when Google OAuth 2.0/OIDC is explicitly enabled and configured."""
    return bool(
        getattr(settings, 'GOOGLE_OAUTH_ENABLED', False)
        and (getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '') or '').strip()
        and (getattr(settings, 'GOOGLE_OAUTH_CLIENT_SECRET', '') or '').strip()
    )


def get_google_redirect_uri(request) -> str:
    """Return configured callback URI or safely derive it from the validated request host."""
    configured = (getattr(settings, 'GOOGLE_OAUTH_REDIRECT_URI', '') or '').strip()
    if configured:
        return configured
    return request.build_absolute_uri(reverse('accounts:google_callback'))


def get_google_oauth_client():
    """Create a fresh Authlib DjangoOAuth2App reading current Django settings."""
    oauth = OAuth()
    return oauth.register(
        name='google',
        client_id=(getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '') or '').strip(),
        client_secret=(getattr(settings, 'GOOGLE_OAUTH_CLIENT_SECRET', '') or '').strip(),
        server_metadata_url=getattr(
            settings,
            'GOOGLE_OAUTH_SERVER_METADATA_URL',
            'https://accounts.google.com/.well-known/openid-configuration',
        ),
        client_kwargs={
            'scope': 'openid email profile',
            'code_challenge_method': 'S256',
        },
    )


def validate_google_claims(claims: dict, *, now_epoch: float | None = None) -> dict:
    """Validate required OIDC identity claims (`iss`, `aud`, `exp`, `sub`, verified `email`)."""
    if not isinstance(claims, dict):
        raise ValidationError('Invalid Google identity payload.')

    expected_client_id = (getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '') or '').strip()
    if not expected_client_id:
        raise ValidationError('Google OAuth client configuration is unavailable.')

    issuer = claims.get('iss')
    if issuer not in VALID_GOOGLE_ISSUERS:
        raise ValidationError('Google identity token has an untrusted issuer.')

    audience = claims.get('aud')
    if isinstance(audience, (list, tuple)):
        if expected_client_id not in audience:
            raise ValidationError('Google identity token audience does not match this application.')
        azp = claims.get('azp')
        if azp and azp != expected_client_id:
            raise ValidationError('Google identity token authorized party mismatch.')
    elif audience != expected_client_id:
        raise ValidationError('Google identity token audience does not match this application.')

    raw_exp = claims.get('exp')
    try:
        exp_ts = float(raw_exp)
    except (TypeError, ValueError):
        raise ValidationError('Google identity token is missing a valid expiration claim.')

    current_ts = float(now_epoch if now_epoch is not None else time.time())
    if exp_ts <= current_ts:
        raise ValidationError('Google identity token has expired.')

    sub = claims.get('sub')
    if not isinstance(sub, str) or not sub.strip() or len(sub.strip()) > 255:
        raise ValidationError('Google identity token is missing a valid subject identifier.')
    sub = sub.strip()

    if claims.get('email_verified') is not True:
        raise ValidationError(
            'Your Google account email address must be verified before continuing.'
        )

    raw_email = claims.get('email')
    if not isinstance(raw_email, str) or not raw_email.strip():
        raise ValidationError('Google identity token did not include an email address.')
    email = raw_email.strip().lower()
    validate_email(email)

    first_name = str(claims.get('given_name') or '').strip()[:150]
    last_name = str(claims.get('family_name') or '').strip()[:150]

    return {
        'sub': sub,
        'email': email,
        'email_verified': True,
        'first_name': first_name,
        'last_name': last_name,
    }


def exchange_google_callback_claims(request) -> dict:
    """Complete OIDC callback via Authlib (validating state, nonce, PKCE, and ID-token signature)."""
    client = get_google_oauth_client()
    expected_client_id = (getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '') or '').strip()
    token = client.authorize_access_token(
        request,
        claims_options={
            'iss': {'values': list(VALID_GOOGLE_ISSUERS)},
            'aud': {'value': expected_client_id},
        },
    )
    if not isinstance(token, dict):
        raise ValidationError('Unable to complete Google sign-in token exchange.')

    userinfo = token.get('userinfo')
    if not userinfo:
        raise ValidationError('Google response did not contain a verified OpenID Connect ID token.')

    return validate_google_claims(dict(userinfo))
