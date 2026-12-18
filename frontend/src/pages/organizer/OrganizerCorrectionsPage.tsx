import React, { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  CorrectionRecord,
  CorrectionType,
  EventWithSessions,
  OrganizerRegistrationRow,
  PaginationMeta,
  SessionRosterResponse,
  SessionSummary,
} from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import { formatCorrectionType } from '../../utils/labels';

export function OrganizerCorrectionsPage() {
  const [corrections, setCorrections] = useState<CorrectionRecord[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [events, setEvents] = useState<EventWithSessions[]>([]);
  const [eventFilter, setEventFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Review Modal
  const [reviewTarget, setReviewTarget] = useState<{
    record: CorrectionRecord;
    decision: 'approve' | 'reject';
  } | null>(null);
  const [reviewNote, setReviewNote] = useState('');
  const [reviewing, setReviewing] = useState(false);

  // Direct Correction Modal (Missing Screen #4)
  const [directOpen, setDirectOpen] = useState(false);
  const [allSessions, setAllSessions] = useState<(SessionSummary & { event_title: string })[]>([]);
  const [directSessionId, setDirectSessionId] = useState('');
  const [directRoster, setDirectRoster] = useState<OrganizerRegistrationRow[]>([]);
  const [directRegId, setDirectRegId] = useState('');
  const [directType, setDirectType] = useState<CorrectionType>('mark_present');
  const [directReason, setDirectReason] = useState('');
  const [directSubmitting, setDirectSubmitting] = useState(false);

  const loadCorrections = useCallback(async () => {
    setLoading(true);
    try {
      const [corrData, evData] = await Promise.all([
        apiRequest<{ corrections: CorrectionRecord[]; pagination?: PaginationMeta }>(
          '/organizer/corrections',
          {
            query: {
              event_id: eventFilter || undefined,
              status: statusFilter || undefined,
              page,
              page_size: 15,
            },
          },
        ),
        apiRequest<{ events: EventWithSessions[] }>('/organizer/events', {
          query: { page: 1, page_size: 200 },
        }),
      ]);
      setCorrections(corrData.corrections);
      setPagination(corrData.pagination ?? null);
      setEvents(evData.events);
      const flat = evData.events.flatMap((ev) =>
        ev.sessions.map((s) => ({ ...s, event_title: ev.title })),
      );
      setAllSessions(flat);
      if (!directSessionId && flat.length > 0) {
        setDirectSessionId(String(flat[0].id));
      }
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load correction requests.'));
    } finally {
      setLoading(false);
    }
  }, [eventFilter, statusFilter, page, directSessionId]);

  useEffect(() => {
    void loadCorrections();
  }, [loadCorrections]);

  useEffect(() => {
    if (!directOpen || !directSessionId) return;
    void (async () => {
      try {
        const roster = await apiRequest<SessionRosterResponse>(
          `/organizer/sessions/${directSessionId}/registrations`,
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
    if (!reviewTarget) return;
    setReviewing(true);
    setError(null);
    setNotice(null);
    try {
      await apiRequest(`/organizer/corrections/${reviewTarget.record.id}/${reviewTarget.decision}`, {
        method: 'POST',
        body: { review_note: reviewNote.trim() || null },
      });
      setNotice(
        `Correction request ${
          reviewTarget.decision === 'approve' ? 'approved and attendance updated' : 'rejected'
        }.`,
      );
      setReviewTarget(null);
      setReviewNote('');
      await loadCorrections();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Review decision failed.'));
      setReviewTarget(null);
      await loadCorrections();
    } finally {
      setReviewing(false);
    }
  };

  const handleDirectSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedDirectRow) return;
    setDirectSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      await apiRequest('/organizer/corrections/direct', {
        method: 'POST',
        body: {
          registration_id: selectedDirectRow.registration_id,
          correction_type: directType,
          target_checkin_id: directType === 'mark_absent' ? selectedDirectRow.active_checkin_id : null,
          reason: directReason.trim(),
        },
      });
      setNotice(`Direct correction applied to ${selectedDirectRow.registration_code}.`);
      setDirectOpen(false);
      setDirectReason('');
      await loadCorrections();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Direct correction rejected.'));
    } finally {
      setDirectSubmitting(false);
    }
  };

  return (
    <OrganizerShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">
            Attendance Corrections & Approvals
          </h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Review attendance correction requests submitted by volunteers, or apply a direct organizer update.
          </p>
        </div>
        <Button icon="edit_note" onClick={() => setDirectOpen(true)} disabled={allSessions.length === 0}>
          Direct Attendance Correction
        </Button>
      </div>

      <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-wrap items-center gap-3">
        <label className="flex flex-col gap-1 w-64">
          <span className="font-label text-label-sm text-light-on-surface-variant">Event Scope</span>
          <select
            value={eventFilter}
            onChange={(e) => {
              setEventFilter(e.target.value);
              setPage(1);
            }}
            className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-1.5"
          >
            <option value="">All Managed Events</option>
            {events.map((ev) => (
              <option key={ev.id} value={String(ev.id)}>
                {ev.title}
              </option>
            ))}
          </select>
        </label>

        <label className="flex flex-col gap-1 w-44">
          <span className="font-label text-label-sm text-light-on-surface-variant">Status</span>
          <select
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(1);
            }}
            className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-1.5"
          >
            <option value="">All Statuses</option>
            <option value="pending">Pending</option>
            <option value="approved">Approved</option>
            <option value="rejected">Rejected</option>
          </select>
        </label>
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

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading correction requests...
        </div>
      ) : corrections.length === 0 ? (
        <EmptyState
          icon="rule"
          title="No correction requests matching filters"
          description="Volunteer correction requests and organizer direct corrections appear here."
        />
      ) : (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-light-surface-container-low border-b border-light-outline-variant font-label text-label-sm text-light-on-surface-variant">
                <th className="py-3 px-4">Registration Code</th>
                <th className="py-3 px-4">Participant & Session</th>
                <th className="py-3 px-4">Requested Change</th>
                <th className="py-3 px-4">Requested By & Reason</th>
                <th className="py-3 px-4">Status</th>
                <th className="py-3 px-4 text-right">Review</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-light-outline-variant font-body text-body-md">
              {corrections.map((c) => (
                <tr key={c.id} className="hover:bg-light-surface-container-low/60">
                  <td className="py-3 px-4 font-mono text-mono-sm">
                    {c.registration_code || 'Registration'}
                  </td>
                  <td className="py-3 px-4">
                    <div className="font-medium">{c.participant_name || 'Participant'}</div>
                    <div className="text-body-sm text-light-on-surface-variant">{c.session_title || ''}</div>
                  </td>
                  <td className="py-3 px-4">
                    <Badge variant="info">{formatCorrectionType(c.correction_type)}</Badge>
                    {c.is_direct && <span className="block font-label text-label-sm text-light-on-surface-variant mt-1">Direct Organizer Update</span>}
                  </td>
                  <td className="py-3 px-4 text-body-sm max-w-xs">
                    <div className="font-medium">{c.requester_name || 'Staff Member'}</div>
                    <div className="text-light-on-surface-variant">{c.reason}</div>
                    <div className="font-mono text-mono-sm text-light-on-surface-variant mt-0.5">
                      {formatDateTime(c.requested_at)}
                    </div>
                  </td>
                  <td className="py-3 px-4">
                    <Badge
                      variant={c.status === 'approved' ? 'success' : c.status === 'rejected' ? 'error' : 'warning'}
                    >
                      {c.status.charAt(0).toUpperCase() + c.status.slice(1)}
                    </Badge>
                    {c.review_note && (
                      <p className="text-body-sm text-light-on-surface-variant mt-1">{c.review_note}</p>
                    )}
                  </td>
                  <td className="py-3 px-4 text-right">
                    {c.status === 'pending' && (
                      <div className="inline-flex items-center gap-2">
                        <Button
                          size="sm"
                          onClick={() => {
                            setReviewTarget({ record: c, decision: 'approve' });
                            setReviewNote('');
                          }}
                        >
                          Approve
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          onClick={() => {
                            setReviewTarget({ record: c, decision: 'reject' });
                            setReviewNote('');
                          }}
                        >
                          Reject
                        </Button>
                      </div>
                    )}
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

      {/* Approve/Reject Modal */}
      <Modal
        open={Boolean(reviewTarget)}
        title={
          reviewTarget
            ? `${reviewTarget.decision === 'approve' ? 'Approve' : 'Reject'} Correction Request`
            : 'Review Correction'
        }
        onClose={() => setReviewTarget(null)}
      >
        {reviewTarget && (
          <form onSubmit={handleConfirmReview} className="flex flex-col gap-4">
            <Alert variant={reviewTarget.decision === 'approve' ? 'info' : 'warning'}>
              {reviewTarget.decision === 'approve'
                ? 'Approving updates attendance if the participant’s status has not changed since the request was submitted.'
                : 'Rejecting closes this request without changing the participant’s attendance.'}
            </Alert>
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Review Note (optional)</span>
              <textarea
                rows={3}
                value={reviewNote}
                onChange={(e) => setReviewNote(e.target.value)}
                placeholder="Optional note explaining your decision..."
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
              />
            </label>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setReviewTarget(null)}>
                Cancel
              </Button>
              <Button
                type="submit"
                variant={reviewTarget.decision === 'reject' ? 'danger' : 'primary'}
                disabled={reviewing}
              >
                {reviewing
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
        title="Organizer Direct Attendance Correction"
        onClose={() => setDirectOpen(false)}
      >
        <form onSubmit={handleDirectSubmit} className="flex flex-col gap-4">
          <Alert variant="info">
            Direct corrections require a confirmed registration and mandatory reason. Original check-in records remain
            preserved in history.
          </Alert>
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Session</span>
            <select
              value={directSessionId}
              onChange={(e) => setDirectSessionId(e.target.value)}
              className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
            >
              {allSessions.map((s) => (
                <option key={s.id} value={String(s.id)}>
                  {s.event_title} — {s.title}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Confirmed Registration</span>
            <select
              value={directRegId}
              onChange={(e) => setDirectRegId(e.target.value)}
              className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
            >
              {directRoster.length === 0 && <option value="">No confirmed registrations</option>}
              {directRoster.map((r) => (
                <option key={r.registration_id} value={String(r.registration_id)}>
                  {r.full_name} ({r.registration_code}) — {r.checked_in ? 'Present' : 'Not Checked In'}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Correction Action</span>
            <select
              value={directType}
              onChange={(e) => setDirectType(e.target.value as CorrectionType)}
              className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
            >
              <option value="mark_present" disabled={Boolean(selectedDirectRow?.checked_in)}>
                Mark Present
              </option>
              <option value="mark_absent" disabled={!selectedDirectRow?.checked_in}>
                Mark Absent
              </option>
            </select>
          </label>
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Mandatory Audit Reason *</span>
            <textarea
              required
              rows={3}
              value={directReason}
              onChange={(e) => setDirectReason(e.target.value)}
              placeholder="Explain direct correction..."
              className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
            />
          </label>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setDirectOpen(false)}>
              Cancel
            </Button>
            <Button
              type="submit"
              disabled={
                directSubmitting ||
                !selectedDirectRow ||
                selectedDirectRow.has_pending_correction ||
                !directReason.trim()
              }
            >
              {selectedDirectRow?.has_pending_correction
                ? 'Pending Correction Blocks Direct Edit'
                : directSubmitting
                  ? 'Applying...'
                  : 'Apply Direct Correction'}
            </Button>
          </div>
        </form>
      </Modal>
    </OrganizerShell>
  );
}
