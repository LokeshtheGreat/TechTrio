from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from eventsync.auth.security import generate_opaque_token, hash_password, hash_token
from eventsync.extensions import db
from eventsync.models import (
    AuditLog,
    Checkin,
    CheckinToken,
    CorrectionRequest,
    Event,
    OutboxEvent,
    Registration,
    RoleInvitation,
    Session as WorkshopSession,
    User,
    UserRole,
    VolunteerAssignment,
)

SYNTHETIC_DOMAIN = "synthetic.eventsync.invalid"
SYNTHETIC_DEFAULT_PASSWORD = "SyntheticPass123!"

_CLEANUP_TABLES = (
    "outbox_events",
    "audit_logs",
    "checkins",
    "correction_requests",
    "checkin_tokens",
    "volunteer_assignments",
    "role_invitations",
    "volunteer_invitations",
    "registrations",
    "sessions",
    "events",
    "password_reset_tokens",
    "account_activation_tokens",
    "user_roles",
    "users",
)
_ALLOWED_TABLES = set(_CLEANUP_TABLES) | {"alembic_version"}
_PROHIBITED_TARGET_DBS = {"eventsync_prod", "eventsync", "defaultdb"}


@dataclass(frozen=True)
class SyntheticDataset:
    """Deterministic synthetic dataset handle covering all EventSync workflow entities."""

    admin_id: int
    organizer_alpha_id: int
    organizer_beta_id: int
    volunteer_id: int
    participant_one_id: int
    participant_two_id: int
    event_published_id: int
    event_draft_id: int
    event_cancelled_id: int
    session_open_id: int
    session_past_deadline_id: int
    session_cancelled_id: int
    reg_checked_in_id: int
    reg_reversed_id: int
    reg_pending_corr_id: int
    reg_cancelled_id: int
    checkin_active_id: int
    checkin_reversed_id: int
    correction_pending_id: int
    correction_approved_id: int
    correction_rejected_id: int
    invite_active_id: int
    invite_active_raw_token: str
    invite_expired_id: int
    invite_expired_raw_token: str
    invite_revoked_id: int
    invite_revoked_raw_token: str
    invite_used_id: int
    outbox_pending_id: int
    outbox_published_id: int
    outbox_retry_pending_id: int
    audit_accepted_id: int
    audit_rejected_id: int
    active_checkin_raw_token: str


def assert_isolated_test_target() -> str:
    """Verify the active SQLAlchemy session targets only SQLite tests or 'eventsync_test'."""
    bind = db.session.get_bind()
    if bind is None:
        raise RuntimeError("SAFETY GUARD: Database engine is not initialized.")

    dialect = bind.dialect.name
    if dialect == "sqlite":
        return "sqlite"
    if dialect != "postgresql":
        raise RuntimeError(f"SAFETY GUARD: Unsupported synthetic target dialect '{dialect}'.")

    url_user = (bind.url.username or "").lower()
    if "prod" in url_user:
        raise RuntimeError(
            f"SAFETY GUARD: Refusing synthetic DB operation with production-like role '{url_user}'."
        )

    current_db = db.session.execute(text("SELECT current_database()")).scalar_one()
    if current_db in _PROHIBITED_TARGET_DBS or current_db != "eventsync_test":
        raise RuntimeError(
            f"SAFETY GUARD: Active database is '{current_db}'; synthetic fixtures require 'eventsync_test'."
        )

    public_tables = {
        row[0]
        for row in db.session.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).all()
    }
    foreign = public_tables - _ALLOWED_TABLES
    if foreign:
        raise RuntimeError(
            f"SAFETY GUARD: Foreign tables detected in public schema: {sorted(foreign)}."
        )
    return current_db


def _create_synthetic_user(
    *,
    email: str,
    full_name: str,
    roles: list[str],
    verified: bool = True,
    now: datetime,
) -> User:
    user = User(
        email=email.lower(),
        password_hash=hash_password(SYNTHETIC_DEFAULT_PASSWORD),
        full_name=full_name,
        is_active=True,
        suspended_at=None,
        email_verified_at=now if verified else None,
        verification_source="email_token" if verified else None,
    )
    db.session.add(user)
    db.session.flush()
    for role in roles:
        db.session.add(UserRole(user_id=user.id, role=role, is_active=True))
    return user


