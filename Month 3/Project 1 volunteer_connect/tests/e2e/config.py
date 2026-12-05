"""Environment-driven configuration for VolunteerConnect Playwright E2E tests."""
import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
E2E_ROOT = Path(__file__).resolve().parent
SCREENSHOTS_DIR = E2E_ROOT / 'screenshots'
REPORTS_DIR = E2E_ROOT / 'reports'

# Snapshot non-empty shell env vars before loading .env files so explicit shell
# overrides always win, while .env.qa's QA_USER_PASSWORD can supersede a stale
# .env.e2e E2E_USER_PASSWORD when neither was supplied by the caller's shell.
_SHELL_ENV_KEYS = frozenset(k for k, v in os.environ.items() if v)

# Load optional .env.qa / .env.e2e without overriding explicit shell env vars.
# Never loads production/dev .env secrets automatically.
for candidate in (PROJECT_ROOT / '.env.qa', PROJECT_ROOT / '.env.e2e'):
    if candidate.exists():
        load_dotenv(candidate, override=False)

ROLE_CREDENTIAL_DEFAULTS: dict[str, tuple[str, str, str]] = {
    'admin': ('E2E_ADMIN_USERNAME', 'qa_admin', 'E2E_ADMIN_PASSWORD'),
    'organizer': ('E2E_ORGANIZER_USERNAME', 'qa_organizer', 'E2E_ORGANIZER_PASSWORD'),
    'organizer_other': ('E2E_ORGANIZER_OTHER_USERNAME', 'qa_organizer_other', 'E2E_ORGANIZER_OTHER_PASSWORD'),
    'zone_lead': ('E2E_ZONE_LEAD_USERNAME', 'qa_lead_north', 'E2E_ZONE_LEAD_PASSWORD'),
    'zone_lead_south': ('E2E_ZONE_LEAD_SOUTH_USERNAME', 'qa_lead_south', 'E2E_ZONE_LEAD_SOUTH_PASSWORD'),
    'zone_lead_unassigned': (
        'E2E_ZONE_LEAD_UNASSIGNED_USERNAME',
        'qa_lead_unassigned',
        'E2E_ZONE_LEAD_UNASSIGNED_PASSWORD',
    ),
    'volunteer': ('E2E_VOLUNTEER_USERNAME', 'qa_vol_alex', 'E2E_VOLUNTEER_PASSWORD'),
    'volunteer_other': ('E2E_VOLUNTEER_OTHER_USERNAME', 'qa_vol_maya', 'E2E_VOLUNTEER_OTHER_PASSWORD'),
}


def get_base_url() -> str:
    """Return configured E2E target URL, defaulting to http://127.0.0.1:8000."""
    raw = (os.environ.get('E2E_BASE_URL') or '').strip()
    return (raw or 'http://127.0.0.1:8000').rstrip('/')


def get_role_credentials(role_key: str) -> tuple[str, str]:
    """Read credentials for a QA role key strictly from environment variables."""
    if role_key not in ROLE_CREDENTIAL_DEFAULTS:
        raise KeyError(f'Unknown E2E role key: {role_key!r}')

    user_env, default_username, pass_env = ROLE_CREDENTIAL_DEFAULTS[role_key]
    username = (os.environ.get(user_env) or default_username).strip()

    shared_password = (
        os.environ.get('E2E_USER_PASSWORD')
        if 'E2E_USER_PASSWORD' in _SHELL_ENV_KEYS
        else os.environ.get('QA_USER_PASSWORD') or os.environ.get('E2E_USER_PASSWORD')
    )
    password = os.environ.get(pass_env) or shared_password or ''

    if not password:
        raise RuntimeError(
            f'Missing E2E password for {role_key!r}. Set {pass_env}, E2E_USER_PASSWORD, '
            'or QA_USER_PASSWORD before running Playwright E2E tests.'
        )
    return username, password


def get_admin_credentials() -> tuple[str, str]:
    """Read Admin E2E credentials strictly from environment variables (no hardcoded passwords)."""
    return get_role_credentials('admin')
