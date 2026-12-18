import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { EventWithSessions, PaginationMeta } from '../../api/types';
import { PublicShell } from '../../components/Shells';
import { Alert, Badge, EmptyState, PaginationBar } from '../../components/ui';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import { formatSessionStatus } from '../../utils/labels';

export function PublicDiscoveryPage() {
  const [events, setEvents] = useState<EventWithSessions[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [search, setSearch] = useState('');
  const [submittedSearch, setSubmittedSearch] = useState('');
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadEvents = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<{ events: EventWithSessions[]; pagination?: PaginationMeta }>('/events', {
        query: {
          q: submittedSearch || undefined,
          page,
          page_size: 10,
        },
        skipAuthRedirect: true,
      });
      setEvents(data.events);
      setPagination(data.pagination ?? null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load published events.'));
    } finally {
      setLoading(false);
    }
  }, [submittedSearch, page]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  return (
    <PublicShell>
      <Alert variant="info">
        Registration is per session. Browsing an event does not register you automatically—reserve each workshop session
        you plan to attend. Back-to-back sessions ending and starting at the same time are allowed.
      </Alert>

      <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col md:flex-row md:items-end justify-between gap-4">
        <div className="flex flex-col gap-1.5 max-w-prose">
          <h1 className="font-headline text-display-lg-mobile md:text-display-lg text-light-on-surface">
            Upcoming Workshops & Sessions
          </h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Browse session schedules, venues, remaining seats, and cancellation deadlines across upcoming events.
          </p>
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            setPage(1);
            setSubmittedSearch(search.trim());
          }}
          className="w-full md:w-80 flex items-end gap-2 shrink-0"
        >
          <label className="flex-1 flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Filter events or sessions</span>
            <div className="relative flex items-center">
              <span
                className="material-symbols-outlined text-[18px] text-light-on-surface-variant absolute left-3 pointer-events-none"
                aria-hidden="true"
              >
                search
              </span>
              <input
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search title, session, or venue"
                className="w-full pl-9 pr-3 py-2 rounded bg-light-surface-container-low border border-light-outline-variant text-light-on-surface font-body text-body-md placeholder:text-light-on-surface-variant focus:border-light-primary focus:ring-1 focus:ring-light-primary"
              />
            </div>
          </label>
          <button
            type="submit"
            className="px-3.5 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
          >
            Search
          </button>
        </form>
      </section>

      {error && <Alert variant="error">{error}</Alert>}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading published sessions...
        </div>
      ) : events.length === 0 ? (
        <EmptyState
          icon="event_busy"
          title="No published events match your filter"
          description="Try clearing your search term or check back once organizers publish upcoming workshop sessions."
          action={
            submittedSearch ? (
              <button
                type="button"
                onClick={() => {
                  setSearch('');
                  setSubmittedSearch('');
                  setPage(1);
                }}
                className="px-3.5 py-2 rounded border border-light-outline-variant bg-light-surface-container-lowest font-label text-label-lg hover:bg-light-surface-container-low"
              >
                Clear Search
              </button>
            ) : undefined
          }
        />
      ) : (
        <div className="flex flex-col gap-6">
          {events.map((evt) => (
            <section key={evt.id} className="flex flex-col gap-3">
              <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                <div>
                  <div className="flex items-center gap-2 mb-1">
                    <Badge variant="success">Open Event</Badge>
                    <span className="font-mono text-mono-sm text-light-on-surface-variant">
                      {evt.sessions.length} session{evt.sessions.length === 1 ? '' : 's'}
                    </span>
                  </div>
                  <h2 className="font-headline text-headline-lg text-light-on-surface">{evt.title}</h2>
                  {evt.description && (
                    <p className="font-body text-body-md text-light-on-surface-variant mt-1">{evt.description}</p>
                  )}
                </div>
              </div>

              {evt.sessions.length === 0 ? (
                <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 text-body-sm text-light-on-surface-variant">
                  No open sessions published under this event yet.
                </div>
              ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-stretch">
                  {evt.sessions.map((sess) => {
                    const isFull = sess.remaining_capacity <= 0;
                    const isClosed = sess.status !== 'scheduled';
                    return (
                      <article
                        key={sess.id}
                        className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-col justify-between gap-4"
                      >
                        <div className="flex flex-col gap-2.5">
                          <div className="flex items-start justify-between gap-3">
                            <h3 className="font-title text-title-md text-light-on-surface">{sess.title}</h3>
                            <Badge variant={isClosed ? 'neutral' : isFull ? 'warning' : 'success'}>
                              {isClosed ? formatSessionStatus(sess.status, true) : isFull ? 'Full' : `${sess.remaining_capacity} seats left`}
                            </Badge>
                          </div>
                          {sess.description && (
                            <p className="font-body text-body-sm text-light-on-surface-variant line-clamp-2">
                              {sess.description}
                            </p>
                          )}
                          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-body-sm bg-light-surface-container-low rounded p-3">
                            <div>
                              <dt className="text-light-on-surface-variant font-label text-label-sm">Schedule</dt>
                              <dd className="font-mono text-mono-sm text-light-on-surface tabular-nums">
                                {formatTimeRange(sess.starts_at, sess.ends_at)}
                              </dd>
                            </div>
                            <div>
                              <dt className="text-light-on-surface-variant font-label text-label-sm">Venue</dt>
                              <dd className="text-light-on-surface">{sess.venue || 'TBA'}</dd>
                            </div>
                            <div>
                              <dt className="text-light-on-surface-variant font-label text-label-sm">Seats</dt>
                              <dd className="font-mono text-mono-sm text-light-on-surface tabular-nums">
                                {sess.confirmed_registrations} / {sess.capacity} reserved
                              </dd>
                            </div>
                            <div>
                              <dt className="text-light-on-surface-variant font-label text-label-sm">
                                Cancellation Deadline
                              </dt>
                              <dd className="font-mono text-mono-sm text-light-on-surface tabular-nums">
                                {formatDateTime(sess.cancellation_deadline)}
                              </dd>
                            </div>
                          </dl>
                        </div>

                        <div className="flex items-center justify-end pt-2 border-t border-light-outline-variant">
                          <Link
                            to={`/sessions/${sess.id}`}
                            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
                          >
                            <span>View Session & Register</span>
                            <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                              arrow_forward
                            </span>
                          </Link>
                        </div>
                      </article>
                    );
                  })}
                </div>
              )}
            </section>
          ))}
          <PaginationBar pagination={pagination} onPageChange={(p) => setPage(p)} />
        </div>
      )}
    </PublicShell>
  );
}
