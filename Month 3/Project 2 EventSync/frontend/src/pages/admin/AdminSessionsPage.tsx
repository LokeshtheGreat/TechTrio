import React, { useCallback, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  AdminEventItem,
  AdminSessionItem,
  PaginationMeta,
  SessionStatus,
  SessionVolunteerAssignment,
} from '../../api/types';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import {
  formatDateTime,
  formatTimeRange,
  fromLocalDateTimeInputToIso,
  toLocalDateTimeInputValue,
} from '../../utils/datetime';
import { formatEventStatus, formatSessionStatus } from '../../utils/labels';

function sessionBadge(status: SessionStatus): 'success' | 'warning' | 'error' | 'info' | 'neutral' {
  if (status === 'ongoing') return 'success';
  if (status === 'scheduled') return 'info';
  if (status === 'cancelled') return 'error';
  return 'neutral';
}

export function AdminSessionsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialEventId = searchParams.get('eventId') || '';

  const [sessions, setSessions] = useState<AdminSessionItem[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [events, setEvents] = useState<AdminEventItem[]>([]);

  const [eventFilter, setEventFilter] = useState(initialEventId);
  const [statusFilter, setStatusFilter] = useState('');
  const [search, setSearch] = useState('');
  const [submittedSearch, setSubmittedSearch] = useState('');
  const [page, setPage] = useState(1);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Create / Edit session modal
  const [formMode, setFormMode] = useState<'create' | 'edit' | null>(null);
  const [editingSession, setEditingSession] = useState<AdminSessionItem | null>(null);
  const [formEventId, setFormEventId] = useState('');
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [venue, setVenue] = useState('');
  const [startsAt, setStartsAt] = useState('');
  const [endsAt, setEndsAt] = useState('');
  const [capacity, setCapacity] = useState('30');
  const [cancellationDeadline, setCancellationDeadline] = useState('');
  const [formStatus, setFormStatus] = useState<SessionStatus>('scheduled');
  const [formBusy, setFormBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  // Capacity modal
  const [capacityTarget, setCapacityTarget] = useState<AdminSessionItem | null>(null);
  const [newCapacity, setNewCapacity] = useState('');
  const [capacityBusy, setCapacityBusy] = useState(false);
  const [capacityError, setCapacityError] = useState<string | null>(null);

  // Session detail modal
  const [detailSession, setDetailSession] = useState<AdminSessionItem | null>(null);
  const [detailAssignments, setDetailAssignments] = useState<SessionVolunteerAssignment[]>([]);
  const [detailLoading, setDetailLoading] = useState(false);

  const loadEvents = useCallback(async () => {
    try {
      const data = await apiRequest<{ events: AdminEventItem[] }>('/admin/events', {
        query: { page: 1, page_size: 200 },
      });
      setEvents(data.events);
    } catch {
      // ignore non-critical dropdown preload error
    }
  }, []);

  const loadSessions = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiRequest<{ sessions: AdminSessionItem[]; pagination?: PaginationMeta }>(
        '/admin/sessions',
        {
          query: {
            event_id: eventFilter || undefined,
            status: statusFilter || undefined,
            q: submittedSearch || undefined,
            page,
            page_size: 12,
          },
        },
      );
      setSessions(data.sessions);
      setPagination(data.pagination ?? null);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load platform sessions.'));
    } finally {
      setLoading(false);
    }
  }, [eventFilter, statusFilter, submittedSearch, page]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  useEffect(() => {
    void loadSessions();
  }, [loadSessions]);

  const eligibleCreateEvents = events.filter((e) => e.status !== 'cancelled');

  const openCreateModal = () => {
    setFormMode('create');
    setEditingSession(null);
    setFormEventId(eventFilter && eligibleCreateEvents.some((e) => String(e.id) === eventFilter)
      ? eventFilter
      : String(eligibleCreateEvents[0]?.id ?? ''));
    setTitle('');
    setDescription('');
    setVenue('');
    setStartsAt('');
    setEndsAt('');
    setCapacity('30');
    setCancellationDeadline('');
    setFormStatus('scheduled');
    setFormError(null);
  };

  const openEditModal = (sess: AdminSessionItem) => {
    setFormMode('edit');
    setEditingSession(sess);
    setFormEventId(String(sess.event_id));
    setTitle(sess.title);
    setDescription(sess.description ?? '');
    setVenue(sess.venue ?? '');
    setStartsAt(toLocalDateTimeInputValue(sess.starts_at));
    setEndsAt(toLocalDateTimeInputValue(sess.ends_at));
    setCancellationDeadline(toLocalDateTimeInputValue(sess.cancellation_deadline));
    setFormStatus(sess.status);
    setFormError(null);
  };

  const handleSaveSession = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);

    if (!startsAt || !endsAt || !cancellationDeadline) {
      setFormError('Start time, end time, and cancellation deadline are required.');
      return;
    }
    const startMs = new Date(startsAt).getTime();
    const endMs = new Date(endsAt).getTime();
    const cancelMs = new Date(cancellationDeadline).getTime();
    if (Number.isNaN(startMs) || Number.isNaN(endMs) || Number.isNaN(cancelMs)) {
      setFormError('Please enter valid dates and times.');
      return;
    }
    if (endMs <= startMs) {
      setFormError('Session end time must be after the start time.');
      return;
    }
    if (cancelMs > startMs) {
      setFormError('The cancellation deadline cannot be after the session start time.');
      return;
    }

    setFormBusy(true);
    try {
      if (formMode === 'create') {
        if (!formEventId) {
          setFormError('Please choose a parent event.');
          setFormBusy(false);
          return;
        }
        const created = await apiRequest<AdminSessionItem>(`/admin/events/${formEventId}/sessions`, {
          method: 'POST',
          body: {
            title: title.trim(),
            description: description.trim() || null,
            venue: venue.trim() || null,
            starts_at: fromLocalDateTimeInputToIso(startsAt),
            ends_at: fromLocalDateTimeInputToIso(endsAt),
            capacity: Number(capacity),
            cancellation_deadline: fromLocalDateTimeInputToIso(cancellationDeadline),
          },
        });
        setNotice(`Session "${created.title}" created.`);
      } else if (formMode === 'edit' && editingSession) {
        const updated = await apiRequest<AdminSessionItem>(`/admin/sessions/${editingSession.id}`, {
          method: 'PATCH',
          body: {
            title: title.trim(),
            description: description.trim() || null,
            venue: venue.trim() || null,
            starts_at: fromLocalDateTimeInputToIso(startsAt),
            ends_at: fromLocalDateTimeInputToIso(endsAt),
            cancellation_deadline: fromLocalDateTimeInputToIso(cancellationDeadline),
            status: formStatus,
          },
        });
        setNotice(`Session "${updated.title}" updated.`);
      }
      setFormMode(null);
      await loadSessions();
    } catch (err) {
      setFormError(formatApiErrorMessage(err, 'Unable to save session changes.'));
    } finally {
      setFormBusy(false);
    }
  };

  const handleOpenCapacity = (sess: AdminSessionItem) => {
    setCapacityTarget(sess);
    setNewCapacity(String(sess.capacity));
    setCapacityError(null);
  };

  const handleCapacitySubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!capacityTarget) return;
    setCapacityError(null);
    setCapacityBusy(true);
    try {
      const updated = await apiRequest<AdminSessionItem>(`/admin/sessions/${capacityTarget.id}/capacity`, {
        method: 'PATCH',
        body: { capacity: Number(newCapacity) },
      });
      setCapacityTarget(null);
      setNotice(`Session capacity for "${updated.title}" updated to ${updated.capacity}.`);
      await loadSessions();
    } catch (err) {
      setCapacityError(formatApiErrorMessage(err, 'Capacity update could not be applied.'));
    } finally {
      setCapacityBusy(false);
    }
  };

  const handleOpenDetail = async (sess: AdminSessionItem) => {
    setDetailSession(sess);
    setDetailAssignments([]);
    setDetailLoading(true);
    try {
      const [fresh, volData] = await Promise.all([
        apiRequest<AdminSessionItem>(`/admin/sessions/${sess.id}`),
        apiRequest<{ assignments: SessionVolunteerAssignment[] }>(`/admin/sessions/${sess.id}/volunteers`),
      ]);
      setDetailSession(fresh);
      setDetailAssignments(volData.assignments.filter((a) => a.is_active));
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load session details.'));
    } finally {
      setDetailLoading(false);
    }
  };

  return (
    <AdminShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Sessions</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Manage workshop schedules, venues, capacities, and operational summaries across all events.
          </p>
        </div>
        <Button icon="add" disabled={eligibleCreateEvents.length === 0} onClick={openCreateModal}>
          Create Session
        </Button>
      </div>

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

      {/* Search & Filter Bar */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setSubmittedSearch(search.trim());
        }}
        className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-end gap-3"
      >
        <label className="flex-1 min-w-[200px] flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Search sessions</span>
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Session title, venue, event, or organizer..."
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
          />
        </label>

        <label className="w-56 flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Event</span>
          <select
            value={eventFilter}
            onChange={(e) => {
              const val = e.target.value;
              setEventFilter(val);
              setPage(1);
              setSearchParams(val ? { eventId: val } : {});
            }}
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
          >
            <option value="">All Events</option>
            {events.map((ev) => (
              <option key={ev.id} value={String(ev.id)}>
                {ev.title} ({formatEventStatus(ev.status)})
              </option>
            ))}
          </select>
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
            <option value="scheduled">Scheduled</option>
            <option value="ongoing">In Progress</option>
            <option value="completed">Completed</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </label>

        <Button type="submit" variant="secondary">
          Filter
        </Button>
      </form>

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading sessions...
        </div>
      ) : sessions.length === 0 ? (
        <EmptyState
          icon="schedule"
          title="No sessions found"
          description={
            eligibleCreateEvents.length === 0
              ? 'Create an active event first before adding workshop sessions.'
              : 'No sessions match your active filters.'
          }
          action={
            eligibleCreateEvents.length > 0 ? (
              <Button icon="add" onClick={openCreateModal}>
                Create Session
              </Button>
            ) : (
              <Link
                to="/admin/events"
                className="px-3.5 py-2 rounded bg-light-primary text-light-on-primary font-label text-label-lg"
              >
                Go to Events
              </Link>
            )
          }
        />
      ) : (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-body-sm">
              <thead>
                <tr className="border-b border-light-outline-variant bg-light-surface-container-low font-label text-label-sm text-light-on-surface-variant">
                  <th className="py-3 px-4">Session &amp; Event</th>
                  <th className="py-3 px-4">Schedule &amp; Venue</th>
                  <th className="py-3 px-4">Capacity &amp; Seats</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-light-outline-variant">
                {sessions.map((s) => (
                  <tr key={s.id} className="hover:bg-light-surface-container-low/50 align-top">
                    <td className="py-3 px-4">
                      <button
                        type="button"
                        onClick={() => void handleOpenDetail(s)}
                        className="font-title text-title-sm text-light-primary hover:underline text-left cursor-pointer"
                      >
                        {s.title}
                      </button>
                      <p className="text-body-sm text-light-on-surface-variant mt-0.5">
                        {s.event_title} {s.organizer_name ? `· ${s.organizer_name}` : ''}
                      </p>
                    </td>
                    <td className="py-3 px-4">
                      <p className="font-mono text-mono-sm text-light-on-surface">
                        {formatTimeRange(s.starts_at, s.ends_at)}
                      </p>
                      <p className="text-body-sm text-light-on-surface-variant mt-0.5">{s.venue || 'Venue pending'}</p>
                    </td>
                    <td className="py-3 px-4 font-mono tabular-nums">
                      <p className="text-light-on-surface">
                        <strong>{s.confirmed_registrations}</strong> / {s.capacity} registered
                      </p>
                      <p className="text-light-on-surface-variant text-mono-sm">
                        {s.remaining_capacity} left · {s.active_checkins} checked in
                      </p>
                    </td>
                    <td className="py-3 px-4">
                      <Badge variant={sessionBadge(s.status)}>{formatSessionStatus(s.status)}</Badge>
                    </td>
                    <td className="py-3 px-4">
                      <div className="flex items-center justify-end gap-1.5 flex-wrap">
                        <Button size="sm" variant="ghost" onClick={() => void handleOpenDetail(s)}>
                          Details
                        </Button>
                        <Button size="sm" variant="secondary" onClick={() => openEditModal(s)}>
                          Edit
                        </Button>
                        <Button size="sm" variant="secondary" onClick={() => handleOpenCapacity(s)}>
                          Capacity
                        </Button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="px-4 pb-4">
            <PaginationBar pagination={pagination} onPageChange={(next) => setPage(next)} />
          </div>
        </div>
      )}

      {/* Create / Edit Session Modal */}
      <Modal
        open={formMode !== null}
        title={formMode === 'edit' ? 'Edit Session' : 'Create Session'}
        onClose={() => setFormMode(null)}
      >
        <form onSubmit={handleSaveSession} className="flex flex-col gap-3.5 max-h-[75vh] overflow-y-auto">
          {formError && <Alert variant="error">{formError}</Alert>}

          {formMode === 'create' ? (
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Parent Event *</span>
              <select
                required
                value={formEventId}
                onChange={(e) => setFormEventId(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              >
                {eligibleCreateEvents.map((ev) => (
                  <option key={ev.id} value={String(ev.id)}>
                    {ev.title} ({formatEventStatus(ev.status)})
                  </option>
                ))}
              </select>
            </label>
          ) : (
            editingSession && (
              <div className="bg-light-surface-container-low rounded p-2.5 text-body-sm">
                <span className="font-label text-label-sm text-light-on-surface-variant">Event: </span>
                <span className="font-medium text-light-on-surface">{editingSession.event_title}</span>
              </div>
            )
          )}

          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Session Title *</span>
            <input
              type="text"
              required
              maxLength={200}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g., Hands-On Workshop A"
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
            />
          </label>

          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Description</span>
            <textarea
              rows={2}
              maxLength={5000}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
            />
          </label>

          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Venue / Room</span>
            <input
              type="text"
              maxLength={200}
              value={venue}
              onChange={(e) => setVenue(e.target.value)}
              placeholder="e.g., Room 204"
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
            />
          </label>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Starts At *</span>
              <input
                type="datetime-local"
                required
                value={startsAt}
                onChange={(e) => setStartsAt(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Ends At *</span>
              <input
                type="datetime-local"
                required
                value={endsAt}
                onChange={(e) => setEndsAt(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
              />
            </label>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Cancellation Cutoff *</span>
              <input
                type="datetime-local"
                required
                value={cancellationDeadline}
                onChange={(e) => setCancellationDeadline(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
              />
            </label>
            {formMode === 'create' ? (
              <label className="flex flex-col gap-1">
                <span className="font-label text-label-sm text-light-on-surface-variant">Seat Capacity *</span>
                <input
                  type="number"
                  required
                  min={1}
                  max={100000}
                  value={capacity}
                  onChange={(e) => setCapacity(e.target.value)}
                  className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-mono text-body-sm"
                />
              </label>
            ) : (
              <label className="flex flex-col gap-1">
                <span className="font-label text-label-sm text-light-on-surface-variant">Session Status</span>
                <select
                  value={formStatus}
                  onChange={(e) => setFormStatus(e.target.value as SessionStatus)}
                  className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
                >
                  <option value="scheduled">Scheduled</option>
                  <option value="ongoing">In Progress</option>
                  <option value="completed">Completed</option>
                  <option value="cancelled">Cancelled</option>
                </select>
              </label>
            )}
          </div>

          <div className="flex justify-end gap-2 pt-2">
            <Button variant="secondary" onClick={() => setFormMode(null)}>
              Cancel
            </Button>
            <Button type="submit" disabled={formBusy}>
              {formBusy ? 'Saving...' : formMode === 'edit' ? 'Save Changes' : 'Create Session'}
            </Button>
          </div>
        </form>
      </Modal>

      {/* Capacity Management Modal */}
      <Modal
        open={Boolean(capacityTarget)}
        title={capacityTarget ? `Manage Capacity · ${capacityTarget.title}` : 'Manage Capacity'}
        onClose={() => setCapacityTarget(null)}
      >
        {capacityTarget && (
          <form onSubmit={handleCapacitySubmit} className="flex flex-col gap-4">
            {capacityError && <Alert variant="error">{capacityError}</Alert>}
            <div className="grid grid-cols-3 gap-2 text-center bg-light-surface-container-low border border-light-outline-variant rounded p-3">
              <div>
                <p className="font-label text-label-sm text-light-on-surface-variant">Current Limit</p>
                <p className="font-headline text-headline-md tabular-nums">{capacityTarget.capacity}</p>
              </div>
              <div>
                <p className="font-label text-label-sm text-light-on-surface-variant">Confirmed</p>
                <p className="font-headline text-headline-md text-light-primary tabular-nums">
                  {capacityTarget.confirmed_registrations}
                </p>
              </div>
              <div>
                <p className="font-label text-label-sm text-light-on-surface-variant">Remaining</p>
                <p className="font-headline text-headline-md tabular-nums">{capacityTarget.remaining_capacity}</p>
              </div>
            </div>

            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">New Seat Capacity *</span>
              <input
                type="number"
                required
                min={1}
                max={100000}
                value={newCapacity}
                onChange={(e) => setNewCapacity(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-mono text-body-md"
              />
              <span className="font-body text-body-sm text-light-on-surface-variant">
                Capacity cannot be lowered below {capacityTarget.confirmed_registrations} confirmed registrations.
              </span>
            </label>

            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setCapacityTarget(null)}>
                Cancel
              </Button>
              <Button type="submit" disabled={capacityBusy}>
                {capacityBusy ? 'Updating...' : 'Update Capacity'}
              </Button>
            </div>
          </form>
        )}
      </Modal>

      {/* Session Details Modal */}
      <Modal
        open={Boolean(detailSession)}
        title={detailSession ? detailSession.title : 'Session Details'}
        onClose={() => setDetailSession(null)}
      >
        {detailSession && (
          <div className="flex flex-col gap-4 max-h-[75vh] overflow-y-auto">
            <div className="flex items-center justify-between gap-2">
              <span className="font-label text-label-md text-light-on-surface-variant">
                {detailSession.event_title}
              </span>
              <Badge variant={sessionBadge(detailSession.status)}>
                {formatSessionStatus(detailSession.status)}
              </Badge>
            </div>

            {detailSession.description && (
              <p className="font-body text-body-sm text-light-on-surface-variant">{detailSession.description}</p>
            )}

            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 bg-light-surface-container-low border border-light-outline-variant rounded p-3 text-body-sm">
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Schedule</dt>
                <dd className="font-mono text-mono-sm text-light-on-surface">
                  {formatTimeRange(detailSession.starts_at, detailSession.ends_at)}
                </dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Venue</dt>
                <dd className="text-light-on-surface">{detailSession.venue || 'Venue pending'}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Cancellation Cutoff</dt>
                <dd className="font-mono text-mono-sm text-light-on-surface">
                  {formatDateTime(detailSession.cancellation_deadline)}
                </dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Registrations &amp; Check-Ins</dt>
                <dd className="font-mono text-mono-sm tabular-nums text-light-on-surface">
                  {detailSession.confirmed_registrations} / {detailSession.capacity} seats ·{' '}
                  {detailSession.active_checkins} checked in
                </dd>
              </div>
            </dl>

            <div className="flex flex-col gap-2">
              <h3 className="font-title text-title-sm text-light-on-surface">
                Assigned Volunteer Checkers ({detailAssignments.length})
              </h3>
              {detailLoading ? (
                <p className="text-body-sm text-light-on-surface-variant">Loading assignments...</p>
              ) : detailAssignments.length === 0 ? (
                <p className="text-body-sm text-light-on-surface-variant">
                  No volunteers are currently assigned to this session.
                </p>
              ) : (
                <div className="flex flex-col gap-1.5">
                  {detailAssignments.map((a) => (
                    <div
                      key={a.id}
                      className="flex items-center justify-between gap-2 border border-light-outline-variant rounded px-3 py-2 text-body-sm"
                    >
                      <div>
                        <p className="font-medium text-light-on-surface">{a.volunteer_name}</p>
                        <p className="text-light-on-surface-variant">{a.volunteer_email}</p>
                      </div>
                      <Badge variant="success">Active</Badge>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="flex flex-wrap gap-2 pt-2 border-t border-light-outline-variant">
              <Link
                to={`/admin/registrations?sessionId=${detailSession.id}`}
                className="px-3 py-1.5 rounded bg-light-primary text-light-on-primary font-label text-label-sm"
              >
                View Session Registrations
              </Link>
              <Link
                to={`/admin/volunteers?sessionId=${detailSession.id}`}
                className="px-3 py-1.5 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-sm"
              >
                Manage Volunteer Assignments
              </Link>
            </div>
          </div>
        )}
      </Modal>
    </AdminShell>
  );
}
