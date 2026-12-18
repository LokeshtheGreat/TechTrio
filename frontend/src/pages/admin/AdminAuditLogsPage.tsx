import { useCallback, useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage, formatReasonCodeLabel } from '../../api/errors';
import type { AdminUserSummary, AuditLogEntry, PaginationMeta } from '../../api/types';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import {
  formatAuditAction,
  formatAuditEntityType,
  formatAuditFieldKey,
  formatRoleLabel,
} from '../../utils/labels';

const AUDIT_ACTION_OPTIONS = [
  'AUTH_LOGIN',
  'AUTH_LOGOUT',
  'AUTH_SWITCH_ROLE',
  'PARTICIPANT_SIGNUP',
  'ACCOUNT_ACTIVATE',
  'ACTIVATION_RESEND',
  'ADMIN_BOOTSTRAP',
  'ROLE_INVITE_CREATE',
  'ROLE_INVITE_RESEND',
  'ROLE_INVITE_REVOKE',
  'ROLE_INVITE_ACCEPT',
  'EVENT_CREATE',
  'EVENT_UPDATE',
  'SESSION_CREATE',
  'SESSION_UPDATE',
  'SESSION_CAPACITY_UPDATE',
  'REGISTRATION_CREATE',
  'REGISTRATION_CANCEL',
  'CHECKIN_TOKEN_REFRESH',
  'CHECKIN_EXECUTE',
  'VOLUNTEER_ASSIGN',
  'VOLUNTEER_ASSIGNMENT_REVOKE',
  'CORRECTION_REQUEST_CREATE',
  'CORRECTION_APPROVE',
  'CORRECTION_REJECT',
  'CORRECTION_DIRECT',
  'USER_SUSPEND',
  'USER_REACTIVATE',
  'USER_ROLE_REVOKE',
];

const AUDIT_ENTITY_OPTIONS = [
  'event',
  'session',
  'registration',
  'checkin',
  'checkin_token',
  'correction_request',
  'volunteer_assignment',
  'role_invitation',
  'account_activation_token',
  'user',
  'user_role',
];

function formatAuditValue(value: unknown): string {
  if (value === null || value === undefined) return 'Not set';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value)) {
    return value.length === 0 ? 'None' : value.map((item) => String(item)).join(', ');
  }
  if (typeof value === 'object') {
    const nested = Object.entries(value as Record<string, unknown>);
    if (nested.length === 0) return 'None';
    return nested
      .filter(([key]) => !key.toLowerCase().includes('hash') && !key.toLowerCase().includes('password'))
      .map(([key, item]) => `${formatAuditFieldKey(key)}: ${formatAuditValue(item)}`)
      .join('; ');
  }
  return String(value);
}

