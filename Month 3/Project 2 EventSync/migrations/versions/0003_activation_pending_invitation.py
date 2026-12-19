"""Bind pending role invitation to account activation token for atomic onboarding.

Revision ID: 0003_pending_invitation
Revises: 0002_admin_invite_activation
Create Date: 2026-12-18
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0003_pending_invitation"
down_revision = "0002_admin_invite_activation"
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


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        op.add_column(
            "account_activation_tokens",
            sa.Column("pending_invitation_id", _pk_type(), nullable=True),
        )
        op.create_foreign_key(
            "fk_activation_tokens_pending_invitation",
            "account_activation_tokens",
            "role_invitations",
            ["pending_invitation_id"],
            ["id"],
            ondelete="RESTRICT",
        )
    else:
        with op.batch_alter_table(
            "account_activation_tokens",
            naming_convention=_SQLITE_NAMING_CONVENTION,
        ) as batch_op:
            batch_op.add_column(sa.Column("pending_invitation_id", _pk_type(), nullable=True))
            batch_op.create_foreign_key(
                "fk_activation_tokens_pending_invitation",
                "role_invitations",
                ["pending_invitation_id"],
                ["id"],
                ondelete="RESTRICT",
            )

    op.create_index(
        "idx_activation_tokens_pending_invitation",
        "account_activation_tokens",
        ["pending_invitation_id"],
        postgresql_where=sa.text("pending_invitation_id IS NOT NULL"),
        sqlite_where=sa.text("pending_invitation_id IS NOT NULL"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    op.drop_index("idx_activation_tokens_pending_invitation", table_name="account_activation_tokens")
    if is_pg:
        op.drop_constraint(
            "fk_activation_tokens_pending_invitation",
            "account_activation_tokens",
            type_="foreignkey",
        )
        op.drop_column("account_activation_tokens", "pending_invitation_id")
    else:
        with op.batch_alter_table(
            "account_activation_tokens",
            naming_convention=_SQLITE_NAMING_CONVENTION,
        ) as batch_op:
            batch_op.drop_constraint("fk_activation_tokens_pending_invitation", type_="foreignkey")
            batch_op.drop_column("pending_invitation_id")
