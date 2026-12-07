"""Strict QA environment and PostgreSQL database safety guard."""
import os

import dj_database_url
from django.conf import settings
from django.core.management.base import CommandError
from django.db import connections


def _normalize_target(host: str | None, port: str | int | None, name: str | None) -> tuple[str, str, str]:
    return (
        (host or 'localhost').strip().lower(),
        str(port or '5432').strip(),
        (name or '').strip(),
    )


def _collect_forbidden_non_qa_targets() -> list[tuple[str, str, str]]:
    """Collect configured dev/prod database targets that QA tools must never touch."""
    targets: list[tuple[str, str, str]] = []

    snapshot = getattr(settings, 'NON_QA_DATABASE_SNAPSHOT', None) or {}
    env_urls = [
        snapshot.get('DATABASE_URL', ''),
        os.environ.get('DATABASE_URL', ''),
        os.environ.get('DEV_DATABASE_URL', ''),
        os.environ.get('PROD_DATABASE_URL', ''),
    ]
    for raw_url in env_urls:
        raw_url = (raw_url or '').strip()
        if raw_url:
            parsed = dj_database_url.parse(raw_url)
            targets.append(_normalize_target(parsed.get('HOST'), parsed.get('PORT'), parsed.get('NAME')))

    pg_db = (snapshot.get('PGDATABASE') or os.environ.get('PGDATABASE') or '').strip()
    if pg_db:
        pg_host = snapshot.get('PGHOST') or os.environ.get('PGHOST') or 'localhost'
        pg_port = snapshot.get('PGPORT') or os.environ.get('PGPORT') or '5432'
        targets.append(_normalize_target(pg_host, pg_port, pg_db))

    return targets


def assert_qa_database_safe(*, using: str = 'default') -> dict[str, str]:
    """Refuse execution unless all four QA isolation checks pass.

    Checks:
    1. ``VOLUNTEERCONNECT_ENV`` is explicitly set to ``QA``.
    2. Database backend is PostgreSQL.
    3. Connected database name matches configured ``QA_DB_NAME`` (default: ``volunteerconnect_qa``).
    4. Connected database target is not a configured development or production database
       (and never uses reserved system/prod names such as ``defaultdb``, ``postgres``, or ``volunteerconnect``).
    """
    env_marker = os.environ.get('VOLUNTEERCONNECT_ENV', '').strip().upper()
    if env_marker != 'QA':
        raise CommandError(
            'Refusing to run QA command: VOLUNTEERCONNECT_ENV must be explicitly set to "QA".'
        )

    conn = connections[using]
    db_cfg = conn.settings_dict
    engine = db_cfg.get('ENGINE', '')
    if conn.vendor != 'postgresql' or engine != 'django.db.backends.postgresql':
        raise CommandError(
            f'Refusing to run QA command: database backend must be PostgreSQL (got {engine!r}).'
        )

    expected_qa_name = os.environ.get('QA_DB_NAME', 'volunteerconnect_qa').strip()
    if not expected_qa_name:
        raise CommandError('Refusing to run QA command: QA_DB_NAME cannot be empty.')

    actual_name = (db_cfg.get('NAME') or '').strip()
    if actual_name != expected_qa_name:
        raise CommandError(
            f'Refusing to run QA command: connected database ({actual_name!r}) '
            f'does not match configured QA_DB_NAME ({expected_qa_name!r}).'
        )

    reserved_non_qa_names = {'defaultdb', 'postgres', 'template0', 'template1', 'volunteerconnect'}
    if actual_name.lower() in reserved_non_qa_names:
        raise CommandError(
            f'Refusing to run QA command: {actual_name!r} is a reserved non-QA database name.'
        )

    actual_target = _normalize_target(db_cfg.get('HOST'), db_cfg.get('PORT'), actual_name)
    forbidden_targets = _collect_forbidden_non_qa_targets()
    if actual_target in forbidden_targets:
        raise CommandError(
            f'Refusing to run QA command: connected database {actual_target[2]!r} on '
            f'{actual_target[0]}:{actual_target[1]} matches the development/production database.'
        )

    return {
        'env': env_marker,
        'engine': engine,
        'host': actual_target[0],
        'port': actual_target[1],
        'name': actual_name,
    }
