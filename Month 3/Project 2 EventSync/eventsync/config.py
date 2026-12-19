from __future__ import annotations

import os
import urllib.parse
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

_INSECURE_SECRET_KEYS = {
    "",
    "dev-insecure-change-in-production",
    "replace-with-a-64-char-random-secret-key",
}
_PROHIBITED_APP_DATABASES = {"defaultdb", "eventsync_test"}
_VALID_SAMESITE_VALUES = {"Lax", "Strict", "None"}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int | None) -> int | None:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def is_production_environment(config: Mapping[str, Any] | None = None) -> bool:
    """Return True when runtime configuration targets production."""
    raw = (
        config.get("FLASK_ENV")
        if config is not None and config.get("FLASK_ENV") is not None
        else os.getenv("FLASK_ENV", "development")
    )
    return str(raw).strip().lower() == "production"


def normalize_database_url(url: str) -> str:
    """Normalize legacy postgres:// URLs to SQLAlchemy postgresql+psycopg2:// URLs."""
    cleaned = (url or "").strip()
    if cleaned.lower().startswith("postgres://"):
        return "postgresql+psycopg2://" + cleaned[len("postgres://"):]
    return cleaned


def _parse_postgresql_database_name(url: str) -> str:
    """Extract database name from a SQLAlchemy PostgreSQL URI regardless of driver suffix."""
    scheme_sep = url.find("://")
    if scheme_sep == -1:
        return ""
    parsed = urllib.parse.urlparse("postgresql://" + url[scheme_sep + 3 :])
    return parsed.path.lstrip("/")


def assert_safe_database_url(
    url: str,
    *,
    context_label: str = "DATABASE_URL",
    expected_database_name: str | None = None,
    allow_test_db: bool = False,
    require_expected_in_production: bool = False,
) -> str:
    """Validate database URI target without leaking credentials and enforce strict DB isolation."""
    cleaned = normalize_database_url(url)
    if not cleaned:
        raise RuntimeError(
            f"{context_label} environment variable is required. "
            "Refusing to fall back silently to a default local database."
        )

    if cleaned.lower().startswith("postgresql"):
        db_name = _parse_postgresql_database_name(cleaned)
        if not db_name:
            raise RuntimeError(
                f"SAFETY GUARD: Refusing {context_label} with an empty PostgreSQL database name."
            )
        if db_name == "defaultdb":
            raise RuntimeError(
                f"SAFETY GUARD: Refusing {context_label} targeting prohibited database 'defaultdb'. "
                "VolunteerConnect's 'defaultdb' must never be accessed by EventSync."
            )

        if allow_test_db:
            if db_name != "eventsync_test":
                raise RuntimeError(
                    f"SAFETY GUARD: Refusing {context_label} targeting database '{db_name}'; "
                    "automated PostgreSQL tests must target 'eventsync_test' only."
                )
            return cleaned

        if db_name == "eventsync_test":
            raise RuntimeError(
                f"SAFETY GUARD: Refusing {context_label} targeting 'eventsync_test' outside test execution."
            )

        raw_expected = (
            expected_database_name
            if expected_database_name is not None
            else os.getenv("EXPECTED_DATABASE_NAME", "")
        )
        expected = (raw_expected or "").strip()

        if require_expected_in_production and is_production_environment() and not expected:
            raise RuntimeError(
                "SAFETY GUARD: EXPECTED_DATABASE_NAME environment variable is required in production "
                "to ensure an explicit dedicated database target."
            )

        if expected:
            if expected in _PROHIBITED_APP_DATABASES:
                raise RuntimeError(
                    f"SAFETY GUARD: EXPECTED_DATABASE_NAME cannot be set to prohibited database '{expected}'."
                )
            if db_name != expected:
                raise RuntimeError(
                    f"SAFETY GUARD: Refusing {context_label} targeting database '{db_name}'; "
                    f"EXPECTED_DATABASE_NAME requires '{expected}'."
                )
    return cleaned


def resolve_database_url(
    *,
    for_testing: bool = False,
    expected_database_name: str | None = None,
    require_expected_in_production: bool = False,
) -> str:
    """Evaluate database URL after environment/dotenv loading."""
    if for_testing:
        test_url = os.getenv("TEST_DATABASE_URL", "").strip()
        if test_url:
            return assert_safe_database_url(
                test_url,
                context_label="TEST_DATABASE_URL",
                allow_test_db=True,
            )
        return "sqlite:///:memory:"
    return assert_safe_database_url(
        os.getenv("DATABASE_URL", ""),
        context_label="DATABASE_URL",
        expected_database_name=expected_database_name,
        allow_test_db=False,
        require_expected_in_production=require_expected_in_production,
    )


