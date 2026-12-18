from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from eventsync.extensions import db
from eventsync.models.types import PKType, pk_identity, utcnow


class Checkin(db.Model):
    __tablename__ = "checkins"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    registration_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("registrations.id", ondelete="RESTRICT"), nullable=False
    )
    checked_in_by: Mapped[int] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    checkin_token_id: Mapped[int | None] = mapped_column(PKType, nullable=True, unique=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    checked_in_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    created_by_correction_id: Mapped[int | None] = mapped_column(PKType, nullable=True, unique=True)
    reversed_by_correction_id: Mapped[int | None] = mapped_column(PKType, nullable=True, unique=True)

    registration = relationship("Registration", foreign_keys=[registration_id])
    actor = relationship("User", foreign_keys=[checked_in_by])
    token = relationship("CheckinToken", foreign_keys=[checkin_token_id])

    __table_args__ = (
        UniqueConstraint("id", "registration_id", name="uq_checkins_id_registration"),
        ForeignKeyConstraint(
            ["checkin_token_id", "registration_id"],
            ["checkin_tokens.id", "checkin_tokens.registration_id"],
            name="fk_checkins_token_matches_reg",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["created_by_correction_id", "registration_id"],
            ["correction_requests.id", "correction_requests.registration_id"],
            name="fk_checkins_created_by_correction_matches_reg",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        ForeignKeyConstraint(
            ["reversed_by_correction_id", "registration_id"],
            ["correction_requests.id", "correction_requests.registration_id"],
            name="fk_checkins_reversed_by_correction_matches_reg",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        CheckConstraint("source IN ('volunteer_scan', 'correction')", name="chk_checkins_source"),
        CheckConstraint(
            "(source = 'volunteer_scan' AND checkin_token_id IS NOT NULL AND created_by_correction_id IS NULL) OR "
            "(source = 'correction' AND checkin_token_id IS NULL AND created_by_correction_id IS NOT NULL)",
            name="chk_checkins_source_links",
        ),
        CheckConstraint(
            "(is_active = true AND reversed_by_correction_id IS NULL) OR "
            "(is_active = false AND reversed_by_correction_id IS NOT NULL)",
            name="chk_checkins_active_reversal",
        ),
        CheckConstraint(
            "created_by_correction_id IS NULL OR reversed_by_correction_id IS NULL OR "
            "created_by_correction_id <> reversed_by_correction_id",
            name="chk_checkins_distinct_corrections",
        ),
        Index(
            "uq_active_checkin_per_registration",
            "registration_id",
            unique=True,
            postgresql_where=text("is_active = true"),
            sqlite_where=text("is_active = 1"),
        ),
        Index(
            "idx_checkins_registration_active",
            "registration_id",
            postgresql_where=text("is_active = true"),
            sqlite_where=text("is_active = 1"),
        ),
    )


class CorrectionRequest(db.Model):
    __tablename__ = "correction_requests"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    registration_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("registrations.id", ondelete="RESTRICT"), nullable=False
    )
    target_checkin_id: Mapped[int | None] = mapped_column(PKType, nullable=True)
    correction_type: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    requested_by: Mapped[int] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    is_direct: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    reviewed_by: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    registration = relationship("Registration", foreign_keys=[registration_id])
    requester = relationship("User", foreign_keys=[requested_by])
    reviewer = relationship("User", foreign_keys=[reviewed_by])
    target_checkin = relationship(
        "Checkin",
        foreign_keys=[target_checkin_id],
        primaryjoin="and_(CorrectionRequest.target_checkin_id == Checkin.id, CorrectionRequest.registration_id == Checkin.registration_id)",
        viewonly=True,
    )

    __table_args__ = (
        UniqueConstraint("id", "registration_id", name="uq_correction_requests_id_registration"),
        ForeignKeyConstraint(
            ["target_checkin_id", "registration_id"],
            ["checkins.id", "checkins.registration_id"],
            name="fk_correction_target_checkin_matches_reg",
            ondelete="RESTRICT",
        ),
        CheckConstraint("correction_type IN ('mark_present', 'mark_absent')", name="chk_correction_type"),
        CheckConstraint("LENGTH(TRIM(reason)) > 0", name="chk_correction_reason_nonempty"),
        CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="chk_correction_status"),
        CheckConstraint(
            "(correction_type = 'mark_absent' AND target_checkin_id IS NOT NULL) OR "
            "(correction_type = 'mark_present' AND target_checkin_id IS NULL)",
            name="chk_correction_type_target",
        ),
        CheckConstraint(
            "(status = 'pending' AND reviewed_by IS NULL AND reviewed_at IS NULL AND is_direct = false) OR "
            "(status IN ('approved', 'rejected') AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)",
            name="chk_correction_review_state",
        ),
        CheckConstraint(
            "(is_direct = false) OR (is_direct = true AND status = 'approved' AND requested_by = reviewed_by)",
            name="chk_correction_direct_rules",
        ),
        Index(
            "uq_pending_correction_per_registration",
            "registration_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        Index("idx_correction_requests_status_time", "status", "requested_at"),
        Index(
            "idx_correction_requests_target_checkin",
            "target_checkin_id",
            postgresql_where=text("target_checkin_id IS NOT NULL"),
            sqlite_where=text("target_checkin_id IS NOT NULL"),
        ),
    )
