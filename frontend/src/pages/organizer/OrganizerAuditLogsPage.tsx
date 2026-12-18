import { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage, formatReasonCodeLabel } from '../../api/errors';
import type { AuditLogEntry, EventWithSessions, PaginationMeta } from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import {
  formatAuditAction,
  formatAuditEntityType,
  formatAuditFieldKey,
  formatRoleLabel,
} from '../../utils/labels';

function StateDetailsList({
  title,
  state,
}: {
  title: string;
  state: Record<string, unknown> | null;
}) {
  const entries = state ? Object.entries(state) : [];

  return (
    <div>
      <p className="font-label text-label-sm text-light-on-surface-variant mb-1.5">{title}</p>
      {entries.length === 0 ? (
        <div className="p-3 rounded bg-light-surface-container-low border border-light-outline-variant text-body-sm text-light-on-surface-variant">
          No recorded state
        </div>
      ) : (
        <dl className="divide-y divide-light-outline-variant rounded bg-light-surface-container-low border border-light-outline-variant text-body-sm">
          {entries.map(([key, value]) => (
            <div key={key} className="px-3 py-2 flex items-start justify-between gap-4">
              <dt className="font-label text-label-sm text-light-on-surface-variant">{formatAuditFieldKey(key)}</dt>
              <dd className="font-mono text-mono-sm text-light-on-surface text-right break-all">
                {value === null || value === undefined ? '—' : String(value)}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

export function OrganizerAuditLogsPage() {
  const [logs, setLogs] = useState<AuditLogEntry[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [events, setEvents] = useState<EventWithSessions[]>([]);

  const [eventFilter, setEventFilter] = useState('');
  const [entityType, setEntityType] = useState('');
  const [resultFilter, setResultFilter] = useState('');
  const [actionFilter, setActionFilter] = useState('');
  const [submittedAction, setSubmittedAction] = useState('');
  const [page, setPage] = useState(1);

  const [selectedLog, setSelectedLog] = useState<AuditLogEntry | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [auditData, evData] = await Promise.all([
        apiRequest<{ audit_logs: AuditLogEntry[]; pagination?: PaginationMeta }>('/organizer/audit-logs', {
          query: {
            event_id: eventFilter || undefined,
            entity_type: entityType || undefined,
            result: resultFilter || undefined,
            action: submittedAction || undefined,
            page,
            page_size: 20,
          },
        }),
        apiRequest<{ events: EventWithSessions[] }>('/organizer/events', {
          query: { page: 1, page_size: 200 },
        }),
      ]);
      setLogs(auditData.audit_logs);
      setPagination(auditData.pagination ?? null);
      setEvents(evData.events);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load activity history right now. Please try again.'));
    } finally {
      setLoading(false);
    }
  }, [eventFilter, entityType, resultFilter, submittedAction, page]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  return (
    <OrganizerShell>
      <div>
        <h1 className="font-headline text-headline-lg text-light-on-surface">Audit & Activity History</h1>
        <p className="font-body text-body-md text-light-on-surface-variant">
          Permanent record of accepted and rejected actions across your events, sessions, registrations, and
          attendance updates.
        </p>
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setSubmittedAction(actionFilter.trim());
        }}
        className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-end gap-3"
      >
        <label className="flex flex-col gap-1 w-52">
          <span className="font-label text-label-sm text-light-on-surface-variant">Event</span>
          <select
            value={eventFilter}
            onChange={(e) => {
              setEventFilter(e.target.value);
              setPage(1);
            }}
            className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-1.5"
          >
            <option value="">All Events</option>
            {events.map((ev) => (
              <option key={ev.id} value={String(ev.id)}>
                {ev.title}
              </option>
            ))}
          </select>
        </label>

        <label className="flex flex-col gap-1 w-48">
          <span className="font-label text-label-sm text-light-on-surface-variant">Category</span>
          <select
            value={entityType}
            onChange={(e) => {
              setEntityType(e.target.value);
              setPage(1);
            }}
            className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-1.5"
          >
            <option value="">All Categories</option>
            <option value="event">Event</option>
            <option value="session">Session</option>
            <option value="registration">Registration</option>
            <option value="checkin">Check-In</option>
            <option value="checkin_token">Check-In Code</option>
            <option value="correction_request">Attendance Correction</option>
            <option value="volunteer_assignment">Volunteer Assignment</option>
            <option value="volunteer_invitation">Volunteer Invitation</option>
          </select>
        </label>

        <label className="flex flex-col gap-1 w-36">
          <span className="font-label text-label-sm text-light-on-surface-variant">Outcome</span>
          <select
            value={resultFilter}
            onChange={(e) => {
              setResultFilter(e.target.value);
              setPage(1);
            }}
            className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-1.5"
          >
            <option value="">All Outcomes</option>
            <option value="accepted">Accepted</option>
            <option value="rejected">Rejected</option>
          </select>
        </label>

        <label className="flex-1 min-w-[180px] flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Action</span>
          <select
            value={actionFilter}
            onChange={(e) => {
              setActionFilter(e.target.value);
              setSubmittedAction(e.target.value);
              setPage(1);
            }}
            className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-1.5"
          >
            <option value="">All Actions</option>
            <option value="EVENT_CREATE">Event Created</option>
            <option value="EVENT_UPDATE">Event Updated</option>
            <option value="SESSION_CREATE">Session Created</option>
            <option value="SESSION_UPDATE">Session Updated</option>
            <option value="SESSION_CAPACITY_UPDATE">Capacity Updated</option>
            <option value="REGISTRATION_CREATE">Registration Confirmed</option>
            <option value="REGISTRATION_CANCEL">Registration Cancelled</option>
            <option value="CHECKIN_TOKEN_REFRESH">Check-In Code Generated</option>
            <option value="CHECKIN_EXECUTE">Participant Checked In</option>
            <option value="VOLUNTEER_INVITE">Volunteer Invited</option>
            <option value="VOLUNTEER_INVITE_ACCEPT">Volunteer Invitation Accepted</option>
            <option value="VOLUNTEER_INVITE_REVOKE">Volunteer Invitation Revoked</option>
            <option value="VOLUNTEER_ASSIGN">Volunteer Assigned</option>
            <option value="VOLUNTEER_ASSIGNMENT_REVOKE">Volunteer Assignment Revoked</option>
            <option value="CORRECTION_REQUEST_CREATE">Correction Requested</option>
            <option value="CORRECTION_APPROVE">Correction Approved</option>
            <option value="CORRECTION_REJECT">Correction Rejected</option>
            <option value="CORRECTION_DIRECT">Direct Attendance Correction</option>
            <option value="AUTH_LOGIN">Account Sign-In</option>
            <option value="AUTH_SWITCH_ROLE">Workspace Role Switch</option>
          </select>
        </label>

        <Button type="submit" variant="secondary">
          Apply Filters
        </Button>
      </form>

      {error && <Alert variant="error">{error}</Alert>}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading activity history...
        </div>
      ) : logs.length === 0 ? (
        <EmptyState
          icon="history"
          title="Nothing to display yet"
          description="Accepted and rejected actions across your events will appear here."
        />
      ) : (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-light-surface-container-low border-b border-light-outline-variant font-label text-label-sm text-light-on-surface-variant">
                <th className="py-3 px-4">Time</th>
                <th className="py-3 px-4">Action</th>
                <th className="py-3 px-4">Category</th>
                <th className="py-3 px-4">Performed By</th>
                <th className="py-3 px-4">Outcome</th>
                <th className="py-3 px-4 text-right">Details</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-light-outline-variant font-body text-body-md">
              {logs.map((entry) => (
                <tr key={entry.id} className="hover:bg-light-surface-container-low/60">
                  <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant">
                    {formatDateTime(entry.created_at)}
                  </td>
                  <td className="py-3 px-4 font-medium text-light-on-surface">{formatAuditAction(entry.action)}</td>
                  <td className="py-3 px-4 text-body-sm">{formatAuditEntityType(entry.entity_type)}</td>
                  <td className="py-3 px-4 text-body-sm">
                    {formatRoleLabel(entry.actor_role)}
                  </td>
                  <td className="py-3 px-4">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant={entry.result === 'accepted' ? 'success' : 'error'}>
                        {entry.result === 'accepted' ? 'Accepted' : 'Rejected'}
                      </Badge>
                      {entry.reason_code && (
                        <span className="text-body-sm text-light-error">
                          {formatReasonCodeLabel(entry.reason_code)}
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="py-3 px-4 text-right">
                    <Button size="sm" variant="secondary" onClick={() => setSelectedLog(entry)}>
                      View Changes
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="p-4 border-t border-light-outline-variant">
            <PaginationBar pagination={pagination} onPageChange={(p) => setPage(p)} />
          </div>
        </div>
      )}

      <Modal
        open={Boolean(selectedLog)}
        title={selectedLog ? formatAuditAction(selectedLog.action) : 'Activity Details'}
        onClose={() => setSelectedLog(null)}
      >
        {selectedLog && (
          <div className="flex flex-col gap-4 text-body-sm">
            <div className="flex flex-wrap items-center justify-between gap-2 bg-light-surface-container-low rounded p-3">
              <span>
                <strong>Time:</strong> {formatDateTime(selectedLog.created_at)}
              </span>
              <Badge variant={selectedLog.result === 'accepted' ? 'success' : 'error'}>
                {selectedLog.result === 'accepted' ? 'Accepted' : 'Rejected'}
              </Badge>
            </div>
            <StateDetailsList title="Previous Details" state={selectedLog.old_state} />
            <StateDetailsList title="Updated Details" state={selectedLog.new_state} />
          </div>
        )}
      </Modal>
    </OrganizerShell>
  );
}
