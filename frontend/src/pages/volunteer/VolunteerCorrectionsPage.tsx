import React, { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  CorrectionRecord,
  CorrectionType,
  VolunteerAssignedSession,
  VolunteerEligibleParticipant,
} from '../../api/types';
import { VolunteerShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import { formatCorrectionType } from '../../utils/labels';

export function VolunteerCorrectionsPage() {
  const [corrections, setCorrections] = useState<CorrectionRecord[]>([]);
  const [sessions, setSessions] = useState<VolunteerAssignedSession[]>([]);
  const [selectedSessionId, setSelectedSessionId] = useState('');
  const [participants, setParticipants] = useState<VolunteerEligibleParticipant[]>([]);
  const [selectedRegId, setSelectedRegId] = useState('');
  const [corrType, setCorrType] = useState<CorrectionType>('mark_present');
  const [reason, setReason] = useState('');

  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [corrData, sessData] = await Promise.all([
        apiRequest<{ corrections: CorrectionRecord[] }>('/volunteer/corrections'),
        apiRequest<{ sessions: VolunteerAssignedSession[] }>('/volunteer/sessions'),
      ]);
      setCorrections(corrData.corrections);
      setSessions(sessData.sessions);
      if (!selectedSessionId && sessData.sessions.length > 0) {
        setSelectedSessionId(String(sessData.sessions[0].session_id));
      }
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load correction history.'));
    } finally {
      setLoading(false);
    }
  }, [selectedSessionId]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    if (!selectedSessionId) {
      setParticipants([]);
      return;
    }
    void (async () => {
      try {
        const data = await apiRequest<{ participants: VolunteerEligibleParticipant[] }>(
          `/volunteer/sessions/${selectedSessionId}/participants`,
          { query: { page: 1, page_size: 200 } },
        );
        setParticipants(data.participants);
        if (data.participants.length > 0) {
          setSelectedRegId(String(data.participants[0].registration_id));
        } else {
          setSelectedRegId('');
        }
      } catch {
        setParticipants([]);
      }
    })();
  }, [selectedSessionId]);

  const selectedParticipant = participants.find((p) => String(p.registration_id) === selectedRegId) ?? null;

  useEffect(() => {
    if (selectedParticipant) {
      setCorrType(selectedParticipant.checked_in ? 'mark_absent' : 'mark_present');
    }
  }, [selectedParticipant]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedParticipant) return;
    setError(null);
    setNotice(null);
    setSubmitting(true);
    try {
      await apiRequest<CorrectionRecord>('/volunteer/corrections', {
        method: 'POST',
        body: {
          registration_id: selectedParticipant.registration_id,
          correction_type: corrType,
          target_checkin_id: corrType === 'mark_absent' ? selectedParticipant.active_checkin_id : null,
          reason: reason.trim(),
        },
      });
      setReason('');
      setNotice('Correction request sent to the organizer for review.');
      await loadData();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to submit correction request.'));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <VolunteerShell>
      <div>
        <h1 className="font-headline text-headline-lg text-light-on-surface">
          Attendance Correction Requests
        </h1>
        <p className="font-body text-body-md text-light-on-surface-variant">
          Submit attendance correction requests for participants in your assigned sessions and track review decisions.
        </p>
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

      {/* Submission Form */}
      <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-4">
        <h2 className="font-headline text-headline-md text-light-on-surface">Submit New Correction Request</h2>
        {sessions.length === 0 ? (
          <p className="text-body-sm text-light-on-surface-variant">
            You need at least one active session assignment to submit a correction request.
          </p>
        ) : (
          <form onSubmit={handleSubmit} className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Assigned Session</span>
              <select
                value={selectedSessionId}
                onChange={(e) => setSelectedSessionId(e.target.value)}
                className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
              >
                {sessions.map((s) => (
                  <option key={s.session_id} value={String(s.session_id)}>
                    {s.event_title} — {s.session_title}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Confirmed Participant</span>
              <select
                value={selectedRegId}
                onChange={(e) => setSelectedRegId(e.target.value)}
                className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
              >
                {participants.length === 0 && <option value="">No eligible participants</option>}
                {participants.map((p) => (
                  <option key={p.registration_id} value={String(p.registration_id)}>
                    {p.full_name} ({p.registration_code}) — {p.checked_in ? 'Present' : 'Not Checked In'}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Correction Type</span>
              <select
                value={corrType}
                onChange={(e) => setCorrType(e.target.value as CorrectionType)}
                className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
              >
                <option value="mark_present" disabled={Boolean(selectedParticipant?.checked_in)}>
                  Mark Present
                </option>
                <option value="mark_absent" disabled={!selectedParticipant?.checked_in}>
                  Mark Absent
                </option>
              </select>
            </label>

            <label className="flex flex-col gap-1 md:col-span-2">
              <span className="font-label text-label-sm text-light-on-surface-variant">Reason *</span>
              <textarea
                required
                rows={2}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="Describe why an attendance correction is requested..."
                className="rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
              />
            </label>

            <div className="md:col-span-2 flex justify-end">
              <Button
                type="submit"
                disabled={submitting || !selectedParticipant || selectedParticipant.has_pending_correction || !reason.trim()}
              >
                {selectedParticipant?.has_pending_correction
                  ? 'Pending Request Already Exists'
                  : submitting
                    ? 'Submitting...'
                    : 'Submit Correction Request'}
              </Button>
            </div>
          </form>
        )}
      </section>

      {/* History Table */}
      <section className="flex flex-col gap-3">
        <h2 className="font-headline text-headline-md text-light-on-surface">Submitted Correction History</h2>
        {loading ? (
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
            Loading correction requests...
          </div>
        ) : corrections.length === 0 ? (
          <EmptyState
            icon="rule"
            title="No correction requests submitted"
            description="Any attendance correction requests you submit will appear here with organizer review notes."
          />
        ) : (
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-light-surface-container-low border-b border-light-outline-variant font-label text-label-sm text-light-on-surface-variant">
                  <th className="py-3 px-4">Registration Code</th>
                  <th className="py-3 px-4">Session & Participant</th>
                  <th className="py-3 px-4">Requested Change</th>
                  <th className="py-3 px-4">Reason</th>
                  <th className="py-3 px-4">Status & Note</th>
                  <th className="py-3 px-4">Requested</th>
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
                    <td className="py-3 px-4 font-body text-body-sm font-medium">{formatCorrectionType(c.correction_type)}</td>
                    <td className="py-3 px-4 text-body-sm max-w-xs">{c.reason}</td>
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
                    <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant">
                      {formatDateTime(c.requested_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </VolunteerShell>
  );
}
