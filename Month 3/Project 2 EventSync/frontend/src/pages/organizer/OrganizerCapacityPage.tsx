import React, { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { EventWithSessions, SessionSummary } from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Button } from '../../components/ui';

export function OrganizerCapacityPage() {
  const { sessionId } = useParams<{ sessionId: string }>();
  const navigate = useNavigate();

  const [session, setSession] = useState<SessionSummary | null>(null);
  const [capacity, setCapacity] = useState('');
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadSession = useCallback(async () => {
    if (!sessionId) return;
    setLoading(true);
    try {
      const data = await apiRequest<{ events: EventWithSessions[] }>('/organizer/events', {
        query: { page: 1, page_size: 200 },
      });
      let found: SessionSummary | undefined;
      for (const ev of data.events) {
        found = ev.sessions.find((s) => String(s.id) === sessionId);
        if (found) break;
      }
      if (!found) {
        setError('Session not found.');
      } else {
        setSession(found);
        setCapacity(String(found.capacity));
        setError(null);
      }
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load session capacity.'));
    } finally {
      setLoading(false);
    }
  }, [sessionId]);

  useEffect(() => {
    void loadSession();
  }, [loadSession]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!sessionId) return;
    setError(null);
    setNotice(null);
    setSubmitting(true);
    try {
      const updated = await apiRequest<SessionSummary>(`/organizer/sessions/${sessionId}/capacity`, {
        method: 'PATCH',
        body: { capacity: Number(capacity) },
      });
      setSession(updated);
      setCapacity(String(updated.capacity));
      setNotice(`Session capacity updated to ${updated.capacity}. Confirmed registrations: ${updated.confirmed_registrations}.`);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Capacity update rejected.'));
      await loadSession();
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
        <h1 className="font-headline text-headline-lg text-light-on-surface">Session Capacity</h1>
        <p className="font-body text-body-md text-light-on-surface-variant">
          Adjust maximum seating. Capacity cannot be lowered below the current number of registered participants.
        </p>
      </div>

      {notice && <Alert variant="success">{notice}</Alert>}
      {error && <Alert variant="error">{error}</Alert>}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading capacity details...
        </div>
      ) : session ? (
        <div className="max-w-xl bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-6 flex flex-col gap-5">
          <div>
            <span className="font-label text-label-sm text-light-on-surface-variant">
              {session.venue || 'Venue not set'}
            </span>
            <h2 className="font-headline text-headline-md text-light-on-surface">{session.title}</h2>
          </div>

          <div className="grid grid-cols-3 gap-3 bg-light-surface-container-low border border-light-outline-variant rounded p-4 text-center">
            <div>
              <span className="block font-label text-label-sm text-light-on-surface-variant">Current Capacity</span>
              <span className="font-mono text-mono-md text-light-on-surface tabular-nums">{session.capacity}</span>
            </div>
            <div>
              <span className="block font-label text-label-sm text-light-on-surface-variant">Registered</span>
              <span className="font-mono text-mono-md text-warning tabular-nums">
                {session.confirmed_registrations}
              </span>
            </div>
            <div>
              <span className="block font-label text-label-sm text-light-on-surface-variant">Seats Left</span>
              <span className="font-mono text-mono-md text-success tabular-nums">
                {session.remaining_capacity}
              </span>
            </div>
          </div>

          <form onSubmit={handleSubmit} className="flex flex-col gap-4">
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">
                New Seat Capacity (minimum allowed: {Math.max(1, session.confirmed_registrations)})
              </span>
              <input
                type="number"
                required
                min={1}
                value={capacity}
                onChange={(e) => setCapacity(e.target.value)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-mono text-mono-md text-light-on-surface"
              />
            </label>

            <Alert variant="info">
              Registration closes automatically once capacity is filled. Waitlists and manual overbooking are not
              supported.
            </Alert>

            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => navigate('/organizer/sessions')}>
                Done
              </Button>
              <Button type="submit" disabled={submitting}>
                {submitting ? 'Updating...' : 'Update Capacity'}
              </Button>
            </div>
          </form>
        </div>
      ) : null}
    </OrganizerShell>
  );
}
