import React, { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  AdminEventItem,
  AdminSessionItem,
  AdminUserSummary,
  CorrectionRecord,
  CorrectionType,
  OrganizerRegistrationRow,
  PaginationMeta,
  SessionRosterResponse,
} from '../../api/types';
import { useAuth } from '../../auth/AuthContext';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import { formatCorrectionType } from '../../utils/labels';

export function AdminCorrectionsPage() {
  const { user } = useAuth();

  const [corrections, setCorrections] = useState<CorrectionRecord[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [pendingTotal, setPendingTotal] = useState<number>(0);

  const [events, setEvents] = useState<AdminEventItem[]>([]);
  const [sessions, setSessions] = useState<AdminSessionItem[]>([]);
  const [reviewerNames, setReviewerNames] = useState<Record<number, string>>({});

  const [eventFilter, setEventFilter] = useState('');
  const [sessionFilter, setSessionFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [page, setPage] = useState(1);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Detail modal
  const [detailRecord, setDetailRecord] = useState<CorrectionRecord | null>(null);

  // Review confirmation modal
  const [reviewTarget, setReviewTarget] = useState<{
    record: CorrectionRecord;
    decision: 'approve' | 'reject';
  } | null>(null);
  const [reviewNote, setReviewNote] = useState('');
  const [reviewBusy, setReviewBusy] = useState(false);

  // Direct Correction Modal
  const [directOpen, setDirectOpen] = useState(false);
  const [directSessionId, setDirectSessionId] = useState('');
  const [directRoster, setDirectRoster] = useState<OrganizerRegistrationRow[]>([]);
  const [directRosterLoading, setDirectRosterLoading] = useState(false);
  const [directRegId, setDirectRegId] = useState('');
  const [directType, setDirectType] = useState<CorrectionType>('mark_present');
  const [directReason, setDirectReason] = useState('');
  const [directBusy, setDirectBusy] = useState(false);
  const [directError, setDirectError] = useState<string | null>(null);

  const loadReferenceData = useCallback(async () => {
    try {
      const [evRes, sessRes, usersRes] = await Promise.all([
        apiRequest<{ events: AdminEventItem[] }>('/admin/events', { query: { page: 1, page_size: 200 } }),
        apiRequest<{ sessions: AdminSessionItem[] }>('/admin/sessions', { query: { page: 1, page_size: 200 } }),
        apiRequest<{ users: AdminUserSummary[] }>('/admin/users', { query: { page: 1, page_size: 200 } }),
      ]);
      setEvents(evRes.events);
      setSessions(sessRes.sessions);
      if (!directSessionId && sessRes.sessions.length > 0) {
        setDirectSessionId(String(sessRes.sessions[0].id));
      }
      const map: Record<number, string> = {};
      for (const u of usersRes.users) {
        map[u.id] = u.full_name;
      }
      setReviewerNames(map);
    } catch {
      // Non-fatal dropdown error
    }
  }, [directSessionId]);

  const loadCorrections = useCallback(async () => {
    setLoading(true);
    try {
      const [listRes, pendingCountRes] = await Promise.all([
        apiRequest<{ corrections: CorrectionRecord[]; pagination?: PaginationMeta }>('/admin/corrections', {
          query: {
            event_id: eventFilter || undefined,
            session_id: sessionFilter || undefined,
            status: statusFilter || undefined,
            page,
            page_size: 15,
          },
        }),
        apiRequest<{ pagination: PaginationMeta }>('/admin/corrections', {
          query: { status: 'pending', page: 1, page_size: 1 },
        }),
      ]);
      setCorrections(listRes.corrections);
      setPagination(listRes.pagination ?? null);
      setPendingTotal(pendingCountRes.pagination.total);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load attendance corrections right now.'));
    } finally {
      setLoading(false);
    }
  }, [eventFilter, sessionFilter, statusFilter, page]);

  useEffect(() => {
    void loadReferenceData();
  }, [loadReferenceData]);

  useEffect(() => {
    void loadCorrections();
  }, [loadCorrections]);

  useEffect(() => {
    if (!directOpen || !directSessionId) return;
    setDirectRosterLoading(true);
    void (async () => {
      try {
        const roster = await apiRequest<SessionRosterResponse>(
          `/admin/sessions/${directSessionId}/registrations`,
          { query: { status: 'confirmed', page: 1, page_size: 200 } },
        );
        setDirectRoster(roster.registrations);
        if (roster.registrations.length > 0) {
          setDirectRegId(String(roster.registrations[0].registration_id));
        } else {
          setDirectRegId('');
        }
      } catch {
        setDirectRoster([]);
        setDirectRegId('');
      } finally {
        setDirectRosterLoading(false);
      }
    })();
  }, [directOpen, directSessionId]);

  const selectedDirectRow = directRoster.find((r) => String(r.registration_id) === directRegId) ?? null;

  useEffect(() => {
    if (selectedDirectRow) {
      setDirectType(selectedDirectRow.checked_in ? 'mark_absent' : 'mark_present');
    }
  }, [selectedDirectRow]);

  const handleConfirmReview = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!reviewTarget || reviewBusy) return;
    setReviewBusy(true);
    setError(null);
    setNotice(null);
    try {
      await apiRequest(`/admin/corrections/${reviewTarget.record.id}/${reviewTarget.decision}`, {
        method: 'POST',
        body: { review_note: reviewNote.trim() || null },
      });
      setNotice(
        reviewTarget.decision === 'approve'
          ? 'Correction request approved and attendance updated.'
          : 'Correction request rejected.',
      );
      setReviewTarget(null);
      setReviewNote('');
      await loadCorrections();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to process the review decision.'));
      setReviewTarget(null);
      await loadCorrections();
    } finally {
      setReviewBusy(false);
    }
  };

  const handleDirectSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedDirectRow || directBusy) return;
    const cleanReason = directReason.trim();
    if (cleanReason.length < 3) {
      setDirectError('Please enter a reason for this attendance correction.');
      return;
    }
    setDirectError(null);
    setNotice(null);
    setDirectBusy(true);
    try {
      await apiRequest('/admin/corrections/direct', {
        method: 'POST',
        body: {
          registration_id: selectedDirectRow.registration_id,
          correction_type: directType,
          target_checkin_id: directType === 'mark_absent' ? selectedDirectRow.active_checkin_id : null,
          reason: cleanReason,
        },
      });
      setDirectOpen(false);
      setDirectReason('');
      setNotice(`Direct attendance correction applied for ${selectedDirectRow.registration_code}.`);
      await loadCorrections();
    } catch (err) {
      setDirectError(formatApiErrorMessage(err, 'Direct correction could not be applied.'));
    } finally {
      setDirectBusy(false);
    }
  };

  const visibleSessions = eventFilter
    ? sessions.filter((s) => String(s.event_id) === eventFilter)
    : sessions;

  const badgeForStatus = (status: CorrectionRecord['status']) =>
    status === 'approved' ? 'success' : status === 'rejected' ? 'error' : 'warning';

  const statusLabel = (status: CorrectionRecord['status']) =>
    status === 'approved' ? 'Approved' : status === 'rejected' ? 'Rejected' : 'Pending Review';

  return (
    <AdminShell pendingCorrectionsCount={pendingTotal}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Attendance Corrections</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Review submitted volunteer correction requests across all events or record an authorized direct correction.
          </p>
        </div>
        <Button
          icon="edit_note"
          disabled={sessions.length === 0}
          onClick={() => {
            setDirectError(null);
            setDirectReason('');
            setDirectOpen(true);
          }}
        >
          Direct Correction
        </Button>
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

      {/* Filters */}
      <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-end gap-3">
        <label className="w-56 flex flex-col gap-1">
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

        <label className="w-56 flex flex-col gap-1">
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
            <option value="pending">Pending Review</option>
            <option value="approved">Approved</option>
            <option value="rejected">Rejected</option>
          </select>
        </label>
      </div>

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading attendance corrections...
        </div>
      ) : corrections.length === 0 ? (
        <EmptyState
          icon="rule"
          title="No correction requests found"
          description="Volunteer correction requests and direct administrative adjustments appear here."
        />
      ) : (
        <div className="flex flex-col gap-3">
          {corrections.map((c) => {
            const isOwnRequest = user?.id === c.requested_by && !c.is_direct;
            const decisionMakerName = c.reviewed_by ? reviewerNames[c.reviewed_by] || 'Authorized Reviewer' : null;
            return (
              <article
                key={c.id}
                className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-3"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <h2 className="font-title text-title-md text-light-on-surface">
                        {c.participant_name || 'Participant'} · {c.registration_code || 'Registration'}
                      </h2>
                      <Badge variant={c.correction_type === 'mark_present' ? 'info' : 'warning'}>
                        {formatCorrectionType(c.correction_type)}
                      </Badge>
                      <Badge variant={badgeForStatus(c.status)}>{statusLabel(c.status)}</Badge>
                      {c.is_direct && <Badge variant="neutral">Direct Adjustment</Badge>}
                    </div>
                    <p className="font-body text-body-sm text-light-on-surface-variant mt-1">
                      {c.event_title ? `${c.event_title} · ` : ''}
                      <strong>{c.session_title || 'Session'}</strong> · Requested by{' '}
                      <strong>{c.requester_name || 'Staff Member'}</strong> on {formatDateTime(c.requested_at)}
                    </p>
                  </div>

                  <div className="flex items-center gap-2 flex-wrap">
                    <Button size="sm" variant="ghost" onClick={() => setDetailRecord(c)}>
                      Details
                    </Button>
                    {c.status === 'pending' && (
                      <>
                        {isOwnRequest ? (
                          <span className="font-body text-body-sm text-light-on-surface-variant">
                            Submitted by your account (requires another reviewer to approve)
                          </span>
                        ) : (
                          <Button
                            size="sm"
                            onClick={() => {
                              setReviewNote('');
                              setReviewTarget({ record: c, decision: 'approve' });
                            }}
                          >
                            Approve
                          </Button>
                        )}
                        <Button
                          size="sm"
                          variant="danger"
                          onClick={() => {
                            setReviewNote('');
                            setReviewTarget({ record: c, decision: 'reject' });
                          }}
                        >
                          Reject
                        </Button>
                      </>
                    )}
                  </div>
                </div>

                <div className="bg-light-surface-container-low border border-light-outline-variant rounded p-3 text-body-sm text-light-on-surface">
                  <strong>Reason:</strong> {c.reason}
                </div>

                {c.reviewed_at && (
                  <p className="font-body text-body-sm text-light-on-surface-variant">
                    {c.status === 'approved' ? 'Approved' : 'Rejected'} by{' '}
                    <strong>{decisionMakerName}</strong> on {formatDateTime(c.reviewed_at)}
                    {c.review_note ? ` — "${c.review_note}"` : ''}
                  </p>
                )}
              </article>
            );
          })}
          <PaginationBar pagination={pagination} onPageChange={(next) => setPage(next)} />
        </div>
      )}

      {/* Detail Modal */}
      <Modal
        open={Boolean(detailRecord)}
        title={detailRecord ? `Correction Details · ${detailRecord.registration_code || ''}` : 'Correction Details'}
        onClose={() => setDetailRecord(null)}
      >
        {detailRecord && (
          <div className="flex flex-col gap-4 text-body-sm">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant={badgeForStatus(detailRecord.status)}>{statusLabel(detailRecord.status)}</Badge>
              <Badge variant={detailRecord.correction_type === 'mark_present' ? 'info' : 'warning'}>
                {formatCorrectionType(detailRecord.correction_type)}
              </Badge>
              {detailRecord.is_direct && <Badge variant="neutral">Direct Adjustment</Badge>}
            </div>

            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 bg-light-surface-container-low border border-light-outline-variant rounded p-3.5">
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Participant</dt>
                <dd className="font-medium text-light-on-surface">{detailRecord.participant_name || '—'}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Reference</dt>
                <dd className="font-mono text-mono-sm">{detailRecord.registration_code || '—'}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Event</dt>
                <dd>{detailRecord.event_title || '—'}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Session</dt>
                <dd>{detailRecord.session_title || '—'}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Requested By</dt>
                <dd>{detailRecord.requester_name || 'Staff Member'}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Requested At</dt>
                <dd className="font-mono text-mono-sm">{formatDateTime(detailRecord.requested_at)}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Reviewed By</dt>
                <dd>
                  {detailRecord.reviewed_by
                    ? reviewerNames[detailRecord.reviewed_by] || 'Authorized Reviewer'
                    : 'Awaiting review'}
                </dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Reviewed At</dt>
                <dd className="font-mono text-mono-sm">{formatDateTime(detailRecord.reviewed_at)}</dd>
              </div>
            </dl>

            <div className="border border-light-outline-variant rounded p-3">
              <p className="font-label text-label-sm text-light-on-surface-variant mb-1">Reason</p>
              <p className="text-light-on-surface">{detailRecord.reason}</p>
            </div>

            {detailRecord.review_note && (
              <div className="border border-light-outline-variant rounded p-3">
                <p className="font-label text-label-sm text-light-on-surface-variant mb-1">Review Note</p>
                <p className="text-light-on-surface">{detailRecord.review_note}</p>
              </div>
            )}
          </div>
        )}
      </Modal>

      {/* Approve / Reject Confirmation Modal */}
      <Modal
        open={Boolean(reviewTarget)}
        title={reviewTarget?.decision === 'approve' ? 'Approve Attendance Correction' : 'Reject Attendance Correction'}
        onClose={() => setReviewTarget(null)}
      >
        {reviewTarget && (
          <form onSubmit={handleConfirmReview} className="flex flex-col gap-4">
            <p className="font-body text-body-md text-light-on-surface">
              {reviewTarget.decision === 'approve' ? (
                <>
                  Approve <strong>{formatCorrectionType(reviewTarget.record.correction_type)}</strong> for{' '}
                  <strong>{reviewTarget.record.participant_name || reviewTarget.record.registration_code}</strong>?
                  Current attendance state will be revalidated before applying the change.
                </>
              ) : (
                <>
                  Reject this request for{' '}
                  <strong>{reviewTarget.record.participant_name || reviewTarget.record.registration_code}</strong>? No
                  attendance record will be altered.
                </>
              )}
            </p>
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Review Note (optional)</span>
              <textarea
                rows={3}
                maxLength={1000}
                value={reviewNote}
                onChange={(e) => setReviewNote(e.target.value)}
                placeholder="Add context for this decision..."
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md"
              />
            </label>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setReviewTarget(null)}>
                Cancel
              </Button>
              <Button
                type="submit"
                variant={reviewTarget.decision === 'reject' ? 'danger' : 'primary'}
                disabled={reviewBusy}
              >
                {reviewBusy
                  ? 'Processing...'
                  : reviewTarget.decision === 'approve'
                    ? 'Confirm Approval'
                    : 'Confirm Rejection'}
              </Button>
            </div>
          </form>
        )}
      </Modal>

      {/* Direct Correction Modal */}
      <Modal
        open={directOpen}
        title="Direct Attendance Correction"
        onClose={() => setDirectOpen(false)}
      >
        <form onSubmit={handleDirectSubmit} className="flex flex-col gap-4">
          {directError && <Alert variant="error">{directError}</Alert>}
          <Alert variant="info">
            Direct corrections apply immediately to confirmed registrations while preserving original check-in history and
            recording your Administrator identity in the audit log.
          </Alert>

          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Session *</span>
            <select
              value={directSessionId}
              onChange={(e) => setDirectSessionId(e.target.value)}
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
            >
              {sessions.map((s) => (
                <option key={s.id} value={String(s.id)}>
                  {s.event_title} — {s.title}
                </option>
              ))}
            </select>
          </label>

          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Confirmed Registration *</span>
            <select
              required
              disabled={directRosterLoading || directRoster.length === 0}
              value={directRegId}
              onChange={(e) => setDirectRegId(e.target.value)}
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
            >
              {directRosterLoading ? (
                <option value="">Loading confirmed registrations...</option>
              ) : directRoster.length === 0 ? (
                <option value="">No confirmed registrations in this session</option>
              ) : (
                directRoster.map((r) => (
                  <option key={r.registration_id} value={String(r.registration_id)}>
                    {r.full_name} ({r.registration_code}) — {r.checked_in ? 'Checked In' : 'Not Checked In'}
                  </option>
                ))
              )}
            </select>
          </label>

          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Correction Action *</span>
            <select
              value={directType}
              onChange={(e) => setDirectType(e.target.value as CorrectionType)}
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-sm"
            >
              <option value="mark_present" disabled={Boolean(selectedDirectRow?.checked_in)}>
                Mark Present
              </option>
              <option value="mark_absent" disabled={!selectedDirectRow?.checked_in}>
                Mark Absent (Reverse Active Check-In)
              </option>
            </select>
          </label>

          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Mandatory Reason *</span>
            <textarea
              required
              minLength={3}
              maxLength={1000}
              rows={3}
              value={directReason}
              onChange={(e) => setDirectReason(e.target.value)}
              placeholder="Explain why this direct attendance update is required..."
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md"
            />
          </label>

          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setDirectOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={!selectedDirectRow || directBusy}>
              {directBusy ? 'Applying...' : 'Apply Direct Correction'}
            </Button>
          </div>
        </form>
      </Modal>
    </AdminShell>
  );
}
