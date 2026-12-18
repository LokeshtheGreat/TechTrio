import React, { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { EventStatus, EventWithSessions } from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Button } from '../../components/ui';

export function OrganizerEventFormPage() {
  const { eventId } = useParams<{ eventId: string }>();
  const isEdit = Boolean(eventId);
  const navigate = useNavigate();

  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [status, setStatus] = useState<EventStatus>('draft');
  const [loading, setLoading] = useState(isEdit);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadExisting = useCallback(async () => {
    if (!eventId) return;
    setLoading(true);
    try {
      const data = await apiRequest<{ events: EventWithSessions[] }>('/organizer/events', {
        query: { page: 1, page_size: 200 },
      });
      const found = data.events.find((e) => String(e.id) === eventId);
      if (!found) {
        setError('Event not found or not owned by your account.');
      } else {
        setTitle(found.title);
        setDescription(found.description ?? '');
        setStatus(found.status);
      }
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load event.'));
    } finally {
      setLoading(false);
    }
  }, [eventId]);

  useEffect(() => {
    if (isEdit) {
      void loadExisting();
    }
  }, [isEdit, loadExisting]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      if (isEdit && eventId) {
        await apiRequest<EventWithSessions>(`/organizer/events/${eventId}`, {
          method: 'PATCH',
          body: {
            title: title.trim(),
            description: description.trim() || null,
            status,
          },
        });
      } else {
        await apiRequest<EventWithSessions>('/organizer/events', {
          method: 'POST',
          body: {
            title: title.trim(),
            description: description.trim() || null,
          },
        });
      }
      navigate('/organizer/events');
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to save event.'));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <OrganizerShell>
      <div className="flex items-center justify-between gap-3">
        <div>
          <Link
            to="/organizer/events"
            className="inline-flex items-center gap-1 font-label text-label-sm text-light-primary hover:underline mb-1"
          >
            <span className="material-symbols-outlined text-[16px]">arrow_back</span>
            <span>Back to Events</span>
          </Link>
          <h1 className="font-headline text-headline-lg text-light-on-surface">
            {isEdit ? 'Edit Event' : 'Create Event'}
          </h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Venues, schedules, and seat capacities are configured separately on each session.
          </p>
        </div>
      </div>

      {error && <Alert variant="error">{error}</Alert>}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading event...
        </div>
      ) : (
        <form
          onSubmit={handleSubmit}
          className="max-w-2xl bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-6 flex flex-col gap-4"
        >
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Event Title *</span>
            <input
              type="text"
              required
              maxLength={200}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g., Annual Engineering Summit"
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
            />
          </label>

          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Description</span>
            <textarea
              rows={4}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Optional overview shown to participants..."
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
            />
          </label>

          {isEdit && (
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Event Status</span>
              <select
                value={status}
                onChange={(e) => setStatus(e.target.value as EventStatus)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              >
                <option value="draft">Draft (hidden from participants)</option>
                <option value="published">Published (open for browsing)</option>
                <option value="completed">Completed</option>
                <option value="cancelled">Cancelled (cancel or complete active sessions first)</option>
              </select>
            </label>
          )}

          <div className="flex items-center justify-end gap-2 pt-2 border-t border-light-outline-variant">
            <Link
              to="/organizer/events"
              className="px-3.5 py-2 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-lg"
            >
              Cancel
            </Link>
            <Button type="submit" disabled={submitting}>
              {submitting ? 'Saving...' : isEdit ? 'Save Changes' : 'Create Draft Event'}
            </Button>
          </div>
        </form>
      )}
    </OrganizerShell>
  );
}
