import { useCallback, useEffect, useState } from 'react';
import { Link, useLocation, useParams } from 'react-router-dom';
import { QRCodeSVG } from 'qrcode.react';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { IssuedCheckinToken, RegistrationResponse } from '../../api/types';
import { ParticipantShell } from '../../components/Shells';
import { Alert, Badge, Button } from '../../components/ui';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';

export function RegistrationConfirmationPage() {
  const { registrationId } = useParams<{ registrationId: string }>();
  const location = useLocation();
  const initialReg = (location.state as { registration?: RegistrationResponse } | null)?.registration ?? null;

  const [registration, setRegistration] = useState<RegistrationResponse | null>(initialReg);
  const [liveToken, setLiveToken] = useState<IssuedCheckinToken | null>(initialReg?.checkin_token ?? null);
  const [showPlaintext, setShowPlaintext] = useState(false);
  const [loading, setLoading] = useState(!initialReg);
  const [rotating, setRotating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copiedCode, setCopiedCode] = useState(false);

  const loadDetail = useCallback(async () => {
    if (!registrationId) return;
    setLoading(true);
    setError(null);
    try {
      const detail = await apiRequest<RegistrationResponse>(`/me/registrations/${registrationId}`);
      setRegistration(detail);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load registration details.'));
    } finally {
      setLoading(false);
    }
  }, [registrationId]);

  useEffect(() => {
    if (!initialReg) {
      void loadDetail();
    }
  }, [initialReg, loadDetail]);

  const handleRotateToken = async () => {
    if (!registrationId) return;
    setError(null);
    setRotating(true);
    try {
      const fresh = await apiRequest<IssuedCheckinToken>(`/me/registrations/${registrationId}/token`, {
        method: 'POST',
      });
      setLiveToken(fresh);
      await loadDetail();
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to rotate check-in token.'));
    } finally {
      setRotating(false);
    }
  };

  return (
    <ParticipantShell>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">
            Registration Confirmation & Check-In Code
          </h1>
          <p className="font-body text-body-md text-light-on-surface-variant">
            Keep your registration code for reference, and show your check-in QR code at session entry.
          </p>
        </div>
        <Link
          to="/me/registrations"
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded border border-light-outline-variant bg-light-surface-container-lowest hover:bg-light-surface-container-low font-label text-label-lg"
        >
          View All Registrations
        </Link>
      </div>

      {error && <Alert variant="error">{error}</Alert>}

      {loading && !registration ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading registration...
        </div>
      ) : registration ? (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-start">
          {/* Booking Reference Card */}
          <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-4">
            <div className="flex items-center justify-between gap-2">
              <Badge variant={registration.status === 'confirmed' ? 'success' : 'neutral'}>
                {registration.status === 'confirmed' ? 'Confirmed Seat' : 'Cancelled'}
              </Badge>
              {registration.checked_in && <Badge variant="success">Checked In</Badge>}
            </div>

            <div>
              <h2 className="font-headline text-headline-md text-light-on-surface">{registration.session_title}</h2>
              <p className="font-mono text-mono-sm text-light-on-surface-variant mt-1 tabular-nums">
                {formatTimeRange(registration.starts_at, registration.ends_at)}
              </p>
            </div>

            <div className="bg-light-surface-container-low border border-light-outline-variant rounded p-4 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <p className="font-label text-label-sm text-light-on-surface-variant">
                  Registration Code
                </p>
                <p className="font-mono text-mono-md text-light-on-surface mt-0.5 break-all">{registration.registration_code}</p>
              </div>
              <Button
                variant="secondary"
                size="sm"
                icon="content_copy"
                className="shrink-0"
                onClick={async () => {
                  await navigator.clipboard.writeText(registration.registration_code);
                  setCopiedCode(true);
                  setTimeout(() => setCopiedCode(false), 1800);
                }}
              >
                {copiedCode ? 'Copied' : 'Copy Code'}
              </Button>
            </div>

            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-body-sm">
              <div>
                <dt className="text-light-on-surface-variant font-label text-label-sm">Registered At</dt>
                <dd className="font-mono text-mono-sm text-light-on-surface">
                  {formatDateTime(registration.registered_at)}
                </dd>
              </div>
              <div>
                <dt className="text-light-on-surface-variant font-label text-label-sm">Cancellation Deadline</dt>
                <dd className="font-mono text-mono-sm text-light-on-surface">
                  {formatDateTime(registration.cancellation_deadline)}
                </dd>
              </div>
            </dl>
          </section>

          {/* Short-lived Token & QR Card */}
          <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="font-headline text-headline-md text-light-on-surface">Check-In Code</h2>
              {liveToken ? (
                <Badge variant="info">Ready for Check-In</Badge>
              ) : (
                <Badge variant="neutral">Hidden for Security</Badge>
              )}
            </div>

            <p className="font-body text-body-sm text-light-on-surface-variant">
              For your security, check-in codes are only displayed when generated and expire automatically. Generate a
              fresh code whenever you need one before entry.
            </p>

            {registration.status !== 'confirmed' ? (
              <Alert variant="warning">Check-in codes are not available for cancelled registrations.</Alert>
            ) : registration.checked_in ? (
              <Alert variant="success">You are already checked in for this session.</Alert>
            ) : liveToken ? (
              <div className="flex flex-col items-center gap-4 bg-light-surface-container-low border border-light-outline-variant rounded-md p-5">
                <div className="bg-white p-3 rounded border border-light-outline-variant">
                  <QRCodeSVG value={liveToken.token} size={176} />
                </div>
                <div className="text-center">
                  <p className="font-label text-label-sm text-light-on-surface-variant">Valid Until</p>
                  <p className="font-mono text-mono-sm text-light-on-surface tabular-nums">
                    {formatDateTime(liveToken.expires_at)}
                  </p>
                </div>
                <div className="w-full flex flex-col gap-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-label text-label-sm text-light-on-surface-variant">Manual Code</span>
                    <button
                      type="button"
                      onClick={() => setShowPlaintext((v) => !v)}
                      className="font-label text-label-sm text-light-primary hover:underline"
                    >
                      {showPlaintext ? 'Hide Code' : 'Show Code'}
                    </button>
                  </div>
                  <div className="p-2.5 rounded bg-light-surface-container-lowest border border-light-outline-variant font-mono text-mono-sm break-all text-center">
                    {showPlaintext ? liveToken.token : '••••••••••••••••••••••••••••••'}
                  </div>
                </div>
              </div>
            ) : (
              <div className="bg-light-surface-container-low border border-light-outline-variant rounded-md p-4 text-body-sm text-light-on-surface-variant">
                Need a fresh QR code at check-in? Generating a new code replaces any unused previous code.
              </div>
            )}

            {registration.status === 'confirmed' && !registration.checked_in && (
              <Button icon="refresh" disabled={rotating} onClick={handleRotateToken} className="w-full">
                {rotating ? 'Generating Code...' : liveToken ? 'Generate New Check-In Code' : 'Generate Check-In Code'}
              </Button>
            )}
          </section>
        </div>
      ) : null}
    </ParticipantShell>
  );
}
