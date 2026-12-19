import React, { useEffect, useState } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { ApiError, formatApiErrorMessage } from '../../api/errors';
import type { ActivateAccountResponse } from '../../api/types';
import { roleHomePath, useAuth } from '../../auth/AuthContext';
import { Alert, Button } from '../../components/ui';
import { formatRoleLabel } from '../../utils/labels';

// Prevent React StrictMode double-invocation from consuming the single-use token twice.
const inFlightActivations = new Map<string, Promise<ActivateAccountResponse>>();

function activateOnce(token: string): Promise<ActivateAccountResponse> {
  const existing = inFlightActivations.get(token);
  if (existing) return existing;
  const req = apiRequest<ActivateAccountResponse>('/auth/activate', {
    method: 'POST',
    body: { token },
    skipAuthRedirect: true,
  });
  inFlightActivations.set(token, req);
  return req;
}

export function ActivateAccountPage() {
  const [searchParams] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const { setAuthenticatedUser } = useAuth();
  const [rawToken] = useState(() => (searchParams.get('token') ?? '').trim());

  const [loading, setLoading] = useState<boolean>(Boolean(rawToken));
  const [activatedResult, setActivatedResult] = useState<ActivateAccountResponse | null>(null);
  const [alreadyVerified, setAlreadyVerified] = useState(false);
  const [error, setError] = useState<string | null>(
    rawToken ? null : 'This email verification link is incomplete. Request a new verification email below.',
  );

  const [resendEmail, setResendEmail] = useState('');
  const [resending, setResending] = useState(false);
  const [resendNotice, setResendNotice] = useState<string | null>(null);
  const [resendError, setResendError] = useState<string | null>(null);

  useEffect(() => {
    if (searchParams.has('token')) {
      window.history.replaceState(window.history.state, '', location.pathname);
    }
  }, [location.pathname, searchParams]);

  useEffect(() => {
    if (!rawToken) return;
    let active = true;
    setLoading(true);
    setError(null);
    activateOnce(rawToken)
      .then((res) => {
        if (!active) return;
        if (res.user) {
          setAuthenticatedUser({ ...res.user, csrf_token: res.csrf_token });
        }
        setActivatedResult(res);
        if (res.user && res.invitation?.status === 'accepted') {
          navigate(roleHomePath(res.user.active_role), { replace: true });
        }
      })
      .catch((err) => {
        if (!active) return;
        if (err instanceof ApiError && (err.code === 'ACTIVATION_TOKEN_ALREADY_USED' || err.code === 'ACCOUNT_ALREADY_VERIFIED')) {
          setAlreadyVerified(true);
        }
        setError(formatApiErrorMessage(err, 'Unable to verify your email address.'));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [navigate, rawToken, setAuthenticatedUser]);

  const handleResend = async (e: React.FormEvent) => {
    e.preventDefault();
    setResendNotice(null);
    setResendError(null);
    setResending(true);
    try {
      const res = await apiRequest<{ message: string }>('/auth/resend-activation', {
        method: 'POST',
        body: { email: resendEmail.trim() },
        skipAuthRedirect: true,
      });
      setResendNotice(res.message);
      setResendEmail('');
    } catch (err) {
      setResendError(formatApiErrorMessage(err, 'Unable to send verification email right now.'));
    } finally {
      setResending(false);
    }
  };

  return (
    <div className="min-h-screen bg-light-surface flex flex-col justify-center items-center px-4 py-10">
      <div className="w-full max-w-md bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-6 flex flex-col gap-5">
        <div className="flex items-center justify-between">
          <Link to="/events" className="flex items-center gap-2 text-light-on-surface">
            <span className="w-8 h-8 rounded bg-light-primary text-light-on-primary flex items-center justify-center">
              <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                sync_alt
              </span>
            </span>
            <span className="font-headline text-headline-md">EventSync</span>
          </Link>
          <Link to="/events" className="font-label text-label-sm text-light-primary hover:underline">
            Browse Events
          </Link>
        </div>

        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Email Verification</h1>
          <p className="font-body text-body-md text-light-on-surface-variant mt-1">
            Confirm your email address to unlock your EventSync Participant account.
          </p>
        </div>

        {loading && (
          <div className="flex items-center gap-3 text-light-on-surface-variant font-body text-body-md py-2">
            <span className="material-symbols-outlined animate-spin text-light-primary">progress_activity</span>
            <span>Verifying your email address...</span>
          </div>
        )}

        {!loading && activatedResult && (
          <div className="flex flex-col gap-4">
            <Alert variant="success">{activatedResult.message}</Alert>
            {activatedResult.invitation?.status === 'error' && (
              <Alert variant="warning">
                {activatedResult.invitation.message ||
                  'Your account is active, but the pending invitation could not be applied. Ask your organizer or administrator for a fresh invitation if needed.'}
              </Alert>
            )}
            <Link
              to={roleHomePath(activatedResult.user?.active_role)}
              className="inline-flex items-center justify-center px-4 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
            >
              Open {formatRoleLabel(activatedResult.user?.active_role ?? 'participant')} Workspace
            </Link>
          </div>
        )}

        {!loading && !activatedResult && error && (
          <div className="flex flex-col gap-4">
            <Alert variant={alreadyVerified ? 'info' : 'error'}>{error}</Alert>
            {alreadyVerified ? (
              <Link
                to="/login"
                className="inline-flex items-center justify-center px-4 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
              >
                Sign In to Continue
              </Link>
            ) : (
              <form onSubmit={handleResend} className="flex flex-col gap-3 border-t border-light-outline-variant pt-4">
                <p className="font-body text-body-sm text-light-on-surface-variant">
                  Enter your email address to request a fresh verification link:
                </p>
                {resendNotice && <Alert variant="success">{resendNotice}</Alert>}
                {resendError && <Alert variant="error">{resendError}</Alert>}
                <input
                  type="email"
                  required
                  value={resendEmail}
                  onChange={(e) => setResendEmail(e.target.value)}
                  placeholder="you@example.com"
                  className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
                />
                <Button type="submit" variant="secondary" disabled={resending}>
                  {resending ? 'Sending...' : 'Send New Verification Email'}
                </Button>
              </form>
            )}
          </div>
        )}

        <div className="pt-3 border-t border-light-outline-variant flex items-center justify-between text-body-sm text-light-on-surface-variant">
          <Link to="/login" className="font-label text-light-primary hover:underline">
            Participant Sign In
          </Link>
          <Link to="/events" className="font-label text-light-primary hover:underline">
            Browse Events
          </Link>
        </div>
      </div>
    </div>
  );
}
