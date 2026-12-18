import React, { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { EventWithSessions, SessionStatus, SessionSummary } from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Button } from '../../components/ui';
import { fromLocalDateTimeInputToIso, toLocalDateTimeInputValue } from '../../utils/datetime';

export function OrganizerSessionFormPage() {
  const { eventId, sessionId } = useParams<{ eventId?: string; sessionId?: string }>();
  const isEdit = Boolean(sessionId);
  const navigate = useNavigate();

  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [venue, setVenue] = useState('');
  const [startsAt, setStartsAt] = useState('');
  const [endsAt, setEndsAt] = useState('');
  const [capacity, setCapacity] = useState('30');
  const [cancellationDeadline, setCancellationDeadline] = useState('');
  const [status, setStatus] = useState<SessionStatus>('scheduled');

  const [loading, setLoading] = useState(isEdit);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadSession = useCallback(async () => {
    if (!sessionId) return;
    setLoading(true);
    try {
      const data = await apiRequest<{ events: EventWithSessions[] }>('/organizer/events', {
        query: { page: 1, page_size: 200 },
      });
      let found: SessionSummary | undefined;
      for (const ev of data.events) {
        const match = ev.sessions.find((s) => String(s.id) === sessionId);
        if (match) {
          found = match;
          break;
        }
      }
      if (!found) {
        setError('Session not found under your managed events.');
      } else {
        setTitle(found.title);
        setDescription(found.description ?? '');
        setVenue(found.venue ?? '');
        setStartsAt(toLocalDateTimeInputValue(found.starts_at));
        setEndsAt(toLocalDateTimeInputValue(found.ends_at));
        setCancellationDeadline(toLocalDateTimeInputValue(found.cancellation_deadline));
        setStatus(found.status);
      }
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load session.'));
    } finally {
      setLoading(false);
    }
  }, [sessionId]);

  useEffect(() => {
    if (isEdit) {
      void loadSession();
    }
  }, [isEdit, loadSession]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      if (isEdit && sessionId) {
        await apiRequest<SessionSummary>(`/organizer/sessions/${sessionId}`, {
          method: 'PATCH',
          body: {
            title: title.trim(),
            description: description.trim() || null,
            venue: venue.trim() || null,
            starts_at: fromLocalDateTimeInputToIso(startsAt),
            ends_at: fromLocalDateTimeInputToIso(endsAt),
            cancellation_deadline: fromLocalDateTimeInputToIso(cancellationDeadline),
            status,
          },
        });
      } else if (eventId) {
        await apiRequest<SessionSummary>(`/organizer/events/${eventId}/sessions`, {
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
      }
      navigate('/organizer/sessions');
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to save session.'));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <OrganizerShell>
      <div>
        <Link
          to="/organizer/sessions"
          className="inline-flex items-center gap-1 font-label text-label-sm text-light-primary hover:underline mb-1"
        >
          <span className="material-symbols-outlined text-[16px]">arrow_back</span>
          <span>Back to Sessions</span>
        </Link>
        <h1 className="font-headline text-headline-lg text-light-on-surface">
          {isEdit ? 'Edit Session' : 'Create Session'}
        </h1>
        <p className="font-body text-body-md text-light-on-surface-variant">
          Enter dates and times in your local timezone.
        </p>
      </div>

      {error && <Alert variant="error">{error}</Alert>}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading session...
        </div>
      ) : (
        <form
          onSubmit={handleSubmit}
          className="max-w-2xl bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-6 flex flex-col gap-4"
        >
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <label className="flex flex-col gap-1 sm:col-span-2">
              <span className="font-label text-label-sm text-light-on-surface-variant">Session Title *</span>
              <input
                type="text"
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="e.g., Morning Architecture Workshop"
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              />
            </label>

            <label className="flex flex-col gap-1 sm:col-span-2">
              <span className="font-label text-label-sm text-light-on-surface-variant">Venue / Room</span>
              <input
                type="text"
                value={venue}
                onChange={(e) => setVenue(e.target.value)}
                placeholder="e.g., Hall B"
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              />
            </label>

            <label className="flex flex-col gap-1 sm:col-span-2">
              <span className="font-label text-label-sm text-light-on-surface-variant">Description</span>
              <textarea
                rows={3}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              />
            </label>

            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Starts At *</span>
              <input
                type="datetime-local"
                required
                value={startsAt}
                onChange={(e) => setStartsAt(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-mono text-mono-sm text-light-on-surface"
              />
            </label>

            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Ends At *</span>
              <input
                type="datetime-local"
                required
                value={endsAt}
                onChange={(e) => setEndsAt(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-mono text-mono-sm text-light-on-surface"
              />
            </label>

            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Cancellation Deadline *</span>
              <input
                type="datetime-local"
                required
                value={cancellationDeadline}
                onChange={(e) => setCancellationDeadline(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-mono text-mono-sm text-light-on-surface"
              />
            </label>

            {!isEdit ? (
              <label className="flex flex-col gap-1">
                <span className="font-label text-label-sm text-light-on-surface-variant">Seat Capacity *</span>
                <input
                  type="number"
                  required
                  min={1}
                  value={capacity}
                  onChange={(e) => setCapacity(e.target.value)}
                  className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-mono text-mono-sm text-light-on-surface"
                />
              </label>
            ) : (
              <label className="flex flex-col gap-1">
                <span className="font-label text-label-sm text-light-on-surface-variant">Session Status</span>
                <select
                  value={status}
                  onChange={(e) => setStatus(e.target.value as SessionStatus)}
                  className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
                >
                  <option value="scheduled">Scheduled</option>
                  <option value="ongoing">Ongoing</option>
                  <option value="completed">Completed</option>
                  <option value="cancelled">Cancelled</option>
                </select>
              </label>
            )}
          </div>

          {isEdit && sessionId && (
            <Alert variant="info">
              To adjust the seat limit for an existing session, use the{' '}
              <Link to={`/organizer/sessions/${sessionId}/capacity`} className="font-label underline">
                Capacity Management page
              </Link>
              .
            </Alert>
          )}

          <div className="flex items-center justify-end gap-2 pt-2 border-t border-light-outline-variant">
            <Link
              to="/organizer/sessions"
              className="px-3.5 py-2 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-lg"
            >
              Cancel
            </Link>
            <Button type="submit" disabled={submitting}>
              {submitting ? 'Saving...' : isEdit ? 'Update Session' : 'Create Session'}
            </Button>
          </div>
        </form>
      )}
    </OrganizerShell>
  );
}
