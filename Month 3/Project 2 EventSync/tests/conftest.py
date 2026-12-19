from __future__ import annotations

import os
import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event, text

from eventsync import create_app
from eventsync.auth.security import hash_password
from eventsync.config import TestingConfig
from eventsync.extensions import db
from eventsync.models import User, UserRole

_EVENTSYNC_DATA_TABLES = (
    "outbox_events",
    "audit_logs",
    "checkins",
    "correction_requests",
    "checkin_tokens",
    "volunteer_assignments",
    "role_invitations",
    "volunteer_invitations",
    "registrations",
    "sessions",
    "events",
    "password_reset_tokens",
    "account_activation_tokens",
    "user_roles",
    "users",
)
_EVENTSYNC_ALLOWED_PUBLIC_TABLES = set(_EVENTSYNC_DATA_TABLES) | {"alembic_version"}


def _parse_pg_target(url: str) -> tuple[str, int, str]:
    parsed = urllib.parse.urlparse(url.replace("+psycopg2", ""))
    return (parsed.hostname or "").lower(), (parsed.port or 5432), parsed.path.lstrip("/")


def _get_pg_test_url() -> str | None:
    url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not url.startswith("postgresql"):
        return None
    test_host, test_port, db_name = _parse_pg_target(url)
    parsed_user = (urllib.parse.urlparse(url.replace("+psycopg2", "")).username or "").lower()
    if "prod" in parsed_user:
        raise RuntimeError(
            "SAFETY GUARD: Refusing PostgreSQL tests with production database credentials."
        )
    if db_name != "eventsync_test":
        raise RuntimeError(
            f"SAFETY GUARD: Refusing destructive PostgreSQL tests against database '{db_name}'. "
            "TEST_DATABASE_URL must target the dedicated 'eventsync_test' database."
        )
    dev_url = os.getenv("DATABASE_URL", "").strip()
    if dev_url.startswith("postgresql"):
        if _parse_pg_target(dev_url) == (test_host, test_port, db_name):
            raise RuntimeError(
                "SAFETY GUARD: TEST_DATABASE_URL matches active DATABASE_URL target. "
                "Refusing to run destructive test suite against primary DATABASE_URL."
            )
    return url


def _assert_pg_connection_is_isolated(conn) -> set[str]:
    """Verify at SQL connection level that target DB is eventsync_test with no foreign tables."""
    current_db = conn.execute(text("SELECT current_database()")).scalar_one()
    if current_db != "eventsync_test":
        raise RuntimeError(
            f"SAFETY GUARD: Active PostgreSQL connection is '{current_db}', expected 'eventsync_test'."
        )
    existing_tables = {
        row[0]
        for row in conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).all()
    }
    foreign_tables = existing_tables - _EVENTSYNC_ALLOWED_PUBLIC_TABLES
    if foreign_tables:
        raise RuntimeError(
            "SAFETY GUARD: Unrecognized non-EventSync tables detected in public schema: "
            f"{sorted(foreign_tables)}. Aborting destructive cleanup."
        )
    return existing_tables


def _truncate_eventsync_test_tables(conn) -> None:
    """Safely truncate EventSync tables only after verifying live isolation."""
    existing_tables = _assert_pg_connection_is_isolated(conn)
    to_truncate = [tbl for tbl in _EVENTSYNC_DATA_TABLES if tbl in existing_tables]
    if to_truncate:
        joined = ", ".join(to_truncate)
        conn.execute(text(f"TRUNCATE TABLE {joined} RESTART IDENTITY CASCADE"))


def _safe_cleanup_pg_engine(pg_url: str) -> None:
    engine = create_engine(pg_url)
    try:
        with engine.begin() as conn:
            _truncate_eventsync_test_tables(conn)
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def _pg_migrated_once():
    pg_url = _get_pg_test_url()
    if not pg_url:
        yield None
        return

    from alembic import command
    from alembic.config import Config

    alembic_cfg = Config("alembic.ini")
    alembic_cfg.attributes["connection_url"] = pg_url
    alembic_cfg.set_main_option("sqlalchemy.url", pg_url)
    _safe_cleanup_pg_engine(pg_url)
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")
    yield pg_url
    # Clear committed test rows strictly inside verified eventsync_test before schema downgrade
    _safe_cleanup_pg_engine(pg_url)
    command.downgrade(alembic_cfg, "base")


@pytest.fixture()
def app(tmp_path, _pg_migrated_once):
    pg_url = _pg_migrated_once

    class LocalTestConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = pg_url or f"sqlite:///{tmp_path / 'test.db'}"
        CHECKIN_TOKEN_TTL_SECONDS = 900
        CHECKIN_WINDOW_OPEN_MINUTES_BEFORE = 60
        CHECKIN_WINDOW_CLOSE_MINUTES_AFTER = 60
        ALLOW_TOKEN_REFRESH_BEFORE_CHECKIN_WINDOW = True
        VOLUNTEER_INVITE_TTL_HOURS = 72
        CORRECTION_WINDOW_HOURS_AFTER_SESSION = None

    application = create_app(LocalTestConfig)

    with application.app_context():
        if pg_url:
            with db.engine.begin() as conn:
                _truncate_eventsync_test_tables(conn)
            yield application
            db.session.remove()
            db.engine.dispose()
        else:
            @event.listens_for(db.engine, "connect")
            def _set_sqlite_pragma(dbapi_connection, connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

            db.create_all()
            yield application
            db.session.remove()
            db.engine.dispose()


@pytest.fixture()
def client(app):
    return app.test_client()


def get_csrf(client) -> str:
    res = client.get("/api/v1/auth/csrf")
    assert res.status_code == 200
    return res.get_json()["csrf_token"]


def create_user_with_roles(
    email: str,
    full_name: str,
    password: str,
    roles: list[str],
    *,
    verified: bool = True,
    is_active: bool = True,
) -> User:
    now = datetime.now(timezone.utc)
    user = User(
        email=email.lower(),
        password_hash=hash_password(password),
        full_name=full_name,
        is_active=is_active,
        suspended_at=None if is_active else now,
        email_verified_at=now if verified else None,
        verification_source="email_token" if verified else None,
    )
    db.session.add(user)
    db.session.flush()
    for r in roles:
        db.session.add(UserRole(user_id=user.id, role=r, is_active=True))
    db.session.commit()
    return user


def login_as(client, email: str, password: str = "Password123!") -> tuple[dict, str]:
    csrf = get_csrf(client)
    res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers={"X-CSRF-Token": csrf},
    )
    assert res.status_code == 200, res.get_json()
    data = res.get_json()
    return data, data["csrf_token"]


def future_window(offset_minutes: int = 10, duration_minutes: int = 60, cancel_before_start_minutes: int = 5):
    now = datetime.now(timezone.utc)
    starts = now + timedelta(minutes=offset_minutes)
    ends = starts + timedelta(minutes=duration_minutes)
    cancel_dl = starts - timedelta(minutes=cancel_before_start_minutes)
    return starts, ends, cancel_dl


@pytest.fixture()
def synthetic_dataset(app):
    """Provide a deterministic, isolated synthetic EventSync dataset and verify cleanup."""
    from tests.synthetic_fixtures import cleanup_synthetic_dataset, seed_synthetic_dataset

    dataset = seed_synthetic_dataset()
    yield dataset
    cleanup_synthetic_dataset()