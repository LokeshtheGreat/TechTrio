"""Initial EventSync V2.2 12-table PostgreSQL schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-16
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def _pk_type():
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    # 1. users
    op.create_table(
        "users",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("full_name", sa.String(length=150), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("uq_users_email_lower", "users", [sa.text("LOWER(email)")], unique=True)

    # 2. user_roles
    op.create_table(
        "user_roles",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("user_id", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("assigned_by", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('participant', 'volunteer', 'organizer')", name="chk_user_roles_role"),
        sa.CheckConstraint(
            "(is_active = true AND revoked_at IS NULL) OR (is_active = false AND revoked_at IS NOT NULL)",
            name="chk_user_roles_active_revoked",
        ),
    )
    op.create_index(
        "uq_active_user_role",
        "user_roles",
        ["user_id", "role"],
        unique=True,
        postgresql_where=sa.text("is_active = true"),
        sqlite_where=sa.text("is_active = 1"),
    )
    op.create_index(
        "idx_user_roles_user_active",
        "user_roles",
        ["user_id"],
        postgresql_where=sa.text("is_active = true"),
        sqlite_where=sa.text("is_active = 1"),
    )

    # 3. events
    op.create_table(
        "events",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("organizer_id", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="draft"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('draft', 'published', 'cancelled', 'completed')", name="chk_events_status"),
    )
    op.create_index("idx_events_organizer", "events", ["organizer_id"])

    # 4. sessions
    op.create_table(
        "sessions",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("event_id", _pk_type(), sa.ForeignKey("events.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("venue", sa.String(length=200), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column("cancellation_deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="scheduled"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("capacity > 0", name="chk_sessions_capacity"),
        sa.CheckConstraint("ends_at > starts_at", name="chk_sessions_time_window"),
        sa.CheckConstraint("cancellation_deadline <= starts_at", name="chk_sessions_cancel_deadline"),
        sa.CheckConstraint("status IN ('scheduled', 'ongoing', 'completed', 'cancelled')", name="chk_sessions_status"),
    )
    op.create_index("idx_sessions_event_time", "sessions", ["event_id", "starts_at", "ends_at"])

    # 5. registrations
    op.create_table(
        "registrations",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("registration_code", sa.String(length=32), nullable=False, unique=True),
        sa.Column("participant_id", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("session_id", _pk_type(), sa.ForeignKey("sessions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="confirmed"),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('confirmed', 'cancelled')", name="chk_registrations_status"),
        sa.CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL) OR (status = 'confirmed' AND cancelled_at IS NULL)",
            name="chk_registrations_cancel_ts",
        ),
    )
    op.create_index(
        "uq_active_registration_per_session",
        "registrations",
        ["participant_id", "session_id"],
        unique=True,
        postgresql_where=sa.text("status = 'confirmed'"),
        sqlite_where=sa.text("status = 'confirmed'"),
    )
    op.create_index(
        "idx_registrations_session_confirmed",
        "registrations",
        ["session_id"],
        postgresql_where=sa.text("status = 'confirmed'"),
        sqlite_where=sa.text("status = 'confirmed'"),
    )
    op.create_index(
        "idx_registrations_participant_confirmed",
        "registrations",
        ["participant_id"],
        postgresql_where=sa.text("status = 'confirmed'"),
        sqlite_where=sa.text("status = 'confirmed'"),
    )

    # 6. volunteer_invitations
    op.create_table(
        "volunteer_invitations",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("invited_by", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_user_id", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('pending', 'accepted', 'revoked', 'expired')", name="chk_volunteer_invites_status"),
        sa.CheckConstraint("expires_at > created_at", name="chk_volunteer_invites_expiry"),
        sa.CheckConstraint(
            "(status = 'accepted' AND accepted_user_id IS NOT NULL AND accepted_at IS NOT NULL AND revoked_at IS NULL) OR "
            "(status = 'revoked' AND revoked_at IS NOT NULL AND accepted_at IS NULL) OR "
            "(status IN ('pending', 'expired') AND accepted_at IS NULL AND revoked_at IS NULL)",
            name="chk_volunteer_invites_state",
        ),
    )
    op.create_index(
        "uq_pending_invite_email_lower",
        "volunteer_invitations",
        [sa.text("LOWER(email)")],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "idx_volunteer_invites_accepted_user",
        "volunteer_invitations",
        ["accepted_user_id"],
        postgresql_where=sa.text("accepted_user_id IS NOT NULL"),
        sqlite_where=sa.text("accepted_user_id IS NOT NULL"),
    )

    # 7. volunteer_assignments
    op.create_table(
        "volunteer_assignments",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("volunteer_id", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("session_id", _pk_type(), sa.ForeignKey("sessions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("assigned_by", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(is_active = true AND revoked_at IS NULL) OR (is_active = false AND revoked_at IS NOT NULL)",
            name="chk_volunteer_assignments_state",
        ),
    )
    op.create_index(
        "uq_active_volunteer_assignment",
        "volunteer_assignments",
        ["volunteer_id", "session_id"],
        unique=True,
        postgresql_where=sa.text("is_active = true"),
        sqlite_where=sa.text("is_active = 1"),
    )
    op.create_index(
        "idx_volunteer_assignments_session_active",
        "volunteer_assignments",
        ["session_id"],
        postgresql_where=sa.text("is_active = true"),
        sqlite_where=sa.text("is_active = 1"),
    )

    # 8. checkin_tokens
    op.create_table(
        "checkin_tokens",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("registration_id", _pk_type(), sa.ForeignKey("registrations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoke_reason", sa.String(length=40), nullable=True),
        sa.UniqueConstraint("id", "registration_id", name="uq_checkin_tokens_id_registration"),
        sa.CheckConstraint("expires_at > issued_at", name="chk_checkin_tokens_expiry"),
        sa.CheckConstraint("NOT (used_at IS NOT NULL AND revoked_at IS NOT NULL)", name="chk_checkin_tokens_used_xor_revoked"),
        sa.CheckConstraint(
            "revoke_reason IS NULL OR revoke_reason IN ('registration_cancelled', 'superseded', 'manual_revoke')",
            name="chk_checkin_tokens_reason_enum",
        ),
        sa.CheckConstraint(
            "(revoked_at IS NULL AND revoke_reason IS NULL) OR (revoked_at IS NOT NULL AND revoke_reason IS NOT NULL)",
            name="chk_checkin_tokens_revoke_reason",
        ),
    )
    op.create_index("idx_checkin_tokens_registration", "checkin_tokens", ["registration_id"])
    op.create_index(
        "idx_checkin_tokens_active_lookup",
        "checkin_tokens",
        ["registration_id", "expires_at"],
        postgresql_where=sa.text("used_at IS NULL AND revoked_at IS NULL"),
        sqlite_where=sa.text("used_at IS NULL AND revoked_at IS NULL"),
    )

    # 9. checkins (correction FKs added after correction_requests)
    op.create_table(
        "checkins",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("registration_id", _pk_type(), sa.ForeignKey("registrations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("checked_in_by", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("checkin_token_id", _pk_type(), nullable=True, unique=True),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("checked_in_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_by_correction_id", _pk_type(), nullable=True, unique=True),
        sa.Column("reversed_by_correction_id", _pk_type(), nullable=True, unique=True),
        sa.UniqueConstraint("id", "registration_id", name="uq_checkins_id_registration"),
        sa.ForeignKeyConstraint(
            ["checkin_token_id", "registration_id"],
            ["checkin_tokens.id", "checkin_tokens.registration_id"],
            name="fk_checkins_token_matches_reg",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("source IN ('volunteer_scan', 'correction')", name="chk_checkins_source"),
    )
    op.create_index(
        "uq_active_checkin_per_registration",
        "checkins",
        ["registration_id"],
        unique=True,
        postgresql_where=sa.text("is_active = true"),
        sqlite_where=sa.text("is_active = 1"),
    )
    op.create_index(
        "idx_checkins_registration_active",
        "checkins",
        ["registration_id"],
        postgresql_where=sa.text("is_active = true"),
        sqlite_where=sa.text("is_active = 1"),
    )

    # 10. correction_requests
    op.create_table(
        "correction_requests",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("registration_id", _pk_type(), sa.ForeignKey("registrations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("target_checkin_id", _pk_type(), nullable=True),
        sa.Column("correction_type", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("requested_by", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("is_direct", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("reviewed_by", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.UniqueConstraint("id", "registration_id", name="uq_correction_requests_id_registration"),
        sa.ForeignKeyConstraint(
            ["target_checkin_id", "registration_id"],
            ["checkins.id", "checkins.registration_id"],
            name="fk_correction_target_checkin_matches_reg",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("correction_type IN ('mark_present', 'mark_absent')", name="chk_correction_type"),
        sa.CheckConstraint("LENGTH(TRIM(reason)) > 0", name="chk_correction_reason_nonempty"),
        sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="chk_correction_status"),
        sa.CheckConstraint(
            "(correction_type = 'mark_absent' AND target_checkin_id IS NOT NULL) OR "
            "(correction_type = 'mark_present' AND target_checkin_id IS NULL)",
            name="chk_correction_type_target",
        ),
        sa.CheckConstraint(
            "(status = 'pending' AND reviewed_by IS NULL AND reviewed_at IS NULL AND is_direct = false) OR "
            "(status IN ('approved', 'rejected') AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)",
            name="chk_correction_review_state",
        ),
        sa.CheckConstraint(
            "(is_direct = false) OR (is_direct = true AND status = 'approved' AND requested_by = reviewed_by)",
            name="chk_correction_direct_rules",
        ),
    )
    op.create_index(
        "uq_pending_correction_per_registration",
        "correction_requests",
        ["registration_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )
    op.create_index("idx_correction_requests_status_time", "correction_requests", ["status", "requested_at"])
    op.create_index(
        "idx_correction_requests_target_checkin",
        "correction_requests",
        ["target_checkin_id"],
        postgresql_where=sa.text("target_checkin_id IS NOT NULL"),
        sqlite_where=sa.text("target_checkin_id IS NOT NULL"),
    )

    # Deferred composite FKs & cross-column invariants on checkins
    if is_pg:
        op.create_foreign_key(
            "fk_checkins_created_by_correction_matches_reg",
            "checkins",
            "correction_requests",
            ["created_by_correction_id", "registration_id"],
            ["id", "registration_id"],
            ondelete="RESTRICT",
        )
        op.create_foreign_key(
            "fk_checkins_reversed_by_correction_matches_reg",
            "checkins",
            "correction_requests",
            ["reversed_by_correction_id", "registration_id"],
            ["id", "registration_id"],
            ondelete="RESTRICT",
        )
        op.create_check_constraint(
            "chk_checkins_source_links",
            "checkins",
            "(source = 'volunteer_scan' AND checkin_token_id IS NOT NULL AND created_by_correction_id IS NULL) OR "
            "(source = 'correction' AND checkin_token_id IS NULL AND created_by_correction_id IS NOT NULL)",
        )
        op.create_check_constraint(
            "chk_checkins_active_reversal",
            "checkins",
            "(is_active = true AND reversed_by_correction_id IS NULL) OR "
            "(is_active = false AND reversed_by_correction_id IS NOT NULL)",
        )
        op.create_check_constraint(
            "chk_checkins_distinct_corrections",
            "checkins",
            "created_by_correction_id IS NULL OR reversed_by_correction_id IS NULL OR "
            "created_by_correction_id <> reversed_by_correction_id",
        )

    # 11. audit_logs
    op.create_table(
        "audit_logs",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("actor_user_id", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("actor_role", sa.String(length=20), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("entity_type", sa.String(length=40), nullable=False),
        sa.Column("entity_id", _pk_type(), nullable=True),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=True),
        sa.Column("old_state", _json_type(), nullable=True),
        sa.Column("new_state", _json_type(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "actor_role IS NULL OR actor_role IN ('participant', 'volunteer', 'organizer')",
            name="chk_audit_logs_actor_role",
        ),
        sa.CheckConstraint("result IN ('accepted', 'rejected')", name="chk_audit_logs_result"),
    )
    op.create_index("idx_audit_logs_entity", "audit_logs", ["entity_type", "entity_id", "created_at"])
    op.create_index("idx_audit_logs_actor", "audit_logs", ["actor_user_id", "created_at"])
    op.create_index("idx_audit_logs_time", "audit_logs", ["created_at"])

    if is_pg:
        op.execute(
            """
            CREATE OR REPLACE FUNCTION prevent_audit_log_mutation()
            RETURNS TRIGGER AS $$
            BEGIN
                RAISE EXCEPTION 'audit_logs is append-only; % operations are prohibited', TG_OP;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_audit_logs_immutable
                BEFORE UPDATE OR DELETE ON audit_logs
                FOR EACH ROW
                EXECUTE FUNCTION prevent_audit_log_mutation();
            """
        )

    # 12. outbox_events
    op.create_table(
        "outbox_events",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("aggregate_type", sa.String(length=40), nullable=False),
        sa.Column("aggregate_id", _pk_type(), nullable=False),
        sa.Column("scope_event_id", _pk_type(), sa.ForeignKey("events.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("scope_session_id", _pk_type(), sa.ForeignKey("sessions.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("scope_participant_id", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("payload", _json_type(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "idx_outbox_events_unpublished",
        "outbox_events",
        ["id"],
        postgresql_where=sa.text("published_at IS NULL"),
        sqlite_where=sa.text("published_at IS NULL"),
    )
    op.create_index(
        "idx_outbox_events_scopes",
        "outbox_events",
        ["scope_event_id", "scope_session_id", "scope_participant_id", "created_at"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    op.drop_table("outbox_events")
    if is_pg:
        op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs;")
        op.execute("DROP FUNCTION IF EXISTS prevent_audit_log_mutation();")
    op.drop_table("audit_logs")
    if is_pg:
        op.drop_constraint("fk_checkins_created_by_correction_matches_reg", "checkins", type_="foreignkey")
        op.drop_constraint("fk_checkins_reversed_by_correction_matches_reg", "checkins", type_="foreignkey")
    op.drop_table("correction_requests")
    op.drop_table("checkins")
    op.drop_table("checkin_tokens")
    op.drop_table("volunteer_assignments")
    op.drop_table("volunteer_invitations")
    op.drop_table("registrations")
    op.drop_table("sessions")
    op.drop_table("events")
    op.drop_table("user_roles")
    op.drop_table("users")
