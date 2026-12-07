"""Django settings for VolunteerConnect – Live Shift Planner."""
import os
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables from .env if present (never commit .env to Git).
load_dotenv(BASE_DIR / '.env')


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {'1', 'true', 'yes', 'on'}


def _env_list(name: str, default: str = '') -> list[str]:
    raw = os.environ.get(name, default)
    return [item.strip() for item in raw.split(',') if item.strip()]


SECRET_KEY = os.environ.get('SECRET_KEY', '')

DEBUG = _env_bool('DEBUG', default=False)

ALLOWED_HOSTS = _env_list('ALLOWED_HOSTS')

CSRF_TRUSTED_ORIGINS = _env_list('CSRF_TRUSTED_ORIGINS')

# Render injects the service's public hostname at runtime. Trusting it here keeps
# ALLOWED_HOSTS / CSRF origins correct without hardcoding hostnames in the repo.
RENDER_EXTERNAL_HOSTNAME = os.environ.get('RENDER_EXTERNAL_HOSTNAME', '').strip()
if RENDER_EXTERNAL_HOSTNAME:
    if RENDER_EXTERNAL_HOSTNAME not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)
    _render_origin = f'https://{RENDER_EXTERNAL_HOSTNAME}'
    if _render_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_render_origin)


INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # VolunteerConnect modular apps
    'core.apps.CoreConfig',
    'accounts.apps.AccountsConfig',
    'events.apps.EventsConfig',
    'shifts.apps.ShiftsConfig',
    'audit.apps.AuditConfig',
    'chat.apps.ChatConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    # Serves collected static files directly from the WSGI process in production.
    # Kept immediately after SecurityMiddleware so assets bypass auth/no-cache
    # middleware and are answered before any database-backed view runs.
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'accounts.middleware.ActiveSessionMiddleware',
    'accounts.middleware.MandatoryPasswordSetupMiddleware',
    'core.middleware.AuthenticatedNoCacheMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.navigation_indicators',
                'core.context_processors.turnstile_settings',
            ],
            # Shared shift date/time formatters available in every template.
            'builtins': ['core.templatetags.datetime_display'],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'


# Database — strictly PostgreSQL (no SQLite fallback)
DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
DB_SSL_REQUIRE = _env_bool('DB_SSL_REQUIRE', default=False)
DB_CONN_MAX_AGE = int(os.environ.get('DB_CONN_MAX_AGE', '0'))

if DATABASE_URL:
    DATABASES = {
        'default': dj_database_url.parse(
            DATABASE_URL,
            conn_max_age=DB_CONN_MAX_AGE,
            ssl_require=DB_SSL_REQUIRE,
        )
    }
    # Ensure PostgreSQL backend even if an unconfigured scheme is passed accidentally
    if DATABASES['default'].get('ENGINE') != 'django.db.backends.postgresql':
        DATABASES['default']['ENGINE'] = 'django.db.backends.postgresql'
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': os.environ.get('PGDATABASE', ''),
            'USER': os.environ.get('PGUSER', ''),
            'PASSWORD': os.environ.get('PGPASSWORD', ''),
            'HOST': os.environ.get('PGHOST', 'localhost'),
            'PORT': os.environ.get('PGPORT', '5432'),
            'CONN_MAX_AGE': DB_CONN_MAX_AGE,
            'OPTIONS': {'sslmode': 'require'} if DB_SSL_REQUIRE else {},
        }
    }


# Custom User Model — must remain set before initial migrations
AUTH_USER_MODEL = 'accounts.User'

# Authentication & Session Security
LOGIN_URL = 'accounts:login'
LOGIN_REDIRECT_URL = 'core:dashboard'
LOGOUT_REDIRECT_URL = 'accounts:login'

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_AGE = 86400
SESSION_IDLE_TIMEOUT_SECONDS = 12 * 60 * 60
SESSION_ABSOLUTE_TIMEOUT_SECONDS = 7 * 24 * 60 * 60
SESSION_ACTIVITY_RENEWAL_INTERVAL_SECONDS = 300
SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', default=not DEBUG)
CSRF_COOKIE_SECURE = _env_bool('CSRF_COOKIE_SECURE', default=not DEBUG)