def _create_synthetic_token(
    *,
    registration_id: int,
    raw_token: str,
    issued_at: datetime,
    expires_at: datetime,
    used_at: datetime | None = None,
    revoked_at: datetime | None = None,
    revoke_reason: str | None = None,
) -> CheckinToken:
    tok = CheckinToken(
        registration_id=registration_id,
        token_hash=hash_token(raw_token),
        issued_at=issued_at,
        expires_at=expires_at,
        used_at=used_at,
        revoked_at=revoked_at,
        revoke_reason=revoke_reason,
    )
    db.session.add(tok)
    db.session.flush()
    return tok


def seed_synthetic_dataset() -> SyntheticDataset:
    """Populate a deterministic, cleanable synthetic EventSync verification dataset."""
    assert_isolated_test_target()
    now = datetime.now(timezone.utc)

    # 1. Identities (Admin, 2 Organizers with distinct roles/events, Volunteer, 2 Participants)
    admin = _create_synthetic_user(
        email=f"syn.admin@{SYNTHETIC_DOMAIN}",
        full_name="Synthetic Platform Admin",
        roles=["admin"],
        now=now,
    )
    org_alpha = _create_synthetic_user(
        email=f"syn.org.alpha@{SYNTHETIC_DOMAIN}",
        full_name="Synthetic Organizer Alpha",
        roles=["organizer"],
        now=now,
    )
    org_beta = _create_synthetic_user(
        email=f"syn.org.beta@{SYNTHETIC_DOMAIN}",
        full_name="Synthetic Organizer Beta",
        roles=["organizer", "volunteer"],
        now=now,
    )
    volunteer = _create_synthetic_user(
        email=f"syn.vol.one@{SYNTHETIC_DOMAIN}",
        full_name="Synthetic Volunteer One",
        roles=["volunteer"],
        now=now,
    )
    part_one = _create_synthetic_user(
        email=f"syn.part.one@{SYNTHETIC_DOMAIN}",
        full_name="Synthetic Participant One",
        roles=["participant"],
        now=now,
    )
    part_two = _create_synthetic_user(
        email=f"syn.part.two@{SYNTHETIC_DOMAIN}",
        full_name="Synthetic Participant Two",
        roles=["participant"],
        now=now,
    )

    # 2. Invitations (active, expired, revoked/invalid, already-used)
    active_raw = f"syn_inv_active_{generate_opaque_token()}"
    expired_raw = f"syn_inv_expired_{generate_opaque_token()}"
    revoked_raw = f"syn_inv_revoked_{generate_opaque_token()}"
    used_raw = f"syn_inv_used_{generate_opaque_token()}"

    inv_active = RoleInvitation(
        email=f"syn.invitee.active@{SYNTHETIC_DOMAIN}",
        target_role="organizer",
        invited_by=admin.id,
        invited_by_role="admin",
        token_hash=hash_token(active_raw),
        status="pending",
        created_at=now - timedelta(hours=1),
        expires_at=now + timedelta(hours=48),
    )
    inv_expired = RoleInvitation(
        email=f"syn.invitee.expired@{SYNTHETIC_DOMAIN}",
        target_role="volunteer",
        invited_by=org_alpha.id,
        invited_by_role="organizer",
        token_hash=hash_token(expired_raw),
        status="pending",
        created_at=now - timedelta(hours=72),
        expires_at=now - timedelta(hours=1),
    )
    inv_revoked = RoleInvitation(
        email=f"syn.invitee.revoked@{SYNTHETIC_DOMAIN}",
        target_role="volunteer",
        invited_by=org_alpha.id,
        invited_by_role="organizer",
        token_hash=hash_token(revoked_raw),
        status="revoked",
        created_at=now - timedelta(hours=12),
        expires_at=now + timedelta(hours=48),
        revoked_at=now - timedelta(hours=2),
    )
    inv_used = RoleInvitation(
        email=volunteer.email,
        target_role="volunteer",
        invited_by=admin.id,
        invited_by_role="admin",
        token_hash=hash_token(used_raw),
        status="accepted",
        created_at=now - timedelta(hours=24),
        expires_at=now + timedelta(hours=48),
        accepted_user_id=volunteer.id,
        accepted_at=now - timedelta(hours=10),
    )
    db.session.add_all([inv_active, inv_expired, inv_revoked, inv_used])
    db.session.flush()

    # 3. Events across lifecycle states (published, draft, cancelled) + Sessions
    ev_published = Event(
        organizer_id=org_alpha.id,
        title="[SYNTHETIC] Cloud Systems Summit",
        description="Published synthetic event for E2E verification.",
        status="published",
    )
    ev_draft = Event(
        organizer_id=org_alpha.id,
        title="[SYNTHETIC] Internal Draft Forum",
        description="Draft synthetic event hidden from public discovery.",
        status="draft",
    )
    ev_cancelled = Event(
        organizer_id=org_beta.id,
        title="[SYNTHETIC] Cancelled Archive Summit",
        description="Cancelled synthetic event for lifecycle checks.",
        status="cancelled",
    )
    db.session.add_all([ev_published, ev_draft, ev_cancelled])
    db.session.flush()

    sess_open = WorkshopSession(
        event_id=ev_published.id,
        title="[SYNTHETIC] Open Hands-On Lab",
        venue="Synthetic Hall A",
        starts_at=now + timedelta(minutes=30),
        ends_at=now + timedelta(minutes=120),
        capacity=10,
        cancellation_deadline=now + timedelta(minutes=15),
        status="scheduled",
    )
    sess_past_deadline = WorkshopSession(
        event_id=ev_published.id,
        title="[SYNTHETIC] Cutoff Enforced Track",
        venue="Synthetic Hall B",
        starts_at=now + timedelta(minutes=150),
        ends_at=now + timedelta(minutes=210),
        capacity=5,
        cancellation_deadline=now - timedelta(minutes=5),
        status="scheduled",
    )
    sess_cancelled = WorkshopSession(
        event_id=ev_cancelled.id,
        title="[SYNTHETIC] Cancelled Session",
        venue="Synthetic Hall C",
        starts_at=now + timedelta(hours=6),
        ends_at=now + timedelta(hours=7),
        capacity=4,
        cancellation_deadline=now + timedelta(hours=5),
        status="cancelled",
    )
    db.session.add_all([sess_open, sess_past_deadline, sess_cancelled])
    db.session.flush()

    db.session.add(
        VolunteerAssignment(
            volunteer_id=volunteer.id,
            session_id=sess_open.id,
            assigned_by=org_alpha.id,
            is_active=True,
        )
    )

    # 4. Registrations in confirmed and cancelled states + Check-in tokens
    reg_checked_in = Registration(
        registration_code="SYN-REG-CHK-0001",
        participant_id=part_one.id,
        session_id=sess_open.id,
        status="confirmed",
    )
    reg_reversed = Registration(
        registration_code="SYN-REG-REV-0002",
        participant_id=part_two.id,
        session_id=sess_open.id,
        status="confirmed",
    )
    reg_pending_corr = Registration(
        registration_code="SYN-REG-COR-0003",
        participant_id=part_one.id,
        session_id=sess_past_deadline.id,
        status="confirmed",
    )
    reg_cancelled = Registration(
        registration_code="SYN-REG-CAN-0004",
        participant_id=part_two.id,
        session_id=sess_past_deadline.id,
        status="cancelled",
        cancelled_at=now - timedelta(minutes=10),
    )
    db.session.add_all([reg_checked_in, reg_reversed, reg_pending_corr, reg_cancelled])
    db.session.flush()

    tok_used = _create_synthetic_token(
        registration_id=reg_checked_in.id,
        raw_token=f"syn_chk_used_{generate_opaque_token()}",
        issued_at=now - timedelta(minutes=20),
        expires_at=now + timedelta(minutes=20),
        used_at=now - timedelta(minutes=5),
    )
    tok_used_rev = _create_synthetic_token(
        registration_id=reg_reversed.id,
        raw_token=f"syn_chk_rev_{generate_opaque_token()}",
        issued_at=now - timedelta(minutes=20),
        expires_at=now + timedelta(minutes=20),
        used_at=now - timedelta(minutes=8),
    )
    active_raw_tok = f"syn_chk_live_{generate_opaque_token()}"
    _create_synthetic_token(
        registration_id=reg_pending_corr.id,
        raw_token=active_raw_tok,
        issued_at=now - timedelta(minutes=5),
        expires_at=now + timedelta(minutes=25),
    )
    _create_synthetic_token(
        registration_id=reg_cancelled.id,
        raw_token=f"syn_chk_can_{generate_opaque_token()}",
        issued_at=now - timedelta(minutes=25),
        expires_at=now + timedelta(minutes=20),
        revoked_at=now - timedelta(minutes=10),
        revoke_reason="registration_cancelled",
    )

    # 5. Check-ins & Corrections (active check-in, reversed check-in, pending/approved/rejected corrections)
    ci_active = Checkin(
        registration_id=reg_checked_in.id,
        checked_in_by=volunteer.id,
        checkin_token_id=tok_used.id,
        source="volunteer_scan",
        checked_in_at=now - timedelta(minutes=5),
        is_active=True,
    )
    ci_reversed = Checkin(
        registration_id=reg_reversed.id,
        checked_in_by=volunteer.id,
        checkin_token_id=tok_used_rev.id,
        source="volunteer_scan",
        checked_in_at=now - timedelta(minutes=8),
        is_active=True,
    )
    db.session.add_all([ci_active, ci_reversed])
    db.session.flush()

    corr_approved = CorrectionRequest(
        registration_id=reg_reversed.id,
        target_checkin_id=ci_reversed.id,
        correction_type="mark_absent",
        reason="Synthetic wrong badge reversal",
        requested_by=volunteer.id,
        status="approved",
        is_direct=False,
        reviewed_by=org_alpha.id,
        requested_at=now - timedelta(minutes=7),
        reviewed_at=now - timedelta(minutes=6),
        review_note="Approved synthetic reversal",
    )
    corr_pending = CorrectionRequest(
        registration_id=reg_pending_corr.id,
        correction_type="mark_present",
        reason="Synthetic scanner offline retry",
        requested_by=volunteer.id,
        status="pending",
        is_direct=False,
        requested_at=now - timedelta(minutes=4),
    )
    corr_rejected = CorrectionRequest(
        registration_id=reg_checked_in.id,
        target_checkin_id=ci_active.id,
        correction_type="mark_absent",
        reason="Synthetic duplicate reversal attempt",
        requested_by=volunteer.id,
        status="rejected",
        is_direct=False,
        reviewed_by=org_alpha.id,
        requested_at=now - timedelta(minutes=3),
        reviewed_at=now - timedelta(minutes=2),
        review_note="Rejected in synthetic fixture",
    )
    db.session.add_all([corr_approved, corr_pending, corr_rejected])
    db.session.flush()

    ci_reversed.is_active = False
    ci_reversed.reversed_by_correction_id = corr_approved.id
    db.session.flush()

    # 6. Immutable Audit records (accepted and rejected)
    audit_ok = AuditLog(
        actor_user_id=admin.id,
        actor_role="admin",
        action="SYNTHETIC_FIXTURE_SEED",
        entity_type="event",
        entity_id=ev_published.id,
        result="accepted",
        new_state={"synthetic": True},
    )
    audit_rej = AuditLog(
        actor_user_id=part_one.id,
        actor_role="participant",
        action="EVENT_CREATE",
        entity_type="event",
        entity_id=None,
        result="rejected",
        reason_code="FORBIDDEN",
    )
    db.session.add_all([audit_ok, audit_rej])
    db.session.flush()

    # 7. Outbox events (pending, published, retry-pending/simulated failure marker)
    outbox_pending = OutboxEvent(
        event_type="registration.confirmed",
        aggregate_type="registration",
        aggregate_id=reg_checked_in.id,
        scope_event_id=ev_published.id,
        scope_session_id=sess_open.id,
        scope_participant_id=part_one.id,
        payload={"synthetic": True, "registration_id": reg_checked_in.id},
        published_at=None,
    )
    outbox_published = OutboxEvent(
        event_type="checkin.recorded",
        aggregate_type="checkin",
        aggregate_id=ci_active.id,
        scope_event_id=ev_published.id,
        scope_session_id=sess_open.id,
        scope_participant_id=part_one.id,
        payload={"synthetic": True, "checkin_id": ci_active.id},
        published_at=now - timedelta(minutes=4),
    )
    outbox_retry = OutboxEvent(
        event_type="correction.requested",
        aggregate_type="correction_request",
        aggregate_id=corr_pending.id,
        scope_event_id=ev_published.id,
        scope_session_id=sess_past_deadline.id,
        scope_participant_id=part_one.id,
        payload={"synthetic": True, "retry_simulation": True, "prior_delivery_failed": True},
        published_at=None,
    )
    db.session.add_all([outbox_pending, outbox_published, outbox_retry])
    db.session.flush()

    dataset = SyntheticDataset(
        admin_id=admin.id,
        organizer_alpha_id=org_alpha.id,
        organizer_beta_id=org_beta.id,
        volunteer_id=volunteer.id,
        participant_one_id=part_one.id,
        participant_two_id=part_two.id,
        event_published_id=ev_published.id,
        event_draft_id=ev_draft.id,
        event_cancelled_id=ev_cancelled.id,
        session_open_id=sess_open.id,
        session_past_deadline_id=sess_past_deadline.id,
        session_cancelled_id=sess_cancelled.id,
        reg_checked_in_id=reg_checked_in.id,
        reg_reversed_id=reg_reversed.id,
        reg_pending_corr_id=reg_pending_corr.id,
        reg_cancelled_id=reg_cancelled.id,
        checkin_active_id=ci_active.id,
        checkin_reversed_id=ci_reversed.id,
        correction_pending_id=corr_pending.id,
        correction_approved_id=corr_approved.id,
        correction_rejected_id=corr_rejected.id,
        invite_active_id=inv_active.id,
        invite_active_raw_token=active_raw,
        invite_expired_id=inv_expired.id,
        invite_expired_raw_token=expired_raw,
        invite_revoked_id=inv_revoked.id,
        invite_revoked_raw_token=revoked_raw,
        invite_used_id=inv_used.id,
        outbox_pending_id=outbox_pending.id,
        outbox_published_id=outbox_published.id,
        outbox_retry_pending_id=outbox_retry.id,
        audit_accepted_id=audit_ok.id,
        audit_rejected_id=audit_rej.id,
        active_checkin_raw_token=active_raw_tok,
    )
    db.session.commit()
    db.session.remove()
    return dataset


def cleanup_synthetic_dataset() -> dict[str, Any]:
    """Safely reset synthetic test tables in SQLite or verified 'eventsync_test' PostgreSQL."""
    target = assert_isolated_test_target()
    db.session.remove()
    if target != "sqlite":
        with db.engine.begin() as conn:
            existing = {
                row[0]
                for row in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                ).all()
            }
            to_truncate = [tbl for tbl in _CLEANUP_TABLES if tbl in existing]
            if to_truncate:
                conn.execute(text(f"TRUNCATE TABLE {', '.join(to_truncate)} RESTART IDENTITY CASCADE"))
        return {"target": target, "truncated": to_truncate}

    with db.engine.begin() as conn:
        for tbl in _CLEANUP_TABLES:
            conn.execute(text(f"DELETE FROM {tbl}"))
    return {"target": target, "cleared": list(_CLEANUP_TABLES)}
