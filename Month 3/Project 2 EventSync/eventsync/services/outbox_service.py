from __future__ import annotations

import atexit
import copy
import json
import os
import queue
import select as std_select
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from flask import Flask, current_app
from sqlalchemy import func, select, text

from eventsync.extensions import db
from eventsync.models import (
    Checkin,
    CorrectionRequest,
    Event,
    OutboxEvent,
    Registration,
    Session,
    User,
    UserRole,
    VolunteerAssignment,
)
from eventsync.models.types import utcnow


@dataclass(frozen=True, slots=True)
class OutboxEventSnapshot:
    """Immutable plain-data snapshot of an OutboxEvent for post-commit broker fanout."""

    id: int
    event_type: str
    aggregate_type: str
    aggregate_id: int
    scope_event_id: int | None
    scope_session_id: int | None
    scope_participant_id: int | None
    payload: dict[str, Any]
    created_at: datetime | None


def _snapshot_outbox_event(evt: OutboxEvent | OutboxEventSnapshot) -> OutboxEventSnapshot:
    """Capture required outbox attributes into an immutable snapshot while session is active."""
    if isinstance(evt, OutboxEventSnapshot):
        return evt
    return OutboxEventSnapshot(
        id=int(evt.id),
        event_type=str(evt.event_type),
        aggregate_type=str(evt.aggregate_type),
        aggregate_id=int(evt.aggregate_id),
        scope_event_id=evt.scope_event_id,
        scope_session_id=evt.scope_session_id,
        scope_participant_id=evt.scope_participant_id,
        payload=copy.deepcopy(evt.payload),
        created_at=evt.created_at,
    )


@dataclass(eq=False)
class SSESubscriber:
    """Represents a single connected SSE client subscription."""

    scope_type: str  # "participant" | "volunteer" | "organizer" | "admin"
    user_id: int
    event_id: int | None = None
    session_id: int | None = None
    queue: queue.Queue[dict[str, Any]] = field(default_factory=lambda: queue.Queue(maxsize=256))
    seen_outbox_ids: set[int] = field(default_factory=set)

    def matches(self, evt: OutboxEvent | OutboxEventSnapshot) -> bool:
        if self.scope_type == "participant":
            return evt.scope_participant_id == self.user_id
        if self.scope_type == "volunteer":
            return self.session_id is not None and evt.scope_session_id == self.session_id
        if self.scope_type in ("organizer", "admin"):
            return self.event_id is not None and evt.scope_event_id == self.event_id
        return False

    def push_outbox_event(self, evt: OutboxEvent | OutboxEventSnapshot) -> None:
        if evt.id in self.seen_outbox_ids:
            return
        self.seen_outbox_ids.add(evt.id)
        if len(self.seen_outbox_ids) > 2048:
            self.seen_outbox_ids = set(sorted(self.seen_outbox_ids)[-1024:])
        message = {
            "id": str(evt.id),
            "event": evt.event_type,
            "data": {
                "outbox_id": evt.id,
                "event_type": evt.event_type,
                "aggregate_type": evt.aggregate_type,
                "aggregate_id": evt.aggregate_id,
                "scope_event_id": evt.scope_event_id,
                "scope_session_id": evt.scope_session_id,
                "scope_participant_id": evt.scope_participant_id,
                "payload": copy.deepcopy(evt.payload),
                "created_at": evt.created_at.isoformat() if evt.created_at else None,
            },
        }
        try:
            self.queue.put_nowait(message)
        except queue.Full:
            try:
                while not self.queue.empty():
                    self.queue.get_nowait()
                self.queue.put_nowait(
                    {
                        "event": "connection_status",
                        "data": {
                            "status": "stale",
                            "reason": "subscriber_queue_overflow",
                            "timestamp": utcnow().isoformat(),
                        },
                    }
                )
            except queue.Full:
                pass


