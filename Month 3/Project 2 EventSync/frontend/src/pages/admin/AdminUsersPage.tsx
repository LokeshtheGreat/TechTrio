import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage, formatReasonCodeLabel } from '../../api/errors';
import type { AdminUserDetail, AdminUserSummary, PaginationMeta, Role } from '../../api/types';
import { useAuth } from '../../auth/AuthContext';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import {
  formatAuditAction,
  formatAuditEntityType,
  formatInvitationStatus,
  formatRoleLabel,
} from '../../utils/labels';

function lifecycleBadge(status: AdminUserSummary['account_status']): {
  variant: 'success' | 'warning' | 'error';
  label: string;
} {
  if (status === 'active') return { variant: 'success', label: 'Active' };
  if (status === 'pending_activation') return { variant: 'warning', label: 'Pending Verification' };
  return { variant: 'error', label: 'Suspended' };
}

export function AdminUsersPage() {
  const { user: currentUser } = useAuth();

  const [users, setUsers] = useState<AdminUserSummary[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [search, setSearch] = useState('');
  const [submittedSearch, setSubmittedSearch] = useState('');
  const [roleFilter, setRoleFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [page, setPage] = useState(1);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // User detail modal
  const [detail, setDetail] = useState<AdminUserDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  // Confirmation modal for suspend / reactivate / revoke role
  const [confirmAction, setConfirmAction] = useState<
    | { kind: 'suspend'; target: AdminUserSummary }
    | { kind: 'reactivate'; target: AdminUserSummary }
    | { kind: 'revoke_role'; target: AdminUserSummary; role: Role }
    | null
  >(null);
  const [actionBusy, setActionBusy] = useState(false);

  const loadUsers = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiRequest<{ users: AdminUserSummary[]; pagination?: PaginationMeta }>('/admin/users', {
        query: {
          q: submittedSearch || undefined,
          role: roleFilter || undefined,
          status: statusFilter || undefined,
          page,
          page_size: 15,
        },
      });
      setUsers(data.users);
      setPagination(data.pagination ?? null);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load platform user accounts.'));
    } finally {
      setLoading(false);
    }
  }, [submittedSearch, roleFilter, statusFilter, page]);

  useEffect(() => {
    void loadUsers();
  }, [loadUsers]);

  const openDetail = async (userId: number) => {
    setDetail(null);
    setDetailLoading(true);
    try {
      const res = await apiRequest<AdminUserDetail>(`/admin/users/${userId}`);
      setDetail(res);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load account details.'));
    } finally {
      setDetailLoading(false);
    }
  };

  const handleConfirmAction = async () => {
    if (!confirmAction || actionBusy) return;
    setError(null);
    setNotice(null);
    setActionBusy(true);
    const targetId = confirmAction.target.id;
    try {
      if (confirmAction.kind === 'suspend') {
        await apiRequest(`/admin/users/${targetId}/suspend`, { method: 'POST' });
        setNotice(`Account for ${confirmAction.target.full_name} suspended.`);
      } else if (confirmAction.kind === 'reactivate') {
        await apiRequest(`/admin/users/${targetId}/reactivate`, { method: 'POST' });
        setNotice(`Account for ${confirmAction.target.full_name} reactivated.`);
      } else {
        await apiRequest(`/admin/users/${targetId}/roles/${confirmAction.role}/revoke`, { method: 'POST' });
        setNotice(
          `${formatRoleLabel(confirmAction.role)} access removed from ${confirmAction.target.full_name}.`,
        );
      }
      setConfirmAction(null);
      await loadUsers();
      if (detail && detail.id === targetId) {
        await openDetail(targetId);
      }
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Action could not be completed.'));
      setConfirmAction(null);
    } finally {
      setActionBusy(false);
    }
  };

  return (
    <AdminShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Users &amp; Roles</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Manage account status, email verification visibility, and active role memberships across EventSync.
          </p>
        </div>
        <Link
          to="/admin/invitations"
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
        >
          <span className="material-symbols-outlined text-[18px]">mail</span>
          <span>Invite Organizer or Volunteer</span>
        </Link>
      </div>

      <Alert variant="info">
        Organizer and Volunteer Checker roles are added strictly through email invitations. Removing a staff role leaves
        other active roles (such as Participant) intact.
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
          <span className="font-label text-label-sm text-light-on-surface-variant">Search users</span>
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Name or email..."
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
          />
        </label>

        <label className="w-48 flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Role</span>
          <select
            value={roleFilter}
            onChange={(e) => {
              setRoleFilter(e.target.value);
              setPage(1);
            }}
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
          >
            <option value="">All Roles</option>
            <option value="participant">Participant</option>
            <option value="volunteer">Volunteer Checker</option>
            <option value="organizer">Organizer</option>
            <option value="admin">Administrator</option>
          </select>
        </label>

        <label className="w-48 flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Account Status</span>
          <select
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(1);
            }}
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
          >
            <option value="">All States</option>
            <option value="active">Active</option>
            <option value="pending_activation">Pending Verification</option>
            <option value="suspended">Suspended</option>
          </select>
        </label>

        <Button type="submit" variant="secondary">
          Filter
        </Button>
      </form>

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading user accounts...
        </div>
      ) : users.length === 0 ? (
        <EmptyState
          icon="manage_accounts"
          title="No matching users"
          description="No user accounts match your current search or filter selection."
        />
      ) : (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-body-sm">
              <thead>
                <tr className="border-b border-light-outline-variant bg-light-surface-container-low font-label text-label-sm text-light-on-surface-variant">
                  <th className="py-3 px-4">User</th>
                  <th className="py-3 px-4">Account &amp; Verification</th>
                  <th className="py-3 px-4">Assigned Roles</th>
                  <th className="py-3 px-4">Joined</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-light-outline-variant">
                {users.map((u) => {
                  const statusBadge = lifecycleBadge(u.account_status);
                  const isSelf = currentUser?.id === u.id;
                  return (
                    <tr key={u.id} className="hover:bg-light-surface-container-low/50 align-top">
                      <td className="py-3 px-4">
                        <button
                          type="button"
                          onClick={() => void openDetail(u.id)}
                          className="font-title text-title-sm text-light-primary hover:underline text-left cursor-pointer"
                        >
                          {u.full_name}
                        </button>
                        <p className="text-body-sm text-light-on-surface-variant">{u.email}</p>
                      </td>
                      <td className="py-3 px-4">
                        <div className="flex flex-col gap-1 items-start">
                          <Badge variant={statusBadge.variant}>{statusBadge.label}</Badge>
                          <span className="text-body-sm text-light-on-surface-variant">
                            {u.is_verified ? 'Email verified' : 'Email not verified'}
                          </span>
                        </div>
                      </td>
                      <td className="py-3 px-4">
                        <div className="flex flex-wrap gap-1.5">
                          {u.active_roles.length === 0 ? (
                            <span className="text-light-on-surface-variant">No active roles</span>
                          ) : (
                            u.active_roles.map((r) => (
                              <Badge key={r} variant={r === 'admin' ? 'info' : 'neutral'} dot={false}>
                                {formatRoleLabel(r)}
                              </Badge>
                            ))
                          )}
                        </div>
                      </td>
                      <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant whitespace-nowrap">
                        {formatDateTime(u.created_at)}
                      </td>
                      <td className="py-3 px-4">
                        <div className="flex items-center justify-end gap-1.5 flex-wrap">
                          <Button size="sm" variant="secondary" onClick={() => void openDetail(u.id)}>
                            Manage
                          </Button>
                          {u.is_active ? (
                            <Button
                              size="sm"
                              variant="danger"
                              disabled={isSelf}
                              title={isSelf ? 'You cannot suspend your own signed-in account' : 'Suspend account'}
                              onClick={() => setConfirmAction({ kind: 'suspend', target: u })}
                            >
                              Suspend
                            </Button>
                          ) : (
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => setConfirmAction({ kind: 'reactivate', target: u })}
                            >
                              Reactivate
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

      {/* User Details & Role Administration Modal */}
      <Modal
        open={detailLoading || Boolean(detail)}
        title={detail ? `${detail.full_name} · Account Details` : 'User Account Details'}
        onClose={() => {
          setDetail(null);
          setDetailLoading(false);
        }}
      >
        {detailLoading ? (
          <p className="py-6 text-center text-body-md text-light-on-surface-variant">Loading account details...</p>
        ) : (
          detail && (
            <div className="flex flex-col gap-4 max-h-[75vh] overflow-y-auto text-body-sm">
              <div className="flex flex-wrap items-center justify-between gap-2 bg-light-surface-container-low border border-light-outline-variant rounded p-3.5">
                <div>
                  <p className="font-title text-title-sm text-light-on-surface">{detail.full_name}</p>
                  <p className="text-light-on-surface-variant">{detail.email}</p>
                </div>
                <div className="flex items-center gap-2">
                  <Badge variant={lifecycleBadge(detail.account_status).variant}>
                    {lifecycleBadge(detail.account_status).label}
                  </Badge>
                  {detail.is_active ? (
                    currentUser?.id !== detail.id && (
                      <Button
                        size="sm"
                        variant="danger"
                        onClick={() => setConfirmAction({ kind: 'suspend', target: detail })}
                      >
                        Suspend
                      </Button>
                    )
                  ) : (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => setConfirmAction({ kind: 'reactivate', target: detail })}
                    >
                      Reactivate
                    </Button>
                  )}
                </div>
              </div>

              <dl className="grid grid-cols-2 gap-3 border border-light-outline-variant rounded p-3.5">
                <div>
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Email Verification</dt>
                  <dd className="text-light-on-surface">
                    {detail.is_verified ? `Verified (${formatDateTime(detail.email_verified_at)})` : 'Not verified'}
                  </dd>
                </div>
                <div>
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Member Since</dt>
                  <dd className="font-mono text-mono-sm text-light-on-surface">{formatDateTime(detail.created_at)}</dd>
                </div>
                <div>
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Confirmed Registrations</dt>
                  <dd className="font-mono text-mono-sm tabular-nums">{detail.confirmed_registrations_count}</dd>
                </div>
                <div>
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Active Session Assignments</dt>
                  <dd className="font-mono text-mono-sm tabular-nums">{detail.active_volunteer_assignments_count}</dd>
                </div>
              </dl>

              <div className="flex flex-col gap-2">
                <h3 className="font-title text-title-sm text-light-on-surface">Active Roles</h3>
                {detail.active_roles.length === 0 ? (
                  <p className="text-light-on-surface-variant">No active roles assigned.</p>
                ) : (
                  <div className="flex flex-col gap-2">
                    {detail.active_roles.map((r) => {
                      const selfAdminBlocked = currentUser?.id === detail.id && r === 'admin';
                      return (
                        <div
                          key={r}
                          className="flex items-center justify-between gap-2 border border-light-outline-variant rounded px-3 py-2"
                        >
                          <span className="font-medium text-light-on-surface">{formatRoleLabel(r)}</span>
                          <Button
                            size="sm"
                            variant="secondary"
                            disabled={selfAdminBlocked}
                            title={
                              selfAdminBlocked
                                ? 'You cannot remove your own Administrator role while signed in'
                                : `Remove ${formatRoleLabel(r)} role`
                            }
                            onClick={() => setConfirmAction({ kind: 'revoke_role', target: detail, role: r })}
                          >
                            Remove Role
                          </Button>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              {detail.role_history.some((rh) => !rh.is_active) && (
                <div className="flex flex-col gap-1.5">
                  <h3 className="font-title text-title-sm text-light-on-surface">Past Role Changes</h3>
                  <div className="flex flex-col gap-1">
                    {detail.role_history
                      .filter((rh) => !rh.is_active)
                      .map((rh) => (
                        <p key={rh.id} className="text-light-on-surface-variant">
                          {formatRoleLabel(rh.role)} — removed on {formatDateTime(rh.revoked_at)}
                        </p>
                      ))}
                  </div>
                </div>
              )}

              {detail.invitations.length > 0 && (
                <div className="flex flex-col gap-1.5">
                  <h3 className="font-title text-title-sm text-light-on-surface">Role Invitations</h3>
                  <div className="flex flex-col gap-1.5">
                    {detail.invitations.map((inv) => (
                      <div
                        key={inv.id}
                        className="flex items-center justify-between gap-2 border border-light-outline-variant rounded px-3 py-1.5"
                      >
                        <span>
                          {formatRoleLabel(inv.target_role)} ({formatInvitationStatus(inv.status)})
                        </span>
                        <span className="font-mono text-mono-sm text-light-on-surface-variant">
                          {formatDateTime(inv.created_at)}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {detail.recent_audit_logs.length > 0 && (
                <div className="flex flex-col gap-1.5">
                  <h3 className="font-title text-title-sm text-light-on-surface">Recent Account Activity</h3>
                  <div className="flex flex-col divide-y divide-light-outline-variant border border-light-outline-variant rounded">
                    {detail.recent_audit_logs.slice(0, 6).map((log) => (
                      <div key={log.id} className="px-3 py-2 flex items-center justify-between gap-2">
                        <div>
                          <p className="font-medium text-light-on-surface">{formatAuditAction(log.action)}</p>
                          <p className="text-light-on-surface-variant">
                            {formatAuditEntityType(log.entity_type)} ·{' '}
                            {log.reason_code ? formatReasonCodeLabel(log.reason_code) : log.result}
                          </p>
                        </div>
                        <span className="font-mono text-mono-sm text-light-on-surface-variant whitespace-nowrap">
                          {formatDateTime(log.created_at)}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )
        )}
      </Modal>

      {/* Confirmation Modal */}
      <Modal
        open={Boolean(confirmAction)}
        title={
          confirmAction?.kind === 'suspend'
            ? 'Suspend User Account'
            : confirmAction?.kind === 'reactivate'
              ? 'Reactivate User Account'
              : 'Remove Account Role'
        }
        onClose={() => setConfirmAction(null)}
      >
        {confirmAction && (
          <div className="flex flex-col gap-4">
            <p className="font-body text-body-md text-light-on-surface">
              {confirmAction.kind === 'suspend' ? (
                <>
                  Suspend <strong>{confirmAction.target.full_name}</strong> ({confirmAction.target.email})? They will
                  no longer be able to sign in, and any active Volunteer Checker session assignments will be revoked.
                </>
              ) : confirmAction.kind === 'reactivate' ? (
                <>
                  Reactivate <strong>{confirmAction.target.full_name}</strong> ({confirmAction.target.email})? Their
                  preserved non-revoked roles will become accessible again.
                </>
              ) : (
                <>
                  Remove the <strong>{formatRoleLabel(confirmAction.role)}</strong> role from{' '}
                  <strong>{confirmAction.target.full_name}</strong>? Other active roles on their account will remain
                  intact.
                </>
              )}
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setConfirmAction(null)}>
                Cancel
              </Button>
              <Button
                variant={confirmAction.kind === 'reactivate' ? 'primary' : 'danger'}
                disabled={actionBusy}
                onClick={handleConfirmAction}
              >
                {actionBusy ? 'Applying...' : 'Confirm'}
              </Button>
            </div>
          </div>
        )}
      </Modal>
    </AdminShell>
  );
}
