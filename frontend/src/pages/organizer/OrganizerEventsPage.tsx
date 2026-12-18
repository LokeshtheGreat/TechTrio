import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { EventStatus, EventWithSessions, PaginationMeta } from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, PaginationBar } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import { formatEventStatus } from '../../utils/labels';

export function OrganizerEventsPage() {
  const [events, setEvents] = useState<EventWithSessions[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [search, setSearch] = useState('');
  const [submittedSearch, setSubmittedSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState<string>('');
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  const loadEvents = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiRequest<{ events: EventWithSessions[]; pagination?: PaginationMeta }>(
        '/organizer/events',
        {
          query: {
            q: submittedSearch || undefined,
            status: statusFilter || undefined,
            page,
            page_size: 10,
          },
        },
      );
      setEvents(data.events);
      setPagination(data.pagination ?? null);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load events.'));
    } finally {
      setLoading(false);
    }
  }, [submittedSearch, statusFilter, page]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  const handleStatusChange = async (eventId: number, nextStatus: EventStatus) => {
    setError(null);
    setNotice(null);
    setBusyId(eventId);
    try {
      await apiRequest(`/organizer/events/${eventId}`, {
        method: 'PATCH',
        body: { status: nextStatus },
      });
      setNotice(`Event updated to ${formatEventStatus(nextStatus)}.`);
      await loadEvents();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to update event status.'));
    } finally {
      setBusyId(null);
    }
  };

  const badgeVariant = (s: EventStatus) =>
    s === 'published' ? 'success' : s === 'cancelled' ? 'error' : s === 'completed' ? 'info' : 'neutral';

  return (
    <OrganizerShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Event Management</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Create events, publish them for registration, and manage their sessions.
          </p>
        </div>
        <Link
          to="/organizer/events/new"
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
        >
          <span className="material-symbols-outlined text-[18px]">add</span>
          <span>Create Event</span>
        </Link>
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setSubmittedSearch(search.trim());
        }}
        className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-end gap-3"
      >
        <label className="flex-1 min-w-[200px] flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Search events</span>
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Title or description..."
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
          />
        </label>
        <label className="w-44 flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Status</span>
          <select
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(1);
            }}
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
          >
            <option value="">All Statuses</option>
            <option value="draft">Draft</option>
            <option value="published">Published</option>
            <option value="completed">Completed</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </label>
        <Button type="submit" variant="secondary">
          Filter
        </Button>
      </form>

      {notice && (
        <Alert variant="success" onDismiss={() => setNotice(null)}>
          {notice}
        </Alert>
      )}
      {error && (
        <Alert variant="error" onDismiss={() => setError(null)}>
          {error}
        </Alert>
      )}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading events...
        </div>
      ) : events.length === 0 ? (
        <EmptyState
          icon="event"
          title="No events found"
          description="Create your first event, then add individual workshop sessions inside it."
          action={
            <Link
              to="/organizer/events/new"
              className="inline-flex items-center px-3.5 py-2 rounded bg-light-primary text-light-on-primary font-label text-label-lg"
            >
              Create Event
            </Link>
          }
        />
      ) : (
        <div className="flex flex-col gap-3">
          {events.map((evt) => (
            <article
              key={evt.id}
              className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-col lg:flex-row lg:items-center justify-between gap-4"
            >
              <div className="flex flex-col gap-1 min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={badgeVariant(evt.status)}>{formatEventStatus(evt.status)}</Badge>
                  <span className="font-mono text-mono-sm text-light-on-surface-variant">
                    Created {formatDateTime(evt.created_at)}
                  </span>
                </div>
                <h2 className="font-title text-title-md text-light-on-surface">{evt.title}</h2>
                {evt.description && (
                  <p className="font-body text-body-sm text-light-on-surface-variant">{evt.description}</p>
                )}
                <p className="font-mono text-mono-sm text-light-on-surface-variant tabular-nums mt-1">
                  {evt.sessions.length} session{evt.sessions.length === 1 ? '' : 's'}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-2 shrink-0">
                <Link
                  to={`/organizer/sessions?eventId=${evt.id}`}
                  className="px-3 py-1.5 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-sm"
                >
                  Sessions ({evt.sessions.length})
                </Link>
                <Link
                  to={`/organizer/events/${evt.id}/sessions/new`}
                  className="px-3 py-1.5 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-sm"
                >
                  + Session
                </Link>
                <Link
                  to={`/organizer/events/${evt.id}/edit`}
                  className="px-3 py-1.5 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-sm"
                >
                  Edit
                </Link>
                {evt.status === 'draft' && (
                  <Button
                    size="sm"
                    disabled={busyId === evt.id}
                    onClick={() => handleStatusChange(evt.id, 'published')}
                  >
                    Publish
                  </Button>
                )}
                {evt.status === 'published' && (
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={busyId === evt.id}
                    onClick={() => handleStatusChange(evt.id, 'cancelled')}
                  >
                    Cancel Event
                  </Button>
                )}
              </div>
            </article>
          ))}
          <PaginationBar pagination={pagination} onPageChange={(p) => setPage(p)} />
        </div>
      )}
    </OrganizerShell>
  );
}
