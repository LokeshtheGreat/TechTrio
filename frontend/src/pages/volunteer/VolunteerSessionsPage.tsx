import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { VolunteerAssignedSession } from '../../api/types';
import { VolunteerShell } from '../../components/Shells';
import { Alert, Badge, EmptyState } from '../../components/ui';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import { formatSessionStatus } from '../../utils/labels';

export function VolunteerSessionsPage() {
  const [sessions, setSessions] = useState<VolunteerAssignedSession[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadAssigned = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiRequest<{ sessions: VolunteerAssignedSession[] }>('/volunteer/sessions');
      setSessions(data.sessions);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load assigned sessions.'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAssigned();
  }, [loadAssigned]);

  return (
    <VolunteerShell>
      <div>
        <h1 className="font-headline text-headline-lg text-light-on-surface">Assigned Check-In Sessions</h1>
        <p className="font-body text-body-md text-light-on-surface-variant">
          Check in registered participants and submit attendance correction requests for the sessions assigned to you.
        </p>
      </div>

      {error && <Alert variant="error">{error}</Alert>}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading assigned sessions...
        </div>
      ) : sessions.length === 0 ? (
        <EmptyState
          icon="assignment_ind"
          title="No active session assignments"
          description="Ask an Event Organizer to assign your volunteer account to an active session before scanning tickets."
        />
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {sessions.map((sess) => (
            <article
              key={sess.assignment_id}
              className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col justify-between gap-4"
            >
              <div className="flex flex-col gap-2">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <span className="font-label text-label-sm text-light-primary">{sess.event_title}</span>
                    <h2 className="font-headline text-headline-md text-light-on-surface">{sess.session_title}</h2>
                  </div>
                  <Badge variant={sess.status === 'scheduled' || sess.status === 'ongoing' ? 'success' : 'neutral'}>
                    {formatSessionStatus(sess.status)}
                  </Badge>
                </div>

                <p className="font-mono text-mono-sm text-light-on-surface-variant tabular-nums">
                  {formatTimeRange(sess.starts_at, sess.ends_at)} · {sess.venue || 'Venue TBA'}
                </p>

                <div className="grid grid-cols-3 gap-2 bg-light-surface-container-low border border-light-outline-variant rounded p-3 text-center">
                  <div>
                    <span className="block font-label text-label-sm text-light-on-surface-variant">Confirmed</span>
                    <span className="font-mono text-mono-md text-light-on-surface tabular-nums">
                      {sess.confirmed_registrations} / {sess.capacity}
                    </span>
                  </div>
                  <div>
                    <span className="block font-label text-label-sm text-light-on-surface-variant">Checked In</span>
                    <span className="font-mono text-mono-md text-light-primary tabular-nums">
                      {sess.active_checkins}
                    </span>
                  </div>
                  <div>
                    <span className="block font-label text-label-sm text-light-on-surface-variant">Remaining</span>
                    <span className="font-mono text-mono-md text-success tabular-nums">
                      {sess.remaining_capacity}
                    </span>
                  </div>
                </div>

                <p className="font-body text-body-sm text-light-on-surface-variant">
                  Assigned {formatDateTime(sess.assigned_at)}
                </p>
              </div>

              <div className="flex items-center justify-end gap-2 pt-2 border-t border-light-outline-variant">
                <Link
                  to={`/volunteer/sessions/${sess.session_id}/checkin`}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
                >
                  <span className="material-symbols-outlined text-[18px]">qr_code_scanner</span>
                  <span>Open Check-In Terminal</span>
                </Link>
              </div>
            </article>
          ))}
        </div>
      )}
    </VolunteerShell>
  );
}
