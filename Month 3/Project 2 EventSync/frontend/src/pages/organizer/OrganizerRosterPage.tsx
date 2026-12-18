import React, { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  CorrectionRecord,
  CorrectionType,
  EventWithSessions,
  OrganizerRegistrationRow,
  SessionRosterResponse,
  SessionSummary,
} from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar, SSEStatusPill } from '../../components/ui';
import { useEventStream } from '../../sse/useEventStream';
import { formatDateTime } from '../../utils/datetime';
import { formatCheckinSource, formatRegistrationStatus } from '../../utils/labels';

export function OrganizerRosterPage() {
  const { sessionId: paramSessionId } = useParams<{ sessionId?: string }>();
  const navigate = useNavigate();

  const [sessionsList, setSessionsList] = useState<(SessionSummary & { event_title: string })[]>([]);
  const [selectedSessionId, setSelectedSessionId] = useState<string>(paramSessionId || '');
  const [roster, setRoster] = useState<SessionRosterResponse | null>(null);
  const [search, setSearch] = useState('');
  const [submittedSearch, setSubmittedSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Direct Correction Modal (Missing Screen #4 integrated into Roster)
  const [directTarget, setDirectTarget] = useState<OrganizerRegistrationRow | null>(null);
  const [directType, setDirectType] = useState<CorrectionType>('mark_present');
  const [directReason, setDirectReason] = useState('');
  const [directSubmitting, setDirectSubmitting] = useState(false);

  const loadSessions = useCallback(async () => {
    try {
      const data = await apiRequest<{ events: EventWithSessions[] }>('/organizer/events', {
        query: { page: 1, page_size: 200 },
      });
      const flat = data.events.flatMap((ev) =>
        ev.sessions.map((s) => ({ ...s, event_title: ev.title })),
      );
      setSessionsList(flat);
      if (!paramSessionId && !selectedSessionId && flat.length > 0) {
        setSelectedSessionId(String(flat[0].id));
      }
    } catch {
      // handled below
    }
  }, [paramSessionId, selectedSessionId]);

  useEffect(() => {
    if (paramSessionId) setSelectedSessionId(paramSessionId);
  }, [paramSessionId]);

  useEffect(() => {
    void loadSessions();
  }, [loadSessions]);

  const activeSessionObj = sessionsList.find((s) => String(s.id) === selectedSessionId) ?? null;

  const loadRoster = useCallback(async () => {
    if (!selectedSessionId) {
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const data = await apiRequest<SessionRosterResponse>(
        `/organizer/sessions/${selectedSessionId}/registrations`,
        {
          query: {
            q: submittedSearch || undefined,
            status: statusFilter || undefined,
            page,
            page_size: 15,
          },
        },
      );
      setRoster(data);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load session roster.'));
    } finally {
      setLoading(false);
    }
  }, [selectedSessionId, submittedSearch, statusFilter, page]);

  useEffect(() => {
    void loadRoster();
  }, [loadRoster]);

  const { status: sseStatus, lastOutboxId } = useEventStream({
    streamPath: activeSessionObj ? `/sse/organizer/events/${activeSessionObj.event_id}` : null,
    enabled: Boolean(activeSessionObj),
    onSnapshot: () => {
      void loadRoster();
    },
    onDomainEvent: () => {
      void loadRoster();
    },
  });

  const handleOpenDirectCorrection = (row: OrganizerRegistrationRow) => {
    setDirectTarget(row);
    setDirectType(row.checked_in ? 'mark_absent' : 'mark_present');
    setDirectReason('');
    setError(null);
  };

  const handleSubmitDirectCorrection = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!directTarget) return;
    setDirectSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      await apiRequest<CorrectionRecord>('/organizer/corrections/direct', {
        method: 'POST',
        body: {
          registration_id: directTarget.registration_id,
          correction_type: directType,
          target_checkin_id: directType === 'mark_absent' ? directTarget.active_checkin_id : null,
          reason: directReason.trim(),
        },
      });
      setNotice(
        `Direct ${directType === 'mark_present' ? 'Mark Present' : 'Mark Absent'} correction applied to ${directTarget.registration_code}.`,
      );
      setDirectTarget(null);
      await loadRoster();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Direct correction rejected.'));
    } finally {
      setDirectSubmitting(false);
    }
  };

  return (
    <OrganizerShell headerRight={<SSEStatusPill status={sseStatus} lastOutboxId={lastOutboxId} />}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Session Participant Roster</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Inspect registrations, active attendance status, and execute direct organizer attendance corrections.
          </p>
        </div>

        <label className="flex items-center gap-2 font-label text-label-sm text-light-on-surface-variant">
          <span>Session:</span>
          <select
            value={selectedSessionId}
            onChange={(e) => {
              const id = e.target.value;
              setSelectedSessionId(id);
              setPage(1);
              if (paramSessionId && id) {
                navigate(`/organizer/sessions/${id}/roster`, { replace: true });
              }
            }}
            className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-1.5 font-body text-body-md text-light-on-surface"
          >
            {sessionsList.length === 0 && <option value="">No sessions yet</option>}
            {sessionsList.map((s) => (
              <option key={s.id} value={String(s.id)}>
                {s.event_title} — {s.title}
              </option>
            ))}
          </select>
        </label>
      </div>

      {roster && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-3.5">
            <span className="font-label text-label-sm text-light-on-surface-variant">Capacity</span>
            <p className="font-mono text-mono-md text-light-on-surface mt-0.5 tabular-nums">{roster.capacity}</p>
          </div>
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-3.5">
            <span className="font-label text-label-sm text-light-on-surface-variant">Confirmed Seats</span>
            <p className="font-mono text-mono-md text-light-on-surface mt-0.5 tabular-nums">
              {roster.confirmed_registrations}
            </p>
          </div>
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-3.5">
            <span className="font-label text-label-sm text-light-on-surface-variant">Remaining Seats</span>
            <p className="font-mono text-mono-md text-success mt-0.5 tabular-nums">{roster.remaining_capacity}</p>
          </div>
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-3.5">
            <span className="font-label text-label-sm text-light-on-surface-variant">Active Check-Ins</span>
            <p className="font-mono text-mono-md text-light-primary mt-0.5 tabular-nums">{roster.active_checkins}</p>
          </div>
        </div>
      )}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setSubmittedSearch(search.trim());
        }}
        className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-end gap-3"
      >
        <label className="flex-1 min-w-[200px] flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">
            Search participant or registration code
          </span>
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Name, email, or registration code"
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
          />
        </label>
        <label className="w-44 flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Filter</span>
          <select
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(1);
            }}
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
          >
            <option value="">All Rows</option>
            <option value="confirmed">Confirmed</option>
            <option value="checked_in">Checked In</option>
            <option value="absent">Confirmed · Not Checked In</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </label>
        <Button type="submit" variant="secondary">
          Apply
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
          Loading participant roster...
        </div>
      ) : !roster || roster.registrations.length === 0 ? (
        <EmptyState
          icon="group"
          title="No matching registrations"
          description="Confirmed and cancelled registrations for this session will appear here."
        />
      ) : (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-light-surface-container-low border-b border-light-outline-variant font-label text-label-sm text-light-on-surface-variant">
                <th className="py-3 px-4">Registration Code</th>
                <th className="py-3 px-4">Participant</th>
                <th className="py-3 px-4">Registration</th>
                <th className="py-3 px-4">Attendance</th>
                <th className="py-3 px-4 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-light-outline-variant font-body text-body-md">
              {roster.registrations.map((row) => (
                <tr key={row.registration_id} className="hover:bg-light-surface-container-low/60">
                  <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface">{row.registration_code}</td>
                  <td className="py-3 px-4">
                    <div className="font-medium text-light-on-surface">{row.full_name}</div>
                    <div className="text-body-sm text-light-on-surface-variant">{row.email}</div>
                  </td>
                  <td className="py-3 px-4">
                    <div className="flex flex-wrap gap-1.5">
                      <Badge variant={row.status === 'confirmed' ? 'success' : 'neutral'}>
                        {formatRegistrationStatus(row.status)}
                      </Badge>
                      {row.has_pending_correction && <Badge variant="warning">Pending Correction</Badge>}
                    </div>
                  </td>
                  <td className="py-3 px-4">
                    {row.checked_in ? (
                      <div>
                        <Badge variant="success">Present · {formatCheckinSource(row.checkin_source)}</Badge>
                        {row.checked_in_at && (
                          <span className="block font-mono text-mono-sm text-light-on-surface-variant mt-0.5">
                            {formatDateTime(row.checked_in_at)}
                          </span>
                        )}
                      </div>
                    ) : (
                      <Badge variant="neutral">Not Checked In</Badge>
                    )}
                  </td>
                  <td className="py-3 px-4 text-right">
                    <div className="inline-flex items-center gap-2">
                      <Link
                        to={`/organizer/registrations/${row.registration_id}`}
                        className="px-2.5 py-1 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-sm"
                      >
                        Details
                      </Link>
                      {row.status === 'confirmed' && !row.has_pending_correction && (
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => handleOpenDirectCorrection(row)}
                        >
                          Update Attendance
                        </Button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="p-4 border-t border-light-outline-variant">
            <PaginationBar pagination={roster.pagination} onPageChange={(p) => setPage(p)} />
          </div>
        </div>
      )}

      <Modal
        open={Boolean(directTarget)}
        title={directTarget ? `Update Attendance · ${directTarget.registration_code}` : 'Update Attendance'}
        onClose={() => setDirectTarget(null)}
      >
        {directTarget && (
          <form onSubmit={handleSubmitDirectCorrection} className="flex flex-col gap-4">
            <Alert variant="info">
              Update attendance directly for this confirmed registration. A reason is required, and previous attendance
              history is retained.
            </Alert>

            <div className="bg-light-surface-container-low rounded p-3 text-body-sm">
              <p>
                <strong>Participant:</strong> {directTarget.full_name} ({directTarget.email})
              </p>
              <p>
                <strong>Current Attendance:</strong>{' '}
                {directTarget.checked_in ? 'Present' : 'Not Checked In'}
              </p>
            </div>

            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Correction Action</span>
              <select
                value={directType}
                onChange={(e) => setDirectType(e.target.value as CorrectionType)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md"
              >
                <option value="mark_present" disabled={directTarget.checked_in}>
                  Mark Present
                </option>
                <option value="mark_absent" disabled={!directTarget.checked_in}>
                  Mark Absent (Reverse Active Check-In)
                </option>
              </select>
            </label>

            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">
                Mandatory Audit Reason *
              </span>
              <textarea
                required
                rows={3}
                value={directReason}
                onChange={(e) => setDirectReason(e.target.value)}
                placeholder="Explain why attendance is being directly corrected..."
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md"
              />
            </label>

            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setDirectTarget(null)}>
                Cancel
              </Button>
              <Button type="submit" disabled={directSubmitting || !directReason.trim()}>
                {directSubmitting ? 'Applying...' : 'Apply Direct Correction'}
              </Button>
            </div>
          </form>
        )}
      </Modal>
    </OrganizerShell>
  );
}
