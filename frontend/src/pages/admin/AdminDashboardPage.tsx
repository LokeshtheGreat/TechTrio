import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  AdminEventItem,
  AdminRoleInvitationItem,
  AdminSessionItem,
  AuditLogEntry,
  CorrectionRecord,
  PaginationMeta,
  Role,
} from '../../api/types';
import { roleHomePath, useAuth } from '../../auth/AuthContext';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState } from '../../components/ui';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import {
  formatAuditAction,
  formatAuditEntityType,
  formatCorrectionType,
  formatEventStatus,
  formatRoleLabel,
  formatSessionStatus,
} from '../../utils/labels';

interface DashboardState {
  totalEvents: number;
  publishedEvents: number;
  draftEvents: number;
  cancelledEvents: number;
  recentEvents: AdminEventItem[];
  totalSessions: number;
  upcomingSessions: AdminSessionItem[];
  totalParticipants: number;
  totalVolunteers: number;
  confirmedRegistrations: number;
  activeCheckins: number;
  pendingCorrectionsCount: number;
  pendingCorrections: CorrectionRecord[];
  pendingInvitationsCount: number;
  pendingInvitations: AdminRoleInvitationItem[];
  totalAuditCount: number;
  recentAuditLogs: AuditLogEntry[];
  loadedAt: string;
}

function eventStatusVariant(status: string): 'success' | 'warning' | 'error' | 'neutral' {
  if (status === 'published') return 'success';
  if (status === 'draft') return 'warning';
  if (status === 'cancelled') return 'error';
  return 'neutral';
}

