import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  AdminEventItem,
  AdminUserSummary,
  EventStatus,
  PaginationMeta,
} from '../../api/types';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import { formatEventStatus, formatSessionStatus } from '../../utils/labels';

function eventStatusBadge(status: EventStatus): 'success' | 'warning' | 'error' | 'info' | 'neutral' {
  if (status === 'published') return 'success';
  if (status === 'cancelled') return 'error';
  if (status === 'completed') return 'info';
  return 'warning';
}

function summarizeVenues(ev: AdminEventItem): string {
  const venues = Array.from(
    new Set(
      (ev.sessions ?? [])
        .map((s) => (s.venue || '').trim())
        .filter(Boolean),
    ),
  );
  if (venues.length === 0) return (ev.sessions?.length ?? 0) > 0 ? 'Venue pending' : 'No sessions yet';
  if (venues.length === 1) return venues[0];
  return `${venues[0]} (+${venues.length - 1} more)`;
}

function summarizeSchedule(ev: AdminEventItem): string {
  const sessions = ev.sessions ?? [];
  if (sessions.length === 0) return 'Not scheduled';
  const sortedStarts = [...sessions].sort(
    (a, b) => new Date(a.starts_at).getTime() - new Date(b.starts_at).getTime(),
  );
  const sortedEnds = [...sessions].sort(
    (a, b) => new Date(b.ends_at).getTime() - new Date(a.ends_at).getTime(),
  );
  if (sessions.length === 1) {
    return formatTimeRange(sortedStarts[0].starts_at, sortedStarts[0].ends_at);
  }
  return `${formatDateTime(sortedStarts[0].starts_at)} – ${formatDateTime(sortedEnds[0].ends_at)}`;
}

