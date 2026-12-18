from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session as OrmSession

from eventsync.extensions import db
from eventsync.models import AuditLog


def record_accepted_audit(
    *,
    actor_user_id: int | None,
    actor_role: str | None,
    action: str,
    entity_type: str,
    entity_id: int | None = None,
    reason_code: str | None = None,
    old_state: dict[str, Any] | None = None,
    new_state: dict[str, Any] | None = None,
) -> AuditLog:
    """Attach an accepted audit entry to the active database transaction."""
    entry = AuditLog(
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        result="accepted",
        reason_code=reason_code,
        old_state=old_state,
        new_state=new_state,
    )
    db.session.add(entry)
    return entry


def record_rejected_audit(
    *,
    actor_user_id: int | None,
    actor_role: str | None,
    action: str,
    entity_type: str,
    entity_id: int | None = None,
    reason_code: str,
    old_state: dict[str, Any] | None = None,
    new_state: dict[str, Any] | None = None,
) -> None:
    """Persist a rejected audit entry in an isolated committed transaction."""
    bind = db.session.get_bind()
    with OrmSession(bind=bind, expire_on_commit=False) as isolated_session:
        entry = AuditLog(
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            result="rejected",
            reason_code=reason_code,
            old_state=old_state,
            new_state=new_state,
        )
        isolated_session.add(entry)
        isolated_session.commit()
