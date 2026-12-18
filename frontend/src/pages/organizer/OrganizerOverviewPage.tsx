import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { CorrectionRecord, EventStatsSnapshot, EventWithSessions } from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Badge, EmptyState, SSEStatusPill } from '../../components/ui';
import { useEventStream } from '../../sse/useEventStream';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import { formatEventStatus, formatSessionStatus } from '../../utils/labels';

export function OrganizerOverviewPage() {
  const [events, setEvents] = useState<EventWithSessions[]>([]);
  const [selectedEventId, setSelectedEventId] = useState<string>('');
  const [stats, setStats] = useState<EventStatsSnapshot | null>(null);
  const [pendingCorrections, setPendingCorrections] = useState<CorrectionRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadBootstrap = useCallback(async () => {
    setLoading(true);
    try {
      const evData = await apiRequest<{ events: EventWithSessions[] }>('/organizer/events', {
        query: { page: 1, page_size: 200 },
      });
      setEvents(evData.events);
      if (!selectedEventId && evData.events.length > 0) {
        setSelectedEventId(String(evData.events[0].id));
      }
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load organizer dashboard.'));
    } finally {
      setLoading(false);
    }
  }, [selectedEventId]);

  useEffect(() => {
    void loadBootstrap();
  }, [loadBootstrap]);

  const loadEventStatsAndCorrections = useCallback(async () => {
    if (!selectedEventId) {
      setStats(null);
      return;
    }
    try {
      const [st, corr] = await Promise.all([
        apiRequest<EventStatsSnapshot>(`/organizer/events/${selectedEventId}/stats`),
        apiRequest<{ corrections: CorrectionRecord[] }>('/organizer/corrections', {
          query: { event_id: selectedEventId, status: 'pending', page: 1, page_size: 10 },
        }),
      ]);
      setStats(st);
      setPendingCorrections(corr.corrections);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load live event stats.'));
    }
  }, [selectedEventId]);

  useEffect(() => {
    void loadEventStatsAndCorrections();
  }, [loadEventStatsAndCorrections]);

  const { status: sseStatus, lastOutboxId } = useEventStream({
    streamPath: selectedEventId ? `/sse/organizer/events/${selectedEventId}` : null,
    enabled: Boolean(selectedEventId),
    onSnapshot: (snap) => {
      setStats(snap);
    },
    onDomainEvent: () => {
      void loadEventStatsAndCorrections();
    },
  });

  const sessions = stats?.sessions ?? [];
  const totalCapacity = sessions.reduce((acc, s) => acc + s.capacity, 0);
  const totalConfirmed = sessions.reduce((acc, s) => acc + s.confirmed_registrations, 0);
  const totalCheckins = sessions.reduce((acc, s) => acc + s.active_checkins, 0);

  return (
    <OrganizerShell
      pendingCorrectionsCount={pendingCorrections.length}
      headerRight={
        <div className="flex items-center gap-3 flex-wrap justify-end">
          <label className="sr-only" htmlFor="overview-event-select">
            Select managed event
          </label>
          <select
            id="overview-event-select"
            value={selectedEventId}
            onChange={(e) => setSelectedEventId(e.target.value)}
            className="rounded border border-light-outline-variant bg-light-surface-container-low px-3 py-1.5 font-title text-title-md text-light-on-surface"
          >
            {events.length === 0 && <option value="">No events created</option>}
            {events.map((ev) => (
              <option key={ev.id} value={String(ev.id)}>
                {ev.title} ({formatEventStatus(ev.status)})
              </option>
            ))}
          </select>
          <SSEStatusPill status={sseStatus} lastOutboxId={lastOutboxId ?? stats?.latest_outbox_id} />
        </div>
      }
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">
            Live Attendance & Operations Overview
          </h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Real-time registration and attendance counts across your event sessions.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link
            to="/organizer/events/new"
            className="px-3 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-sm"
          >
            + Create Event
          </Link>
          <Link
            to="/organizer/volunteers"
            className="px-3 py-2 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-sm"
          >
            Invite Volunteer
          </Link>
        </div>
      </div>

      {error && <Alert variant="error">{error}</Alert>}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading dashboard...
        </div>
      ) : events.length === 0 ? (
        <EmptyState
          icon="monitoring"
          title="No managed events yet"
          description="Create your first event and add sessions to monitor live seat reservations and check-ins."
          action={
            <Link
              to="/organizer/events/new"
              className="px-3.5 py-2 rounded bg-light-primary text-light-on-primary font-label text-label-lg"
            >
              Create First Event
            </Link>
          }
        />
      ) : (
        <>
          <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Reserved Capacity</span>
              <p className="font-headline text-headline-lg text-light-on-surface mt-1 tabular-nums">
                {totalConfirmed} / {totalCapacity}
              </p>
              <span className="font-body text-body-sm text-light-on-surface-variant">
                Confirmed participant seats
              </span>
            </div>

            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Active Check-Ins</span>
              <p className="font-headline text-headline-lg text-light-primary mt-1 tabular-nums">{totalCheckins}</p>
              <span className="font-body text-body-sm text-light-on-surface-variant">
                Checked-in attendance count
              </span>
            </div>

            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">
                Active Volunteer Assignments
              </span>
              <p className="font-headline text-headline-lg text-light-secondary mt-1 tabular-nums">
                {stats?.active_volunteer_assignments_count ?? 0}
              </p>
              <span className="font-body text-body-sm text-light-on-surface-variant">
                Assigned session checkers
              </span>
            </div>

            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Pending Corrections</span>
              <p
                className={`font-headline text-headline-lg mt-1 tabular-nums ${
                  pendingCorrections.length > 0 ? 'text-warning' : 'text-light-on-surface'
                }`}
              >
                {pendingCorrections.length}
              </p>
              <Link to="/organizer/corrections" className="font-label text-label-sm text-light-primary hover:underline">
                Review approval queue →
              </Link>
            </div>
          </section>

          {stats?.snapshot_at && (
            <p className="font-mono text-mono-sm text-light-on-surface-variant">
              Last updated: {formatDateTime(stats.snapshot_at)}
            </p>
          )}

          {/* Session Breakdown */}
          <section className="flex flex-col gap-3">
            <div className="flex items-center justify-between gap-2">
              <h2 className="font-headline text-headline-md text-light-on-surface">Session Attendance Breakdown</h2>
              <Link
                to={`/organizer/events/${selectedEventId}/sessions/new`}
                className="font-label text-label-sm text-light-primary hover:underline"
              >
                + Add Session
              </Link>
            </div>

            {sessions.length === 0 ? (
              <EmptyState
                icon="schedule"
                title="No sessions under this event"
                description="Add a workshop session to open seat reservations and live attendance tracking."
              />
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {sessions.map((s) => {
                  const pct =
                    s.confirmed_registrations > 0
                      ? Math.round((s.active_checkins / s.confirmed_registrations) * 100)
                      : 0;
                  return (
                    <article
                      key={s.session_id}
                      className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-col gap-3"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <h3 className="font-title text-title-md text-light-on-surface">{s.title}</h3>
                          <p className="font-mono text-mono-sm text-light-on-surface-variant">
                            {formatTimeRange(s.starts_at, s.ends_at)} · {s.venue || 'TBA'}
                          </p>
                        </div>
                        <Badge variant={s.status === 'scheduled' || s.status === 'ongoing' ? 'success' : 'neutral'}>
                          {formatSessionStatus(s.status)}
                        </Badge>
                      </div>

                      <div className="flex flex-col gap-1">
                        <div className="flex justify-between text-body-sm font-mono tabular-nums">
                          <span>
                            Check-ins: <strong>{s.active_checkins}</strong> / {s.confirmed_registrations} confirmed
                          </span>
                          <span>
                            Cap: {s.capacity} ({s.remaining_capacity} left)
                          </span>
                        </div>
                        <div className="w-full h-2 rounded-full bg-light-surface-container-high overflow-hidden">
                          <div
                            className="h-full bg-light-primary transition-all"
                            style={{ width: `${Math.min(100, pct)}%` }}
                          />
                        </div>
                      </div>

                      <div className="flex flex-wrap gap-2 pt-2 border-t border-light-outline-variant">
                        <Link
                          to={`/organizer/sessions/${s.session_id}/roster`}
                          className="font-label text-label-sm text-light-primary hover:underline"
                        >
                          Open Roster
                        </Link>
                        <Link
                          to={`/organizer/sessions/${s.session_id}/capacity`}
                          className="font-label text-label-sm text-light-on-surface-variant hover:underline"
                        >
                          Capacity
                        </Link>
                        <Link
                          to={`/organizer/volunteers/assignments?sessionId=${s.session_id}`}
                          className="font-label text-label-sm text-light-on-surface-variant hover:underline"
                        >
                          Volunteers
                        </Link>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </section>
        </>
      )}
    </OrganizerShell>
  );
}