# HTTPS / reverse-proxy hardening.
# Render (and most managed hosts) terminate TLS at the proxy and forward
# ``X-Forwarded-Proto``; trusting it keeps request.is_secure() and CSRF origins
# correct. Both settings are opt-out/opt-in so local HTTP development is unaffected.
SECURE_PROXY_SSL_HEADER = (
    ('HTTP_X_FORWARDED_PROTO', 'https')
    if _env_bool('TRUST_X_FORWARDED_PROTO', default=not DEBUG)
    else None
)
# HTTPS is enforced by default whenever DEBUG is off; opt out only for plain-HTTP
# local/staging experiments. HSTS starts short so a misconfigured certificate can
# be corrected before the value is raised for production.
SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', default=not DEBUG)
# Platform health probes may arrive over plain HTTP on the internal port. The probe
# returns no sensitive data, so exempt it from the HTTPS redirect to keep liveness
# checks independent of TLS termination.
SECURE_REDIRECT_EXEMPT = [r'^healthz$']
SECURE_HSTS_SECONDS = int(
    os.environ.get('SECURE_HSTS_SECONDS', '3600' if not DEBUG else '0')
)
SECURE_HSTS_INCLUDE_SUBDOMAINS = _env_bool('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=False)
SECURE_HSTS_PRELOAD = _env_bool('SECURE_HSTS_PRELOAD', default=False)


AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]


# Email Delivery, Verification & Password Reset Security Settings
EMAIL_BACKEND = os.environ.get(
    'EMAIL_BACKEND',
    'django.core.mail.backends.console.EmailBackend'
    if DEBUG
    else 'django.core.mail.backends.smtp.EmailBackend',
).strip()
EMAIL_HOST = os.environ.get('EMAIL_HOST', '').strip()
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '').strip()
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = _env_bool('EMAIL_USE_TLS', default=True)
EMAIL_USE_SSL = _env_bool('EMAIL_USE_SSL', default=False)
EMAIL_TIMEOUT = int(os.environ.get('EMAIL_TIMEOUT', '10'))
DEFAULT_FROM_EMAIL = os.environ.get(
    'DEFAULT_FROM_EMAIL',
    'VolunteerConnect <noreply@volunteerconnect.local>',
).strip()
SERVER_EMAIL = os.environ.get('SERVER_EMAIL', DEFAULT_FROM_EMAIL).strip()

# Brevo transactional email HTTPS API (used by config.email_backends.BrevoEmailBackend).
BREVO_API_KEY = os.environ.get('BREVO_API_KEY', '').strip()
BREVO_API_URL = os.environ.get(
    'BREVO_API_URL',
    'https://api.brevo.com/v3/smtp/email',
).strip()
BREVO_TIMEOUT_SECONDS = int(os.environ.get('BREVO_TIMEOUT_SECONDS', str(EMAIL_TIMEOUT)))

EMAIL_VERIFICATION_TOKEN_TTL_SECONDS = int(
    os.environ.get('EMAIL_VERIFICATION_TOKEN_TTL_SECONDS', '86400')
)
EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS = int(
    os.environ.get('EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS', '60')
)
EMAIL_VERIFICATION_MAX_RESENDS_PER_HOUR = int(
    os.environ.get('EMAIL_VERIFICATION_MAX_RESENDS_PER_HOUR', '5')
)
PASSWORD_RESET_TIMEOUT = int(os.environ.get('PASSWORD_RESET_TIMEOUT', '3600'))

