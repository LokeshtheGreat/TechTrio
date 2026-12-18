import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { QRCodeSVG } from 'qrcode.react';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { IssuedCheckinToken, RegistrationResponse } from '../../api/types';
import { ParticipantShell } from '../../components/Shells';
import { Alert, Badge, Button, EmptyState, Modal, SSEStatusPill } from '../../components/ui';
import { useEventStream } from '../../sse/useEventStream';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import { formatRegistrationStatus } from '../../utils/labels';

export function MyRegistrationsPage() {
  const navigate = useNavigate();
  const [registrations, setRegistrations] = useState<RegistrationResponse[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  const [tokenModalReg, setTokenModalReg] = useState<RegistrationResponse | null>(null);
  const [issuedToken, setIssuedToken] = useState<IssuedCheckinToken | null>(null);
  const [showPlaintext, setShowPlaintext] = useState(false);

  const loadRegistrations = useCallback(async () => {
    try {
      const data = await apiRequest<{ registrations: RegistrationResponse[] }>('/me/registrations');
      setRegistrations(data.registrations);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load your registrations.'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadRegistrations();
  }, [loadRegistrations]);

  const { status: sseStatus, lastOutboxId } = useEventStream({
    streamPath: '/sse/participant',
    onSnapshot: () => {
      void loadRegistrations();
    },
    onDomainEvent: () => {
      void loadRegistrations();
    },
  });

  const handleOpenTokenModal = async (reg: RegistrationResponse) => {
    setError(null);
    setBusyId(reg.id);
    try {
      const fresh = await apiRequest<IssuedCheckinToken>(`/me/registrations/${reg.id}/token`, {
        method: 'POST',
      });
      setIssuedToken(fresh);
      setShowPlaintext(false);
      setTokenModalReg(reg);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Could not issue a fresh check-in token.'));
    } finally {
      setBusyId(null);
    }
  };

  const handleCancel = async (reg: RegistrationResponse) => {
    setError(null);
    setNotice(null);
    setBusyId(reg.id);
    try {
      await apiRequest<RegistrationResponse>(`/me/registrations/${reg.id}/cancel`, {
        method: 'POST',
      });
      setNotice(`Registration ${reg.registration_code} was cancelled and your seat has been released.`);
      await loadRegistrations();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Cancellation rejected.'));
    } finally {
      setBusyId(null);
    }
  };

  const handleReRegister = async (sessionId: number) => {
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<RegistrationResponse>(`/sessions/${sessionId}/registrations`, {
        method: 'POST',
      });
      navigate(`/me/registrations/${res.id}/confirmation`, { state: { registration: res } });
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to re-register for this session.'));
    }
  };

  const confirmedSessionIds = new Set(
    registrations.filter((r) => r.status === 'confirmed').map((r) => r.session_id),
  );

  return (
    <ParticipantShell headerRight={<SSEStatusPill status={sseStatus} lastOutboxId={lastOutboxId} />}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">My Registrations</h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            View your reserved sessions, open your check-in QR code, or cancel before the deadline.
          </p>
        </div>
        <Link
          to="/events"
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
        >
          <span className="material-symbols-outlined text-[18px]">explore</span>
          <span>Discover More Sessions</span>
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

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading registrations...
        </div>
      ) : registrations.length === 0 ? (
        <EmptyState
          icon="confirmation_number"
          title="No session registrations yet"
          description="Browse published workshop events and reserve individual sessions to generate your check-in pass."
          action={
            <Link
              to="/events"
              className="inline-flex items-center px-3.5 py-2 rounded bg-light-primary text-light-on-primary font-label text-label-lg"
            >
              Browse Events
            </Link>
          }
        />
      ) : (
        <div className="flex flex-col gap-3">
          {registrations.map((reg) => {
            const cutoffPassed = new Date(reg.cancellation_deadline).getTime() <= Date.now();
            const canCancel =
              reg.status === 'confirmed' && !reg.checked_in && !reg.has_pending_correction && !cutoffPassed;

            return (
              <article
                key={reg.id}
                className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-4 flex flex-col lg:flex-row lg:items-center justify-between gap-4"
              >
                <div className="flex flex-col gap-1.5 min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-mono-sm text-light-on-surface-variant">
                      {reg.registration_code}
                    </span>
                    <Badge variant={reg.status === 'confirmed' ? 'success' : 'neutral'}>
                      {formatRegistrationStatus(reg.status)}
                    </Badge>
                    {reg.checked_in && <Badge variant="success">Checked In</Badge>}
                    {reg.has_pending_correction && <Badge variant="warning">Attendance Under Review</Badge>}
                  </div>
                  <h2 className="font-title text-title-md text-light-on-surface">{reg.session_title}</h2>
                  <p className="font-mono text-mono-sm text-light-on-surface-variant tabular-nums">
                    {formatTimeRange(reg.starts_at, reg.ends_at)} · Cancel before {formatDateTime(reg.cancellation_deadline)}
                  </p>
                  {reg.status === 'confirmed' && reg.checked_in && (
                    <p className="font-body text-body-sm text-light-on-surface-variant">
                      You are already checked in for this session. Contact an organizer or volunteer if your attendance
                      needs an update.
                    </p>
                  )}
                  {reg.status === 'confirmed' && reg.has_pending_correction && (
                    <p className="font-body text-body-sm text-warning">
                      Cancellation is unavailable while an attendance review is pending.
                    </p>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  {reg.status === 'confirmed' ? (
                    <>
                      <Link
                        to={`/me/registrations/${reg.id}/confirmation`}
                        className="px-3 py-1.5 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-sm"
                      >
                        View Details
                      </Link>
                      {!reg.checked_in && (
                        <Button
                          size="sm"
                          icon="qr_code_2"
                          disabled={busyId === reg.id}
                          onClick={() => handleOpenTokenModal(reg)}
                        >
                          Check-In Code
                        </Button>
                      )}
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={!canCancel || busyId === reg.id}
                        title={
                          reg.checked_in
                            ? 'Already checked in'
                            : reg.has_pending_correction
                              ? 'Pending attendance review'
                              : cutoffPassed
                                ? 'Cancellation deadline passed'
                                : 'Cancel registration and release seat'
                        }
                        onClick={() => handleCancel(reg)}
                      >
                        Cancel Registration
                      </Button>
                    </>
                  ) : (
                    !confirmedSessionIds.has(reg.session_id) &&
                    !cutoffPassed && (
                      <Button size="sm" variant="secondary" onClick={() => handleReRegister(reg.session_id)}>
                        Re-Register Seat
                      </Button>
                    )
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}

      <Modal
        open={Boolean(tokenModalReg && issuedToken)}
        title={tokenModalReg ? `Check-In Code · ${tokenModalReg.session_title}` : 'Check-In Code'}
        onClose={() => {
          setTokenModalReg(null);
          setIssuedToken(null);
        }}
      >
        {tokenModalReg && issuedToken && (
          <div className="flex flex-col items-center gap-4">
            <Alert variant="info" className="w-full">
              A fresh check-in code is ready for <strong>{tokenModalReg.registration_code}</strong>. Any previous unused
              codes are no longer active. Show this QR code to a volunteer at entry.
            </Alert>
            <div className="bg-white p-3 rounded border border-light-outline-variant">
              <QRCodeSVG value={issuedToken.token} size={184} />
            </div>
            <div className="text-center">
              <p className="font-label text-label-sm text-light-on-surface-variant">Valid Until</p>
              <p className="font-mono text-mono-sm text-light-on-surface">{formatDateTime(issuedToken.expires_at)}</p>
            </div>
            <div className="w-full">
              <div className="flex justify-between items-center mb-1">
                <span className="font-label text-label-sm text-light-on-surface-variant">Manual Code</span>
                <button
                  type="button"
                  onClick={() => setShowPlaintext((v) => !v)}
                  className="font-label text-label-sm text-light-primary hover:underline"
                >
                  {showPlaintext ? 'Hide' : 'Show'}
                </button>
              </div>
              <div className="p-2.5 rounded bg-light-surface-container-low border border-light-outline-variant font-mono text-mono-sm break-all text-center">
                {showPlaintext ? issuedToken.token : '••••••••••••••••••••••••••••'}
              </div>
            </div>
          </div>
        )}
      </Modal>
    </ParticipantShell>
  );
}
