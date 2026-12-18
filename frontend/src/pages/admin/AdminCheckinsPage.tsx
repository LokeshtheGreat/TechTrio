import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  AdminCheckinItem,
  AdminEventItem,
  AdminSessionItem,
  PaginationMeta,
} from '../../api/types';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import { formatCheckinSource, formatRegistrationStatus } from '../../utils/labels';

export function AdminCheckinsPage() {
  const [checkins, setCheckins] = useState<AdminCheckinItem[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [events, setEvents] = useState<AdminEventItem[]>([]);
  const [sessions, setSessions] = useState<AdminSessionItem[]>([]);

  const [eventFilter, setEventFilter] = useState('');
  const [sessionFilter, setSessionFilter] = useState('');
  const [activeFilter, setActiveFilter] = useState('');
  const [sourceFilter, setSourceFilter] = useState('');
  const [search, setSearch] = useState('');
  const [submittedSearch, setSubmittedSearch] = useState('');
  const [page, setPage] = useState(1);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [detail, setDetail] = useState<AdminCheckinItem | null>(null);

  const loadFilterOptions = useCallback(async () => {
    try {
      const [evRes, sessRes] = await Promise.all([
        apiRequest<{ events: AdminEventItem[] }>('/admin/events', { query: { page: 1, page_size: 200 } }),
        apiRequest<{ sessions: AdminSessionItem[] }>('/admin/sessions', { query: { page: 1, page_size: 200 } }),
      ]);
      setEvents(evRes.events);
      setSessions(sessRes.sessions);
    } catch {
      // Non-fatal filter preload error
    }
  }, []);

  const loadCheckins = useCallback(async () => {
    setLoading(true);
    try {
      const data = await apiRequest<{ checkins: AdminCheckinItem[]; pagination?: PaginationMeta }>(
        '/admin/checkins',
        {
          query: {
            event_id: eventFilter || undefined,
            session_id: sessionFilter || undefined,
            is_active: activeFilter || undefined,
            source: sourceFilter || undefined,
            q: submittedSearch || undefined,
            page,
            page_size: 15,
          },
        },
      );
      setCheckins(data.checkins);
      setPagination(data.pagination ?? null);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load attendance and check-in records right now.'));
    } finally {
      setLoading(false);
    }
  }, [eventFilter, sessionFilter, activeFilter, sourceFilter, submittedSearch, page]);

  useEffect(() => {
    void loadFilterOptions();
  }, [loadFilterOptions]);

  useEffect(() => {
    void loadCheckins();
  }, [loadCheckins]);

  const visibleSessions = eventFilter
    ? sessions.filter((s) => String(s.event_id) === eventFilter)
    : sessions;
  const selectedSessionSummary = sessionFilter
    ? sessions.find((s) => String(s.id) === sessionFilter) ?? null
    : null;

  return (
    <AdminShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Attendance &amp; Check-ins</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Monitor active and historical participant check-ins across all events and sessions.
          </p>
        </div>
        <Link
          to="/admin/corrections"
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-lg text-light-on-surface"
        >
          <span className="material-symbols-outlined text-[18px]">rule</span>
          <span>Attendance Corrections</span>
        </Link>
      </div>

      <Alert variant="info">
        This view is for platform oversight only. Normal check-ins require an assigned Volunteer Checker verifying a
        participant&apos;s check-in code; authorized attendance adjustments must go through{' '}
        <Link to="/admin/corrections" className="font-label text-light-primary hover:underline">
          Attendance Corrections
        </Link>
        .
      </Alert>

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
        <label className="flex-1 min-w-[200px] flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Search records</span>
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Participant, email, reference, or checker..."
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface"
          />
        </label>

        <label className="w-48 flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Event</span>
          <select
            value={eventFilter}
            onChange={(e) => {
              setEventFilter(e.target.value);
              setSessionFilter('');
              setPage(1);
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
              setSessionFilter(e.target.value);
              setPage(1);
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
          <span className="font-label text-label-sm text-light-on-surface-variant">Attendance Status</span>
          <select
            value={activeFilter}
            onChange={(e) => {
              setActiveFilter(e.target.value);
              setPage(1);
            }}
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
          >
            <option value="">All Records</option>
            <option value="true">Active Attendance</option>
            <option value="false">Reversed (Historical)</option>
          </select>
        </label>

        <label className="w-44 flex flex-col gap-1">
          <span className="font-label text-label-sm text-light-on-surface-variant">Method</span>
          <select
            value={sourceFilter}
            onChange={(e) => {
              setSourceFilter(e.target.value);
              setPage(1);
            }}
            className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
          >
            <option value="">All Methods</option>
            <option value="volunteer_scan">Volunteer Check-In</option>
            <option value="correction">Attendance Correction</option>
          </select>
        </label>

        <Button type="submit" variant="secondary">
          Filter
        </Button>
      </form>

      {/* Selected Session Attendance Summary */}
      {selectedSessionSummary && (
        <section className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
            <span className="font-label text-label-sm text-light-on-surface-variant">Session Capacity</span>
            <p className="font-headline text-headline-md text-light-on-surface mt-1 tabular-nums">
              {selectedSessionSummary.capacity}
            </p>
          </div>
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
            <span className="font-label text-label-sm text-light-on-surface-variant">Confirmed Registrations</span>
            <p className="font-headline text-headline-md text-light-primary mt-1 tabular-nums">
              {selectedSessionSummary.confirmed_registrations}
            </p>
          </div>
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4">
            <span className="font-label text-label-sm text-light-on-surface-variant">Currently Checked In</span>
            <p className="font-headline text-headline-md text-success mt-1 tabular-nums">
              {selectedSessionSummary.active_checkins}
            </p>
          </div>
        </section>
      )}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading check-in records...
        </div>
      ) : checkins.length === 0 ? (
        <EmptyState
          icon="fact_check"
          title="No check-in records found"
          description="Participant check-ins recorded by Volunteer Checkers or approved corrections appear here."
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
                  <th className="py-3 px-4">Method &amp; Recorded By</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4">Checked In</th>
                  <th className="py-3 px-4 text-right">Details</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-light-outline-variant">
                {checkins.map((ci) => (
                  <tr key={ci.id} className="hover:bg-light-surface-container-low/50 align-top">
                    <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface whitespace-nowrap">
                      {ci.registration_code}
                    </td>
                    <td className="py-3 px-4">
                      <p className="font-medium text-light-on-surface">{ci.participant_name}</p>
                      <p className="text-body-sm text-light-on-surface-variant">{ci.participant_email}</p>
                    </td>
                    <td className="py-3 px-4">
                      <p className="font-medium text-light-on-surface">{ci.session_title}</p>
                      <p className="text-body-sm text-light-on-surface-variant">{ci.event_title}</p>
                    </td>
                    <td className="py-3 px-4">
                      <p className="text-light-on-surface">{formatCheckinSource(ci.source)}</p>
                      <p className="text-body-sm text-light-on-surface-variant">
                        {ci.checked_in_by_name || 'Staff Member'}
                      </p>
                    </td>
                    <td className="py-3 px-4">
                      <Badge variant={ci.is_active ? 'success' : 'neutral'}>
                        {ci.is_active ? 'Active Attendance' : 'Reversed (Historical)'}
                      </Badge>
                    </td>
                    <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant whitespace-nowrap">
                      {formatDateTime(ci.checked_in_at)}
                    </td>
                    <td className="py-3 px-4 text-right">
                      <Button size="sm" variant="secondary" onClick={() => setDetail(ci)}>
                        View
                      </Button>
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

      {/* Read-Only Check-In Detail Modal */}
      <Modal
        open={Boolean(detail)}
        title={detail ? `Attendance Record · ${detail.registration_code}` : 'Attendance Record'}
        onClose={() => setDetail(null)}
      >
        {detail && (
          <div className="flex flex-col gap-4 text-body-sm">
            <div className="flex items-center justify-between gap-2">
              <Badge variant={detail.is_active ? 'success' : 'neutral'}>
                {detail.is_active ? 'Active Attendance' : 'Reversed (Historical Record)'}
              </Badge>
              <Badge variant={detail.registration_status === 'confirmed' ? 'info' : 'neutral'}>
                Registration: {formatRegistrationStatus(detail.registration_status)}
              </Badge>
            </div>

            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 bg-light-surface-container-low border border-light-outline-variant rounded p-3.5">
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Participant</dt>
                <dd className="font-medium text-light-on-surface">{detail.participant_name}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Email</dt>
                <dd className="text-light-on-surface">{detail.participant_email}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Event</dt>
                <dd className="text-light-on-surface">{detail.event_title}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Session</dt>
                <dd className="text-light-on-surface">{detail.session_title}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Method</dt>
                <dd className="text-light-on-surface">{formatCheckinSource(detail.source)}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Recorded By</dt>
                <dd className="text-light-on-surface">{detail.checked_in_by_name || 'Staff Member'}</dd>
              </div>
              <div className="sm:col-span-2">
                <dt className="font-label text-label-sm text-light-on-surface-variant">Checked In At</dt>
                <dd className="font-mono text-mono-sm text-light-on-surface">{formatDateTime(detail.checked_in_at)}</dd>
              </div>
            </dl>

            <div className="border border-light-outline-variant rounded p-3.5 text-light-on-surface-variant">
              {detail.is_active ? (
                detail.created_by_correction_id ? (
                  <p>This active check-in was recorded through an approved attendance correction.</p>
                ) : (
                  <p>This active check-in was recorded through a verified Volunteer Checker scan.</p>
                )
              ) : (
                <p>
                  This original check-in record has been reversed by an attendance correction and is preserved in
                  history.
                </p>
              )}
            </div>
          </div>
        )}
      </Modal>
    </AdminShell>
  );
}