# Two-Factor Authentication (Email OTP) Security Settings
EMAIL_OTP_TTL_SECONDS = int(os.environ.get('EMAIL_OTP_TTL_SECONDS', '600'))
EMAIL_OTP_RESEND_COOLDOWN_SECONDS = int(os.environ.get('EMAIL_OTP_RESEND_COOLDOWN_SECONDS', '60'))
EMAIL_OTP_MAX_ISSUES_PER_HOUR = int(os.environ.get('EMAIL_OTP_MAX_ISSUES_PER_HOUR', '6'))
EMAIL_OTP_MAX_ATTEMPTS = int(os.environ.get('EMAIL_OTP_MAX_ATTEMPTS', '5'))
EMAIL_OTP_PEPPER = os.environ.get('EMAIL_OTP_PEPPER', '').strip()

# Optional Google OAuth 2.0 / OIDC Configuration (never hardcode secrets)
GOOGLE_OAUTH_CLIENT_ID = os.environ.get('GOOGLE_OAUTH_CLIENT_ID', '').strip()
GOOGLE_OAUTH_CLIENT_SECRET = os.environ.get('GOOGLE_OAUTH_CLIENT_SECRET', '').strip()
GOOGLE_OAUTH_REDIRECT_URI = os.environ.get('GOOGLE_OAUTH_REDIRECT_URI', '').strip()
GOOGLE_OAUTH_SERVER_METADATA_URL = os.environ.get(
    'GOOGLE_OAUTH_SERVER_METADATA_URL',
    'https://accounts.google.com/.well-known/openid-configuration',
).strip()
GOOGLE_OAUTH_ENABLED = _env_bool(
    'GOOGLE_OAUTH_ENABLED',
    default=bool(GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET),
)

# Optional Cloudflare Turnstile Human Verification (never expose TURNSTILE_SECRET_KEY in templates)
TURNSTILE_ENABLED = _env_bool('TURNSTILE_ENABLED', default=False)
TURNSTILE_SITE_KEY = os.environ.get('TURNSTILE_SITE_KEY', '').strip()
TURNSTILE_SECRET_KEY = os.environ.get('TURNSTILE_SECRET_KEY', '').strip()
TURNSTILE_EXPECTED_HOSTNAME = os.environ.get('TURNSTILE_EXPECTED_HOSTNAME', '').strip()
TURNSTILE_VERIFY_URL = os.environ.get(
    'TURNSTILE_VERIFY_URL',
    'https://challenges.cloudflare.com/turnstile/v0/siteverify',
).strip()
TURNSTILE_TIMEOUT_SECONDS = int(os.environ.get('TURNSTILE_TIMEOUT_SECONDS', '5'))


LANGUAGE_CODE = 'en-us'
# User-facing scheduling timezone: all times are entered and displayed in IST.
# USE_TZ keeps every DateTimeField timezone-aware and stored in UTC; Django
# interprets naive form input in this zone and renders aware values back into it.
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True


STATIC_URL = 'static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

# WhiteNoise serves STATIC_ROOT from the WSGI process, so no separate static host
# is required on Render. CompressedStaticFilesStorage (not the Manifest variant) is
# used deliberately: it compresses and serves hashed-free asset names without
# raising on unresolved template references.
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage',
    },
}


DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# Logging — everything to stdout/stderr so Render captures it without a log shipper.
LOG_LEVEL = os.environ.get('LOG_LEVEL', 'INFO').strip().upper()
DJANGO_LOG_LEVEL = os.environ.get('DJANGO_LOG_LEVEL', 'INFO').strip().upper()

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'standard': {
            'format': '{levelname} {asctime} {name} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'standard',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': LOG_LEVEL,
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': DJANGO_LOG_LEVEL,
            'propagate': False,
        },
        'django.request': {
            'handlers': ['console'],
            'level': 'WARNING',
            'propagate': False,
        },
        'django.security': {
            'handlers': ['console'],
            'level': 'WARNING',
            'propagate': False,
        },
    },
}
