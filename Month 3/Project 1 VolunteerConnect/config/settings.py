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
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'accounts.middleware.ActiveSessionMiddleware',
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
SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', default=not DEBUG)
CSRF_COOKIE_SECURE = _env_bool('CSRF_COOKIE_SECURE', default=not DEBUG)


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
TIME_ZONE = os.environ.get('TIME_ZONE', 'UTC')
USE_I18N = True
USE_TZ = True


STATIC_URL = 'static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'


DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
