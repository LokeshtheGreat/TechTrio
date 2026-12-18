from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from eventsync.extensions import db
from eventsync.models.types import PKType, pk_identity, utcnow


class Registration(db.Model):
    __tablename__ = "registrations"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    registration_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    participant_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    session_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("sessions.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="confirmed", server_default="confirmed"
    )
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    participant = relationship("User", foreign_keys=[participant_id])
    session = relationship("Session", foreign_keys=[session_id])
    tokens: Mapped[list[CheckinToken]] = relationship("CheckinToken", back_populates="registration")

    __table_args__ = (
        CheckConstraint("status IN ('confirmed', 'cancelled')", name="chk_registrations_status"),
        CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL) OR "
            "(status = 'confirmed' AND cancelled_at IS NULL)",
            name="chk_registrations_cancel_ts",
        ),
        Index(
            "uq_active_registration_per_session",
            "participant_id",
            "session_id",
            unique=True,
            postgresql_where=text("status = 'confirmed'"),
            sqlite_where=text("status = 'confirmed'"),
        ),
        Index(
            "idx_registrations_session_confirmed",
            "session_id",
            postgresql_where=text("status = 'confirmed'"),
            sqlite_where=text("status = 'confirmed'"),
        ),
        Index(
            "idx_registrations_participant_confirmed",
            "participant_id",
            postgresql_where=text("status = 'confirmed'"),
            sqlite_where=text("status = 'confirmed'"),
        ),
    )


class CheckinToken(db.Model):
    __tablename__ = "checkin_tokens"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    registration_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("registrations.id", ondelete="RESTRICT"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)

    registration: Mapped[Registration] = relationship("Registration", back_populates="tokens")

    __table_args__ = (
        UniqueConstraint("id", "registration_id", name="uq_checkin_tokens_id_registration"),
        CheckConstraint("expires_at > issued_at", name="chk_checkin_tokens_expiry"),
        CheckConstraint(
            "NOT (used_at IS NOT NULL AND revoked_at IS NOT NULL)",
            name="chk_checkin_tokens_used_xor_revoked",
        ),
        CheckConstraint(
            "revoke_reason IS NULL OR revoke_reason IN ('registration_cancelled', 'superseded', 'manual_revoke')",
            name="chk_checkin_tokens_reason_enum",
        ),
        CheckConstraint(
            "(revoked_at IS NULL AND revoke_reason IS NULL) OR "
            "(revoked_at IS NOT NULL AND revoke_reason IS NOT NULL)",
            name="chk_checkin_tokens_revoke_reason",
        ),
        Index("idx_checkin_tokens_registration", "registration_id"),
        Index(
            "idx_checkin_tokens_active_lookup",
            "registration_id",
            "expires_at",
            postgresql_where=text("used_at IS NULL AND revoked_at IS NULL"),
            sqlite_where=text("used_at IS NULL AND revoked_at IS NULL"),
        ),
    )
