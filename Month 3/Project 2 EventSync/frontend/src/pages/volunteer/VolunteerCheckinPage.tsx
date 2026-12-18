import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type {
  CheckinResult,
  CorrectionRecord,
  CorrectionType,
  PaginationMeta,
  VolunteerAssignedSession,
  VolunteerEligibleParticipant,
} from '../../api/types';
import { VolunteerShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, PaginationBar, SSEStatusPill } from '../../components/ui';
import { useEventStream } from '../../sse/useEventStream';
import { formatDateTime } from '../../utils/datetime';

export function VolunteerCheckinPage() {
  const { sessionId } = useParams<{ sessionId: string }>();

  const [sessionInfo, setSessionInfo] = useState<VolunteerAssignedSession | null>(null);
  const [participants, setParticipants] = useState<VolunteerEligibleParticipant[]>([]);
  const [pagination, setPagination] = useState<PaginationMeta | null>(null);
  const [search, setSearch] = useState('');
  const [submittedSearch, setSubmittedSearch] = useState('');
  const [page, setPage] = useState(1);

  const [tokenInput, setTokenInput] = useState('');
  const [scanning, setScanning] = useState(false);
  const [scanSuccess, setScanSuccess] = useState<CheckinResult | null>(null);
  const [scanError, setScanError] = useState<string | null>(null);

  const [cameraOpen, setCameraOpen] = useState(false);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);

  // Correction modal
  const [corrTarget, setCorrTarget] = useState<VolunteerEligibleParticipant | null>(null);
  const [corrType, setCorrType] = useState<CorrectionType>('mark_present');
  const [corrReason, setCorrReason] = useState('');
  const [corrSubmitting, setCorrSubmitting] = useState(false);
  const [corrNotice, setCorrNotice] = useState<string | null>(null);
  const [corrError, setCorrError] = useState<string | null>(null);

  const [loading, setLoading] = useState(true);

  const loadSessionAndParticipants = useCallback(async () => {
    if (!sessionId) return;
    try {
      const [sessList, partData] = await Promise.all([
        apiRequest<{ sessions: VolunteerAssignedSession[] }>('/volunteer/sessions'),
        apiRequest<{ participants: VolunteerEligibleParticipant[]; pagination?: PaginationMeta }>(
          `/volunteer/sessions/${sessionId}/participants`,
          {
            query: {
              q: submittedSearch || undefined,
              page,
              page_size: 15,
            },
          },
        ),
      ]);
      const match = sessList.sessions.find((s) => String(s.session_id) === sessionId) ?? null;
      setSessionInfo(match);
      setParticipants(partData.participants);
      setPagination(partData.pagination ?? null);
    } catch (err) {
      setScanError(formatApiErrorMessage(err, 'Failed to load assigned session roster.'));
    } finally {
      setLoading(false);
    }
  }, [sessionId, submittedSearch, page]);

  useEffect(() => {
    void loadSessionAndParticipants();
  }, [loadSessionAndParticipants]);

  const { status: sseStatus, lastOutboxId } = useEventStream({
    streamPath: sessionId ? `/sse/volunteer/sessions/${sessionId}` : null,
    enabled: Boolean(sessionId),
    onSnapshot: (snap) => {
      if (snap.scope === 'volunteer' && typeof snap.confirmed_registrations === 'number') {
        setSessionInfo((prev) =>
          prev
            ? {
                ...prev,
                confirmed_registrations: snap.confirmed_registrations ?? prev.confirmed_registrations,
                remaining_capacity:
                  typeof snap.capacity === 'number' && typeof snap.confirmed_registrations === 'number'
                    ? Math.max(0, snap.capacity - snap.confirmed_registrations)
                    : prev.remaining_capacity,
                active_checkins: snap.active_checkins ?? prev.active_checkins,
              }
            : prev,
        );
      }
      void loadSessionAndParticipants();
    },
    onDomainEvent: () => {
      void loadSessionAndParticipants();
    },
  });

  const submitToken = useCallback(
    async (rawToken: string) => {
      const clean = rawToken.trim();
      if (!clean) return;
      setScanSuccess(null);
      setScanError(null);
      setScanning(true);
      try {
        const result = await apiRequest<CheckinResult>('/volunteer/checkins', {
          method: 'POST',
          body: { token: clean },
        });
        setScanSuccess(result);
        setTokenInput('');
        await loadSessionAndParticipants();
      } catch (err) {
        setScanError(formatApiErrorMessage(err, 'Check-in rejected.'));
      } finally {
        setScanning(false);
      }
    },
    [loadSessionAndParticipants],
  );

  const handleTokenFormSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void submitToken(tokenInput);
  };

  // Optional browser camera QR scanner using native BarcodeDetector
  useEffect(() => {
    if (!cameraOpen) return;
    let stream: MediaStream | null = null;
    let cancelled = false;
    let timerId: number | null = null;

    const startCamera = async () => {
      setCameraError(null);
      const win = window as unknown as {
        BarcodeDetector?: new (opts: { formats: string[] }) => {
          detect: (src: HTMLVideoElement) => Promise<Array<{ rawValue?: string }>>;
        };
      };
      if (!win.BarcodeDetector) {
        setCameraError('Camera QR scanning is unavailable in this browser. Enter or paste the check-in code below.');
        return;
      }
      try {
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
        if (cancelled || !videoRef.current) return;
        videoRef.current.srcObject = stream;
        await videoRef.current.play();
        const detector = new win.BarcodeDetector({ formats: ['qr_code'] });

        const tick = async () => {
          if (cancelled || !videoRef.current) return;
          try {
            const codes = await detector.detect(videoRef.current);
            const val = codes[0]?.rawValue;
            if (val) {
              setTokenInput(val);
              setCameraOpen(false);
              void submitToken(val);
              return;
            }
          } catch {
            // ignore frame detection error
          }
          timerId = window.setTimeout(tick, 350);
        };
        timerId = window.setTimeout(tick, 350);
      } catch {
        setCameraError('Camera access was denied or is unavailable. Please enter the check-in code manually.');
      }
    };

    void startCamera();

    return () => {
      cancelled = true;
      if (timerId !== null) clearTimeout(timerId);
      if (stream) {
        stream.getTracks().forEach((t) => t.stop());
      }
    };
  }, [cameraOpen, submitToken]);

  const handleSubmitCorrection = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!corrTarget) return;
    setCorrError(null);
    setCorrNotice(null);
    setCorrSubmitting(true);
    try {
      await apiRequest<CorrectionRecord>('/volunteer/corrections', {
        method: 'POST',
        body: {
          registration_id: corrTarget.registration_id,
          correction_type: corrType,
          target_checkin_id: corrType === 'mark_absent' ? corrTarget.active_checkin_id : null,
          reason: corrReason.trim(),
        },
      });
      setCorrNotice(
        `Correction request submitted for ${corrTarget.full_name} (${corrTarget.registration_code}). Pending organizer approval.`,
      );
      setCorrTarget(null);
      await loadSessionAndParticipants();
    } catch (err) {
      setCorrError(formatApiErrorMessage(err, 'Could not submit correction request.'));
    } finally {
      setCorrSubmitting(false);
    }
  };

  return (
    <VolunteerShell headerRight={<SSEStatusPill status={sseStatus} lastOutboxId={lastOutboxId} />}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Link
            to="/volunteer/sessions"
            className="inline-flex items-center gap-1 font-label text-label-sm text-light-primary hover:underline mb-1"
          >
            <span className="material-symbols-outlined text-[16px]">arrow_back</span>
            <span>Back to Assigned Sessions</span>
          </Link>
          <h1 className="font-headline text-headline-lg text-light-on-surface">
            Check-In Terminal {sessionInfo ? `· ${sessionInfo.session_title}` : ''}
          </h1>
        </div>
        {sessionInfo && (
          <div className="flex items-center gap-4 bg-light-surface-container-lowest border border-light-outline-variant rounded px-4 py-2 font-mono text-mono-sm tabular-nums">
            <span>
              Checked In: <strong className="text-light-primary">{sessionInfo.active_checkins}</strong> /{' '}
              {sessionInfo.confirmed_registrations}
            </span>
            <span>Capacity: {sessionInfo.capacity}</span>
          </div>
        )}
      </div>

      {sseStatus === 'revoked' && (
        <Alert variant="error">
          Your assignment for this session is no longer active. You can no longer check in participants here.
        </Alert>
      )}

      {corrNotice && (
        <Alert variant="success" onDismiss={() => setCorrNotice(null)}>
          {corrNotice}
        </Alert>
      )}

      {/* Token Verification Panel */}
      <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="font-headline text-headline-md text-light-on-surface">Scan or Enter Check-In Code</h2>
            <p className="font-body text-body-sm text-light-on-surface-variant">
              Scan the participant's QR code or enter their check-in code below. Each code can be used once.
            </p>
          </div>
          <Button variant="secondary" icon="photo_camera" onClick={() => setCameraOpen((v) => !v)}>
            {cameraOpen ? 'Close Camera Scanner' : 'Camera QR Scan'}
          </Button>
        </div>

        {cameraOpen && (
          <div className="bg-light-surface-container-low border border-light-outline-variant rounded p-4 flex flex-col items-center gap-3">
            {cameraError ? (
              <Alert variant="warning">{cameraError}</Alert>
            ) : (
              <video ref={videoRef} className="w-full max-w-sm rounded border border-light-outline-variant bg-black" muted />
            )}
          </div>
        )}

        <form onSubmit={handleTokenFormSubmit} className="flex flex-wrap items-end gap-3">
          <label className="flex-1 min-w-[240px] flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Check-In Code *</span>
            <input
              type="text"
              required
              minLength={16}
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              placeholder="Enter or scan participant check-in code..."
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-mono text-mono-sm text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
            />
          </label>
          <Button type="submit" disabled={scanning || !tokenInput.trim()} icon="check_circle">
            {scanning ? 'Checking In...' : 'Complete Check-In'}
          </Button>
        </form>

        {scanSuccess && (
          <Alert variant="success" onDismiss={() => setScanSuccess(null)}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span>
                <strong>Check-In Complete:</strong> {scanSuccess.registration_code} checked in at{' '}
                {formatDateTime(scanSuccess.checked_in_at)}.
              </span>
            </div>
          </Alert>
        )}

        {scanError && (
          <Alert variant="error" onDismiss={() => setScanError(null)}>
            {scanError}
          </Alert>
        )}
      </section>

      {/* Eligible Confirmed Participants Roster */}
      <section className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="font-headline text-headline-md text-light-on-surface">
            Eligible Confirmed Participants
          </h2>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              setPage(1);
              setSubmittedSearch(search.trim());
            }}
            className="flex items-center gap-2"
          >
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search name or REG-..."
              className="w-64 rounded bg-light-surface-container-lowest border border-light-outline-variant px-3 py-1.5 font-body text-body-md"
            />
            <Button type="submit" size="sm" variant="secondary">
              Search
            </Button>
          </form>
        </div>

        {loading ? (
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
            Loading participants...
          </div>
        ) : participants.length === 0 ? (
          <EmptyState
            icon="group"
            title="No registered participants found"
            description="Registered participants for this session appear here."
          />
        ) : (
          <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-light-surface-container-low border-b border-light-outline-variant font-label text-label-sm text-light-on-surface-variant">
                  <th className="py-3 px-4">Registration Code</th>
                  <th className="py-3 px-4">Participant</th>
                  <th className="py-3 px-4">Email</th>
                  <th className="py-3 px-4">Check-In Status</th>
                  <th className="py-3 px-4 text-right">Correction</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-light-outline-variant font-body text-body-md">
                {participants.map((p) => (
                  <tr key={p.registration_id} className="hover:bg-light-surface-container-low/60">
                    <td className="py-3 px-4 font-mono text-mono-sm">{p.registration_code}</td>
                    <td className="py-3 px-4 font-medium">{p.full_name}</td>
                    <td className="py-3 px-4 font-mono text-mono-sm text-light-on-surface-variant">{p.email}</td>
                    <td className="py-3 px-4">
                      <div className="flex flex-wrap gap-1.5">
                        <Badge variant={p.checked_in ? 'success' : 'neutral'}>
                          {p.checked_in ? 'Checked In' : 'Awaiting Arrival'}
                        </Badge>
                        {p.has_pending_correction && <Badge variant="warning">Pending Correction</Badge>}
                      </div>
                    </td>
                    <td className="py-3 px-4 text-right">
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={p.has_pending_correction}
                        onClick={() => {
                          setCorrTarget(p);
                          setCorrType(p.checked_in ? 'mark_absent' : 'mark_present');
                          setCorrReason('');
                          setCorrError(null);
                        }}
                      >
                        {p.has_pending_correction ? 'Pending' : 'Request Correction'}
                      </Button>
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
      </section>

      <Modal
        open={Boolean(corrTarget)}
        title={corrTarget ? `Request Attendance Correction · ${corrTarget.registration_code}` : 'Request Correction'}
        onClose={() => setCorrTarget(null)}
      >
        {corrTarget && (
          <form onSubmit={handleSubmitCorrection} className="flex flex-col gap-4">
            <Alert variant="info">
              Volunteer correction requests require organizer review and approval before modifying attendance counts.
            </Alert>
            {corrError && <Alert variant="error">{corrError}</Alert>}
            <div className="bg-light-surface-container-low rounded p-3 text-body-sm">
              <p>
                <strong>Participant:</strong> {corrTarget.full_name}
              </p>
              <p>
                <strong>Current State:</strong> {corrTarget.checked_in ? 'Checked In' : 'Not Checked In'}
              </p>
            </div>
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Requested Action</span>
              <select
                value={corrType}
                onChange={(e) => setCorrType(e.target.value as CorrectionType)}
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
              >
                <option value="mark_present" disabled={corrTarget.checked_in}>
                  Mark Present
                </option>
                <option value="mark_absent" disabled={!corrTarget.checked_in}>
                  Mark Absent
                </option>
              </select>
            </label>
            <label className="flex flex-col gap-1">
              <span className="font-label text-label-sm text-light-on-surface-variant">Reason for Organizer Review *</span>
              <textarea
                required
                rows={3}
                value={corrReason}
                onChange={(e) => setCorrReason(e.target.value)}
                placeholder="e.g., Participant lost badge / wrong attendee scanned..."
                className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2"
              />
            </label>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setCorrTarget(null)}>
                Cancel
              </Button>
              <Button type="submit" disabled={corrSubmitting || !corrReason.trim()}>
                {corrSubmitting ? 'Submitting...' : 'Submit for Approval'}
              </Button>
            </div>
          </form>
        )}
      </Modal>
    </VolunteerShell>
  );
}
