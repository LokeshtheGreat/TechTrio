import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { RegistrationResponse, SessionSummary } from '../../api/types';
import { useAuth } from '../../auth/AuthContext';
import { PublicShell } from '../../components/Shells';
import { Alert, Badge, Button } from '../../components/ui';
import { formatDateTime, formatTimeRange } from '../../utils/datetime';
import { formatSessionStatus } from '../../utils/labels';

export function SessionDetailsPage() {
  const { sessionId } = useParams<{ sessionId: string }>();
  const { user, switchRole } = useAuth();
  const navigate = useNavigate();

  const [session, setSession] = useState<SessionSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [registering, setRegistering] = useState(false);
  const [registerError, setRegisterError] = useState<string | null>(null);

  const loadSession = useCallback(async () => {
    if (!sessionId) return;
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<SessionSummary>(`/sessions/${sessionId}`, {
        skipAuthRedirect: true,
      });
      setSession(data);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to load session details.'));
    } finally {
      setLoading(false);
    }
  }, [sessionId]);

  useEffect(() => {
    void loadSession();
  }, [loadSession]);

  const handleRegister = async () => {
    if (!session) return;
    if (!user) {
      navigate('/login', { state: { from: `/sessions/${session.id}` } });
      return;
    }
    setRegisterError(null);
    setRegistering(true);
    try {
      if (user.active_role !== 'participant') {
        if (!user.active_roles.includes('participant')) {
          setRegisterError('Your account does not hold the participant role.');
          setRegistering(false);
          return;
        }
        await switchRole('participant');
      }
      const res = await apiRequest<RegistrationResponse>(`/sessions/${session.id}/registrations`, {
        method: 'POST',
      });
      navigate(`/me/registrations/${res.id}/confirmation`, {
        state: { registration: res },
      });
    } catch (err) {
      setRegisterError(formatApiErrorMessage(err, 'Registration failed.'));
      await loadSession();
    } finally {
      setRegistering(false);
    }
  };

  return (
    <PublicShell>
      <div>
        <Link
          to="/events"
          className="inline-flex items-center gap-1 font-label text-label-lg text-light-primary hover:underline"
        >
          <span className="material-symbols-outlined text-[18px]">arrow_back</span>
          <span>Back to All Sessions</span>
        </Link>
      </div>

      {loading ? (
        <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center text-light-on-surface-variant">
          Loading session details...
        </div>
      ) : error || !session ? (
        <Alert variant="error">{error || 'Session not found.'}</Alert>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 items-start">
          <div className="lg:col-span-2 bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-6 flex flex-col gap-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Badge variant={session.status === 'scheduled' ? 'success' : 'neutral'}>
                  {formatSessionStatus(session.status, true)}
                </Badge>
                {session.venue && (
                  <span className="font-label text-label-sm text-light-on-surface-variant">{session.venue}</span>
                )}
              </div>
              <Badge variant={session.remaining_capacity > 0 ? 'info' : 'warning'}>
                {session.remaining_capacity > 0
                  ? `${session.remaining_capacity} of ${session.capacity} seats available`
                  : 'Session Full'}
              </Badge>
            </div>

            <div>
              <h1 className="font-headline text-display-lg-mobile md:text-display-lg text-light-on-surface">
                {session.title}
              </h1>
              {session.description && (
                <p className="font-body text-body-md text-light-on-surface-variant mt-2">{session.description}</p>
              )}
            </div>

            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-4 bg-light-surface-container-low border border-light-outline-variant rounded-md p-4">
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Session Time</dt>
                <dd className="font-mono text-mono-sm text-light-on-surface mt-1 tabular-nums">
                  {formatTimeRange(session.starts_at, session.ends_at)}
                </dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Venue</dt>
                <dd className="font-body text-body-md text-light-on-surface mt-1">{session.venue || 'To be announced'}</dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Cancellation Deadline</dt>
                <dd className="font-mono text-mono-sm text-light-on-surface mt-1 tabular-nums">
                  {formatDateTime(session.cancellation_deadline)}
                </dd>
              </div>
              <div>
                <dt className="font-label text-label-sm text-light-on-surface-variant">Seat Availability</dt>
                <dd className="font-mono text-mono-sm text-light-on-surface mt-1 tabular-nums">
                  {session.confirmed_registrations} of {session.capacity} seats reserved
                </dd>
              </div>
            </dl>

            <Alert variant="info">
              Back-to-back sessions that end and start at the same time are allowed. Overlapping sessions cannot be
              booked at the same time.
            </Alert>
          </div>

          <aside className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-5 flex flex-col gap-4">
            <h2 className="font-headline text-headline-md text-light-on-surface">Reserve Your Seat</h2>
            <p className="font-body text-body-sm text-light-on-surface-variant">
              Registering reserves your seat immediately and gives you a registration code and check-in pass for entry.
            </p>

            {registerError && <Alert variant="error">{registerError}</Alert>}

            {session.remaining_capacity <= 0 ? (
              <Alert variant="warning">This session is currently full. Check back later in case a seat opens up.</Alert>
            ) : session.status !== 'scheduled' ? (
              <Alert variant="warning">This session is currently {formatSessionStatus(session.status, true).toLowerCase()} and no longer accepting registrations.</Alert>
            ) : (
              <Button
                disabled={registering}
                icon="confirmation_number"
                onClick={handleRegister}
                className="w-full"
              >
                {user
                  ? registering
                    ? 'Reserving Seat...'
                    : 'Confirm Session Registration'
                  : 'Sign In to Register'}
              </Button>
            )}

            {!user && (
              <div className="text-center text-body-sm text-light-on-surface-variant">
                Need an account?{' '}
                <Link
                  to="/signup"
                  state={{ from: `/sessions/${session.id}` }}
                  className="font-label text-light-primary hover:underline"
                >
                  Create Participant Account
                </Link>
              </div>
            )}
          </aside>
        </div>
      )}
    </PublicShell>
  );
}
