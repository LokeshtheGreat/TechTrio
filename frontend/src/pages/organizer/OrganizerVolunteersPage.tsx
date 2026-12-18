import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  OrganizerInvitationItem,
  OrganizerVolunteerDirectoryItem,
  PaginationMeta,
} from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, PaginationBar } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import { formatInvitationStatus } from '../../utils/labels';

export function OrganizerVolunteersPage() {
  const [invitations, setInvitations] = useState<OrganizerInvitationItem[]>([]);
  const [invPagination, setInvPagination] = useState<PaginationMeta | null>(null);
  const [volunteers, setVolunteers] = useState<OrganizerVolunteerDirectoryItem[]>([]);
  const [volPagination, setVolPagination] = useState<PaginationMeta | null>(null);

  const [invStatusFilter, setInvStatusFilter] = useState('');
  const [invPage, setInvPage] = useState(1);
  const [volPage, setVolPage] = useState(1);

  const [inviteEmail, setInviteEmail] = useState('');
  const [inviting, setInviting] = useState(false);
  const [actionBusyId, setActionBusyId] = useState<number | null>(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [invData, volData] = await Promise.all([
        apiRequest<{ invitations: OrganizerInvitationItem[]; pagination?: PaginationMeta }>(
          '/organizer/volunteer-invitations',
          {
            query: {
              status: invStatusFilter || undefined,
              page: invPage,
              page_size: 10,
            },
          },
        ),
        apiRequest<{ volunteers: OrganizerVolunteerDirectoryItem[]; pagination?: PaginationMeta }>(
          '/organizer/volunteers',
          {
            query: {
              page: volPage,
              page_size: 10,
            },
          },
        ),
      ]);
      setInvitations(invData.invitations);
      setInvPagination(invData.pagination ?? null);
      setVolunteers(volData.volunteers);
      setVolPagination(volData.pagination ?? null);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load volunteer management data.'));
    } finally {
      setLoading(false);
    }
  }, [invStatusFilter, invPage, volPage]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleSendInvite = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setInviting(true);
    try {
      const res = await apiRequest<OrganizerInvitationItem>(
        '/organizer/volunteer-invitations',
        {
          method: 'POST',
          body: { email: inviteEmail.trim() },
        },
      );
      setInviteEmail('');
      setNotice(
        res.email_accepted === false
          ? `Invitation for ${res.email} was saved, but the email could not be sent right now. Use Resend to try again.`
          : `Invitation email sent to ${res.email}. They can accept using the secure link sent to their inbox.`,
      );
      await loadData();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to send volunteer invitation.'));
    } finally {
      setInviting(false);
    }
  };

  const handleResendInvite = async (invId: number) => {
    setError(null);
    setNotice(null);
    setActionBusyId(invId);
    try {
      const res = await apiRequest<OrganizerInvitationItem>(
        `/organizer/volunteer-invitations/${invId}/resend`,
        { method: 'POST' },
      );
      setNotice(
        res.email_accepted === false
          ? `Invitation for ${res.email} was updated, but the email could not be sent right now. Please try again shortly.`
          : `Fresh invitation email sent to ${res.email}.`,
      );
      await loadData();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to resend invitation.'));
    } finally {
      setActionBusyId(null);
    }
  };

  const handleRevokeInvite = async (invId: number) => {
    setError(null);
    setNotice(null);
    setActionBusyId(invId);
    try {
      await apiRequest(`/organizer/volunteer-invitations/${invId}/revoke`, { method: 'POST' });
      setNotice('Invitation cancelled.');
      await loadData();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to revoke invitation.'));
    } finally {
      setActionBusyId(null);
    }
  };

  return (
    <OrganizerShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">
            Volunteers & Invitation Management
          </h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Invite volunteers, track invitation status, and assign active volunteers to your workshop sessions.
          </p>
        </div>
        <Link
          to="/organizer/volunteers/assignments"
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
        >
          <span className="material-symbols-outlined text-[18px]">assignment_ind</span>
          <span>Manage Session Assignments</span>
        </Link>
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

      {/* Create Volunteer Invitation */}
      <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-4">
        <h2 className="font-headline text-headline-md text-light-on-surface">Invite Volunteer Checker</h2>
        <form onSubmit={handleSendInvite} className="flex flex-wrap items-end gap-3">
          <label className="flex-1 min-w-[240px] flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Volunteer Email *</span>
            <input
              type="email"
              required
              value={inviteEmail}
              onChange={(e) => setInviteEmail(e.target.value)}
              placeholder="volunteer@organization.com"
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md"
            />
          </label>
          <Button type="submit" disabled={inviting} icon="mail">
            {inviting ? 'Sending Invite...' : 'Send Invitation Email'}
          </Button>
        </form>
      </section>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-start">
        {/* Invitations Table */}
        <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="font-headline text-headline-md text-light-on-surface">Sent Invitations</h2>
            <select
              value={invStatusFilter}
              onChange={(e) => {
                setInvStatusFilter(e.target.value);
                setInvPage(1);
              }}
              className="rounded bg-light-surface-container-low border border-light-outline-variant px-2.5 py-1 text-body-sm"
            >
              <option value="">All Statuses</option>
              <option value="pending">Pending</option>
              <option value="accepted">Accepted</option>
              <option value="expired">Expired</option>
              <option value="revoked">Revoked</option>
            </select>
          </div>

          {loading ? (
            <p className="text-body-sm text-light-on-surface-variant py-4">Loading invitations...</p>
          ) : invitations.length === 0 ? (
            <EmptyState
              icon="mail"
              title="No invitations"
              description="Invitations created by your account appear here."
            />
          ) : (
            <div className="flex flex-col gap-2">
              {invitations.map((inv) => (
                <div
                  key={inv.id}
                  className="border border-light-outline-variant rounded p-3 flex items-center justify-between gap-3"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-light-on-surface truncate">{inv.email}</span>
                      <Badge
                        variant={
                          inv.status === 'accepted'
                            ? 'success'
                            : inv.status === 'pending'
                              ? 'warning'
                              : inv.status === 'revoked'
                                ? 'error'
                                : 'neutral'
                        }
                      >
                        {formatInvitationStatus(inv.status)}
                      </Badge>
                    </div>
                    <p className="font-mono text-mono-sm text-light-on-surface-variant mt-0.5">
                      Expires {formatDateTime(inv.expires_at)}
                    </p>
                  </div>
                  {(inv.status === 'pending' || inv.status === 'expired') && (
                    <div className="flex items-center gap-2 shrink-0">
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={actionBusyId === inv.id}
                        onClick={() => handleResendInvite(inv.id)}
                      >
                        Resend
                      </Button>
                      {inv.status === 'pending' && (
                        <Button
                          size="sm"
                          variant="secondary"
                          disabled={actionBusyId === inv.id}
                          onClick={() => handleRevokeInvite(inv.id)}
                        >
                          Revoke
                        </Button>
                      )}
                    </div>
                  )}
                </div>
              ))}
              <PaginationBar pagination={invPagination} onPageChange={(p) => setInvPage(p)} />
            </div>
          )}
        </section>

        {/* Active Volunteers Directory */}
        <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="font-headline text-headline-md text-light-on-surface">Active Volunteers Directory</h2>
            <span className="font-mono text-mono-sm text-light-on-surface-variant tabular-nums">
              {volPagination?.total ?? volunteers.length} active
            </span>
          </div>

          {loading ? (
            <p className="text-body-sm text-light-on-surface-variant py-4">Loading volunteers...</p>
          ) : volunteers.length === 0 ? (
            <EmptyState
              icon="badge"
              title="No active volunteers yet"
              description="Once an invited user accepts their volunteer invitation, they appear here ready for session assignment."
            />
          ) : (
            <div className="flex flex-col gap-2">
              {volunteers.map((v) => (
                <div
                  key={v.id}
                  className="border border-light-outline-variant rounded p-3 flex items-center justify-between gap-3"
                >
                  <div className="min-w-0">
                    <p className="font-medium text-light-on-surface truncate">{v.full_name}</p>
                    <p className="text-body-sm text-light-on-surface-variant truncate">{v.email}</p>
                  </div>
                  <Badge variant="success">Active Volunteer</Badge>
                </div>
              ))}
              <PaginationBar pagination={volPagination} onPageChange={(p) => setVolPage(p)} />
            </div>
          )}
        </section>
      </div>
    </OrganizerShell>
  );
}