function StateSnapshotPanel({
  title,
  state,
}: {
  title: string;
  state: Record<string, unknown> | null;
}) {
  const entries = useMemo(() => {
    if (!state) return [];
    return Object.entries(state).filter(
      ([key]) => !key.toLowerCase().includes('hash') && !key.toLowerCase().includes('password')
    );
  }, [state]);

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
              <dt className="font-label text-label-sm text-light-on-surface-variant">
                {formatAuditFieldKey(key)}
              </dt>
              <dd className="text-body-sm text-light-on-surface text-right break-all max-w-[65%]">
                {formatAuditValue(value)}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

export function AdminAuditLogsPage() {
  const [logs, setLogs] = useState<AuditLogEntry[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [users, setUsers] = useState<AdminUserSummary[]>([]);

  const [actorFilter, setActorFilter] = useState('');
  const [actorRoleFilter, setActorRoleFilter] = useState('');
  const [entityTypeFilter, setEntityTypeFilter] = useState('');
  const [actionFilter, setActionFilter] = useState('');
  const [resultFilter, setResultFilter] = useState('');
  const [page, setPage] = useState(1);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedLog, setSelectedLog] = useState<AuditLogEntry | null>(null);

  const userById = useMemo(() => {
    const map = new Map<number, AdminUserSummary>();
    users.forEach((user) => map.set(user.id, user));
    return map;
  }, [users]);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [auditData, usersData] = await Promise.all([
        apiRequest<{ audit_logs: AuditLogEntry[]; pagination?: PaginationMeta }>('/admin/audit-logs', {
          query: {
            actor_user_id: actorFilter || undefined,
            actor_role: actorRoleFilter || undefined,
            entity_type: entityTypeFilter || undefined,
            action: actionFilter || undefined,
            result: resultFilter || undefined,
            page,
            page_size: 20,
          },
        }),
        apiRequest<{ users: AdminUserSummary[] }>('/admin/users', {
          query: { page: 1, page_size: 200 },
        }).catch(() => ({ users: [] as AdminUserSummary[] })),
      ]);
      setLogs(auditData.audit_logs);
      setPagination(auditData.pagination ?? null);
      setUsers(usersData.users);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'We could not load platform audit history right now.'));
    } finally {
      setLoading(false);
    }
  }, [actorFilter, actorRoleFilter, entityTypeFilter, actionFilter, resultFilter, page]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const clearFilters = () => {
    setActorFilter('');
    setActorRoleFilter('');
    setEntityTypeFilter('');
    setActionFilter('');
    setResultFilter('');
    setPage(1);
  };

  const formatActorDisplay = (log: AuditLogEntry) => {
    if (log.actor_user_id === null) {
      return { name: 'Automated System', subline: null };
    }
    const matched = userById.get(log.actor_user_id);
    if (matched) {
      return { name: matched.full_name, subline: matched.email };
    }
    return { name: `Account #${log.actor_user_id}`, subline: null };
  };

  const hasActiveFilters = Boolean(
    actorFilter || actorRoleFilter || entityTypeFilter || actionFilter || resultFilter
  );

  return (
    <AdminShell>
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="font-display text-headline-lg text-light-on-surface">Platform Audit History</h1>
          <p className="text-body-md text-light-on-surface-variant">
            Permanent, read-only record of accepted and rejected actions across the platform.
          </p>
        </div>
        <Button variant="secondary" size="sm" onClick={() => void loadData()} disabled={loading}>
          Refresh History
        </Button>
      </div>

      {error && (
        <Alert variant="error" onDismiss={() => setError(null)}>
          {error}
        </Alert>
      )}

      {/* Filter Bar */}
      <section className="rounded-lg bg-light-surface-container-lowest border border-light-outline-variant p-4 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 items-end">
        <div>
          <label className="block font-label text-label-sm text-light-on-surface-variant mb-1" htmlFor="audit-actor">
            Actor
          </label>
          <select
            id="audit-actor"
            value={actorFilter}
            onChange={(e) => {
              setActorFilter(e.target.value);
              setPage(1);
            }}
            className="w-full h-10 px-3 rounded border border-light-outline bg-light-surface-container-lowest text-body-sm"
          >
            <option value="">All accounts</option>
            {users.map((u) => (
              <option key={u.id} value={u.id}>
                {u.full_name} ({u.email})
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="block font-label text-label-sm text-light-on-surface-variant mb-1" htmlFor="audit-role">
            Acting Role
          </label>
          <select
            id="audit-role"
            value={actorRoleFilter}
            onChange={(e) => {
              setActorRoleFilter(e.target.value);
              setPage(1);
            }}
            className="w-full h-10 px-3 rounded border border-light-outline bg-light-surface-container-lowest text-body-sm"
          >
            <option value="">All roles</option>
            <option value="admin">Administrator</option>
            <option value="organizer">Organizer</option>
            <option value="volunteer">Volunteer Checker</option>
            <option value="participant">Participant</option>
          </select>
        </div>

        <div>
          <label className="block font-label text-label-sm text-light-on-surface-variant mb-1" htmlFor="audit-entity">
            Record Area
          </label>
          <select
            id="audit-entity"
            value={entityTypeFilter}
            onChange={(e) => {
              setEntityTypeFilter(e.target.value);
              setPage(1);
            }}
            className="w-full h-10 px-3 rounded border border-light-outline bg-light-surface-container-lowest text-body-sm"
          >
            <option value="">All areas</option>
            {AUDIT_ENTITY_OPTIONS.map((type) => (
              <option key={type} value={type}>
                {formatAuditEntityType(type)}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="block font-label text-label-sm text-light-on-surface-variant mb-1" htmlFor="audit-action">
            Action
          </label>
          <select
            id="audit-action"
            value={actionFilter}
            onChange={(e) => {
              setActionFilter(e.target.value);
              setPage(1);
            }}
            className="w-full h-10 px-3 rounded border border-light-outline bg-light-surface-container-lowest text-body-sm"
          >
            <option value="">All actions</option>
            {AUDIT_ACTION_OPTIONS.map((act) => (
              <option key={act} value={act}>
                {formatAuditAction(act)}
              </option>
            ))}
          </select>
        </div>

        <div className="flex gap-2 items-end">
          <div className="flex-1">
            <label className="block font-label text-label-sm text-light-on-surface-variant mb-1" htmlFor="audit-result">
              Outcome
            </label>
            <select
              id="audit-result"
              value={resultFilter}
              onChange={(e) => {
                setResultFilter(e.target.value);
                setPage(1);
              }}
              className="w-full h-10 px-3 rounded border border-light-outline bg-light-surface-container-lowest text-body-sm"
            >
              <option value="">All outcomes</option>
              <option value="accepted">Accepted</option>
              <option value="rejected">Rejected</option>
            </select>
          </div>
          {hasActiveFilters && (
            <Button variant="ghost" size="sm" onClick={clearFilters}>
              Clear
            </Button>
          )}
        </div>
      </section>

      {/* Audit Entries */}
      {loading ? (
        <div className="space-y-3" aria-busy="true">
          {[1, 2, 3, 4].map((idx) => (
            <div
              key={idx}
              className="h-16 rounded-lg bg-light-surface-container-low animate-pulse border border-light-outline-variant"
            />
          ))}
        </div>
      ) : logs.length === 0 ? (
        <EmptyState
          icon="history"
          title="No matching audit activity"
          description={
            hasActiveFilters
              ? 'No audit entries matched your selected filters. Try clearing or broadening them.'
              : 'Platform activity records will appear here as actions occur.'
          }
          action={
            hasActiveFilters ? (
              <Button variant="secondary" size="sm" onClick={clearFilters}>
                Reset Filters
              </Button>
            ) : undefined
          }
        />
      ) : (
        <section className="rounded-lg bg-light-surface-container-lowest border border-light-outline-variant overflow-hidden shadow-elevation-1">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead className="bg-light-surface-container-low border-b border-light-outline-variant">
                <tr>
                  <th className="py-3 px-4 font-label text-label-sm text-light-on-surface-variant">Recorded At</th>
                  <th className="py-3 px-4 font-label text-label-sm text-light-on-surface-variant">Actor & Role</th>
                  <th className="py-3 px-4 font-label text-label-sm text-light-on-surface-variant">Action & Area</th>
                  <th className="py-3 px-4 font-label text-label-sm text-light-on-surface-variant">Outcome</th>
                  <th className="py-3 px-4 font-label text-label-sm text-light-on-surface-variant text-right">Details</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-light-outline-variant text-body-sm">
                {logs.map((log) => {
                  const actor = formatActorDisplay(log);
                  return (
                    <tr key={log.id} className="hover:bg-light-surface-container-low/50">
                      <td className="py-3 px-4 whitespace-nowrap text-light-on-surface-variant">
                        {formatDateTime(log.created_at)}
                      </td>
                      <td className="py-3 px-4">
                        <p className="font-medium text-light-on-surface">{actor.name}</p>
                        <div className="flex items-center gap-2 mt-0.5 flex-wrap">
                          {log.actor_role && (
                            <Badge variant="neutral">{formatRoleLabel(log.actor_role)}</Badge>
                          )}
                          {actor.subline && (
                            <span className="text-xs text-light-on-surface-variant">{actor.subline}</span>
                          )}
                        </div>
                      </td>
                      <td className="py-3 px-4">
                        <p className="font-medium text-light-on-surface">{formatAuditAction(log.action)}</p>
                        <p className="text-xs text-light-on-surface-variant">
                          {formatAuditEntityType(log.entity_type)}
                          {log.entity_id !== null ? ` #${log.entity_id}` : ''}
                        </p>
                      </td>
                      <td className="py-3 px-4">
                        <div className="flex flex-col items-start gap-1">
                          <Badge variant={log.result === 'accepted' ? 'success' : 'error'}>
                            {log.result === 'accepted' ? 'Accepted' : 'Rejected'}
                          </Badge>
                          {log.reason_code && (
                            <span className="text-xs text-light-on-surface-variant">
                              {formatReasonCodeLabel(log.reason_code)}
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-3 px-4 text-right whitespace-nowrap">
                        <Button variant="ghost" size="sm" onClick={() => setSelectedLog(log)}>
                          Inspect
                        </Button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {pagination && (
            <div className="px-4 py-3 border-t border-light-outline-variant">
              <PaginationBar pagination={pagination} onPageChange={setPage} />
            </div>
          )}
        </section>
      )}

      {/* Read-only Detail Modal */}
      <Modal
        open={selectedLog !== null}
        onClose={() => setSelectedLog(null)}
        title="Audit Entry Details"
      >
        {selectedLog && (
          <div className="space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 p-3 rounded bg-light-surface-container-low border border-light-outline-variant text-body-sm">
              <div>
                <p className="font-label text-label-sm text-light-on-surface-variant">Action</p>
                <p className="font-medium text-light-on-surface">{formatAuditAction(selectedLog.action)}</p>
              </div>
              <div>
                <p className="font-label text-label-sm text-light-on-surface-variant">Outcome</p>
                <div className="mt-0.5 flex items-center gap-2 flex-wrap">
                  <Badge variant={selectedLog.result === 'accepted' ? 'success' : 'error'}>
                    {selectedLog.result === 'accepted' ? 'Accepted' : 'Rejected'}
                  </Badge>
                  {selectedLog.reason_code && (
                    <span className="text-xs text-light-on-surface-variant">
                      {formatReasonCodeLabel(selectedLog.reason_code)}
                    </span>
                  )}
                </div>
              </div>
              <div>
                <p className="font-label text-label-sm text-light-on-surface-variant">Actor</p>
                <p className="text-light-on-surface">{formatActorDisplay(selectedLog).name}</p>
                {selectedLog.actor_role && (
                  <p className="text-xs text-light-on-surface-variant">
                    Acting as {formatRoleLabel(selectedLog.actor_role)}
                  </p>
                )}
              </div>
              <div>
                <p className="font-label text-label-sm text-light-on-surface-variant">Recorded At</p>
                <p className="text-light-on-surface">{formatDateTime(selectedLog.created_at)}</p>
                <p className="text-xs text-light-on-surface-variant">
                  {formatAuditEntityType(selectedLog.entity_type)}
                  {selectedLog.entity_id !== null ? ` #${selectedLog.entity_id}` : ''}
                </p>
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <StateSnapshotPanel title="Previous State" state={selectedLog.old_state} />
              <StateSnapshotPanel title="Updated State" state={selectedLog.new_state} />
            </div>

            <div className="flex items-center justify-between pt-2 border-t border-light-outline-variant">
              <p className="text-xs text-light-on-surface-variant">
                Audit records are permanent and cannot be modified or removed.
              </p>
              <Button variant="secondary" size="sm" onClick={() => setSelectedLog(null)}>
                Close
              </Button>
            </div>
          </div>
        )}
      </Modal>
    </AdminShell>
  );
}
