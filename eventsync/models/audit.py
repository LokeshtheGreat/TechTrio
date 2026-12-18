from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, event, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from eventsync.extensions import db
from eventsync.models.types import JSONType, PKType, pk_identity, utcnow


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    actor_user_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    actor_role: Mapped[str | None] = mapped_column(String(20), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_id: Mapped[int | None] = mapped_column(PKType, nullable=True)
    result: Mapped[str] = mapped_column(String(16), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    old_state: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    new_state: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    actor = relationship("User", foreign_keys=[actor_user_id])

    __table_args__ = (
        CheckConstraint(
            "actor_role IS NULL OR actor_role IN ('participant', 'volunteer', 'organizer', 'admin')",
            name="chk_audit_logs_actor_role",
        ),
        CheckConstraint("result IN ('accepted', 'rejected')", name="chk_audit_logs_result"),
        Index("idx_audit_logs_entity", "entity_type", "entity_id", "created_at"),
        Index("idx_audit_logs_actor", "actor_user_id", "created_at"),
        Index("idx_audit_logs_time", "created_at"),
    )


@event.listens_for(AuditLog, "before_update")
def _prevent_audit_log_orm_update(mapper, connection, target) -> None:
    raise ValueError("audit_logs is append-only; UPDATE is prohibited.")


@event.listens_for(AuditLog, "before_delete")
def _prevent_audit_log_orm_delete(mapper, connection, target) -> None:
    raise ValueError("audit_logs is append-only; DELETE is prohibited.")


class OutboxEvent(db.Model):
    __tablename__ = "outbox_events"

    id: Mapped[int] = mapped_column(PKType, pk_identity(), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(40), nullable=False)
    aggregate_id: Mapped[int] = mapped_column(PKType, nullable=False)
    scope_event_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("events.id", ondelete="RESTRICT"), nullable=True
    )
    scope_session_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("sessions.id", ondelete="RESTRICT"), nullable=True
    )
    scope_participant_id: Mapped[int | None] = mapped_column(
        PKType, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "idx_outbox_events_unpublished",
            "id",
            postgresql_where=text("published_at IS NULL"),
            sqlite_where=text("published_at IS NULL"),
        ),
        Index(
            "idx_outbox_events_scopes",
            "scope_event_id",
            "scope_session_id",
            "scope_participant_id",
            "created_at",
        ),
    )
