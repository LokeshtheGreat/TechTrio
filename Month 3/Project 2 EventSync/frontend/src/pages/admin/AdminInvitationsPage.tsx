import React, { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { AdminRoleInvitationItem, PaginationMeta } from '../../api/types';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import { formatInvitationStatus, formatRoleLabel } from '../../utils/labels';

function inviteStatusBadge(status: AdminRoleInvitationItem['status']): 'success' | 'warning' | 'error' | 'neutral' {
  if (status === 'accepted') return 'success';
  if (status === 'pending') return 'warning';
  if (status === 'revoked') return 'error';
  return 'neutral';
}

export function AdminInvitationsPage() {
  const [invitations, setInvitations] = useState<AdminRoleInvitationItem[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);

  const [roleFilter, setRoleFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [search, setSearch] = useState('');
  const [submittedSearch, setSubmittedSearch] = useState('');
  const [page, setPage] = useState(1);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Send invitation modal
  const [createOpen, setCreateOpen] = useState(false);
  const [inviteEmail, setInviteEmail] = useState('');
  const [inviteRole, setInviteRole] = useState<'organizer' | 'volunteer'>('volunteer');
  const [createBusy, setCreateBusy] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // Detail modal
  const [detail, setDetail] = useState<AdminRoleInvitationItem | null>(null);

  // Revoke confirmation modal
  const [revokeTarget, setRevokeTarget] = useState<AdminRoleInvitationItem | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  const loadInvitations = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiRequest<{ invitations: AdminRoleInvitationItem[]; pagination?: PaginationMeta }>(
        '/admin/invitations',
        {
          query: {
            target_role: roleFilter || undefined,
            status: statusFilter || undefined,
            q: submittedSearch || undefined,
            page,
            page_size: 15,
          },
        },
      );
      setInvitations(data.invitations);
      setPagination(data.pagination ?? null);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load role invitations right now.'));
    } finally {
      setLoading(false);
    }
  }, [roleFilter, statusFilter, submittedSearch, page]);

  useEffect(() => {
    void loadInvitations();
  }, [loadInvitations]);

  const handleCreateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (createBusy) return;
    setCreateError(null);
    setNotice(null);
    setCreateBusy(true);
    try {
      const created = await apiRequest<AdminRoleInvitationItem>('/admin/invitations', {
        method: 'POST',
        body: {
          email: inviteEmail.trim(),
          target_role: inviteRole,
        },
      });
      setCreateOpen(false);
      setInviteEmail('');
      setNotice(
        created.email_accepted === false
          ? `${formatRoleLabel(created.target_role)} invitation was saved for ${created.email}, but the email could not be sent right now. Use Resend to try again.`
          : `${formatRoleLabel(created.target_role)} invitation email sent to ${created.email}. They can accept it from the link in their inbox.`,
      );
      setPage(1);
      await loadInvitations();
    } catch (err) {
      setCreateError(formatApiErrorMessage(err, 'Unable to send invitation.'));
    } finally {
      setCreateBusy(false);
    }
  };

  const handleResend = async (inv: AdminRoleInvitationItem) => {
    if (busyId !== null) return;
    setError(null);
    setNotice(null);
    setBusyId(inv.id);
    try {
      const updated = await apiRequest<AdminRoleInvitationItem>(`/admin/invitations/${inv.id}/resend`, {
        method: 'POST',
      });
      setNotice(
        updated.email_accepted === false
          ? `The invitation for ${updated.email} was updated, but the email could not be sent right now. Please try Resend again shortly.`
          : `A fresh ${formatRoleLabel(updated.target_role)} invitation email was sent to ${updated.email}.`,
      );
      await loadInvitations();
      if (detail && detail.id === inv.id) {
        setDetail(updated);
      }
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to resend invitation.'));
    } finally {
      setBusyId(null);
    }
  };

  const handleConfirmRevoke = async () => {
    if (!revokeTarget || busyId !== null) return;
    setError(null);
    setNotice(null);
    setBusyId(revokeTarget.id);
    try {
      const updated = await apiRequest<AdminRoleInvitationItem>(`/admin/invitations/${revokeTarget.id}/revoke`, {
        method: 'POST',
      });
      setRevokeTarget(null);
      setNotice(`Invitation for ${updated.email} has been cancelled.`);
      await loadInvitations();
      if (detail && detail.id === updated.id) {
        setDetail(updated);
      }
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to cancel invitation.'));
      setRevokeTarget(null);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <AdminShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Invitations</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Send and manage email-based invitations for Organizer and Volunteer Checker roles.
          </p>
        </div>
        <Button
          icon="mail"
          onClick={() => {
            setCreateError(null);
            setCreateOpen(true);
          }}
        >
          Send Invitation
        </Button>
      </div>

      <Alert variant="info">
        All invitations are delivered strictly by email link. Existing verified accounts keep their history when adding a
        new role; new recipients must create and verify a Participant account first. Administrator access cannot be
        granted by invitation.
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

      {/* Filters */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setSubmittedSearch(search.trim());
        }}
        className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-end gap-3"
      >
        <label className="flex-1 min-w-[220px] flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Search invitations</span>
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Recipient email or sender name..."
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
          />
        </label>

        <label className="w-48 flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Invited Role</span>
          <select
            value={roleFilter}
            onChange={(e) => {
              setRoleFilter(e.target.value);
              setPage(1);
            }}
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
          >
            <option value="">All Roles</option>
            <option value="organizer">Organizer</option>
            <option value="volunteer">Volunteer Checker</option>
          </select>
        </label>

        <label className="w-44 flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Status</span>
          <select
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(1);
            }}
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
          >
            <option value="">All Statuses</option>
            <option value="pending">Pending</option>
            <option value="accepted">Accepted</option>
            <option value="expired">Expired</option>
            <option value="revoked">Revoked</option>
          </select>
        </label>

        <Button type="submit" variant="secondary">
          Filter
        </Button>
      </form>

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading invitations...
        </div>
      ) : invitations.length === 0 ? (
        <EmptyState
          icon="mail"
          title="No invitations found"
          description="Send an Organizer or Volunteer Checker invitation to onboard staff cleanly via email."
          action={
            <Button
              icon="mail"
              onClick={() => {
                setCreateError(null);
                setCreateOpen(true);
              }}
            >
              Send Invitation
            </Button>
          }
        />
      ) : (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-body-sm">
              <thead>
                <tr className="border-b border-light-outline-variant bg-light-surface-container-low font-label text-label-sm text-light-on-surface-variant">
                  <th className="py-3 px-4">Recipient</th>
                  <th className="py-3 px-4">Invited Role</th>
                  <th className="py-3 px-4">Sent By</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4">Dates</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-light-outline-variant">
                {invitations.map((inv) => (
                  <tr key={inv.id} className="hover:bg-light-surface-container-low/50 align-top">
                    <td className="py-3 px-4 font-medium text-light-on-surface break-all max-w-[260px]">{inv.email}</td>
                    <td className="py-3 px-4">
                      <Badge variant="info" dot={false}>
                        {formatRoleLabel(inv.target_role)}
                      </Badge>
                    </td>
                    <td className="py-3 px-4">
                      <p className="text-light-on-surface">{inv.inviter_name}</p>
                      <p className="text-light-on-surface-variant">{formatRoleLabel(inv.invited_by_role)}</p>
                    </td>
                    <td className="py-3 px-4">
                      <Badge variant={inviteStatusBadge(inv.status)}>{formatInvitationStatus(inv.status)}</Badge>
                    </td>
                    <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant">
                      <p>Sent {formatDateTime(inv.created_at)}</p>
                      <p>Expires {formatDateTime(inv.expires_at)}</p>
                    </td>
                    <td className="py-3 px-4">
                      <div className="flex items-center justify-end gap-1.5 flex-wrap">
                        <Button size="sm" variant="ghost" onClick={() => setDetail(inv)}>
                          Details
                        </Button>
                        {(inv.status === 'pending' || inv.status === 'expired') && (
                          <Button
                            size="sm"
                            variant="secondary"
                            disabled={busyId === inv.id}
                            onClick={() => void handleResend(inv)}
                          >
                            {busyId === inv.id ? 'Sending...' : 'Resend'}
                          </Button>
                        )}
                        {inv.status === 'pending' && (
                          <Button
                            size="sm"
                            variant="danger"
                            disabled={busyId === inv.id}
                            onClick={() => setRevokeTarget(inv)}
                          >
                            Revoke
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="px-4 pb-4">
            <PaginationBar pagination={pagination} onPageChange={(next) => setPage(next)} />
          </div>
        </div>
      )}

      {/* Send Invitation Modal (Zero secret link display) */}
      <Modal open={createOpen} title="Send Role Invitation" onClose={() => setCreateOpen(false)}>
        <form onSubmit={handleCreateSubmit} className="flex flex-col gap-4">
          {createError && <Alert variant="error">{createError}</Alert>}
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Recipient Email *</span>
            <input
              type="email"
              required
              value={inviteEmail}
              onChange={(e) => setInviteEmail(e.target.value)}
              placeholder="colleague@organization.com"
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
            />
          </label>
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Invited Role *</span>
            <select
              value={inviteRole}
              onChange={(e) => setInviteRole(e.target.value as 'organizer' | 'volunteer')}
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
            >
              <option value="volunteer">Volunteer Checker</option>
              <option value="organizer">Organizer</option>
            </select>
            <span className="font-body text-body-sm text-light-on-surface-variant">
              EventSync sends a single-use acceptance link directly to this email address.
            </span>
          </label>
          <div className="flex justify-end gap-2 pt-1">
            <Button variant="secondary" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={createBusy}>
              {createBusy ? 'Sending...' : 'Send Invitation Email'}
            </Button>
          </div>
        </form>
      </Modal>

      {/* Invitation Details Modal */}
      <Modal
        open={Boolean(detail)}
        title={detail ? `Invitation · ${detail.email}` : 'Invitation Details'}
        onClose={() => setDetail(null)}
      >
        {detail && (
          <div className="flex flex-col gap-4 text-body-sm">
            <div className="flex items-center justify-between gap-2">
              <Badge variant="info">{formatRoleLabel(detail.target_role)}</Badge>
              <Badge variant={inviteStatusBadge(detail.status)}>{formatInvitationStatus(detail.status)}</Badge>
            </div>
            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 bg-light-surface-container-low border border-light-outline-variant rounded p-3.5">
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Recipient Email</dt>
                <dd className="font-medium text-light-on-surface break-all">{detail.email}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Invited By</dt>
                <dd className="text-light-on-surface">
                  {detail.inviter_name} ({formatRoleLabel(detail.invited_by_role)})
                </dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Created</dt>
                <dd className="font-mono text-mono-sm">{formatDateTime(detail.created_at)}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Expires</dt>
                <dd className="font-mono text-mono-sm">{formatDateTime(detail.expires_at)}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Accepted At</dt>
                <dd className="font-mono text-mono-sm">{formatDateTime(detail.accepted_at)}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Cancelled At</dt>
                <dd className="font-mono text-mono-sm">{formatDateTime(detail.revoked_at)}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Times Resent</dt>
                <dd className="font-mono text-mono-sm tabular-nums">{detail.resent_count}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Last Resent</dt>
                <dd className="font-mono text-mono-sm">{formatDateTime(detail.last_resent_at)}</dd>
              </div>
            </dl>
          </div>
        )}
      </Modal>

      {/* Revoke Confirmation Modal */}
      <Modal
        open={Boolean(revokeTarget)}
        title="Cancel Invitation"
        onClose={() => setRevokeTarget(null)}
      >
        {revokeTarget && (
          <div className="flex flex-col gap-4">
            <p className="font-body text-body-md text-light-on-surface">
              Cancel the pending <strong>{formatRoleLabel(revokeTarget.target_role)}</strong> invitation sent to{' '}
              <strong>{revokeTarget.email}</strong>? Its existing link will immediately stop working.
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setRevokeTarget(null)}>
                Keep Active
              </Button>
              <Button variant="danger" disabled={busyId !== null} onClick={handleConfirmRevoke}>
                {busyId !== null ? 'Cancelling...' : 'Confirm Cancellation'}
              </Button>
            </div>
          </div>
        )}
      </Modal>
    </AdminShell>
  );
}
