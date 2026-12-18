from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from dotenv import load_dotenv
from sqlalchemy import engine_from_config, pool

if "PYTEST_CURRENT_TEST" not in os.environ:
    load_dotenv()

from eventsync.config import assert_safe_database_url
from eventsync.extensions import db
import eventsync.models  # noqa: F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

test_conn_url = config.attributes.get("connection_url")
is_test_alembic = bool(test_conn_url) and str(test_conn_url).strip() == os.getenv("TEST_DATABASE_URL", "").strip()
db_url = test_conn_url or os.getenv("DATABASE_URL")
resolved_url = assert_safe_database_url(
    db_url or "",
    context_label="TEST_DATABASE_URL / Alembic connection_url" if is_test_alembic else "DATABASE_URL / Alembic connection_url",
    allow_test_db=is_test_alembic,
    require_expected_in_production=not is_test_alembic,
)
config.set_main_option("sqlalchemy.url", resolved_url)

target_metadata = db.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