def validate_production_config(config: Mapping[str, Any]) -> None:
    """Enforce production security invariants before serving requests."""
    if not is_production_environment(config):
        return

    if bool(config.get("DEBUG", False)):
        raise RuntimeError("SECURITY GUARD: DEBUG mode must remain disabled in production.")

    secret = str(config.get("SECRET_KEY") or "").strip()
    if secret in _INSECURE_SECRET_KEYS or len(secret) < 32:
        raise RuntimeError(
            "SECURITY GUARD: Production requires a strong SECRET_KEY (at least 32 characters, not a default placeholder)."
        )

    expected_db = str(config.get("EXPECTED_DATABASE_NAME") or "").strip()
    if not expected_db or expected_db in _PROHIBITED_APP_DATABASES:
        raise RuntimeError(
            "SAFETY GUARD: EXPECTED_DATABASE_NAME must be explicitly configured to a dedicated non-test database in production."
        )

    if not bool(config.get("SESSION_COOKIE_HTTPONLY", True)):
        raise RuntimeError("SECURITY GUARD: SESSION_COOKIE_HTTPONLY must be true in production.")

    if not bool(config.get("SESSION_COOKIE_SECURE", False)):
        raise RuntimeError("SECURITY GUARD: SESSION_COOKIE_SECURE must be true in production.")

    samesite = str(config.get("SESSION_COOKIE_SAMESITE") or "").strip()
    if samesite not in _VALID_SAMESITE_VALUES:
        raise RuntimeError(
            f"SECURITY GUARD: Invalid SESSION_COOKIE_SAMESITE '{samesite}'. Expected one of Lax, Strict, or None."
        )

    origins = config.get("CORS_ALLOWED_ORIGINS") or []
    if not origins or any(str(origin).strip() == "*" for origin in origins):
        raise RuntimeError(
            "SECURITY GUARD: CORS_ALLOWED_ORIGINS must contain explicit frontend origin(s) without '*' in production."
        )