class OutboxBroker:
    """Thread-safe local fanout broker fed by transactional outbox + LISTEN/NOTIFY or Redis."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[SSESubscriber] = set()
        self._listener_started = False
        self._listener_pid: int | None = None
        self._listener_generation = 0
        self._listener_stop_event: threading.Event | None = None
        self._listener_thread: threading.Thread | None = None
        self._retiring_listeners: list[tuple[threading.Thread, threading.Event, int]] = []
        self._pending_listener_app: Flask | None = None
        self._atexit_registered = False

    def register(self, subscriber: SSESubscriber) -> None:
        with self._lock:
            self._subscribers.add(subscriber)

    def unregister(self, subscriber: SSESubscriber) -> None:
        with self._lock:
            self._subscribers.discard(subscriber)

    def fanout(self, events: Sequence[OutboxEvent | OutboxEventSnapshot]) -> None:
        if not events:
            return
        with self._lock:
            subs = list(self._subscribers)
        for evt in events:
            for sub in subs:
                if sub.matches(evt):
                    sub.push_outbox_event(evt)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def notify_status_for_session(self, session_id: int, status: str, reason: str) -> None:
        with self._lock:
            subs = [s for s in self._subscribers if s.scope_type == "volunteer" and s.session_id == session_id]
        for sub in subs:
            try:
                sub.queue.put_nowait(
                    {
                        "event": "connection_status",
                        "data": {"status": status, "reason": reason, "timestamp": utcnow().isoformat()},
                    }
                )
            except queue.Full:
                pass


broker = OutboxBroker()


def enqueue_outbox_event(
    *,
    event_type: str,
    aggregate_type: str,
    aggregate_id: int,
    payload: dict[str, Any],
    scope_event_id: int | None = None,
    scope_session_id: int | None = None,
    scope_participant_id: int | None = None,
) -> OutboxEvent:
    """Write an outbox row inside the active DB transaction and emit transactional pg_notify."""
    evt = OutboxEvent(
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        scope_event_id=scope_event_id,
        scope_session_id=scope_session_id,
        scope_participant_id=scope_participant_id,
        payload=payload,
    )
    db.session.add(evt)
    db.session.flush()

    bind = db.session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        db.session.execute(
            text("SELECT pg_notify('eventsync_outbox', :payload)"),
            {"payload": json.dumps({"outbox_id": evt.id})},
        )
    return evt


def dispatch_unpublished_outbox(
    *,
    limit: int = 100,
    target_broker: OutboxBroker | None = None,
) -> list[OutboxEventSnapshot]:
    """Claim unpublished committed outbox events, mark published_at, and fan out locally.

    Transaction ownership:
    - This function owns its transaction boundary and commits or rolls back internally.
    - When unpublished events are claimed, it snapshots fields before committing
      ``published_at`` so post-commit fanout triggers no ORM refresh queries.
    - When no unpublished events exist, it rolls back the empty read transaction and returns ``[]``.
    - Callers MUST invoke this function only after their business transaction has committed, and
      MUST NOT call it while unrelated uncommitted business changes are pending in the same session.
    """
    active_broker = target_broker or broker
    bind = db.session.get_bind()
    stmt = (
        select(OutboxEvent)
        .where(OutboxEvent.published_at.is_(None))
        .order_by(OutboxEvent.id.asc())
        .limit(limit)
    )
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    events = list(db.session.scalars(stmt).all())
    if not events:
        db.session.rollback()
        return []

    now = utcnow()
    for evt in events:
        evt.published_at = now
    snapshots = [_snapshot_outbox_event(evt) for evt in events]
    db.session.commit()
    active_broker.fanout(snapshots)
    return snapshots


def relay_catchup_to_broker(
    target_broker: OutboxBroker | None = None,
    *,
    lookback_seconds: int = 60,
    limit: int = 200,
) -> list[OutboxEventSnapshot]:
    """Fan out committed outbox events in a safe lookback window (or unpublished) to a worker broker.

    Avoids losing out-of-order commits or events whose published_at was marked by another worker;
    SSESubscriber.push_outbox_event deduplicates by stable outbox_events.id (at-least-once).
    """
    from datetime import timedelta

    active_broker = target_broker or broker
    cutoff = utcnow() - timedelta(seconds=lookback_seconds)
    stmt = (
        select(OutboxEvent)
        .where((OutboxEvent.published_at.is_(None)) | (OutboxEvent.created_at >= cutoff))
        .order_by(OutboxEvent.id.asc())
        .limit(limit)
    )
    events = list(db.session.scalars(stmt).all())
    if not events:
        db.session.rollback()
        return []
    snapshots = [_snapshot_outbox_event(evt) for evt in events]
    db.session.commit()
    active_broker.fanout(snapshots)
    return snapshots


def fanout_committed_outbox_after_commit() -> None:
    """Best-effort immediate local/relay dispatch after commit for single-worker or test runs."""
    try:
        dispatch_unpublished_outbox(limit=50)
    except Exception:
        db.session.rollback()


def _open_dedicated_pg_listen_connection(app: Flask):
    """Open an unpooled psycopg2 connection dedicated solely to PostgreSQL LISTEN/NOTIFY.

    Production connection budget per Render worker (--workers 1, DB_POOL_SIZE=2, DB_MAX_OVERFLOW=2):
    - 1 dedicated LISTEN connection
    - 2 SQLAlchemy base pool connections + up to 2 overflow connections
    - 5 total connections per worker at peak (up to 10 during two-instance deploy overlap)
    """
    import psycopg2

    cargs, cparams = db.engine.dialect.create_connect_args(db.engine.url)
    cparams.setdefault("connect_timeout", int(app.config.get("DB_CONNECT_TIMEOUT_SECONDS") or 10))
    cparams.setdefault("keepalives", 1)
    cparams.setdefault("keepalives_idle", 30)
    cparams.setdefault("keepalives_interval", 10)
    cparams.setdefault("keepalives_count", 5)
    return psycopg2.connect(*cargs, **cparams)


def _prune_retiring_listeners_locked(current_pid: int) -> None:
    """Drop exited or pre-fork parent retiring listener entries while holding broker._lock."""
    broker._retiring_listeners = [
        (th, ev, pid)
        for (th, ev, pid) in broker._retiring_listeners
        if pid == current_pid and th.is_alive()
    ]


def _start_listener_locked(
    app: Flask,
    *,
    current_pid: int,
    wait_for_thread: threading.Thread | None = None,
) -> None:
    """Spawn a new PostgreSQL LISTEN listener generation; caller must hold broker._lock."""
    if app.config.get("TESTING"):
        return
    uri = str(app.config.get("SQLALCHEMY_DATABASE_URI") or "")
    if not uri.lower().startswith("postgresql"):
        return

    def _listen_loop(
        stop_event: threading.Event,
        owner_pid: int,
        previous_thread: threading.Thread | None,
    ) -> None:
        if previous_thread is not None and previous_thread is not threading.current_thread():
            previous_thread.join(timeout=1.0)
        try:
            while not stop_event.is_set():
                raw_conn = None
                cur = None
                with app.app_context():
                    try:
                        raw_conn = _open_dedicated_pg_listen_connection(app)
                        if stop_event.is_set():
                            break
                        raw_conn.set_isolation_level(0)
                        cur = raw_conn.cursor()
                        cur.execute("LISTEN eventsync_outbox;")
                        if stop_event.is_set():
                            break
                        # Catch up any committed events from before/during listener startup
                        try:
                            relay_catchup_to_broker(broker)
                        finally:
                            db.session.remove()
                        while not stop_event.is_set():
                            if std_select.select([raw_conn], [], [], 5.0) == ([], [], []):
                                if stop_event.is_set():
                                    break
                                try:
                                    relay_catchup_to_broker(broker)
                                finally:
                                    db.session.remove()
                                continue
                            if stop_event.is_set():
                                break
                            raw_conn.poll()
                            notified_snapshots: list[OutboxEventSnapshot] = []
                            try:
                                while raw_conn.notifies:
                                    note = raw_conn.notifies.pop(0)
                                    try:
                                        data = json.loads(note.payload)
                                        outbox_id = int(data["outbox_id"])
                                    except (ValueError, KeyError, TypeError):
                                        continue
                                    evt = db.session.get(OutboxEvent, outbox_id)
                                    if evt is not None:
                                        notified_snapshots.append(_snapshot_outbox_event(evt))
                                if notified_snapshots:
                                    broker.fanout(notified_snapshots)
                                relay_catchup_to_broker(broker)
                            finally:
                                db.session.remove()
                    except Exception as exc:
                        try:
                            db.session.rollback()
                        except Exception:
                            pass
                        finally:
                            db.session.remove()
                        app.logger.warning(
                            "PostgreSQL outbox listener reconnecting after transient error (%s).",
                            type(exc).__name__,
                        )
                        stop_event.wait(2.0)
                    finally:
                        db.session.remove()
                        if cur is not None:
                            try:
                                cur.close()
                            except Exception:
                                pass
                        if raw_conn is not None:
                            try:
                                raw_conn.close()
                            except Exception:
                                pass
        finally:
            current_thread = threading.current_thread()
            with broker._lock:
                broker._retiring_listeners = [
                    (th, ev, pid)
                    for (th, ev, pid) in broker._retiring_listeners
                    if th is not current_thread and ev is not stop_event
                ]
                if (
                    broker._listener_stop_event is stop_event
                    and broker._listener_thread is current_thread
                ):
                    broker._listener_started = False
                    broker._listener_pid = None
                    broker._listener_stop_event = None
                    broker._listener_thread = None

                live_pid = os.getpid()
                _prune_retiring_listeners_locked(live_pid)
                has_live_listener = (
                    (
                        broker._listener_thread is not None
                        and broker._listener_pid == live_pid
                        and broker._listener_thread.is_alive()
                    )
                    or bool(broker._retiring_listeners)
                )
                if broker._pending_listener_app is not None and not has_live_listener:
                    pending_app = broker._pending_listener_app
                    broker._pending_listener_app = None
                    _start_listener_locked(
                        pending_app,
                        current_pid=live_pid,
                        wait_for_thread=current_thread,
                    )

    broker._listener_generation += 1
    generation = broker._listener_generation
    stop_event = threading.Event()
    thread = threading.Thread(
        target=_listen_loop,
        args=(stop_event, current_pid, wait_for_thread),
        name=f"eventsync-pg-outbox-listener-{generation}",
        daemon=True,
    )
    broker._listener_started = True
    broker._listener_pid = current_pid
    broker._listener_stop_event = stop_event
    broker._listener_thread = thread
    if not broker._atexit_registered:
        atexit.register(stop_pg_outbox_listener)
        broker._atexit_registered = True
    thread.start()


def stop_pg_outbox_listener() -> None:
    """Signal the active PostgreSQL outbox listener generation to exit cleanly without blocking."""
    current_pid = os.getpid()
    with broker._lock:
        broker._pending_listener_app = None
        _prune_retiring_listeners_locked(current_pid)
        active_thread = broker._listener_thread
        active_stop = broker._listener_stop_event
        active_pid = broker._listener_pid
        if active_stop is not None:
            active_stop.set()
        if (
            active_thread is not None
            and active_stop is not None
            and active_pid == current_pid
            and active_thread.is_alive()
        ):
            broker._retiring_listeners.append((active_thread, active_stop, active_pid))
        broker._listener_started = False
        broker._listener_pid = None
        broker._listener_stop_event = None
        broker._listener_thread = None


def start_pg_outbox_listener(app: Flask) -> None:
    """Start background PostgreSQL LISTEN/NOTIFY listener, deferring if an old one is still exiting."""
    if app.config.get("TESTING"):
        return
    uri = str(app.config.get("SQLALCHEMY_DATABASE_URI") or "")
    if not uri.lower().startswith("postgresql"):
        return

    current_pid = os.getpid()
    with broker._lock:
        if broker._listener_pid is not None and broker._listener_pid != current_pid:
            # Child process after fork(): discard inherited parent-process bookkeeping only.
            broker._listener_started = False
            broker._listener_pid = None
            broker._listener_stop_event = None
            broker._listener_thread = None
            broker._pending_listener_app = None

        _prune_retiring_listeners_locked(current_pid)

        if (
            broker._listener_started
            and broker._listener_pid == current_pid
            and broker._listener_thread is not None
            and broker._listener_thread.is_alive()
        ):
            if broker._listener_stop_event is not None and broker._listener_stop_event.is_set():
                broker._pending_listener_app = app
            return

        if broker._retiring_listeners:
            broker._pending_listener_app = app
            return

        broker._pending_listener_app = None
        _start_listener_locked(app, current_pid=current_pid)


def build_authoritative_snapshot(
    *,
    scope_type: str,
    user_id: int,
    event_id: int | None = None,
    session_id: int | None = None,
) -> dict[str, Any]:
    """Query authoritative database state to repair client state on connect/reconnect."""
    latest_outbox_id = db.session.scalar(select(func.max(OutboxEvent.id))) or 0

    if scope_type == "participant":
        regs = db.session.scalars(
            select(Registration)
            .where(Registration.participant_id == user_id)
            .order_by(Registration.registered_at.desc())
        ).all()
        items = []
        for reg in regs:
            has_active_checkin = (
                db.session.scalar(
                    select(Checkin.id).where(
                        Checkin.registration_id == reg.id,
                        Checkin.is_active.is_(True),
                    )
                )
                is not None
            )
            pending_corr = db.session.scalar(
                select(CorrectionRequest.id).where(
                    CorrectionRequest.registration_id == reg.id,
                    CorrectionRequest.status == "pending",
                )
            )
            items.append(
                {
                    "registration_id": reg.id,
                    "registration_code": reg.registration_code,
                    "session_id": reg.session_id,
                    "status": reg.status,
                    "checked_in": has_active_checkin,
                    "has_pending_correction": pending_corr is not None,
                }
            )
        return {
            "scope": "participant",
            "latest_outbox_id": latest_outbox_id,
            "snapshot_at": utcnow().isoformat(),
            "registrations": items,
        }

    if scope_type == "volunteer":
        assert session_id is not None
        sess = db.session.get(Session, session_id)
        confirmed_count = (
            db.session.scalar(
                select(func.count(Registration.id)).where(
                    Registration.session_id == session_id,
                    Registration.status == "confirmed",
                )
            )
            or 0
        )
        checked_in_count = (
            db.session.scalar(
                select(func.count(Checkin.id))
                .join(Registration, Registration.id == Checkin.registration_id)
                .where(Registration.session_id == session_id, Checkin.is_active.is_(True))
            )
            or 0
        )
        pending_corrections = (
            db.session.scalar(
                select(func.count(CorrectionRequest.id))
                .join(Registration, Registration.id == CorrectionRequest.registration_id)
                .where(
                    Registration.session_id == session_id,
                    CorrectionRequest.status == "pending",
                )
            )
            or 0
        )
        return {
            "scope": "volunteer",
            "session_id": session_id,
            "latest_outbox_id": latest_outbox_id,
            "snapshot_at": utcnow().isoformat(),
            "session_status": sess.status if sess else None,
            "capacity": sess.capacity if sess else 0,
            "confirmed_registrations": confirmed_count,
            "active_checkins": checked_in_count,
            "pending_corrections": pending_corrections,
            "email_masked": bool(current_app.config.get("VOLUNTEER_SSE_MASK_EMAIL", True)),
        }

    assert event_id is not None
    event = db.session.get(Event, event_id)
    sessions_list = db.session.scalars(
        select(Session).where(Session.event_id == event_id).order_by(Session.starts_at.asc())
    ).all()
    session_stats = []
    for s in sessions_list:
        confirmed_count = (
            db.session.scalar(
                select(func.count(Registration.id)).where(
                    Registration.session_id == s.id,
                    Registration.status == "confirmed",
                )
            )
            or 0
        )
        checked_in_count = (
            db.session.scalar(
                select(func.count(Checkin.id))
                .join(Registration, Registration.id == Checkin.registration_id)
                .where(Registration.session_id == s.id, Checkin.is_active.is_(True))
            )
            or 0
        )
        pending_corr = (
            db.session.scalar(
                select(func.count(CorrectionRequest.id))
                .join(Registration, Registration.id == CorrectionRequest.registration_id)
                .where(Registration.session_id == s.id, CorrectionRequest.status == "pending")
            )
            or 0
        )
        session_stats.append(
            {
                "session_id": s.id,
                "title": s.title,
                "venue": s.venue,
                "starts_at": s.starts_at.isoformat(),
                "ends_at": s.ends_at.isoformat(),
                "status": s.status,
                "capacity": s.capacity,
                "confirmed_registrations": confirmed_count,
                "remaining_capacity": max(0, s.capacity - confirmed_count),
                "active_checkins": checked_in_count,
                "pending_corrections": pending_corr,
            }
        )
    active_volunteers = (
        db.session.scalar(
            select(func.count(VolunteerAssignment.id))
            .join(Session, Session.id == VolunteerAssignment.session_id)
            .where(Session.event_id == event_id, VolunteerAssignment.is_active.is_(True))
        )
        or 0
    )
    return {
        "scope": scope_type,
        "event_id": event_id,
        "event_status": event.status if event else None,
        "latest_outbox_id": latest_outbox_id,
        "snapshot_at": utcnow().isoformat(),
        "active_volunteer_assignments_count": int(active_volunteers),
        "sessions": session_stats,
    }


def verify_stream_authorization(
    *,
    scope_type: str,
    user_id: int,
    event_id: int | None = None,
    session_id: int | None = None,
) -> bool:
    """Re-verify user, role, and resource authorization for SSE connections."""
    user = db.session.get(User, user_id)
    if user is None or not user.is_active or user.email_verified_at is None:
        return False

    roles = set(
        db.session.scalars(
            select(UserRole.role).where(UserRole.user_id == user_id, UserRole.is_active.is_(True))
        ).all()
    )
    if scope_type == "participant":
        return "participant" in roles
    if scope_type == "volunteer":
        if "volunteer" not in roles or session_id is None:
            return False
        assignment = db.session.scalar(
            select(VolunteerAssignment.id).where(
                VolunteerAssignment.volunteer_id == user_id,
                VolunteerAssignment.session_id == session_id,
                VolunteerAssignment.is_active.is_(True),
            )
        )
        return assignment is not None
    if scope_type == "organizer":
        if "organizer" not in roles or event_id is None:
            return False
        event = db.session.get(Event, event_id)
        return event is not None and event.organizer_id == user_id
    if scope_type == "admin":
        if "admin" not in roles or event_id is None:
            return False
        event = db.session.get(Event, event_id)
        return event is not None
    return False
