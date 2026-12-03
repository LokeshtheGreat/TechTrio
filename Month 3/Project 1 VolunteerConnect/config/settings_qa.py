"""Isolated QA settings module for VolunteerConnect.

Usage:
    $env:DJANGO_SETTINGS_MODULE = "config.settings_qa"
    $env:VOLUNTEERCONNECT_ENV = "QA"
    $env:QA_DATABASE_URL = "postgresql://user:pass@host:5432/volunteerconnect_qa"
    python manage.py migrate
    python manage.py seed_qa_data

Never silently falls back to development or production ``DATABASE_URL``.
"""
import os
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Snapshot any existing non-QA database configuration before loading .env.qa
# so safety guards can verify the QA database never aliases dev or production.
_NON_QA_DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
_NON_QA_PGDATABASE = os.environ.get('PGDATABASE', '').strip()
_NON_QA_PGHOST = os.environ.get('PGHOST', '').strip()
_NON_QA_PGPORT = str(os.environ.get('PGPORT', '')).strip()

# Load base settings first, then optionally overlay .env.qa
from config.settings import *  # noqa: F401,F403,E402

QA_ENV_FILE = BASE_DIR / '.env.qa'
if QA_ENV_FILE.exists():
    load_dotenv(QA_ENV_FILE, override=True)

VOLUNTEERCONNECT_ENV = os.environ.get('VOLUNTEERCONNECT_ENV', '').strip()
if VOLUNTEERCONNECT_ENV.upper() != 'QA':
    raise ImproperlyConfigured(
        'config.settings_qa requires VOLUNTEERCONNECT_ENV=QA to be explicitly set.'
    )