export function AdminEventsPage() {
  const [events, setEvents] = useState<AdminEventItem[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [organizers, setOrganizers] = useState<AdminUserSummary[]>([]);

  const [search, setSearch] = useState('');
  const [submittedSearch, setSubmittedSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [organizerFilter, setOrganizerFilter] = useState('');
  const [page, setPage] = useState(1);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Create modal state
  const [createOpen, setCreateOpen] = useState(false);
  const [createTitle, setCreateTitle] = useState('');
  const [createDesc, setCreateDesc] = useState('');
  const [createOwnerId, setCreateOwnerId] = useState('');
  const [createBusy, setCreateBusy] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // Edit modal state
  const [editTarget, setEditTarget] = useState<AdminEventItem | null>(null);
  const [editTitle, setEditTitle] = useState('');
  const [editDesc, setEditDesc] = useState('');
  const [editStatus, setEditStatus] = useState<EventStatus>('draft');
  const [editBusy, setEditBusy] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);

  // Publish / Cancel confirmation modal
  const [confirmTransition, setConfirmTransition] = useState<{
    event: AdminEventItem;
    nextStatus: EventStatus;
  } | null>(null);
  const [transitionBusy, setTransitionBusy] = useState(false);
  const [transitionError, setTransitionError] = useState<string | null>(null);

  // Detail modal
  const [detailEvent, setDetailEvent] = useState<AdminEventItem | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const loadOrganizers = useCallback(async () => {
    try {
      const res = await apiRequest<{ users: AdminUserSummary[] }>('/admin/users', {
        query: { role: 'organizer', status: 'active', page: 1, page_size: 200 },
      });
      setOrganizers(res.users);
    } catch {
      // Non-fatal: administrator can still create self-owned events
    }
  }, []);

  const loadEvents = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiRequest<{ events: AdminEventItem[]; pagination?: PaginationMeta }>('/admin/events', {
        query: {
          q: submittedSearch || undefined,
          status: statusFilter || undefined,
          organizer_id: organizerFilter || undefined,
          page,
          page_size: 10,
        },
      });
      setEvents(res.events);
      setPagination(res.pagination ?? null);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load platform events right now.'));
    } finally {
      setLoading(false);
    }
  }, [submittedSearch, statusFilter, organizerFilter, page]);

  useEffect(() => {
    void loadOrganizers();
  }, [loadOrganizers]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  const handleOpenDetail = async (ev: AdminEventItem) => {
    setDetailEvent(ev);
    setDetailLoading(true);
    try {
      const fresh = await apiRequest<AdminEventItem>(`/admin/events/${ev.id}`);
      setDetailEvent(fresh);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load full event details.'));
    } finally {
      setDetailLoading(false);
    }
  };

  const handleCreateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanTitle = createTitle.trim();
    if (!cleanTitle) {
      setCreateError('Please enter an event title.');
      return;
    }
    setCreateError(null);
    setCreateBusy(true);
    try {
      const created = await apiRequest<AdminEventItem>('/admin/events', {
        method: 'POST',
        body: {
          title: cleanTitle,
          description: createDesc.trim() || null,
          ...(createOwnerId ? { organizer_id: Number(createOwnerId) } : {}),
        },
      });
      setCreateOpen(false);
      setCreateTitle('');
      setCreateDesc('');
      setCreateOwnerId('');
      setNotice(`Event "${created.title}" created as a draft.`);
      setPage(1);
      await loadEvents();
    } catch (err) {
      setCreateError(formatApiErrorMessage(err, 'Unable to create event.'));
    } finally {
      setCreateBusy(false);
    }
  };

  const openEditModal = (ev: AdminEventItem) => {
    setEditTarget(ev);
    setEditTitle(ev.title);
    setEditDesc(ev.description ?? '');
    setEditStatus(ev.status);
    setEditError(null);
  };

  const handleEditSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editTarget) return;
    const cleanTitle = editTitle.trim();
    if (!cleanTitle) {
      setEditError('Please enter an event title.');
      return;
    }
    setEditError(null);
    setEditBusy(true);
    try {
      const updated = await apiRequest<AdminEventItem>(`/admin/events/${editTarget.id}`, {
        method: 'PATCH',
        body: {
          title: cleanTitle,
          description: editDesc.trim() || null,
          status: editStatus,
        },
      });
      setEditTarget(null);
      setNotice(`Event "${updated.title}" updated.`);
      await loadEvents();
      if (detailEvent && detailEvent.id === updated.id) {
        setDetailEvent(updated);
      }
    } catch (err) {
      setEditError(formatApiErrorMessage(err, 'Unable to save event changes.'));
    } finally {
      setEditBusy(false);
    }
  };

  const handleConfirmStatusTransition = async () => {
    if (!confirmTransition) return;
    setTransitionError(null);
    setTransitionBusy(true);
    try {
      const updated = await apiRequest<AdminEventItem>(`/admin/events/${confirmTransition.event.id}`, {
        method: 'PATCH',
        body: { status: confirmTransition.nextStatus },
      });
      setConfirmTransition(null);
      setNotice(`Event "${updated.title}" marked ${formatEventStatus(updated.status)}.`);
      await loadEvents();
      if (detailEvent && detailEvent.id === updated.id) {
        setDetailEvent(updated);
      }
    } catch (err) {
      setTransitionError(formatApiErrorMessage(err, 'Unable to change event status.'));
    } finally {
      setTransitionBusy(false);
    }
  };

  return (
    <AdminShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Events</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Manage events across all organizers, review child sessions, and publish or cancel events.
          </p>
        </div>
        <Button
          icon="add"
          onClick={() => {
            setCreateError(null);
            setCreateOpen(true);
          }}
        >
          Create Event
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

      {/* Search & Filters */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setSubmittedSearch(search.trim());
        }}
        className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-end gap-3"
      >
        <label className="flex-1 min-w-[220px] flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Search events</span>
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Title, organizer, venue, or session..."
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

        <label className="w-56 flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Organizer</span>
          <select
            value={organizerFilter}
            onChange={(e) => {
              setOrganizerFilter(e.target.value);
              setPage(1);
            }}
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
          >
            <option value="">All Organizers</option>
            {organizers.map((org) => (
              <option key={org.id} value={String(org.id)}>
                {org.full_name}
              </option>
            ))}
          </select>
        </label>

        <Button type="submit" variant="secondary">
          Filter
        </Button>
      </form>

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading platform events...
        </div>
      ) : events.length === 0 ? (
        <EmptyState
          icon="event"
          title="No matching events"
          description={
            submittedSearch || statusFilter || organizerFilter
              ? 'No events match your current search or filter settings.'
              : 'No events have been created on the platform yet.'
          }
          action={
            <Button
              icon="add"
              onClick={() => {
                setCreateError(null);
                setCreateOpen(true);
              }}
            >
              Create Event
            </Button>
          }
        />
      ) : (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-body-sm">
              <thead>
                <tr className="border-b border-light-outline-variant bg-light-surface-container-low font-label text-label-sm text-light-on-surface-variant">
                  <th className="py-3 px-4">Event</th>
                  <th className="py-3 px-4">Organizer</th>
                  <th className="py-3 px-4">Schedule &amp; Venue</th>
                  <th className="py-3 px-4">Sessions</th>
                  <th className="py-3 px-4">Registrations</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-light-outline-variant">
                {events.map((ev) => {
                  const sessList = ev.sessions ?? [];
                  const confirmed = sessList.reduce((acc, s) => acc + s.confirmed_registrations, 0);
                  const capacity = sessList.reduce((acc, s) => acc + s.capacity, 0);
                  return (
                    <tr key={ev.id} className="hover:bg-light-surface-container-low/50 align-top">
                      <td className="py-3 px-4 max-w-[260px]">
                        <button
                          type="button"
                          onClick={() => void handleOpenDetail(ev)}
                          className="font-title text-title-sm text-light-primary hover:underline text-left cursor-pointer"
                        >
                          {ev.title}
                        </button>
                        {ev.description && (
                          <p className="text-body-sm text-light-on-surface-variant line-clamp-2 mt-0.5">
                            {ev.description}
                          </p>
                        )}
                      </td>
                      <td className="py-3 px-4">
                        <p className="font-medium text-light-on-surface">{ev.organizer_name || 'Administrator'}</p>
                        {ev.organizer_email && (
                          <p className="text-body-sm text-light-on-surface-variant">{ev.organizer_email}</p>
                        )}
                      </td>
                      <td className="py-3 px-4">
                        <p className="font-mono text-mono-sm text-light-on-surface">{summarizeSchedule(ev)}</p>
                        <p className="text-body-sm text-light-on-surface-variant mt-0.5">{summarizeVenues(ev)}</p>
                      </td>
                      <td className="py-3 px-4 font-mono tabular-nums">
                        {sessList.length}
                      </td>
                      <td className="py-3 px-4 font-mono tabular-nums">
                        {confirmed} / {capacity}
                      </td>
                      <td className="py-3 px-4">
                        <Badge variant={eventStatusBadge(ev.status)}>{formatEventStatus(ev.status)}</Badge>
                      </td>
                      <td className="py-3 px-4">
                        <div className="flex items-center justify-end gap-1.5 flex-wrap">
                          <Button size="sm" variant="ghost" onClick={() => void handleOpenDetail(ev)}>
                            Details
                          </Button>
                          <Button size="sm" variant="secondary" onClick={() => openEditModal(ev)}>
                            Edit
                          </Button>
                          {ev.status === 'draft' && (
                            <Button
                              size="sm"
                              onClick={() => {
                                setTransitionError(null);
                                setConfirmTransition({ event: ev, nextStatus: 'published' });
                              }}
                            >
                              Publish
                            </Button>
                          )}
                          {(ev.status === 'draft' || ev.status === 'published') && (
                            <Button
                              size="sm"
                              variant="danger"
                              onClick={() => {
                                setTransitionError(null);
                                setConfirmTransition({ event: ev, nextStatus: 'cancelled' });
                              }}
                            >
                              Cancel
                            </Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div className="px-4 pb-4">
            <PaginationBar pagination={pagination} onPageChange={(next) => setPage(next)} />
          </div>
        </div>
      )}

      {/* Create Event Modal */}
      <Modal open={createOpen} title="Create Event" onClose={() => setCreateOpen(false)}>
        <form onSubmit={handleCreateSubmit} className="flex flex-col gap-4">
          {createError && <Alert variant="error">{createError}</Alert>}
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Event Title *</span>
            <input
              type="text"
              required
              maxLength={200}
              value={createTitle}
              onChange={(e) => setCreateTitle(e.target.value)}
              placeholder="e.g., Cloud Architecture Workshop Series"
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
            />
          </label>
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Description</span>
            <textarea
              rows={3}
              maxLength={5000}
              value={createDesc}
              onChange={(e) => setCreateDesc(e.target.value)}
              placeholder="Overview, audience notes, or workshop context..."
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
            />
          </label>
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Event Owner</span>
            <select
              value={createOwnerId}
              onChange={(e) => setCreateOwnerId(e.target.value)}
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
            >
              <option value="">Keep owned by my Administrator account</option>
              {organizers.map((org) => (
                <option key={org.id} value={String(org.id)}>
                  {org.full_name} ({org.email})
                </option>
              ))}
            </select>
            <span className="font-body text-body-sm text-light-on-surface-variant">
              New events start as Draft until published.
            </span>
          </label>
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="secondary" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={createBusy}>
              {createBusy ? 'Creating...' : 'Create Event'}
            </Button>
          </div>
        </form>
      </Modal>

      {/* Edit Event Modal */}
      <Modal open={Boolean(editTarget)} title="Edit Event" onClose={() => setEditTarget(null)}>
        {editTarget && (
          <form onSubmit={handleEditSubmit} className="flex flex-col gap-4">
            {editError && <Alert variant="error">{editError}</Alert>}
            <div className="bg-light-surface-container-low rounded p-3 text-body-sm">
              <span className="font-label text-label-sm text-light-on-surface-variant">Organizer Owner: </span>
              <span className="font-medium text-light-on-surface">
                {editTarget.organizer_name || 'Administrator'}
                {editTarget.organizer_email ? ` (${editTarget.organizer_email})` : ''}
              </span>
            </div>
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Event Title *</span>
              <input
                type="text"
                required
                maxLength={200}
                value={editTitle}
                onChange={(e) => setEditTitle(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Description</span>
              <textarea
                rows={3}
                maxLength={5000}
                value={editDesc}
                onChange={(e) => setEditDesc(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Status</span>
              <select
                value={editStatus}
                onChange={(e) => setEditStatus(e.target.value as EventStatus)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              >
                <option value="draft">Draft</option>
                <option value="published">Published</option>
                <option value="completed">Completed</option>
                <option value="cancelled">Cancelled</option>
              </select>
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="secondary" onClick={() => setEditTarget(null)}>
                Cancel
              </Button>
              <Button type="submit" disabled={editBusy}>
                {editBusy ? 'Saving...' : 'Save Changes'}
              </Button>
            </div>
          </form>
        )}
      </Modal>

      {/* Publish / Cancel Confirmation Modal */}
      <Modal
        open={Boolean(confirmTransition)}
        title={
          confirmTransition?.nextStatus === 'cancelled'
            ? 'Cancel Event'
            : `Update Event Status to ${confirmTransition ? formatEventStatus(confirmTransition.nextStatus) : ''}`
        }
        onClose={() => setConfirmTransition(null)}
      >
        {confirmTransition && (
          <div className="flex flex-col gap-4">
            {transitionError && <Alert variant="error">{transitionError}</Alert>}
            <p className="font-body text-body-md text-light-on-surface">
              {confirmTransition.nextStatus === 'published' ? (
                <>
                  Publish <strong>{confirmTransition.event.title}</strong>? Once published, its scheduled sessions
                  become visible for participant registration.
                </>
              ) : (
                <>
                  Cancel <strong>{confirmTransition.event.title}</strong>? All scheduled or in-progress child sessions
                  must be cancelled or completed before an event can be cancelled.
                </>
              )}
            </p>
            <div className="flex justify-end gap-2 pt-1">
              <Button variant="secondary" onClick={() => setConfirmTransition(null)}>
                Keep Current Status
              </Button>
              <Button
                variant={confirmTransition.nextStatus === 'cancelled' ? 'danger' : 'primary'}
                disabled={transitionBusy}
                onClick={handleConfirmStatusTransition}
              >
                {transitionBusy
                  ? 'Updating...'
                  : confirmTransition.nextStatus === 'cancelled'
                    ? 'Confirm Cancellation'
                    : 'Confirm Publish'}
              </Button>
            </div>
          </div>
        )}
      </Modal>

      {/* Event Details Modal */}
      <Modal
        open={Boolean(detailEvent)}
        title={detailEvent ? detailEvent.title : 'Event Details'}
        onClose={() => setDetailEvent(null)}
      >
        {detailEvent && (
          <div className="flex flex-col gap-4 max-h-[75vh] overflow-y-auto">
            <div className="flex items-center justify-between gap-2">
              <Badge variant={eventStatusBadge(detailEvent.status)}>{formatEventStatus(detailEvent.status)}</Badge>
              <span className="font-mono text-mono-sm text-light-on-surface-variant">
                Created {formatDateTime(detailEvent.created_at)}
              </span>
            </div>
            <p className="font-body text-body-sm text-light-on-surface-variant">
              {detailEvent.description || 'No description provided.'}
            </p>
            <div className="bg-light-surface-container-low rounded p-3 text-body-sm">
              <span className="font-label text-label-sm text-light-on-surface-variant">Organizer: </span>
              <span className="font-medium text-light-on-surface">
                {detailEvent.organizer_name || 'Administrator'}
                {detailEvent.organizer_email ? ` (${detailEvent.organizer_email})` : ''}
              </span>
            </div>

            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between">
                <h3 className="font-title text-title-sm text-light-on-surface">
                  Sessions ({detailEvent.sessions?.length ?? 0})
                </h3>
                <Link
                  to={`/admin/sessions?eventId=${detailEvent.id}`}
                  className="font-label text-label-sm text-light-primary hover:underline"
                >
                  Open in Sessions →
                </Link>
              </div>
              {detailLoading ? (
                <p className="text-body-sm text-light-on-surface-variant">Refreshing sessions...</p>
              ) : (detailEvent.sessions?.length ?? 0) === 0 ? (
                <p className="text-body-sm text-light-on-surface-variant">No sessions added yet.</p>
              ) : (
                <div className="flex flex-col gap-2">
                  {(detailEvent.sessions ?? []).map((s) => (
                    <div
                      key={s.id}
                      className="border border-light-outline-variant rounded p-3 flex flex-col gap-1 text-body-sm"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-light-on-surface">{s.title}</span>
                        <Badge variant={s.status === 'scheduled' || s.status === 'ongoing' ? 'success' : 'neutral'}>
                          {formatSessionStatus(s.status)}
                        </Badge>
                      </div>
                      <p className="font-mono text-mono-sm text-light-on-surface-variant">
                        {formatTimeRange(s.starts_at, s.ends_at)} · {s.venue || 'Venue pending'}
                      </p>
                      <p className="font-mono text-mono-sm text-light-on-surface-variant tabular-nums">
                        {s.confirmed_registrations} / {s.capacity} seats · {s.active_checkins} checked in
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </Modal>
    </AdminShell>
  );
}
