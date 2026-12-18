import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  AdminEventItem,
  AdminRegistrationRow,
  AdminSessionItem,
  AdminUserSummary,
  OrganizerRegistrationDetail,
  PaginationMeta,
} from '../../api/types';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import { formatCheckinSource, formatRegistrationStatus, formatTokenStatus } from '../../utils/labels';

function accountStatusBadge(status: AdminUserSummary['account_status']): {
  variant: 'success' | 'warning' | 'error';
  label: string;
} {
  if (status === 'active') return { variant: 'success', label: 'Active' };
  if (status === 'pending_activation') return { variant: 'warning', label: 'Pending Verification' };
  return { variant: 'error', label: 'Suspended' };
}

export function AdminRegistrationsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialSessionId = searchParams.get('sessionId') || '';
  const initialParticipantId = searchParams.get('participantId') || '';

  const [activeTab, setActiveTab] = useState<'registrations' | 'participants'>('registrations');

  // Shared filter options
  const [events, setEvents] = useState<AdminEventItem[]>([]);
  const [sessions, setSessions] = useState<AdminSessionItem[]>([]);

  // Registration list state
  const [registrations, setRegistrations] = useState<AdminRegistrationRow[]>([]);
  const [regPagination, setRegPagination] = useState<PaginationMeta | null>(null);
  const [eventFilter, setEventFilter] = useState('');
  const [sessionFilter, setSessionFilter] = useState(initialSessionId);
  const [participantFilter, setParticipantFilter] = useState(initialParticipantId);
  const [regStatusFilter, setRegStatusFilter] = useState('');
  const [regSearch, setRegSearch] = useState('');
  const [submittedRegSearch, setSubmittedRegSearch] = useState('');
  const [regPage, setRegPage] = useState(1);
  const [regLoading, setRegLoading] = useState(true);

  // Registration details modal
  const [detail, setDetail] = useState<OrganizerRegistrationDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  // Participant accounts list state
  const [participants, setParticipants] = useState<AdminUserSummary[]>([]);
  const [partPagination, setPartPagination] = useState<PaginationMeta | null>(null);
  const [partSearch, setPartSearch] = useState('');
  const [submittedPartSearch, setSubmittedPartSearch] = useState('');
  const [partStatusFilter, setPartStatusFilter] = useState('');
  const [partPage, setPartPage] = useState(1);
  const [partLoading, setPartLoading] = useState(false);

  const [error, setError] = useState<string | null>(null);

  const loadFilterOptions = useCallback(async () => {
    try {
      const [evRes, sessRes] = await Promise.all([
        apiRequest<{ events: AdminEventItem[] }>('/admin/events', { query: { page: 1, page_size: 200 } }),
        apiRequest<{ sessions: AdminSessionItem[] }>('/admin/sessions', { query: { page: 1, page_size: 200 } }),
      ]);
      setEvents(evRes.events);
      setSessions(sessRes.sessions);
    } catch {
      // Non-fatal dropdown error
    }
  }, []);

  const loadRegistrations = useCallback(async () => {
    setRegLoading(true);
    try {
      const data = await apiRequest<{ registrations: AdminRegistrationRow[]; pagination?: PaginationMeta }>(
        '/admin/registrations',
        {
          query: {
            event_id: eventFilter || undefined,
            session_id: sessionFilter || undefined,
            participant_id: participantFilter || undefined,
            status: regStatusFilter || undefined,
            q: submittedRegSearch || undefined,
            page: regPage,
            page_size: 15,
          },
        },
      );
      setRegistrations(data.registrations);
      setRegPagination(data.pagination ?? null);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load session registrations right now.'));
    } finally {
      setRegLoading(false);
    }
  }, [eventFilter, sessionFilter, participantFilter, regStatusFilter, submittedRegSearch, regPage]);

  const loadParticipants = useCallback(async () => {
    setPartLoading(true);
    try {
      const data = await apiRequest<{ users: AdminUserSummary[]; pagination?: PaginationMeta }>('/admin/users', {
        query: {
          role: 'participant',
          status: partStatusFilter || undefined,
          q: submittedPartSearch || undefined,
          page: partPage,
          page_size: 15,
        },
      });
      setParticipants(data.users);
      setPartPagination(data.pagination ?? null);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load participant accounts right now.'));
    } finally {
      setPartLoading(false);
    }
  }, [partStatusFilter, submittedPartSearch, partPage]);

  useEffect(() => {
    void loadFilterOptions();
  }, [loadFilterOptions]);

  useEffect(() => {
    if (activeTab === 'registrations') {
      void loadRegistrations();
    } else {
      void loadParticipants();
    }
  }, [activeTab, loadRegistrations, loadParticipants]);

  const handleOpenDetail = async (registrationId: number) => {
    setDetail(null);
    setDetailLoading(true);
    setError(null);
    try {
      const res = await apiRequest<OrganizerRegistrationDetail>(`/admin/registrations/${registrationId}`);
      setDetail(res);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load registration record.'));
    } finally {
      setDetailLoading(false);
    }
  };

  const visibleSessions = eventFilter
    ? sessions.filter((s) => String(s.event_id) === eventFilter)
    : sessions;

  const syncQueryParams = (nextSess: string, nextPart: string) => {
    const next: Record<string, string> = {};
    if (nextSess) next.sessionId = nextSess;
    if (nextPart) next.participantId = nextPart;
    setSearchParams(next);
  };

  return (
    <AdminShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Participants &amp; Registrations</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Inspect individual session registrations separately from registered participant accounts across EventSync.
          </p>
        </div>
      </div>

      {error && (
        <Alert variant="error" onDismiss={() => setError(null)}>
          {error}
        </Alert>
      )}

      {/* Distinct Tabs: Session Registrations vs Participant Accounts */}
      <div className="flex items-center gap-2 border-b border-light-outline-variant">
        <button
          type="button"
          onClick={() => setActiveTab('registrations')}
          className={`px-4 py-2.5 font-label text-label-md border-b-2 transition-colors cursor-pointer ${
            activeTab === 'registrations'
              ? 'border-light-primary text-light-primary'
              : 'border-transparent text-light-on-surface-variant hover:text-light-on-surface'
          }`}
        >
          Session Registrations
        </button>
        <button
          type="button"
          onClick={() => setActiveTab('participants')}
          className={`px-4 py-2.5 font-label text-label-md border-b-2 transition-colors cursor-pointer ${
            activeTab === 'participants'
              ? 'border-light-primary text-light-primary'
              : 'border-transparent text-light-on-surface-variant hover:text-light-on-surface'
          }`}
        >
          Participant Accounts
        </button>
      </div>

      {activeTab === 'registrations' ? (
        <>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              setRegPage(1);
              setSubmittedRegSearch(regSearch.trim());
            }}
            className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-end gap-3"
          >
            <label className="flex-1 min-w-[200px] flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Search registrations</span>
              <input
                type="search"
                value={regSearch}
                onChange={(e) => setRegSearch(e.target.value)}
                placeholder="Participant name, email, or booking reference..."
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              />
            </label>

            <label className="w-48 flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Event</span>
              <select
                value={eventFilter}
                onChange={(e) => {
                  const val = e.target.value;
                  setEventFilter(val);
                  setSessionFilter('');
                  setRegPage(1);
                  syncQueryParams('', participantFilter);
                }}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
              >
                <option value="">All Events</option>
                {events.map((ev) => (
                  <option key={ev.id} value={String(ev.id)}>
                    {ev.title}
                  </option>
                ))}
              </select>
            </label>

            <label className="w-52 flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Session</span>
              <select
                value={sessionFilter}
                onChange={(e) => {
                  const val = e.target.value;
                  setSessionFilter(val);
                  setRegPage(1);
                  syncQueryParams(val, participantFilter);
                }}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
              >
                <option value="">All Sessions</option>
                {visibleSessions.map((s) => (
                  <option key={s.id} value={String(s.id)}>
                    {s.title} ({s.event_title})
                  </option>
                ))}
              </select>
            </label>

            <label className="w-44 flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Status</span>
              <select
                value={regStatusFilter}
                onChange={(e) => {
                  setRegStatusFilter(e.target.value);
                  setRegPage(1);
                }}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
              >
                <option value="">All Statuses</option>
                <option value="confirmed">Confirmed</option>
                <option value="cancelled">Cancelled</option>
                <option value="checked_in">Checked In</option>
                <option value="absent">Confirmed (Not Checked In)</option>
              </select>
            </label>

            <Button type="submit" variant="secondary">
              Filter
            </Button>
          </form>

          {participantFilter && (
            <Alert variant="info">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span>Showing registrations filtered for the selected participant account.</span>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setParticipantFilter('');
                    setRegPage(1);
                    syncQueryParams(sessionFilter, '');
                  }}
                >
                  Clear Participant Filter
                </Button>
              </div>
            </Alert>
          )}

          {regLoading ? (
            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
              Loading registrations...
            </div>
          ) : registrations.length === 0 ? (
            <EmptyState
              icon="confirmation_number"
              title="No matching registrations"
              description="No per-session registrations match the selected filters."
            />
          ) : (
            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-hidden">
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-body-sm">
                  <thead>
                    <tr className="border-b border-light-outline-variant bg-light-surface-container-low font-label text-label-sm text-light-on-surface-variant">
                      <th className="py-3 px-4">Reference</th>
                      <th className="py-3 px-4">Participant</th>
                      <th className="py-3 px-4">Event &amp; Session</th>
                      <th className="py-3 px-4">Registration</th>
                      <th className="py-3 px-4">Attendance</th>
                      <th className="py-3 px-4">Registered</th>
                      <th className="py-3 px-4 text-right">Details</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-light-outline-variant">
                    {registrations.map((row) => (
                      <tr key={row.registration_id} className="hover:bg-light-surface-container-low/50 align-top">
                        <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface whitespace-nowrap">
                          {row.registration_code}
                        </td>
                        <td className="py-3 px-4">
                          <p className="font-medium text-light-on-surface">{row.full_name}</p>
                          <p className="text-body-sm text-light-on-surface-variant">{row.email}</p>
                        </td>
                        <td className="py-3 px-4">
                          <p className="font-medium text-light-on-surface">{row.session_title}</p>
                          <p className="text-body-sm text-light-on-surface-variant">{row.event_title}</p>
                        </td>
                        <td className="py-3 px-4">
                          <Badge variant={row.status === 'confirmed' ? 'success' : 'neutral'}>
                            {formatRegistrationStatus(row.status)}
                          </Badge>
                        </td>
                        <td className="py-3 px-4">
                          {row.status === 'cancelled' ? (
                            <span className="text-light-on-surface-variant">—</span>
                          ) : row.checked_in ? (
                            <Badge variant="success">Checked In</Badge>
                          ) : (
                            <Badge variant="neutral">Not Checked In</Badge>
                          )}
                        </td>
                        <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant whitespace-nowrap">
                          {formatDateTime(row.registered_at)}
                        </td>
                        <td className="py-3 px-4 text-right">
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => void handleOpenDetail(row.registration_id)}
                          >
                            View
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="px-4 pb-4">
                <PaginationBar pagination={regPagination} onPageChange={(next) => setRegPage(next)} />
              </div>
            </div>
          )}
        </>
      ) : (
        <>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              setPartPage(1);
              setSubmittedPartSearch(partSearch.trim());
            }}
            className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-end gap-3"
          >
            <label className="flex-1 min-w-[220px] flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Search participant accounts</span>
              <input
                type="search"
                value={partSearch}
                onChange={(e) => setPartSearch(e.target.value)}
                placeholder="Name or email..."
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
              />
            </label>

            <label className="w-48 flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Account Status</span>
              <select
                value={partStatusFilter}
                onChange={(e) => {
                  setPartStatusFilter(e.target.value);
                  setPartPage(1);
                }}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
              >
                <option value="">All Accounts</option>
                <option value="active">Active</option>
                <option value="pending_activation">Pending Verification</option>
                <option value="suspended">Suspended</option>
              </select>
            </label>

            <Button type="submit" variant="secondary">
              Filter
            </Button>
          </form>

          {partLoading ? (
            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
              Loading participant accounts...
            </div>
          ) : participants.length === 0 ? (
            <EmptyState
              icon="group"
              title="No participant accounts found"
              description="Registered participant accounts matching your search appear here."
            />
          ) : (
            <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-hidden">
              <div className="px-4 py-3 border-b border-light-outline-variant bg-light-surface-container-low flex items-center justify-between text-body-sm text-light-on-surface-variant">
                <span>
                  {partPagination?.total ?? participants.length} participant account
                  {(partPagination?.total ?? participants.length) === 1 ? '' : 's'} (accounts are distinct from
                  per-session registrations)
                </span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-body-sm">
                  <thead>
                    <tr className="border-b border-light-outline-variant font-label text-label-sm text-light-on-surface-variant">
                      <th className="py-3 px-4">Participant</th>
                      <th className="py-3 px-4">Account Status</th>
                      <th className="py-3 px-4">Account Created</th>
                      <th className="py-3 px-4 text-right">Session History</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-light-outline-variant">
                    {participants.map((p) => {
                      const badge = accountStatusBadge(p.account_status);
                      return (
                        <tr key={p.id} className="hover:bg-light-surface-container-low/50">
                          <td className="py-3 px-4">
                            <p className="font-medium text-light-on-surface">{p.full_name}</p>
                            <p className="text-body-sm text-light-on-surface-variant">{p.email}</p>
                          </td>
                          <td className="py-3 px-4">
                            <Badge variant={badge.variant}>{badge.label}</Badge>
                          </td>
                          <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant whitespace-nowrap">
                            {formatDateTime(p.created_at)}
                          </td>
                          <td className="py-3 px-4 text-right">
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => {
                                setParticipantFilter(String(p.id));
                                setRegPage(1);
                                setActiveTab('registrations');
                                syncQueryParams(sessionFilter, String(p.id));
                              }}
                            >
                              View Registrations
                            </Button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <div className="px-4 pb-4">
                <PaginationBar pagination={partPagination} onPageChange={(next) => setPartPage(next)} />
              </div>
            </div>
          )}
        </>
      )}

      {/* Read-Only Registration Details Modal (No raw tokens, no bypass mutations) */}
      <Modal
        open={detailLoading || Boolean(detail)}
        title={detail ? `Registration ${detail.registration_code}` : 'Registration Details'}
        onClose={() => {
          setDetail(null);
          setDetailLoading(false);
        }}
      >
        {detailLoading ? (
          <p className="py-6 text-center text-body-md text-light-on-surface-variant">Loading registration details...</p>
        ) : (
          detail && (
            <div className="flex flex-col gap-4 max-h-[75vh] overflow-y-auto text-body-sm">
              <div className="flex items-center justify-between gap-2">
                <Badge variant={detail.status === 'confirmed' ? 'success' : 'neutral'}>
                  {formatRegistrationStatus(detail.status)}
                </Badge>
                <Badge variant={detail.checked_in ? 'success' : 'neutral'}>
                  {detail.checked_in ? 'Checked In' : 'Not Checked In'}
                </Badge>
              </div>

              <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 bg-light-surface-container-low border border-light-outline-variant rounded p-3.5">
                <div>
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Participant</dt>
                  <dd className="font-medium text-light-on-surface">{detail.participant.full_name}</dd>
                </div>
                <div>
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Email</dt>
                  <dd className="text-light-on-surface">{detail.participant.email}</dd>
                </div>
                <div>
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Event</dt>
                  <dd className="text-light-on-surface">{detail.event.title}</dd>
                </div>
                <div>
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Session</dt>
                  <dd className="text-light-on-surface">
                    {detail.session.title} ({detail.session.venue || 'Venue pending'})
                  </dd>
                </div>
                <div className="sm:col-span-2">
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Session Schedule</dt>
                  <dd className="font-mono text-mono-sm text-light-on-surface">
                    {formatTimeRange(detail.session.starts_at, detail.session.ends_at)}
                  </dd>
                </div>
                <div>
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Registered At</dt>
                  <dd className="font-mono text-mono-sm text-light-on-surface">{formatDateTime(detail.registered_at)}</dd>
                </div>
                <div>
                  <dt className="font-label text-label-sm text-light-on-surface-variant">Cancelled At</dt>
                  <dd className="font-mono text-mono-sm text-light-on-surface">
                    {detail.cancelled_at ? formatDateTime(detail.cancelled_at) : '—'}
                  </dd>
                </div>
              </dl>

              <div className="border border-light-outline-variant rounded p-3.5 flex flex-col gap-1.5">
                <p className="font-label text-label-sm text-light-on-surface">Attendance Summary</p>
                {detail.active_checkin ? (
                  <>
                    <p>
                      <strong>Method:</strong> {formatCheckinSource(detail.active_checkin.source)}
                    </p>
                    <p>
                      <strong>Recorded By:</strong> {detail.active_checkin.checked_in_by_name || 'Staff Member'}
                    </p>
                    <p>
                      <strong>Checked In At:</strong> {formatDateTime(detail.active_checkin.checked_in_at)}
                    </p>
                  </>
                ) : (
                  <p className="text-light-on-surface-variant">No active check-in is currently recorded.</p>
                )}
                {detail.has_pending_correction && (
                  <p className="text-warning font-medium mt-1">An attendance correction request is pending review.</p>
                )}
              </div>

              <div className="border border-light-outline-variant rounded p-3.5 flex flex-col gap-1">
                <p className="font-label text-label-sm text-light-on-surface">Check-In Code Status</p>
                {detail.latest_token_metadata ? (
                  <div className="flex flex-wrap items-center justify-between gap-2 text-light-on-surface-variant">
                    <span>
                      Status:{' '}
                      <strong className="text-light-on-surface">
                        {formatTokenStatus(detail.latest_token_metadata.status)}
                      </strong>
                    </span>
                    <span className="font-mono text-mono-sm">
                      Expires {formatDateTime(detail.latest_token_metadata.expires_at)}
                    </span>
                  </div>
                ) : (
                  <p className="text-light-on-surface-variant">No check-in code history recorded.</p>
                )}
              </div>
            </div>
          )
        )}
      </Modal>
    </AdminShell>
  );
}
