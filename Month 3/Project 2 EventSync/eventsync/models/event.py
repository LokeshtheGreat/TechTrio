from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from eventsync.extensions import db
from eventsync.models.types import PKType, pk_identity, utcnow


class Event(db.Model):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    organizer_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="draft", server_default="draft"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    organizer = relationship("User", foreign_keys=[organizer_id])
    sessions: Mapped[list[Session]] = relationship("Session", back_populates="event")

    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'published', 'cancelled', 'completed')",
            name="chk_events_status",
        ),
        Index("idx_events_organizer", "organizer_id"),
    )


class Session(db.Model):
    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    event_id: Mapped[int] = mapped_column(
        PKType, ForeignKey("events.id", ondelete="RESTRICT"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    venue: Mapped[str | None] = mapped_column(String(200), nullable=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    cancellation_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="scheduled", server_default="scheduled"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    event: Mapped[Event] = relationship("Event", back_populates="sessions")

    __table_args__ = (
        CheckConstraint("capacity > 0", name="chk_sessions_capacity"),
        CheckConstraint("ends_at > starts_at", name="chk_sessions_time_window"),
        CheckConstraint("cancellation_deadline <= starts_at", name="chk_sessions_cancel_deadline"),
        CheckConstraint(
            "status IN ('scheduled', 'ongoing', 'completed', 'cancelled')",
            name="chk_sessions_status",
        ),
        Index("idx_sessions_event_time", "event_id", "starts_at", "ends_at"),
    )
