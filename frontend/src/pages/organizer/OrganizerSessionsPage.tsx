import { useCallback, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { EventWithSessions } from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Badge, EmptyState } from '../../components/ui';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import { formatEventStatus, formatSessionStatus } from '../../utils/labels';

export function OrganizerSessionsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedEventParam = searchParams.get('eventId') || '';

  const [events, setEvents] = useState<EventWithSessions[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiRequest<{ events: EventWithSessions[] }>('/organizer/events', {
        query: { page: 1, page_size: 200 },
      });
      setEvents(data.events);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load sessions.'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const filteredEvents = selectedEventParam
    ? events.filter((e) => String(e.id) === selectedEventParam)
    : events;

  const targetCreateEventId = selectedEventParam || (events[0]?.id ? String(events[0].id) : '');

  return (
    <OrganizerShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Sessions & Capacity</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Manage session schedules, venues, seat capacities, participant rosters, and volunteer assignments.
          </p>
        </div>
        {targetCreateEventId && (
          <Link
            to={`/organizer/events/${targetCreateEventId}/sessions/new`}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
          >
            <span className="material-symbols-outlined text-[18px]">add</span>
            <span>Create Session</span>
          </Link>
        )}
      </div>

      <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 font-label text-label-sm text-light-on-surface-variant">
          <span>Filter by Event:</span>
          <select
            value={selectedEventParam}
            onChange={(e) => {
              const v = e.target.value;
              setSearchParams(v ? { eventId: v } : {});
            }}
            className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-1.5 font-body text-body-md text-light-on-surface"
          >
            <option value="">All Events ({events.length})</option>
            {events.map((ev) => (
              <option key={ev.id} value={String(ev.id)}>
                {ev.title} ({formatEventStatus(ev.status)})
              </option>
            ))}
          </select>
        </label>
      </div>

      {error && <Alert variant="error">{error}</Alert>}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading sessions...
        </div>
      ) : events.length === 0 ? (
        <EmptyState
          icon="event"
          title="Create an event first"
          description="Create an event first so you can add workshop sessions to it."
          action={
            <Link
              to="/organizer/events/new"
              className="px-3.5 py-2 rounded bg-light-primary text-light-on-primary font-label text-label-lg"
            >
              Create Event
            </Link>
          }
        />
      ) : (
        <div className="flex flex-col gap-6">
          {filteredEvents.map((evt) => (
            <section key={evt.id} className="flex flex-col gap-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <h2 className="font-headline text-headline-md text-light-on-surface">{evt.title}</h2>
                  <Badge variant={evt.status === 'published' ? 'success' : 'neutral'}>
                    {formatEventStatus(evt.status)}
                  </Badge>
                </div>
                <Link
                  to={`/organizer/events/${evt.id}/sessions/new`}
                  className="font-label text-label-sm text-light-primary hover:underline"
                >
                  + Add Session to Event
                </Link>
              </div>

              {evt.sessions.length === 0 ? (
                <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 text-body-sm text-light-on-surface-variant">
                  No sessions created for this event yet.
                </div>
              ) : (
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  {evt.sessions.map((sess) => (
                    <article
                      key={sess.id}
                      className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-col justify-between gap-3"
                    >
                      <div className="flex flex-col gap-2">
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <span className="font-mono text-mono-sm text-light-on-surface-variant">
                              {sess.venue || 'Venue not set'}
                            </span>
                            <h3 className="font-title text-title-md text-light-on-surface">{sess.title}</h3>
                          </div>
                          <Badge variant={sess.status === 'scheduled' ? 'success' : 'neutral'}>
                            {formatSessionStatus(sess.status)}
                          </Badge>
                        </div>
                        <p className="font-mono text-mono-sm text-light-on-surface-variant tabular-nums">
                          {formatTimeRange(sess.starts_at, sess.ends_at)}
                        </p>
                        <div className="grid grid-cols-3 gap-2 bg-light-surface-container-low rounded p-2.5 text-center">
                          <div>
                            <span className="block font-label text-label-sm text-light-on-surface-variant">Capacity</span>
                            <span className="font-mono text-mono-md text-light-on-surface tabular-nums">
                              {sess.capacity}
                            </span>
                          </div>
                          <div>
                            <span className="block font-label text-label-sm text-light-on-surface-variant">Confirmed</span>
                            <span className="font-mono text-mono-md text-light-on-surface tabular-nums">
                              {sess.confirmed_registrations}
                            </span>
                          </div>
                          <div>
                            <span className="block font-label text-label-sm text-light-on-surface-variant">Checked In</span>
                            <span className="font-mono text-mono-md text-light-primary tabular-nums">
                              {sess.active_checkins}
                            </span>
                          </div>
                        </div>
                        <p className="font-body text-body-sm text-light-on-surface-variant">
                          Cancel cutoff: {formatDateTime(sess.cancellation_deadline)}
                        </p>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-light-outline-variant">
                        <Link
                          to={`/organizer/sessions/${sess.id}/roster`}
                          className="px-2.5 py-1.5 rounded bg-light-primary text-light-on-primary font-label text-label-sm"
                        >
                          Roster
                        </Link>
                        <Link
                          to={`/organizer/sessions/${sess.id}/capacity`}
                          className="px-2.5 py-1.5 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-sm"
                        >
                          Capacity
                        </Link>
                        <Link
                          to={`/organizer/volunteers/assignments?sessionId=${sess.id}`}
                          className="px-2.5 py-1.5 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-sm"
                        >
                          Volunteers
                        </Link>
                        <Link
                          to={`/organizer/sessions/${sess.id}/edit`}
                          className="px-2.5 py-1.5 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-sm"
                        >
                          Edit
                        </Link>
                      </div>
                    </article>
                  ))}
                </div>
              )}
            </section>
          ))}
        </div>
      )}
    </OrganizerShell>
  );
}
