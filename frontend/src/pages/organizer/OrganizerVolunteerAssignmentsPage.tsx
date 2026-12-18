import React, { useCallback, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  EventWithSessions,
  OrganizerVolunteerDirectoryItem,
  SessionSummary,
  SessionVolunteerAssignment,
} from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';

export function OrganizerVolunteerAssignmentsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialSessionId = searchParams.get('sessionId') || '';

  const [sessions, setSessions] = useState<(SessionSummary & { event_title: string })[]>([]);
  const [selectedSessionId, setSelectedSessionId] = useState(initialSessionId);
  const [volunteers, setVolunteers] = useState<OrganizerVolunteerDirectoryItem[]>([]);
  const [selectedVolunteerId, setSelectedVolunteerId] = useState('');
  const [assignments, setAssignments] = useState<SessionVolunteerAssignment[]>([]);

  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadBootstrap = useCallback(async () => {
    setLoading(true);
    try {
      const [evData, volData] = await Promise.all([
        apiRequest<{ events: EventWithSessions[] }>('/organizer/events', {
          query: { page: 1, page_size: 200 },
        }),
        apiRequest<{ volunteers: OrganizerVolunteerDirectoryItem[] }>('/organizer/volunteers', {
          query: { page: 1, page_size: 200 },
        }),
      ]);
      const flat = evData.events.flatMap((ev) =>
        ev.sessions.map((s) => ({ ...s, event_title: ev.title })),
      );
      setSessions(flat);
      setVolunteers(volData.volunteers);
      if (!initialSessionId && flat.length > 0) {
        setSelectedSessionId(String(flat[0].id));
      }
      if (volData.volunteers.length > 0 && !selectedVolunteerId) {
        setSelectedVolunteerId(String(volData.volunteers[0].id));
      }
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load sessions and volunteers.'));
    } finally {
      setLoading(false);
    }
  }, [initialSessionId, selectedVolunteerId]);

  useEffect(() => {
    void loadBootstrap();
  }, [loadBootstrap]);

  const loadAssignments = useCallback(async () => {
    if (!selectedSessionId) {
      setAssignments([]);
      return;
    }
    try {
      const data = await apiRequest<{ session_id: number; assignments: SessionVolunteerAssignment[] }>(
        `/organizer/sessions/${selectedSessionId}/volunteers`,
      );
      setAssignments(data.assignments);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load session volunteer assignments.'));
    }
  }, [selectedSessionId]);

  useEffect(() => {
    void loadAssignments();
  }, [loadAssignments]);

  const handleAssign = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedSessionId || !selectedVolunteerId) return;
    setError(null);
    setNotice(null);
    setSubmitting(true);
    try {
      await apiRequest(`/organizer/sessions/${selectedSessionId}/volunteers`, {
        method: 'POST',
        body: { volunteer_id: Number(selectedVolunteerId) },
      });
      setNotice('Volunteer assigned to session.');
      await loadAssignments();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to assign volunteer.'));
    } finally {
      setSubmitting(false);
    }
  };

  const handleRevoke = async (volunteerId: number) => {
    if (!selectedSessionId) return;
    setError(null);
    setNotice(null);
    try {
      await apiRequest(`/organizer/sessions/${selectedSessionId}/volunteers/${volunteerId}/revoke`, {
        method: 'POST',
      });
      setNotice('Volunteer session assignment revoked immediately.');
      await loadAssignments();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to revoke assignment.'));
    }
  };

  return (
    <OrganizerShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Link
            to="/organizer/volunteers"
            className="inline-flex items-center gap-1 font-label text-label-sm text-light-primary hover:underline mb-1"
          >
            <span className="material-symbols-outlined text-[16px]">arrow_back</span>
            <span>Back to Volunteers & Invitations</span>
          </Link>
          <h1 className="font-headline text-headline-lg text-light-on-surface">
            Volunteer Session Assignments
          </h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Assign active volunteers to specific sessions so they can check in participants there.
          </p>
        </div>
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

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading assignments...
        </div>
      ) : sessions.length === 0 ? (
        <EmptyState
          icon="schedule"
          title="No sessions available"
          description="Create an event and session first before assigning volunteer checkers."
        />
      ) : (
        <div className="flex flex-col gap-6">
          <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-4">
            <h2 className="font-headline text-headline-md text-light-on-surface">Assign Volunteer to Session</h2>
            <form onSubmit={handleAssign} className="grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
              <label className="flex flex-col gap-1">
                <span className="font-label text-label-sm text-light-on-surface-variant">Target Session</span>
                <select
                  value={selectedSessionId}
                  onChange={(e) => {
                    const id = e.target.value;
                    setSelectedSessionId(id);
                    setSearchParams(id ? { sessionId: id } : {});
                  }}
                  className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md"
                >
                  {sessions.map((s) => (
                    <option key={s.id} value={String(s.id)}>
                      {s.event_title} — {s.title}
                    </option>
                  ))}
                </select>
              </label>

              <label className="flex flex-col gap-1">
                <span className="font-label text-label-sm text-light-on-surface-variant">Active Volunteer</span>
                <select
                  value={selectedVolunteerId}
                  onChange={(e) => setSelectedVolunteerId(e.target.value)}
                  className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md"
                >
                  {volunteers.length === 0 && <option value="">No active volunteers</option>}
                  {volunteers.map((v) => (
                    <option key={v.id} value={String(v.id)}>
                      {v.full_name} ({v.email})
                    </option>
                  ))}
                </select>
              </label>

              <Button type="submit" disabled={submitting || !selectedSessionId || !selectedVolunteerId}>
                {submitting ? 'Assigning...' : 'Assign to Session'}
              </Button>
            </form>
          </section>

          <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-3">
            <h2 className="font-headline text-headline-md text-light-on-surface">
              Assigned Volunteers
            </h2>
            {assignments.length === 0 ? (
              <EmptyState
                icon="assignment_ind"
                title="No volunteers assigned to this session"
                description="Select an active volunteer above to authorize check-in operations for this workshop."
              />
            ) : (
              <div className="divide-y divide-light-outline-variant border border-light-outline-variant rounded">
                {assignments.map((a) => (
                  <div key={a.id} className="p-3.5 flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="font-medium text-light-on-surface">{a.volunteer_name}</span>
                        <Badge variant={a.is_active ? 'success' : 'neutral'}>
                          {a.is_active ? 'Active Assignment' : 'Revoked'}
                        </Badge>
                        {!a.volunteer_account_active && <Badge variant="error">User Deactivated</Badge>}
                      </div>
                      <p className="text-body-sm text-light-on-surface-variant">{a.volunteer_email}</p>
                      <p className="font-mono text-mono-sm text-light-on-surface-variant mt-0.5">
                        Assigned {formatDateTime(a.assigned_at)}
                        {a.revoked_at ? ` · Revoked ${formatDateTime(a.revoked_at)}` : ''}
                      </p>
                    </div>

                    {a.is_active && (
                      <Button size="sm" variant="danger" onClick={() => handleRevoke(a.volunteer_id)}>
                        Revoke Access
                      </Button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>
      )}
    </OrganizerShell>
  );
}