export function AdminDashboardPage() {
  const { user, switchRole } = useAuth();
  const navigate = useNavigate();

  const [data, setData] = useState<DashboardState | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [switchingRole, setSwitchingRole] = useState<Role | null>(null);

  const loadDashboard = useCallback(async (isRefresh = false) => {
    if (isRefresh) {
      setRefreshing(true);
    } else {
      setLoading(true);
    }
    try {
      const [
        eventsRecentRes,
        eventsPublishedRes,
        eventsDraftRes,
        eventsCancelledRes,
        sessionsRes,
        participantsRes,
        volunteersRes,
        registrationsRes,
        checkinsRes,
        correctionsRes,
        invitationsRes,
        auditRes,
      ] = await Promise.all([
        apiRequest<{ events: AdminEventItem[]; pagination: PaginationMeta }>('/admin/events', {
          query: { page: 1, page_size: 5 },
        }),
        apiRequest<{ pagination: PaginationMeta }>('/admin/events', {
          query: { status: 'published', page: 1, page_size: 1 },
        }),
        apiRequest<{ pagination: PaginationMeta }>('/admin/events', {
          query: { status: 'draft', page: 1, page_size: 1 },
        }),
        apiRequest<{ pagination: PaginationMeta }>('/admin/events', {
          query: { status: 'cancelled', page: 1, page_size: 1 },
        }),
        apiRequest<{ sessions: AdminSessionItem[]; pagination: PaginationMeta }>('/admin/sessions', {
          query: { page: 1, page_size: 100 },
        }),
        apiRequest<{ pagination: PaginationMeta }>('/admin/users', {
          query: { role: 'participant', page: 1, page_size: 1 },
        }),
        apiRequest<{ pagination: PaginationMeta }>('/admin/volunteers', {
          query: { page: 1, page_size: 1 },
        }),
        apiRequest<{ pagination: PaginationMeta }>('/admin/registrations', {
          query: { status: 'confirmed', page: 1, page_size: 1 },
        }),
        apiRequest<{ pagination: PaginationMeta }>('/admin/checkins', {
          query: { is_active: true, page: 1, page_size: 1 },
        }),
        apiRequest<{ corrections: CorrectionRecord[]; pagination: PaginationMeta }>('/admin/corrections', {
          query: { status: 'pending', page: 1, page_size: 5 },
        }),
        apiRequest<{ invitations: AdminRoleInvitationItem[]; pagination: PaginationMeta }>('/admin/invitations', {
          query: { status: 'pending', page: 1, page_size: 5 },
        }),
        apiRequest<{ audit_logs: AuditLogEntry[]; pagination: PaginationMeta }>('/admin/audit-logs', {
          query: { page: 1, page_size: 6 },
        }),
      ]);

      const nowMs = Date.now();
      const upcoming = sessionsRes.sessions.filter((s) => {
        if (s.status === 'ongoing') return true;
        if (s.status !== 'scheduled') return false;
        const endMs = new Date(s.ends_at).getTime();
        return Number.isNaN(endMs) || endMs > nowMs;
      });

      setData({
        totalEvents: eventsRecentRes.pagination.total,
        publishedEvents: eventsPublishedRes.pagination.total,
        draftEvents: eventsDraftRes.pagination.total,
        cancelledEvents: eventsCancelledRes.pagination.total,
        recentEvents: eventsRecentRes.events,
        totalSessions: sessionsRes.pagination.total,
        upcomingSessions: upcoming,
        totalParticipants: participantsRes.pagination.total,
        totalVolunteers: volunteersRes.pagination.total,
        confirmedRegistrations: registrationsRes.pagination.total,
        activeCheckins: checkinsRes.pagination.total,
        pendingCorrectionsCount: correctionsRes.pagination.total,
        pendingCorrections: correctionsRes.corrections,
        pendingInvitationsCount: invitationsRes.pagination.total,
        pendingInvitations: invitationsRes.invitations,
        totalAuditCount: auditRes.pagination.total,
        recentAuditLogs: auditRes.audit_logs,
        loadedAt: new Date().toISOString(),
      });
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'We could not load platform overview metrics right now. Please try again.'));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void loadDashboard(false);
  }, [loadDashboard]);

  const operationalRoles = (user?.active_roles ?? []).filter((r): r is Exclude<Role, 'admin'> => r !== 'admin');
  const checkInRate =
    data && data.confirmedRegistrations > 0
      ? Math.round((data.activeCheckins / data.confirmedRegistrations) * 100)
      : 0;

  return (
    <AdminShell
      pendingCorrectionsCount={data?.pendingCorrectionsCount}
      headerRight={
        <Button
          size="sm"
          variant="secondary"
          icon="refresh"
          disabled={loading || refreshing}
          onClick={() => void loadDashboard(true)}
        >
          {refreshing ? 'Refreshing...' : 'Refresh'}
        </Button>
      }
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Platform Overview</h1>
          <p className="font-body text-body-md text-light-on-surface-variant mt-0.5">
            Live summary of events, sessions, registrations, attendance activity, and open queues across EventSync.
          </p>
        </div>
        {data?.loadedAt && (
          <p className="font-mono text-mono-sm text-light-on-surface-variant">
            Updated {formatDateTime(data.loadedAt)}
          </p>
        )}
      </div>

      {error && (
        <Alert variant="error" onDismiss={() => setError(null)}>
          {error}
        </Alert>
      )}

      {loading && !data ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-10 flex items-center justify-center gap-3 text-light-on-surface-variant font-body text-body-md">
          <span className="material-symbols-outlined animate-spin text-light-primary">progress_activity</span>
          <span>Loading platform overview...</span>
        </div>
      ) : !data ? (
        <EmptyState
          icon="monitoring"
          title="Platform overview unavailable"
          description="We could not retrieve platform metrics right now. Try refreshing in a moment."
          action={
            <Button variant="secondary" icon="refresh" onClick={() => void loadDashboard(false)}>
              Retry
            </Button>
          }
        />
      ) : (
        <>
          {/* Operational Alerts */}
          {(data.pendingCorrectionsCount > 0 || (data.totalEvents > 0 && data.publishedEvents === 0 && data.draftEvents > 0)) && (
            <div className="flex flex-col gap-2">
              {data.pendingCorrectionsCount > 0 && (
                <Alert variant="warning">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span>
                      <strong>{data.pendingCorrectionsCount}</strong> attendance correction{' '}
                      {data.pendingCorrectionsCount === 1 ? 'request is' : 'requests are'} waiting for review.
                    </span>
                    <Link to="/admin/corrections" className="font-label text-label-sm text-light-primary hover:underline">
                      Go to Attendance Corrections →
                    </Link>
                  </div>
                </Alert>
              )}
              {data.publishedEvents === 0 && data.draftEvents > 0 && (
                <Alert variant="info">
                  <span>
                    No published events are currently open for registration. {data.draftEvents} draft{' '}
                    {data.draftEvents === 1 ? 'event is' : 'events are'} saved on the platform.
                  </span>
                </Alert>
              )}
            </div>
          )}

          {/* Platform Metrics */}
          <section aria-label="Platform metrics" className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Total Events</span>
              <p className="font-headline text-headline-lg text-light-on-surface mt-1 tabular-nums">
                {data.totalEvents}
              </p>
              <p className="font-body text-body-sm text-light-on-surface-variant mt-0.5 tabular-nums">
                {data.publishedEvents} published · {data.draftEvents} draft · {data.cancelledEvents} cancelled
              </p>
            </div>

            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Total Sessions</span>
              <p className="font-headline text-headline-lg text-light-on-surface mt-1 tabular-nums">
                {data.totalSessions}
              </p>
              <p className="font-body text-body-sm text-light-on-surface-variant mt-0.5 tabular-nums">
                {data.upcomingSessions.length} upcoming or in progress
              </p>
            </div>

            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Registered Participants</span>
              <p className="font-headline text-headline-lg text-light-on-surface mt-1 tabular-nums">
                {data.totalParticipants}
              </p>
              <p className="font-body text-body-sm text-light-on-surface-variant mt-0.5 tabular-nums">
                {data.confirmedRegistrations} confirmed seat reservations
              </p>
            </div>

            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Volunteer Checkers</span>
              <p className="font-headline text-headline-lg text-light-secondary mt-1 tabular-nums">
                {data.totalVolunteers}
              </p>
              <p className="font-body text-body-sm text-light-on-surface-variant mt-0.5">
                Active volunteer accounts
              </p>
            </div>

            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Active Check-Ins</span>
              <p className="font-headline text-headline-lg text-light-primary mt-1 tabular-nums">
                {data.activeCheckins}
              </p>
              <p className="font-body text-body-sm text-light-on-surface-variant mt-0.5 tabular-nums">
                {checkInRate}% of confirmed reservations
              </p>
            </div>

            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Pending Corrections</span>
              <p
                className={`font-headline text-headline-lg mt-1 tabular-nums ${
                  data.pendingCorrectionsCount > 0 ? 'text-warning' : 'text-light-on-surface'
                }`}
              >
                {data.pendingCorrectionsCount}
              </p>
              <Link to="/admin/corrections" className="font-label text-label-sm text-light-primary hover:underline">
                View corrections →
              </Link>
            </div>

            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Pending Invitations</span>
              <p className="font-headline text-headline-lg text-light-on-surface mt-1 tabular-nums">
                {data.pendingInvitationsCount}
              </p>
              <Link to="/admin/invitations" className="font-label text-label-sm text-light-primary hover:underline">
                View invitations →
              </Link>
            </div>

            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
              <span className="font-label text-label-sm text-light-on-surface-variant">Recorded Activity</span>
              <p className="font-headline text-headline-lg text-light-on-surface mt-1 tabular-nums">
                {data.totalAuditCount}
              </p>
              <Link to="/admin/audit-logs" className="font-label text-label-sm text-light-primary hover:underline">
                View audit log →
              </Link>
            </div>
          </section>

          {/* Operational Overview: Recent Events + Upcoming Sessions */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-start">
            <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-3">
              <div className="flex items-center justify-between gap-2">
                <h2 className="font-headline text-headline-md text-light-on-surface">Recent Events</h2>
                <Link to="/admin/events" className="font-label text-label-sm text-light-primary hover:underline">
                  All Events →
                </Link>
              </div>
              {data.recentEvents.length === 0 ? (
                <EmptyState
                  icon="event"
                  title="No events yet"
                  description="Events created by organizers or administrators will appear here."
                />
              ) : (
                <div className="flex flex-col divide-y divide-light-outline-variant">
                  {data.recentEvents.map((ev) => (
                    <div key={ev.id} className="py-3 first:pt-0 last:pb-0 flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <p className="font-title text-title-sm text-light-on-surface truncate">{ev.title}</p>
                        <p className="font-body text-body-sm text-light-on-surface-variant mt-0.5 truncate">
                          {ev.organizer_name ? `Organizer: ${ev.organizer_name}` : 'Platform Event'} ·{' '}
                          {ev.sessions?.length ?? 0} {(ev.sessions?.length ?? 0) === 1 ? 'session' : 'sessions'}
                        </p>
                        <p className="font-mono text-mono-sm text-light-on-surface-variant mt-0.5">
                          Created {formatDateTime(ev.created_at)}
                        </p>
                      </div>
                      <Badge variant={eventStatusVariant(ev.status)}>{formatEventStatus(ev.status)}</Badge>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-3">
              <div className="flex items-center justify-between gap-2">
                <h2 className="font-headline text-headline-md text-light-on-surface">Upcoming &amp; Active Sessions</h2>
                <Link to="/admin/sessions" className="font-label text-label-sm text-light-primary hover:underline">
                  All Sessions →
                </Link>
              </div>
              {data.upcomingSessions.length === 0 ? (
                <EmptyState
                  icon="schedule"
                  title="No upcoming sessions"
                  description="Scheduled and ongoing workshop sessions across events will appear here."
                />
              ) : (
                <div className="flex flex-col divide-y divide-light-outline-variant">
                  {data.upcomingSessions.slice(0, 5).map((s) => {
                    const pct =
                      s.confirmed_registrations > 0
                        ? Math.round((s.active_checkins / s.confirmed_registrations) * 100)
                        : 0;
                    return (
                      <div key={s.id} className="py-3 first:pt-0 last:pb-0 flex flex-col gap-1.5">
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <p className="font-title text-title-sm text-light-on-surface truncate">{s.title}</p>
                            <p className="font-body text-body-sm text-light-on-surface-variant truncate">
                              {s.event_title} · {s.venue || 'Venue pending'}
                            </p>
                          </div>
                          <Badge variant={s.status === 'ongoing' ? 'success' : 'info'}>
                            {formatSessionStatus(s.status)}
                          </Badge>
                        </div>
                        <p className="font-mono text-mono-sm text-light-on-surface-variant">
                          {formatTimeRange(s.starts_at, s.ends_at)}
                        </p>
                        <div className="flex items-center justify-between gap-2 text-body-sm font-mono tabular-nums text-light-on-surface-variant">
                          <span>
                            Check-ins: <strong className="text-light-on-surface">{s.active_checkins}</strong> /{' '}
                            {s.confirmed_registrations} confirmed
                          </span>
                          <span>
                            Capacity: {s.capacity} ({s.remaining_capacity} left)
                          </span>
                        </div>
                        <div className="w-full h-1.5 rounded-full bg-light-surface-container-high overflow-hidden">
                          <div className="h-full bg-light-primary" style={{ width: `${Math.min(100, pct)}%` }} />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          </div>

          {/* Administrative Visibility: Pending Corrections + Pending Invitations */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-start">
            <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-3">
              <div className="flex items-center justify-between gap-2">
                <h2 className="font-headline text-headline-md text-light-on-surface">Pending Corrections</h2>
                <Link to="/admin/corrections" className="font-label text-label-sm text-light-primary hover:underline">
                  Open Queue →
                </Link>
              </div>
              {data.pendingCorrections.length === 0 ? (
                <EmptyState
                  icon="rule"
                  title="No pending correction requests"
                  description="Volunteer attendance correction requests awaiting review appear here."
                />
              ) : (
                <div className="flex flex-col divide-y divide-light-outline-variant">
                  {data.pendingCorrections.map((c) => (
                    <div key={c.id} className="py-3 first:pt-0 last:pb-0 flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <p className="font-title text-title-sm text-light-on-surface truncate">
                          {c.participant_name || c.registration_code || 'Participant'}
                        </p>
                        <p className="font-body text-body-sm text-light-on-surface-variant truncate">
                          {c.event_title ? `${c.event_title} · ` : ''}
                          {c.session_title || 'Session'}
                        </p>
                        <p className="font-body text-body-sm text-light-on-surface-variant mt-0.5 line-clamp-2">
                          {c.reason}
                        </p>
                        <p className="font-mono text-mono-sm text-light-on-surface-variant mt-0.5">
                          Requested by {c.requester_name || 'Staff'} · {formatDateTime(c.requested_at)}
                        </p>
                      </div>
                      <Badge variant="warning">{formatCorrectionType(c.correction_type)}</Badge>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-3">
              <div className="flex items-center justify-between gap-2">
                <h2 className="font-headline text-headline-md text-light-on-surface">Pending Role Invitations</h2>
                <Link to="/admin/invitations" className="font-label text-label-sm text-light-primary hover:underline">
                  Manage Invitations →
                </Link>
              </div>
              {data.pendingInvitations.length === 0 ? (
                <EmptyState
                  icon="mail"
                  title="No pending invitations"
                  description="Outstanding Organizer and Volunteer Checker invitations appear here."
                />
              ) : (
                <div className="flex flex-col divide-y divide-light-outline-variant">
                  {data.pendingInvitations.map((inv) => (
                    <div key={inv.id} className="py-3 first:pt-0 last:pb-0 flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <p className="font-title text-title-sm text-light-on-surface truncate">{inv.email}</p>
                        <p className="font-body text-body-sm text-light-on-surface-variant mt-0.5">
                          Sent by {inv.inviter_name} ({formatRoleLabel(inv.invited_by_role)})
                        </p>
                        <p className="font-mono text-mono-sm text-light-on-surface-variant mt-0.5">
                          Expires {formatDateTime(inv.expires_at)}
                        </p>
                      </div>
                      <Badge variant="info">{formatRoleLabel(inv.target_role)}</Badge>
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>

          {/* Recent Platform Activity */}
          <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-3">
            <div className="flex items-center justify-between gap-2">
              <h2 className="font-headline text-headline-md text-light-on-surface">Recent Platform Activity</h2>
              <Link to="/admin/audit-logs" className="font-label text-label-sm text-light-primary hover:underline">
                Full Audit Log →
              </Link>
            </div>
            {data.recentAuditLogs.length === 0 ? (
              <EmptyState
                icon="history"
                title="No activity recorded yet"
                description="Accepted and rejected actions across EventSync appear here."
              />
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-body-sm">
                  <thead>
                    <tr className="border-b border-light-outline-variant font-label text-label-sm text-light-on-surface-variant">
                      <th className="py-2 pr-4">Action</th>
                      <th className="py-2 pr-4">Subject</th>
                      <th className="py-2 pr-4">Actor Role</th>
                      <th className="py-2 pr-4">Outcome</th>
                      <th className="py-2 text-right">Time</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-light-outline-variant">
                    {data.recentAuditLogs.map((log) => (
                      <tr key={log.id} className="hover:bg-light-surface-container-low/60">
                        <td className="py-2.5 pr-4 font-medium text-light-on-surface">
                          {formatAuditAction(log.action)}
                        </td>
                        <td className="py-2.5 pr-4 text-light-on-surface-variant">
                          {formatAuditEntityType(log.entity_type)}
                        </td>
                        <td className="py-2.5 pr-4 text-light-on-surface-variant">
                          {log.actor_role ? formatRoleLabel(log.actor_role) : 'System'}
                        </td>
                        <td className="py-2.5 pr-4">
                          <Badge variant={log.result === 'accepted' ? 'success' : 'error'}>
                            {log.result === 'accepted' ? 'Accepted' : 'Rejected'}
                          </Badge>
                        </td>
                        <td className="py-2.5 text-right font-mono text-mono-sm text-light-on-surface-variant whitespace-nowrap">
                          {formatDateTime(log.created_at)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {/* Authorized Multi-Role Workspaces */}
          {operationalRoles.length > 0 && (
            <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-3">
              <div>
                <h2 className="font-headline text-headline-md text-light-on-surface">
                  Other Authorized Workspaces on This Account
                </h2>
                <p className="font-body text-body-sm text-light-on-surface-variant mt-0.5">
                  Switch to another workspace assigned to your account without signing out.
                </p>
              </div>
              <div className="flex flex-wrap gap-2.5">
                {operationalRoles.map((role) => (
                  <Button
                    key={role}
                    variant="secondary"
                    size="sm"
                    disabled={switchingRole === role}
                    onClick={async () => {
                      setSwitchingRole(role);
                      try {
                        const updated = await switchRole(role);
                        navigate(roleHomePath(updated.active_role));
                      } finally {
                        setSwitchingRole(null);
                      }
                    }}
                  >
                    {switchingRole === role ? 'Switching...' : `Switch to ${formatRoleLabel(role)}`}
                  </Button>
                ))}
              </div>
            </section>
          )}
        </>
      )}
    </AdminShell>
  );
}