QA_DB_NAME = os.environ.get('QA_DB_NAME', 'volunteerconnect_qa').strip() or 'volunteerconnect_qa'
QA_DATABASE_URL = os.environ.get('QA_DATABASE_URL', '').strip()
QA_PGDATABASE = os.environ.get('QA_PGDATABASE', '').strip()
QA_DB_SSL_REQUIRE = os.environ.get('QA_DB_SSL_REQUIRE', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
QA_DB_CONN_MAX_AGE = int(os.environ.get('QA_DB_CONN_MAX_AGE', '0'))

if QA_DATABASE_URL:
    qa_db_config = dj_database_url.parse(
        QA_DATABASE_URL,
        conn_max_age=QA_DB_CONN_MAX_AGE,
        ssl_require=QA_DB_SSL_REQUIRE,
    )
elif QA_PGDATABASE:
    qa_db_config = {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': QA_PGDATABASE,
        'USER': os.environ.get('QA_PGUSER', '').strip(),
        'PASSWORD': os.environ.get('QA_PGPASSWORD', ''),
        'HOST': os.environ.get('QA_PGHOST', 'localhost').strip(),
        'PORT': os.environ.get('QA_PGPORT', '5432').strip(),
        'CONN_MAX_AGE': QA_DB_CONN_MAX_AGE,
        'OPTIONS': {'sslmode': 'require'} if QA_DB_SSL_REQUIRE else {},
    }
else:
    raise ImproperlyConfigured(
        'QA database is not configured. Set QA_DATABASE_URL (or QA_PGDATABASE) in your environment or .env.qa. '
        'Refusing to fall back to development/production DATABASE_URL.'
    )

if qa_db_config.get('ENGINE') != 'django.db.backends.postgresql':
    raise ImproperlyConfigured('QA database must use django.db.backends.postgresql.')

if qa_db_config.get('NAME') != QA_DB_NAME:
    raise ImproperlyConfigured(
        f'QA database NAME ({qa_db_config.get("NAME")!r}) does not match expected QA_DB_NAME ({QA_DB_NAME!r}).'
    )

# Ensure configured QA target is never identical to the non-QA DATABASE_URL / PGDATABASE
if _NON_QA_DATABASE_URL:
    _non_qa_cfg = dj_database_url.parse(_NON_QA_DATABASE_URL)
    if (
        (_non_qa_cfg.get('HOST') or 'localhost'),
        str(_non_qa_cfg.get('PORT') or '5432'),
        _non_qa_cfg.get('NAME') or '',
    ) == (
        (qa_db_config.get('HOST') or 'localhost'),
        str(qa_db_config.get('PORT') or '5432'),
        qa_db_config.get('NAME') or '',
    ):
        raise ImproperlyConfigured(
            'QA database target matches development/production DATABASE_URL. Refusing to start.'
        )

if _NON_QA_PGDATABASE and (
    (_NON_QA_PGHOST or 'localhost'),
    (_NON_QA_PGPORT or '5432'),
    _NON_QA_PGDATABASE,
) == (
    (qa_db_config.get('HOST') or 'localhost'),
    str(qa_db_config.get('PORT') or '5432'),
    qa_db_config.get('NAME') or '',
):
    raise ImproperlyConfigured(
        'QA database target matches development/production PGDATABASE. Refusing to start.'
    )

NON_QA_DATABASE_SNAPSHOT = {
    'DATABASE_URL': _NON_QA_DATABASE_URL,
    'PGDATABASE': _NON_QA_PGDATABASE,
    'PGHOST': _NON_QA_PGHOST,
    'PGPORT': _NON_QA_PGPORT,
}

DATABASES = {'default': qa_db_config}

# Isolated QA Email Backend (never sends real SMTP emails unless explicitly configured for QA)
EMAIL_BACKEND = os.environ.get(
    'QA_EMAIL_BACKEND',
    'django.core.mail.backends.console.EmailBackend',
).strip()
if os.environ.get('QA_EMAIL_FILE_PATH', '').strip():
    EMAIL_FILE_PATH = os.environ.get('QA_EMAIL_FILE_PATH', '').strip()
EMAIL_HOST = os.environ.get('QA_EMAIL_HOST', '').strip()
EMAIL_PORT = int(os.environ.get('QA_EMAIL_PORT', '587'))
EMAIL_HOST_USER = os.environ.get('QA_EMAIL_HOST_USER', '').strip()
EMAIL_HOST_PASSWORD = os.environ.get('QA_EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = os.environ.get('QA_EMAIL_USE_TLS', 'True').strip().lower() in {'1', 'true', 'yes', 'on'}
EMAIL_USE_SSL = os.environ.get('QA_EMAIL_USE_SSL', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
EMAIL_TIMEOUT = int(os.environ.get('QA_EMAIL_TIMEOUT', '10'))
DEFAULT_FROM_EMAIL = os.environ.get(
    'QA_DEFAULT_FROM_EMAIL',
    'VolunteerConnect QA <noreply-qa@volunteerconnect.local>',
).strip()
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# Isolated QA Google OAuth Configuration (never reuses dev/prod .env client secrets)
GOOGLE_OAUTH_CLIENT_ID = os.environ.get('QA_GOOGLE_OAUTH_CLIENT_ID', '').strip()
GOOGLE_OAUTH_CLIENT_SECRET = os.environ.get('QA_GOOGLE_OAUTH_CLIENT_SECRET', '').strip()
GOOGLE_OAUTH_REDIRECT_URI = os.environ.get('QA_GOOGLE_OAUTH_REDIRECT_URI', '').strip()
GOOGLE_OAUTH_ENABLED = (
    os.environ.get('QA_GOOGLE_OAUTH_ENABLED', '').strip().lower() in {'1', 'true', 'yes', 'on'}
    if os.environ.get('QA_GOOGLE_OAUTH_ENABLED') is not None
    else bool(GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET)
)

# Isolated QA Cloudflare Turnstile Configuration (never reuses dev/prod credentials)
TURNSTILE_ENABLED = (
    os.environ.get('QA_TURNSTILE_ENABLED', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
)
TURNSTILE_SITE_KEY = os.environ.get('QA_TURNSTILE_SITE_KEY', '').strip()
TURNSTILE_SECRET_KEY = os.environ.get('QA_TURNSTILE_SECRET_KEY', '').strip()
TURNSTILE_EXPECTED_HOSTNAME = os.environ.get('QA_TURNSTILE_EXPECTED_HOSTNAME', '').strip()
TURNSTILE_TIMEOUT_SECONDS = int(os.environ.get('QA_TURNSTILE_TIMEOUT_SECONDS', '5'))

# Isolated QA Two-Factor Authentication (Email OTP) Configuration (never reuses dev/prod secrets)
EMAIL_OTP_TTL_SECONDS = int(os.environ.get('QA_EMAIL_OTP_TTL_SECONDS', '600'))
EMAIL_OTP_RESEND_COOLDOWN_SECONDS = int(os.environ.get('QA_EMAIL_OTP_RESEND_COOLDOWN_SECONDS', '60'))
EMAIL_OTP_MAX_ISSUES_PER_HOUR = int(os.environ.get('QA_EMAIL_OTP_MAX_ISSUES_PER_HOUR', '6'))
EMAIL_OTP_MAX_ATTEMPTS = int(os.environ.get('QA_EMAIL_OTP_MAX_ATTEMPTS', '5'))
EMAIL_OTP_PEPPER = os.environ.get('QA_EMAIL_OTP_PEPPER', '').strip()