class BaseConfig:
    """Base application configuration including explicit configurable policy settings."""

    FLASK_ENV = os.getenv("FLASK_ENV", "development").strip().lower() or "development"
    DEBUG = False

    SECRET_KEY = os.getenv("SECRET_KEY", "dev-insecure-change-in-production")
    EXPECTED_DATABASE_NAME = os.getenv("EXPECTED_DATABASE_NAME", "").strip() or None
    SQLALCHEMY_DATABASE_URI: str | None = None
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    DB_POOL_SIZE = _env_int("DB_POOL_SIZE", 5) or 5
    DB_MAX_OVERFLOW = _env_int("DB_MAX_OVERFLOW", 5) or 5
    DB_POOL_RECYCLE_SECONDS = _env_int("DB_POOL_RECYCLE_SECONDS", 300) or 300
    DB_CONNECT_TIMEOUT_SECONDS = _env_int("DB_CONNECT_TIMEOUT_SECONDS", 10) or 10
    DB_STATEMENT_TIMEOUT_MS = _env_int("DB_STATEMENT_TIMEOUT_MS", 15000) or 15000
    DB_LOCK_TIMEOUT_MS = _env_int("DB_LOCK_TIMEOUT_MS", 5000) or 5000
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": DB_POOL_RECYCLE_SECONDS,
    }

    # Cookie-based browser session & CSRF configuration
    SESSION_COOKIE_NAME = "eventsync_session"
    SESSION_COOKIE_HTTPONLY = _env_bool("SESSION_COOKIE_HTTPONLY", True)
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", FLASK_ENV == "production")
    SESSION_COOKIE_SAMESITE = os.getenv("SESSION_COOKIE_SAMESITE", "Lax").strip() or "Lax"
    SESSION_COOKIE_DOMAIN = os.getenv("SESSION_COOKIE_DOMAIN", "").strip() or None
    PERMANENT_SESSION_LIFETIME = timedelta(hours=12)

    TRUSTED_PROXY_COUNT = _env_int("TRUSTED_PROXY_COUNT", 1) or 0

    CSRF_COOKIE_NAME = "eventsync_csrf"
    CSRF_HEADER_NAME = "X-CSRF-Token"
    CSRF_ENFORCED = _env_bool("CSRF_ENFORCED", True)

    CORS_ALLOWED_ORIGINS = [
        o.strip().rstrip("/")
        for o in os.getenv(
            "CORS_ALLOWED_ORIGINS",
            "http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173,http://127.0.0.1:5173",
        ).split(",")
        if o.strip()
    ]

    # Configurable policy settings
    CHECKIN_TOKEN_TTL_SECONDS = _env_int("CHECKIN_TOKEN_TTL_SECONDS", 900)
    CHECKIN_WINDOW_OPEN_MINUTES_BEFORE = _env_int("CHECKIN_WINDOW_OPEN_MINUTES_BEFORE", 30)
    CHECKIN_WINDOW_CLOSE_MINUTES_AFTER = _env_int("CHECKIN_WINDOW_CLOSE_MINUTES_AFTER", 0)
    ALLOW_TOKEN_REFRESH_BEFORE_CHECKIN_WINDOW = _env_bool("ALLOW_TOKEN_REFRESH_BEFORE_CHECKIN_WINDOW", True)
    VOLUNTEER_INVITE_TTL_HOURS = _env_int("VOLUNTEER_INVITE_TTL_HOURS", 72)
    ROLE_INVITE_TTL_HOURS = _env_int("ROLE_INVITE_TTL_HOURS", _env_int("VOLUNTEER_INVITE_TTL_HOURS", 72))
    ACTIVATION_TOKEN_TTL_HOURS = _env_int("ACTIVATION_TOKEN_TTL_HOURS", 24)
    ACTIVATION_RESEND_COOLDOWN_SECONDS = _env_int("ACTIVATION_RESEND_COOLDOWN_SECONDS", 60)
    PASSWORD_RESET_TOKEN_TTL_MINUTES = _env_int("PASSWORD_RESET_TOKEN_TTL_MINUTES", 60) or 60
    PASSWORD_RESET_COOLDOWN_SECONDS = _env_int("PASSWORD_RESET_COOLDOWN_SECONDS", 60)
    CORRECTION_WINDOW_HOURS_AFTER_SESSION = _env_int("CORRECTION_WINDOW_HOURS_AFTER_SESSION", None)
    VOLUNTEER_SSE_MASK_EMAIL = _env_bool("VOLUNTEER_SSE_MASK_EMAIL", True)
    EVENT_CANCELLATION_MODE = os.getenv("EVENT_CANCELLATION_MODE", "require_sessions_cancelled")

    # Frontend link & Brevo transactional email configuration
    FRONTEND_BASE_URL = os.getenv("FRONTEND_BASE_URL", "http://localhost:5173")
    BREVO_API_KEY = os.getenv("BREVO_API_KEY", "").strip() or None
    BREVO_SENDER_EMAIL = os.getenv("BREVO_SENDER_EMAIL", "").strip() or None
    BREVO_SENDER_NAME = os.getenv("BREVO_SENDER_NAME", "EventSync").strip() or "EventSync"
    BREVO_API_URL = os.getenv("BREVO_API_URL", "https://api.brevo.com/v3/smtp/email").strip()
    BREVO_TIMEOUT_SECONDS = _env_float("BREVO_TIMEOUT_SECONDS", 10.0)
    BREVO_MAX_RETRIES = _env_int("BREVO_MAX_RETRIES", 2) or 0
    BREVO_RETRY_BACKOFF_SECONDS = _env_float("BREVO_RETRY_BACKOFF_SECONDS", 0.5)

    # Transaction deadlock/serialization retry settings
    DB_LOCK_MAX_RETRIES = _env_int("DB_LOCK_MAX_RETRIES", 3) or 3
    DB_LOCK_RETRY_BASE_MS = _env_int("DB_LOCK_RETRY_BASE_MS", 25) or 25

    # SSE / Outbox settings
    OUTBOX_POLL_INTERVAL_SECONDS = _env_float("OUTBOX_POLL_INTERVAL_SECONDS", 0.5)
    SSE_HEARTBEAT_SECONDS = _env_int("SSE_HEARTBEAT_SECONDS", 15) or 15
    SSE_RETRY_MS = _env_int("SSE_RETRY_MS", 3000) or 3000
    REDIS_URL = os.getenv("REDIS_URL", "") or None


class TestingConfig(BaseConfig):
    """Testing configuration."""

    FLASK_ENV = "testing"
    DEBUG = False
    TESTING = True
    EXPECTED_DATABASE_NAME = None
    WTF_CSRF_ENABLED = False
    CSRF_ENFORCED = True
    SESSION_COOKIE_SECURE = False
    SESSION_COOKIE_SAMESITE = "Lax"
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    SQLALCHEMY_DATABASE_URI = os.getenv("TEST_DATABASE_URL", "sqlite:///:memory:")
