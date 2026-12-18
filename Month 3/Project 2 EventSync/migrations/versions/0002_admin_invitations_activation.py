"""Expand EventSync schema for 4 roles (admin), account activation, and unified role invitations.

Revision ID: 0002_admin_invite_activation
Revises: 0001_initial_schema
Create Date: 2026-12-16
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_admin_invite_activation"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None

_SQLITE_NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def _pk_type():
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _assert_downgrade_safe(bind) -> None:
    """Abort downgrade before touching schema if data incompatible with 0001 exists."""
    checks: list[tuple[str, str]] = [
        (
            "user_roles rows with role='admin'",
            "SELECT COUNT(*) FROM user_roles WHERE role = 'admin'",
        ),
        (
            "audit_logs rows with actor_role='admin'",
            "SELECT COUNT(*) FROM audit_logs WHERE actor_role = 'admin'",
        ),
        (
            "role_invitations targeting 'organizer' (non-volunteer)",
            "SELECT COUNT(*) FROM role_invitations WHERE target_role <> 'volunteer'",
        ),
        (
            "role_invitations issued by 'admin' (non-organizer)",
            "SELECT COUNT(*) FROM role_invitations WHERE invited_by_role <> 'organizer'",
        ),
        (
            "role_invitations with resend history",
            "SELECT COUNT(*) FROM role_invitations WHERE resent_count > 0 OR last_resent_at IS NOT NULL",
        ),
        (
            "pending role_invitations colliding on LOWER(email) across roles",
            "SELECT COUNT(*) FROM ("
            "SELECT LOWER(email) FROM role_invitations WHERE status = 'pending' "
            "GROUP BY LOWER(email) HAVING COUNT(*) > 1"
            ") AS dup_invites",
        ),
        (
            "account_activation_tokens records",
            "SELECT COUNT(*) FROM account_activation_tokens",
        ),
        (
            "users with non-null suspended_at timestamps",
            "SELECT COUNT(*) FROM users WHERE suspended_at IS NOT NULL",
        ),
        (
            "users with non-legacy email verification source or timestamps",
            "SELECT COUNT(*) FROM users WHERE email_verified_at IS NOT NULL "
            "AND (verification_source IS NULL OR verification_source <> 'legacy_backfill')",
        ),
        (
            "active users still awaiting email activation (unverified post-0002 signups)",
            "SELECT COUNT(*) FROM users WHERE is_active = true AND email_verified_at IS NULL",
        ),
    ]
    blockers: list[str] = []
    for label, sql in checks:
        count = bind.execute(sa.text(sql)).scalar_one()
        if count and int(count) > 0:
            blockers.append(f"{label}: {int(count)}")
    if blockers:
        details = "; ".join(blockers)
        raise RuntimeError(
            "ABORTED 0002_admin_invitations_activation downgrade before altering schema: "
            f"existing data cannot be represented safely in 0001_initial_schema ({details}). "
            "No tables, columns, constraints, or rows were modified."
        )


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    # 1. Add email verification, verification_source & suspension tracking to users
    op.add_column("users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("verification_source", sa.String(length=30), nullable=True))
    op.add_column("users", sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True))

    # Safeguard 1 & 2: Legacy grandfathering applies strictly to already-active users;
    # disabled users keep is_active=false, remain unverified, and receive backfilled suspended_at.
    op.execute(
        sa.text(
            "UPDATE users "
            "SET email_verified_at = COALESCE(created_at, CURRENT_TIMESTAMP), "
            "    verification_source = 'legacy_backfill' "
            "WHERE is_active = true AND email_verified_at IS NULL"
        )
    )
    op.execute(
        sa.text(
            "UPDATE users "
            "SET suspended_at = COALESCE(updated_at, created_at, CURRENT_TIMESTAMP) "
            "WHERE is_active = false AND suspended_at IS NULL"
        )
    )

    if is_pg:
        op.create_check_constraint(
            "chk_users_active_suspended",
            "users",
            "(is_active = true AND suspended_at IS NULL) OR (is_active = false AND suspended_at IS NOT NULL)",
        )
        op.create_check_constraint(
            "chk_users_verification_source",
            "users",
            "verification_source IS NULL OR verification_source IN ('legacy_backfill', 'email_token', 'admin_bootstrap')",
        )
        op.create_check_constraint(
            "chk_users_verification_pair",
            "users",
            "(email_verified_at IS NULL AND verification_source IS NULL) OR "
            "(email_verified_at IS NOT NULL AND verification_source IS NOT NULL)",
        )
    else:
        # Preserve expression unique index explicitly during SQLite batch rebuild
        op.drop_index("uq_users_email_lower", table_name="users")
        with op.batch_alter_table("users", naming_convention=_SQLITE_NAMING_CONVENTION) as batch_op:
            batch_op.create_check_constraint(
                "chk_users_active_suspended",
                "(is_active = true AND suspended_at IS NULL) OR (is_active = false AND suspended_at IS NOT NULL)",
            )
            batch_op.create_check_constraint(
                "chk_users_verification_source",
                "verification_source IS NULL OR verification_source IN ('legacy_backfill', 'email_token', 'admin_bootstrap')",
            )
            batch_op.create_check_constraint(
                "chk_users_verification_pair",
                "(email_verified_at IS NULL AND verification_source IS NULL) OR "
                "(email_verified_at IS NOT NULL AND verification_source IS NOT NULL)",
            )
        op.create_index("uq_users_email_lower", "users", [sa.text("LOWER(email)")], unique=True)

    # 2. Account activation tokens for new Participant signups
    op.create_table(
        "account_activation_tokens",
        sa.Column("id", _pk_type(), sa.Identity(always=True), primary_key=True),
        sa.Column("user_id", _pk_type(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_activation_tokens_token_hash"),
        sa.CheckConstraint("expires_at > issued_at", name="chk_activation_tokens_expiry"),
        sa.CheckConstraint(
            "NOT (used_at IS NOT NULL AND revoked_at IS NOT NULL)",
            name="chk_activation_tokens_used_xor_revoked",
        ),
    )
    op.create_index(
        "idx_activation_tokens_active_lookup",
        "account_activation_tokens",
        ["user_id", "expires_at"],
        postgresql_where=sa.text("used_at IS NULL AND revoked_at IS NULL"),
        sqlite_where=sa.text("used_at IS NULL AND revoked_at IS NULL"),
    )

    # 3. Expand user_roles & audit_logs role constraints to include 'admin'
    if is_pg:
        op.drop_constraint("chk_user_roles_role", "user_roles", type_="check")
        op.create_check_constraint(
            "chk_user_roles_role",
            "user_roles",
            "role IN ('participant', 'volunteer', 'organizer', 'admin')",
        )
        op.drop_constraint("chk_audit_logs_actor_role", "audit_logs", type_="check")
        op.create_check_constraint(
            "chk_audit_logs_actor_role",
            "audit_logs",
            "actor_role IS NULL OR actor_role IN ('participant', 'volunteer', 'organizer', 'admin')",
        )
    else:
        # Explicitly drop & recreate partial indexes around SQLite batch rebuild on user_roles
        op.drop_index("uq_active_user_role", table_name="user_roles")
        op.drop_index("idx_user_roles_user_active", table_name="user_roles")
        with op.batch_alter_table("user_roles", naming_convention=_SQLITE_NAMING_CONVENTION) as batch_op:
            batch_op.drop_constraint("chk_user_roles_role", type_="check")
            batch_op.create_check_constraint(
                "chk_user_roles_role",
                "role IN ('participant', 'volunteer', 'organizer', 'admin')",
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
        with op.batch_alter_table("audit_logs", naming_convention=_SQLITE_NAMING_CONVENTION) as batch_op:
            batch_op.drop_constraint("chk_audit_logs_actor_role", type_="check")
            batch_op.create_check_constraint(
                "chk_audit_logs_actor_role",
                "actor_role IS NULL OR actor_role IN ('participant', 'volunteer', 'organizer', 'admin')",
            )

    # 4. Evolve volunteer_invitations -> role_invitations in-place preserving all rows & history
    op.drop_index("uq_pending_invite_email_lower", table_name="volunteer_invitations")

    if is_pg:
        op.rename_table("volunteer_invitations", "role_invitations")
        op.add_column(
            "role_invitations",
            sa.Column("target_role", sa.String(length=20), nullable=False, server_default="volunteer"),
        )
        op.add_column(
            "role_invitations",
            sa.Column("invited_by_role", sa.String(length=20), nullable=False, server_default="organizer"),
        )
        op.add_column(
            "role_invitations",
            sa.Column("resent_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        )
        op.add_column(
            "role_invitations",
            sa.Column("last_resent_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_check_constraint(
            "chk_role_invites_target_role",
            "role_invitations",
            "target_role IN ('organizer', 'volunteer')",
        )
        op.create_check_constraint(
            "chk_role_invites_inviter_role",
            "role_invitations",
            "invited_by_role IN ('admin', 'organizer')",
        )
        op.create_check_constraint(
            "chk_role_invites_resent_nonneg",
            "role_invitations",
            "resent_count >= 0",
        )
    else:
        # Preserve partial index & unnamed inline token_hash uniqueness on SQLite rebuild
        op.drop_index("idx_volunteer_invites_accepted_user", table_name="volunteer_invitations")
        op.rename_table("volunteer_invitations", "role_invitations")
        with op.batch_alter_table("role_invitations", naming_convention=_SQLITE_NAMING_CONVENTION) as batch_op:
            batch_op.add_column(
                sa.Column("target_role", sa.String(length=20), nullable=False, server_default="volunteer")
            )
            batch_op.add_column(
                sa.Column("invited_by_role", sa.String(length=20), nullable=False, server_default="organizer")
            )
            batch_op.add_column(
                sa.Column("resent_count", sa.Integer(), nullable=False, server_default=sa.text("0"))
            )
            batch_op.add_column(sa.Column("last_resent_at", sa.DateTime(timezone=True), nullable=True))
            batch_op.create_check_constraint(
                "chk_role_invites_target_role",
                "target_role IN ('organizer', 'volunteer')",
            )
            batch_op.create_check_constraint(
                "chk_role_invites_inviter_role",
                "invited_by_role IN ('admin', 'organizer')",
            )
            batch_op.create_check_constraint(
                "chk_role_invites_resent_nonneg",
                "resent_count >= 0",
            )
        op.create_index(
            "idx_volunteer_invites_accepted_user",
            "role_invitations",
            ["accepted_user_id"],
            postgresql_where=sa.text("accepted_user_id IS NOT NULL"),
            sqlite_where=sa.text("accepted_user_id IS NOT NULL"),
        )

    op.create_index(
        "uq_pending_role_invite_email_role",
        "role_invitations",
        [sa.text("LOWER(email)"), "target_role"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "idx_role_invites_role_status_created",
        "role_invitations",
        ["target_role", "status", "created_at"],
    )
    op.create_index(
        "idx_role_invites_invited_by",
        "role_invitations",
        ["invited_by", "created_at"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    # Preflight guard runs BEFORE any DDL or destructive operation
    _assert_downgrade_safe(bind)

    op.drop_index("idx_role_invites_invited_by", table_name="role_invitations")
    op.drop_index("idx_role_invites_role_status_created", table_name="role_invitations")
    op.drop_index("uq_pending_role_invite_email_role", table_name="role_invitations")

    if is_pg:
        op.drop_constraint("chk_role_invites_resent_nonneg", "role_invitations", type_="check")
        op.drop_constraint("chk_role_invites_inviter_role", "role_invitations", type_="check")
        op.drop_constraint("chk_role_invites_target_role", "role_invitations", type_="check")
        op.drop_column("role_invitations", "last_resent_at")
        op.drop_column("role_invitations", "resent_count")
        op.drop_column("role_invitations", "invited_by_role")
        op.drop_column("role_invitations", "target_role")
        op.rename_table("role_invitations", "volunteer_invitations")
    else:
        op.drop_index("idx_volunteer_invites_accepted_user", table_name="role_invitations")
        op.rename_table("role_invitations", "volunteer_invitations")
        with op.batch_alter_table("volunteer_invitations", naming_convention=_SQLITE_NAMING_CONVENTION) as batch_op:
            batch_op.drop_constraint("chk_role_invites_resent_nonneg", type_="check")
            batch_op.drop_constraint("chk_role_invites_inviter_role", type_="check")
            batch_op.drop_constraint("chk_role_invites_target_role", type_="check")
            batch_op.drop_column("last_resent_at")
            batch_op.drop_column("resent_count")
            batch_op.drop_column("invited_by_role")
            batch_op.drop_column("target_role")
        op.create_index(
            "idx_volunteer_invites_accepted_user",
            "volunteer_invitations",
            ["accepted_user_id"],
            postgresql_where=sa.text("accepted_user_id IS NOT NULL"),
            sqlite_where=sa.text("accepted_user_id IS NOT NULL"),
        )

    op.create_index(
        "uq_pending_invite_email_lower",
        "volunteer_invitations",
        [sa.text("LOWER(email)")],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )

    if is_pg:
        op.drop_constraint("chk_audit_logs_actor_role", "audit_logs", type_="check")
        op.create_check_constraint(
            "chk_audit_logs_actor_role",
            "audit_logs",
            "actor_role IS NULL OR actor_role IN ('participant', 'volunteer', 'organizer')",
        )
        op.drop_constraint("chk_user_roles_role", "user_roles", type_="check")
        op.create_check_constraint(
            "chk_user_roles_role",
            "user_roles",
            "role IN ('participant', 'volunteer', 'organizer')",
        )
    else:
        with op.batch_alter_table("audit_logs", naming_convention=_SQLITE_NAMING_CONVENTION) as batch_op:
            batch_op.drop_constraint("chk_audit_logs_actor_role", type_="check")
            batch_op.create_check_constraint(
                "chk_audit_logs_actor_role",
                "actor_role IS NULL OR actor_role IN ('participant', 'volunteer', 'organizer')",
            )
        op.drop_index("uq_active_user_role", table_name="user_roles")
        op.drop_index("idx_user_roles_user_active", table_name="user_roles")
        with op.batch_alter_table("user_roles", naming_convention=_SQLITE_NAMING_CONVENTION) as batch_op:
            batch_op.drop_constraint("chk_user_roles_role", type_="check")
            batch_op.create_check_constraint(
                "chk_user_roles_role",
                "role IN ('participant', 'volunteer', 'organizer')",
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

    op.drop_index("idx_activation_tokens_active_lookup", table_name="account_activation_tokens")
    op.drop_table("account_activation_tokens")

    if is_pg:
        op.drop_constraint("chk_users_verification_pair", "users", type_="check")
        op.drop_constraint("chk_users_verification_source", "users", type_="check")
        op.drop_constraint("chk_users_active_suspended", "users", type_="check")
        op.drop_column("users", "suspended_at")
        op.drop_column("users", "verification_source")
        op.drop_column("users", "email_verified_at")
    else:
        op.drop_index("uq_users_email_lower", table_name="users")
        with op.batch_alter_table("users", naming_convention=_SQLITE_NAMING_CONVENTION) as batch_op:
            batch_op.drop_constraint("chk_users_verification_pair", type_="check")
            batch_op.drop_constraint("chk_users_verification_source", type_="check")
            batch_op.drop_constraint("chk_users_active_suspended", type_="check")
            batch_op.drop_column("suspended_at")
            batch_op.drop_column("verification_source")
            batch_op.drop_column("email_verified_at")
        op.create_index("uq_users_email_lower", "users", [sa.text("LOWER(email)")], unique=True)
