from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from eventsync.extensions import db
from eventsync.models.types import PKType, pk_identity, utcnow

INVITABLE_ROLES = ("organizer", "volunteer")
INVITER_ROLES = ("admin", "organizer")


class RoleInvitation(db.Model):
    __tablename__ = "role_invitations"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    target_role: Mapped[str] = mapped_column(
        String(20), nullable=False, default="volunteer", server_default="volunteer"
    )
    invited_by: Mapped[int] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    invited_by_role: Mapped[str] = mapped_column(
        String(20), nullable=False, default="organizer", server_default="organizer"
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_user_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resent_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    last_resent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    inviter = relationship("User", foreign_keys=[invited_by])
    accepted_user = relationship("User", foreign_keys=[accepted_user_id])

    __table_args__ = (
        CheckConstraint(
            "target_role IN ('organizer', 'volunteer')",
            name="chk_role_invites_target_role",
        ),
        CheckConstraint(
            "invited_by_role IN ('admin', 'organizer')",
            name="chk_role_invites_inviter_role",
        ),
        CheckConstraint(
            "status IN ('pending', 'accepted', 'revoked', 'expired')",
            name="chk_volunteer_invites_status",
        ),
        CheckConstraint("expires_at > created_at", name="chk_volunteer_invites_expiry"),
        CheckConstraint(
            "(status = 'accepted' AND accepted_user_id IS NOT NULL AND accepted_at IS NOT NULL AND revoked_at IS NULL) OR "
            "(status = 'revoked' AND revoked_at IS NOT NULL AND accepted_at IS NULL) OR "
            "(status IN ('pending', 'expired') AND accepted_at IS NULL AND revoked_at IS NULL)",
            name="chk_volunteer_invites_state",
        ),
        CheckConstraint("resent_count >= 0", name="chk_role_invites_resent_nonneg"),
        Index(
            "uq_pending_role_invite_email_role",
            func.lower(email),
            "target_role",
            unique=True,
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        Index(
            "idx_volunteer_invites_accepted_user",
            "accepted_user_id",
            postgresql_where=text("accepted_user_id IS NOT NULL"),
            sqlite_where=text("accepted_user_id IS NOT NULL"),
        ),
        Index("idx_role_invites_role_status_created", "target_role", "status", "created_at"),
        Index("idx_role_invites_invited_by", "invited_by", "created_at"),
    )


class VolunteerAssignment(db.Model):
    __tablename__ = "volunteer_assignments"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    volunteer_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    session_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("sessions.id", ondelete="RESTRICT"), nullable=False
    )
    assigned_by: Mapped[int] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    volunteer = relationship("User", foreign_keys=[volunteer_id])
    assigner = relationship("User", foreign_keys=[assigned_by])
    session = relationship("Session", foreign_keys=[session_id])

    __table_args__ = (
        CheckConstraint(
            "(is_active = true AND revoked_at IS NULL) OR (is_active = false AND revoked_at IS NOT NULL)",
            name="chk_volunteer_assignments_state",
        ),
        Index(
            "uq_active_volunteer_assignment",
            "volunteer_id",
            "session_id",
            unique=True,
            postgresql_where=text("is_active = true"),
            sqlite_where=text("is_active = 1"),
        ),
        Index(
            "idx_volunteer_assignments_session_active",
            "session_id",
            postgresql_where=text("is_active = true"),
            sqlite_where=text("is_active = 1"),
        ),
    )
