from __future__ import annotations

import os

import click
from dotenv import load_dotenv
from flask import Flask, jsonify
from sqlalchemy import func, select, text
from werkzeug.middleware.proxy_fix import ProxyFix

# Ensure environment variables from .env are loaded BEFORE importing BaseConfig
# so database and policy settings never evaluate against empty process defaults.
if "PYTEST_CURRENT_TEST" not in os.environ:
    load_dotenv()

from eventsync.api import admin_bp, auth_bp, invitations_bp, organizer_bp, participant_bp, sse_bp, volunteer_bp
from eventsync.auth.security import hash_password
from eventsync.config import (
    BaseConfig,
    assert_safe_database_url,
    is_production_environment,
    resolve_database_url,
    validate_production_config,
)
from eventsync.errors import register_error_handlers
from eventsync.extensions import cors, db, migrate
from eventsync.models import User, UserRole
from eventsync.models.types import utcnow
from eventsync.services.admin_service import bootstrap_initial_admin, promote_existing_initial_admin
from eventsync.services.outbox_service import dispatch_unpublished_outbox, start_pg_outbox_listener


def create_app(config_object: type[BaseConfig] | None = None) -> Flask:
    is_testing = bool(config_object and getattr(config_object, "TESTING", False))
    if not is_testing:
        load_dotenv()

    app = Flask(__name__)
    app.config.from_object(config_object or BaseConfig)

    if not is_testing and is_production_environment(app.config):
        app.config["DEBUG"] = False
        validate_production_config(app.config)

    expected_db_name = app.config.get("EXPECTED_DATABASE_NAME")
    if not app.config.get("SQLALCHEMY_DATABASE_URI"):
        app.config["SQLALCHEMY_DATABASE_URI"] = resolve_database_url(
            for_testing=is_testing,
            expected_database_name=expected_db_name,
            require_expected_in_production=not is_testing,
        )
    else:
        app.config["SQLALCHEMY_DATABASE_URI"] = assert_safe_database_url(
            str(app.config["SQLALCHEMY_DATABASE_URI"]),
            context_label="SQLALCHEMY_DATABASE_URI",
            expected_database_name=expected_db_name,
            allow_test_db=is_testing,
            require_expected_in_production=not is_testing,
        )

    engine_options = dict(app.config.get("SQLALCHEMY_ENGINE_OPTIONS") or {})
    if str(app.config["SQLALCHEMY_DATABASE_URI"]).lower().startswith("postgresql"):
        engine_options.setdefault("pool_pre_ping", True)
        engine_options.setdefault("pool_recycle", int(app.config.get("DB_POOL_RECYCLE_SECONDS") or 300))
        engine_options.setdefault("pool_size", int(app.config.get("DB_POOL_SIZE") or 5))
        engine_options.setdefault("max_overflow", int(app.config.get("DB_MAX_OVERFLOW") or 5))
        connect_args = dict(engine_options.get("connect_args") or {})
        connect_args.setdefault("connect_timeout", int(app.config.get("DB_CONNECT_TIMEOUT_SECONDS") or 10))
        if not is_testing:
            connect_args.setdefault("keepalives", 1)
            connect_args.setdefault("keepalives_idle", 30)
            connect_args.setdefault("keepalives_interval", 10)
            connect_args.setdefault("keepalives_count", 5)
            stmt_timeout_ms = int(app.config.get("DB_STATEMENT_TIMEOUT_MS") or 15000)
            lock_timeout_ms = int(app.config.get("DB_LOCK_TIMEOUT_MS") or 5000)
            pg_opts: list[str] = []
            if lock_timeout_ms > 0:
                pg_opts.append(f"-c lock_timeout={lock_timeout_ms}")
            if stmt_timeout_ms > 0:
                pg_opts.append(f"-c statement_timeout={stmt_timeout_ms}")
            if pg_opts:
                connect_args.setdefault("options", " ".join(pg_opts))
        engine_options["connect_args"] = connect_args
    else:
        engine_options.pop("pool_size", None)
        engine_options.pop("max_overflow", None)
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = engine_options

    proxy_hops = int(app.config.get("TRUSTED_PROXY_COUNT") or 0)
    if not is_testing and proxy_hops > 0:
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=proxy_hops,
            x_proto=proxy_hops,
            x_host=proxy_hops,
        )

    db.init_app(app)
    migrate.init_app(app, db)
    cors.init_app(
        app,
        resources={r"/api/*": {"origins": app.config["CORS_ALLOWED_ORIGINS"]}},
        supports_credentials=True,
    )

    register_error_handlers(app)

    app.register_blueprint(auth_bp)
    app.register_blueprint(invitations_bp)
    app.register_blueprint(participant_bp)
    app.register_blueprint(volunteer_bp)
    app.register_blueprint(organizer_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(sse_bp)

    @app.get("/api/v1/health")
    def health():
        with db.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return jsonify({"status": "ok"}), 200

    _register_cli(app)
    start_pg_outbox_listener(app)
    return app


def _register_cli(app: Flask) -> None:
    @app.cli.command("bootstrap-admin")
    @click.option("--email", required=True, help="Administrator email address.")
    @click.option("--full-name", required=True, help="Administrator full name.")
    def bootstrap_admin(email: str, full_name: str) -> None:
        """One-time atomic initial Administrator bootstrap command.

        Reads password from EVENTSYNC_BOOTSTRAP_ADMIN_PASSWORD or hidden interactive prompt.
        Never accepts --password via CLI flags to prevent command-history exposure.
        """
        password = os.getenv("EVENTSYNC_BOOTSTRAP_ADMIN_PASSWORD", "")
        if not password:
            password = click.prompt(
                "Administrator password (min 12 chars)",
                hide_input=True,
                confirmation_prompt=True,
            )
        try:
            result = bootstrap_initial_admin(email=email, password=password, full_name=full_name)
        except Exception as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Administrator ready: id={result['id']}, email={result['email']}")

    @app.cli.command("promote-existing-admin")
    @click.option("--email", required=True, help="Existing active verified account email address.")
    def promote_existing_admin(email: str) -> None:
        """One-time atomic promotion of an existing verified active account to Administrator.

        Prompts interactively for the account's current password with hidden terminal input
        to verify ownership without modifying the password or accepting CLI password flags.
        """
        password = click.prompt("Existing account password", hide_input=True)
        required_db = (
            None
            if app.config.get("TESTING")
            else (app.config.get("EXPECTED_DATABASE_NAME") or "eventsync")
        )
        try:
            result = promote_existing_initial_admin(
                email=email,
                password=password,
                required_pg_database=required_db,
            )
        except Exception as exc:
            raise click.ClickException(str(exc)) from exc
        roles_str = ", ".join(result["active_roles"])
        click.echo(f"Administrator promoted: id={result['id']}, email={result['email']}, active_roles=[{roles_str}]")

    @app.cli.command("bootstrap-organizer")
    @click.option("--email", required=True)
    @click.option("--password", required=True)
    @click.option("--full-name", required=True)
    def bootstrap_organizer(email: str, password: str, full_name: str) -> None:
        """Provision a preconfigured Event Organizer account."""
        normalized = email.strip().lower()
        user = db.session.scalar(select(User).where(func.lower(User.email) == normalized))
        if user is None:
            now = utcnow()
            user = User(
                email=normalized,
                password_hash=hash_password(password),
                full_name=full_name.strip(),
                is_active=True,
                suspended_at=None,
                email_verified_at=now,
                verification_source="admin_bootstrap",
            )
            db.session.add(user)
            db.session.flush()
        has_role = db.session.scalar(
            select(UserRole.id).where(
                UserRole.user_id == user.id,
                UserRole.role == "organizer",
                UserRole.is_active.is_(True),
            )
        )
        if has_role is None:
            db.session.add(UserRole(user_id=user.id, role="organizer", is_active=True, assigned_by=None))
        db.session.commit()
        click.echo(f"Organizer ready: id={user.id}, email={user.email}")

    @app.cli.command("outbox-relay")
    def outbox_relay() -> None:
        """Run standalone outbox relay loop for multi-worker deployments."""
        import time

        interval = float(app.config.get("OUTBOX_POLL_INTERVAL_SECONDS", 0.5))
        click.echo("Starting EventSync outbox relay...")
        while True:
            try:
                dispatch_unpublished_outbox(limit=100)
            finally:
                db.session.remove()
            time.sleep(interval)
