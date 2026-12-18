import React, { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  AdminSessionItem,
  OrganizerVolunteerDirectoryItem,
  PaginationMeta,
  SessionVolunteerAssignment,
} from '../../api/types';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import { formatSessionStatus } from '../../utils/labels';

export function AdminVolunteersPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialSessionId = searchParams.get('sessionId') || '';

  const [activeTab, setActiveTab] = useState<'assignments' | 'directory'>('assignments');

  // Session assignments state
  const [sessions, setSessions] = useState<AdminSessionItem[]>([]);
  const [selectedSessionId, setSelectedSessionId] = useState(initialSessionId);
  const [eligibleVolunteers, setEligibleVolunteers] = useState<OrganizerVolunteerDirectoryItem[]>([]);
  const [selectedVolunteerId, setSelectedVolunteerId] = useState('');
  const [assignments, setAssignments] = useState<SessionVolunteerAssignment[]>([]);

  const [bootstrapLoading, setBootstrapLoading] = useState(true);
  const [assignmentsLoading, setAssignmentsLoading] = useState(false);
  const [assigning, setAssigning] = useState(false);

  // Revoke confirmation modal
  const [revokeTarget, setRevokeTarget] = useState<SessionVolunteerAssignment | null>(null);
  const [revoking, setRevoking] = useState(false);

  // Directory tab state
  const [dirVolunteers, setDirVolunteers] = useState<OrganizerVolunteerDirectoryItem[]>([]);
  const [dirPagination, setDirPagination] = useState<PaginationMeta | null>(null);
  const [dirSearch, setDirSearch] = useState('');
  const [submittedDirSearch, setSubmittedDirSearch] = useState('');
  const [dirPage, setDirPage] = useState(1);
  const [dirLoading, setDirLoading] = useState(false);

  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadBootstrap = useCallback(async () => {
    setBootstrapLoading(true);
    try {
      const [sessRes, volRes] = await Promise.all([
        apiRequest<{ sessions: AdminSessionItem[] }>('/admin/sessions', {
          query: { page: 1, page_size: 200 },
        }),
        apiRequest<{ volunteers: OrganizerVolunteerDirectoryItem[] }>('/admin/volunteers', {
          query: { page: 1, page_size: 200 },
        }),
      ]);
      setSessions(sessRes.sessions);
      setEligibleVolunteers(volRes.volunteers);
      if (!selectedSessionId && sessRes.sessions.length > 0) {
        setSelectedSessionId(String(sessRes.sessions[0].id));
      }
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load sessions and volunteer directory.'));
    } finally {
      setBootstrapLoading(false);
    }
  }, [selectedSessionId]);

  const loadAssignments = useCallback(async () => {
    if (!selectedSessionId) {
      setAssignments([]);
      return;
    }
    setAssignmentsLoading(true);
    try {
      const data = await apiRequest<{ session_id: number; assignments: SessionVolunteerAssignment[] }>(
        `/admin/sessions/${selectedSessionId}/volunteers`,
      );
      setAssignments(data.assignments);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load session volunteer assignments.'));
    } finally {
      setAssignmentsLoading(false);
    }
  }, [selectedSessionId]);

  const loadDirectory = useCallback(async () => {
    setDirLoading(true);
    try {
      const data = await apiRequest<{
        volunteers: OrganizerVolunteerDirectoryItem[];
        pagination?: PaginationMeta;
      }>('/admin/volunteers', {
        query: {
          q: submittedDirSearch || undefined,
          page: dirPage,
          page_size: 12,
        },
      });
      setDirVolunteers(data.volunteers);
      setDirPagination(data.pagination ?? null);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load eligible volunteer accounts.'));
    } finally {
      setDirLoading(false);
    }
  }, [submittedDirSearch, dirPage]);

  useEffect(() => {
    void loadBootstrap();
  }, [loadBootstrap]);

  useEffect(() => {
    if (activeTab === 'assignments') {
      void loadAssignments();
    }
  }, [activeTab, loadAssignments]);

  useEffect(() => {
    if (activeTab === 'directory') {
      void loadDirectory();
    }
  }, [activeTab, loadDirectory]);

  const activeAssignedIds = new Set(assignments.filter((a) => a.is_active).map((a) => a.volunteer_id));
  const unassignedVolunteers = eligibleVolunteers.filter((v) => !activeAssignedIds.has(v.id));

  useEffect(() => {
    if (unassignedVolunteers.length > 0 && !unassignedVolunteers.some((v) => String(v.id) === selectedVolunteerId)) {
      setSelectedVolunteerId(String(unassignedVolunteers[0].id));
    } else if (unassignedVolunteers.length === 0) {
      setSelectedVolunteerId('');
    }
  }, [unassignedVolunteers, selectedVolunteerId]);

  const selectedSessionObj = sessions.find((s) => String(s.id) === selectedSessionId) ?? null;

  const handleAssign = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedSessionId || !selectedVolunteerId || assigning) return;
    setError(null);
    setNotice(null);
    setAssigning(true);
    try {
      await apiRequest(`/admin/sessions/${selectedSessionId}/volunteers`, {
        method: 'POST',
        body: { volunteer_id: Number(selectedVolunteerId) },
      });
      setNotice('Volunteer Checker assigned to session.');
      await loadAssignments();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to assign volunteer to this session.'));
    } finally {
      setAssigning(false);
    }
  };

  const handleConfirmRevoke = async () => {
    if (!selectedSessionId || !revokeTarget || revoking) return;
    setError(null);
    setNotice(null);
    setRevoking(true);
    try {
      await apiRequest(`/admin/sessions/${selectedSessionId}/volunteers/${revokeTarget.volunteer_id}/revoke`, {
        method: 'POST',
      });
      setNotice(`Session assignment for ${revokeTarget.volunteer_name} revoked.`);
      setRevokeTarget(null);
      await loadAssignments();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to revoke session assignment.'));
    } finally {
      setRevoking(false);
    }
  };

  return (
    <AdminShell>
      <div>
        <h1 className="font-headline text-headline-lg text-light-on-surface">Volunteers &amp; Assignments</h1>
        <p className="font-body text-body-md text-light-on-surface-variant">
          Review active Volunteer Checkers and manage session-specific check-in assignments across all events.
        </p>
      </div>

      <Alert variant="info">
        Holding the Volunteer Checker role does not grant check-in access on its own. A volunteer can check in
        participants only for sessions to which they are actively assigned below. Revoking a session assignment does not
        remove their account role.
      </Alert>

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

      {/* Tabs: Session Assignments vs Eligible Volunteer Directory */}
      <div className="flex items-center gap-2 border-b border-light-outline-variant">
        <button
          type="button"
          onClick={() => setActiveTab('assignments')}
          className={`px-4 py-2.5 font-label text-label-md border-b-2 transition-colors cursor-pointer ${
            activeTab === 'assignments'
              ? 'border-light-primary text-light-primary'
              : 'border-transparent text-light-on-surface-variant hover:text-light-on-surface'
          }`}
        >
          Session Assignments
        </button>
        <button
          type="button"
          onClick={() => setActiveTab('directory')}
          className={`px-4 py-2.5 font-label text-label-md border-b-2 transition-colors cursor-pointer ${
            activeTab === 'directory'
              ? 'border-light-primary text-light-primary'
              : 'border-transparent text-light-on-surface-variant hover:text-light-on-surface'
          }`}
        >
          Eligible Volunteer Directory
        </button>
      </div>

      {activeTab === 'assignments' ? (
        bootstrapLoading ? (
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
            Loading sessions and volunteer directory...
          </div>
        ) : sessions.length === 0 ? (
          <EmptyState
            icon="schedule"
            title="No sessions available"
            description="Create a workshop session before assigning Volunteer Checkers."
          />
        ) : (
          <div className="flex flex-col gap-6">
            {/* Session Selection & Assign Volunteer Form */}
            <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-4">
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-end">
                <label className="flex flex-col gap-1">
                  <span className="font-label text-label-sm text-light-on-surface-variant">Target Session</span>
                  <select
                    value={selectedSessionId}
                    onChange={(e) => {
                      const val = e.target.value;
                      setSelectedSessionId(val);
                      setSearchParams(val ? { sessionId: val } : {});
                    }}
                    className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
                  >
                    {sessions.map((s) => (
                      <option key={s.id} value={String(s.id)}>
                        {s.event_title} — {s.title} ({formatSessionStatus(s.status)})
                      </option>
                    ))}
                  </select>
                </label>

                <form onSubmit={handleAssign} className="flex flex-wrap items-end gap-2">
                  <label className="flex-1 min-w-[210px] flex flex-col gap-1">
                    <span className="font-label text-label-sm text-light-on-surface-variant">
                      Assign Eligible Volunteer Checker
                    </span>
                    <select
                      value={selectedVolunteerId}
                      disabled={unassignedVolunteers.length === 0}
                      onChange={(e) => setSelectedVolunteerId(e.target.value)}
                      className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
                    >
                      {unassignedVolunteers.length === 0 ? (
                        <option value="">
                          {eligibleVolunteers.length === 0
                            ? 'No active Volunteer Checkers on platform'
                            : 'All active volunteers are already assigned'}
                        </option>
                      ) : (
                        unassignedVolunteers.map((v) => (
                          <option key={v.id} value={String(v.id)}>
                            {v.full_name} ({v.email})
                          </option>
                        ))
                      )}
                    </select>
                  </label>
                  <Button type="submit" disabled={!selectedVolunteerId || assigning}>
                    {assigning ? 'Assigning...' : 'Assign Volunteer'}
                  </Button>
                </form>
              </div>

              {selectedSessionObj && (
                <div className="bg-light-surface-container-low border border-light-outline-variant rounded px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-body-sm text-light-on-surface-variant">
                  <span>
                    <strong className="text-light-on-surface">{selectedSessionObj.title}</strong> ·{' '}
                    {selectedSessionObj.event_title} · {selectedSessionObj.venue || 'Venue pending'}
                  </span>
                  <span className="font-mono text-mono-sm">
                    {formatTimeRange(selectedSessionObj.starts_at, selectedSessionObj.ends_at)}
                  </span>
                </div>
              )}
            </section>

            {/* Current Session Assignments */}
            <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-hidden">
              <div className="px-5 py-3.5 border-b border-light-outline-variant flex items-center justify-between gap-2">
                <h2 className="font-headline text-headline-md text-light-on-surface">Session Volunteer Assignments</h2>
                <span className="font-mono text-mono-sm text-light-on-surface-variant tabular-nums">
                  {activeAssignedIds.size} active
                </span>
              </div>

              {assignmentsLoading ? (
                <p className="p-6 text-center text-body-sm text-light-on-surface-variant">Loading assignments...</p>
              ) : assignments.length === 0 ? (
                <div className="p-5">
                  <EmptyState
                    icon="assignment_ind"
                    title="No volunteers assigned to this session"
                    description="Choose an eligible Volunteer Checker above to grant check-in access for this session."
                  />
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse text-body-sm">
                    <thead>
                      <tr className="border-b border-light-outline-variant bg-light-surface-container-low font-label text-label-sm text-light-on-surface-variant">
                        <th className="py-3 px-4">Volunteer Checker</th>
                        <th className="py-3 px-4">Account State</th>
                        <th className="py-3 px-4">Assignment Status</th>
                        <th className="py-3 px-4">Assigned</th>
                        <th className="py-3 px-4 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-light-outline-variant">
                      {assignments.map((a) => (
                        <tr key={a.id} className="hover:bg-light-surface-container-low/50">
                          <td className="py-3 px-4">
                            <p className="font-medium text-light-on-surface">{a.volunteer_name}</p>
                            <p className="text-body-sm text-light-on-surface-variant">{a.volunteer_email}</p>
                          </td>
                          <td className="py-3 px-4">
                            <Badge variant={a.volunteer_account_active ? 'success' : 'error'}>
                              {a.volunteer_account_active ? 'Active Account' : 'Inactive Account'}
                            </Badge>
                          </td>
                          <td className="py-3 px-4">
                            <Badge variant={a.is_active ? 'success' : 'neutral'}>
                              {a.is_active ? 'Active' : 'Revoked'}
                            </Badge>
                          </td>
                          <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant">
                            <p>{formatDateTime(a.assigned_at)}</p>
                            {a.revoked_at && <p>Revoked {formatDateTime(a.revoked_at)}</p>}
                          </td>
                          <td className="py-3 px-4 text-right">
                            {a.is_active ? (
                              <Button
                                size="sm"
                                variant="danger"
                                onClick={() => setRevokeTarget(a)}
                              >
                                Revoke
                              </Button>
                            ) : (
                              <span className="text-light-on-surface-variant">—</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>
        )
      ) : (
        /* Tab 2: Eligible Volunteer Directory */
        <>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              setDirPage(1);
              setSubmittedDirSearch(dirSearch.trim());
            }}
            className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-end gap-3"
          >
            <label className="flex-1 min-w-[220px] flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">
                Search eligible Volunteer Checkers
              </span>
              <input
                type="search"
                value={dirSearch}
                onChange={(e) => setDirSearch(e.target.value)}
                placeholder="Name or email..."
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              />
            </label>
            <Button type="submit" variant="secondary">
              Search
            </Button>
          </form>

          {dirLoading ? (
            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
              Loading volunteer directory...
            </div>
          ) : dirVolunteers.length === 0 ? (
            <EmptyState
              icon="badge"
              title="No active Volunteer Checkers found"
              description="Accounts granted the Volunteer Checker role appear here ready for session assignment."
            />
          ) : (
            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-hidden">
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-body-sm">
                  <thead>
                    <tr className="border-b border-light-outline-variant bg-light-surface-container-low font-label text-label-sm text-light-on-surface-variant">
                      <th className="py-3 px-4">Volunteer Checker</th>
                      <th className="py-3 px-4">Account &amp; Role State</th>
                      <th className="py-3 px-4">Role Granted</th>
                      <th className="py-3 px-4 text-right">Session Assignment</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-light-outline-variant">
                    {dirVolunteers.map((v) => (
                      <tr key={v.id} className="hover:bg-light-surface-container-low/50">
                        <td className="py-3 px-4">
                          <p className="font-medium text-light-on-surface">{v.full_name}</p>
                          <p className="text-body-sm text-light-on-surface-variant">{v.email}</p>
                        </td>
                        <td className="py-3 px-4">
                          <Badge variant={v.is_active ? 'success' : 'error'}>
                            {v.is_active ? 'Active Role' : 'Inactive'}
                          </Badge>
                        </td>
                        <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant">
                          {formatDateTime(v.role_assigned_at)}
                        </td>
                        <td className="py-3 px-4 text-right">
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => {
                              setSelectedVolunteerId(String(v.id));
                              setActiveTab('assignments');
                            }}
                          >
                            Assign to Session
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="px-4 pb-4">
                <PaginationBar pagination={dirPagination} onPageChange={(next) => setDirPage(next)} />
              </div>
            </div>
          )}
        </>
      )}

      {/* Revoke Confirmation Modal */}
      <Modal
        open={Boolean(revokeTarget)}
        title="Revoke Session Assignment"
        onClose={() => setRevokeTarget(null)}
      >
        {revokeTarget && (
          <div className="flex flex-col gap-4">
            <p className="font-body text-body-md text-light-on-surface">
              Revoke check-in access for <strong>{revokeTarget.volunteer_name}</strong> ({revokeTarget.volunteer_email})
              on <strong>{selectedSessionObj?.title || 'this session'}</strong>? Their Volunteer Checker role will
              remain active on their account.
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setRevokeTarget(null)}>
                Cancel
              </Button>
              <Button variant="danger" disabled={revoking} onClick={handleConfirmRevoke}>
                {revoking ? 'Revoking...' : 'Confirm Revocation'}
              </Button>
            </div>
          </div>
        )}
      </Modal>
    </AdminShell>
  );
}
