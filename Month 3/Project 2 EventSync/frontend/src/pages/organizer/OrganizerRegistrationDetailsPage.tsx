import { useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { OrganizerRegistrationDetail } from '../../api/types';
import { OrganizerShell } from '../../components/Shells';
import { Alert, Badge } from '../../components/ui';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import { formatCheckinSource, formatRegistrationStatus, formatTokenStatus } from '../../utils/labels';

export function OrganizerRegistrationDetailsPage() {
  const { registrationId } = useParams<{ registrationId: string }>();
  const [detail, setDetail] = useState<OrganizerRegistrationDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadDetail = useCallback(async () => {
    if (!registrationId) return;
    setLoading(true);
    try {
      const data = await apiRequest<OrganizerRegistrationDetail>(`/organizer/registrations/${registrationId}`);
      setDetail(data);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Failed to load registration details.'));
    } finally {
      setLoading(false);
    }
  }, [registrationId]);

  useEffect(() => {
    void loadDetail();
  }, [loadDetail]);

  return (
    <OrganizerShell>
      <div>
        <Link
          to={detail ? `/organizer/sessions/${detail.session.id}/roster` : '/organizer/roster'}
          className="inline-flex items-center gap-1 font-label text-label-sm text-light-primary hover:underline mb-1"
        >
          <span className="material-symbols-outlined text-[16px]">arrow_back</span>
          <span>Back to Session Roster</span>
        </Link>
        <h1 className="font-headline text-headline-lg text-light-on-surface">
          Registration Record {detail ? `· ${detail.registration_code}` : ''}
        </h1>
      </div>

      {error && <Alert variant="error">{error}</Alert>}

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading registration record...
        </div>
      ) : detail ? (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="font-headline text-headline-md text-light-on-surface">Participant & Reservation</h2>
              <Badge variant={detail.status === 'confirmed' ? 'success' : 'neutral'}>
                {formatRegistrationStatus(detail.status)}
              </Badge>
            </div>
            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-body-sm">
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Participant</dt>
                <dd className="text-light-on-surface font-medium">{detail.participant.full_name}</dd>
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
                  {detail.session.title} ({detail.session.venue || 'TBA'})
                </dd>
              </div>
              <div className="sm:col-span-2">
                <dt className="font-label text-label-sm text-light-on-surface-variant">Session Time</dt>
                <dd className="font-mono text-mono-sm text-light-on-surface">
                  {formatTimeRange(detail.session.starts_at, detail.session.ends_at)}
                </dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Registered At</dt>
                <dd className="font-mono text-mono-sm">{formatDateTime(detail.registered_at)}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Cancelled At</dt>
                <dd className="font-mono text-mono-sm">{formatDateTime(detail.cancelled_at)}</dd>
              </div>
            </dl>
          </section>

          <section className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="font-headline text-headline-md text-light-on-surface">Attendance & Check-In Code</h2>
              <Badge variant={detail.checked_in ? 'success' : 'neutral'}>
                {detail.checked_in ? 'Checked In' : 'Not Checked In'}
              </Badge>
            </div>

            {detail.active_checkin ? (
              <div className="bg-light-surface-container-low rounded p-3.5 text-body-sm flex flex-col gap-1">
                <p>
                  <strong>Method:</strong> {formatCheckinSource(detail.active_checkin.source)}
                </p>
                <p>
                  <strong>Recorded By:</strong> {detail.active_checkin.checked_in_by_name || 'Staff Member'}
                </p>
                <p>
                  <strong>Checked In At:</strong> {formatDateTime(detail.active_checkin.checked_in_at)}
                </p>
              </div>
            ) : (
              <div className="bg-light-surface-container-low rounded p-3.5 text-body-sm text-light-on-surface-variant">
                This participant has not checked in yet.
              </div>
            )}

            {detail.has_pending_correction && (
              <Alert variant="warning">
                An attendance correction request is awaiting review under{' '}
                <Link to="/organizer/corrections" className="underline font-label">
                  Corrections
                </Link>
                .
              </Alert>
            )}

            <div className="border-t border-light-outline-variant pt-3">
              <h3 className="font-title text-title-md text-light-on-surface mb-2">Check-In Code History</h3>
              {detail.latest_token_metadata ? (
                <dl className="grid grid-cols-2 gap-2 text-body-sm bg-light-surface-container-low rounded p-3">
                  <div>
                    <dt className="text-light-on-surface-variant">Code Status</dt>
                    <dd className="font-body font-medium">{formatTokenStatus(detail.latest_token_metadata.status)}</dd>
                  </div>
                  <div>
                    <dt className="text-light-on-surface-variant">Issued</dt>
                    <dd className="font-mono text-mono-sm">{formatDateTime(detail.latest_token_metadata.issued_at)}</dd>
                  </div>
                  <div>
                    <dt className="text-light-on-surface-variant">Valid Until</dt>
                    <dd className="font-mono text-mono-sm">{formatDateTime(detail.latest_token_metadata.expires_at)}</dd>
                  </div>
                  <div>
                    <dt className="text-light-on-surface-variant">Used or Replaced</dt>
                    <dd className="font-mono text-mono-sm">
                      {formatDateTime(detail.latest_token_metadata.used_at || detail.latest_token_metadata.revoked_at)}
                    </dd>
                  </div>
                </dl>
              ) : (
                <p className="text-body-sm text-light-on-surface-variant">No check-in code history recorded.</p>
              )}
              <p className="text-body-sm text-light-on-surface-variant mt-2">
                For participant privacy and security, active check-in codes are never shown on organizer screens.
              </p>
            </div>
          </section>
        </div>
      ) : null}
    </OrganizerShell>
  );
}
