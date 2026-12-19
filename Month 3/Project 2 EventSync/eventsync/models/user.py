from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from eventsync.extensions import db
from eventsync.models.types import PKType, pk_identity, utcnow

VALID_ROLES = ("participant", "volunteer", "organizer", "admin")
VALID_VERIFICATION_SOURCES = ("legacy_backfill", "email_token", "admin_bootstrap")


class User(db.Model):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    session_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_source: Mapped[str | None] = mapped_column(String(30), nullable=True)
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    roles: Mapped[list[UserRole]] = relationship(
        "UserRole",
        foreign_keys="UserRole.user_id",
        back_populates="user",
        lazy="selectin",
    )

    @property
    def is_verified(self) -> bool:
        return self.email_verified_at is not None

    @property
    def has_verified_email_token(self) -> bool:
        return self.email_verified_at is not None and self.verification_source == "email_token"

    __table_args__ = (
        CheckConstraint(
            "(is_active = true AND suspended_at IS NULL) OR (is_active = false AND suspended_at IS NOT NULL)",
            name="chk_users_active_suspended",
        ),
        CheckConstraint(
            "verification_source IS NULL OR verification_source IN ('legacy_backfill', 'email_token', 'admin_bootstrap')",
            name="chk_users_verification_source",
        ),
        CheckConstraint(
            "(email_verified_at IS NULL AND verification_source IS NULL) OR "
            "(email_verified_at IS NOT NULL AND verification_source IS NOT NULL)",
            name="chk_users_verification_pair",
        ),
        Index("uq_users_email_lower", func.lower(email), unique=True),
    )


class UserRole(db.Model):
    __tablename__ = "user_roles"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    assigned_by: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship("User", foreign_keys=[user_id], back_populates="roles")
    assigner: Mapped[User | None] = relationship("User", foreign_keys=[assigned_by])

    __table_args__ = (
        CheckConstraint(
            "role IN ('participant', 'volunteer', 'organizer', 'admin')",
            name="chk_user_roles_role",
        ),
        CheckConstraint(
            "(is_active = true AND revoked_at IS NULL) OR (is_active = false AND revoked_at IS NOT NULL)",
            name="chk_user_roles_active_revoked",
        ),
        Index(
            "uq_active_user_role",
            "user_id",
            "role",
            unique=True,
            postgresql_where=text("is_active = true"),
            sqlite_where=text("is_active = 1"),
        ),
        Index(
            "idx_user_roles_user_active",
            "user_id",
            postgresql_where=text("is_active = true"),
            sqlite_where=text("is_active = 1"),
        ),
    )


class AccountActivationToken(db.Model):
    __tablename__ = "account_activation_tokens"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    pending_invitation_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("role_invitations.id", ondelete="RESTRICT"), nullable=True
    )
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])
    pending_invitation = relationship("RoleInvitation", foreign_keys=[pending_invitation_id])

    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_activation_tokens_token_hash"),
        CheckConstraint("expires_at > issued_at", name="chk_activation_tokens_expiry"),
        CheckConstraint(
            "NOT (used_at IS NOT NULL AND revoked_at IS NOT NULL)",
            name="chk_activation_tokens_used_xor_revoked",
        ),
        Index(
            "idx_activation_tokens_active_lookup",
            "user_id",
            "expires_at",
            postgresql_where=text("used_at IS NULL AND revoked_at IS NULL"),
            sqlite_where=text("used_at IS NULL AND revoked_at IS NULL"),
        ),
        Index(
            "idx_activation_tokens_pending_invitation",
            "pending_invitation_id",
            postgresql_where=text("pending_invitation_id IS NOT NULL"),
            sqlite_where=text("pending_invitation_id IS NOT NULL"),
        ),
    )


class PasswordResetToken(db.Model):
    __tablename__ = "password_reset_tokens"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])

    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_password_reset_tokens_token_hash"),
        CheckConstraint("expires_at > issued_at", name="chk_password_reset_tokens_expiry"),
        CheckConstraint(
            "NOT (used_at IS NOT NULL AND revoked_at IS NOT NULL)",
            name="chk_password_reset_tokens_used_xor_revoked",
        ),
        Index(
            "idx_password_reset_tokens_active_lookup",
            "user_id",
            "expires_at",
            postgresql_where=text("used_at IS NULL AND revoked_at IS NULL"),
            sqlite_where=text("used_at IS NULL AND revoked_at IS NULL"),
        ),
    )
