import React, { useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../../auth/AuthContext';
import { ApiError, formatApiErrorMessage } from '../../api/errors';
import { Alert, Button } from '../../components/ui';

interface LoginRouteState {
  from?: string;
  prefillEmail?: string;
  invitationToken?: string;
  autoAcceptInvitation?: boolean;
}

export function LoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const routeState = (location.state as LoginRouteState | null) ?? null;
  const returnTo = routeState?.from;

  const [email, setEmail] = useState(routeState?.prefillEmail ?? '');
  const [password, setPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showStaffPrompt, setShowStaffPrompt] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setShowStaffPrompt(false);
    setSubmitting(true);
    try {
      await login(email.trim(), password, 'participant');
      navigate(returnTo || '/me/registrations', {
        replace: true,
        ...(routeState?.invitationToken
          ? {
              state: {
                invitationToken: routeState.invitationToken,
                autoAcceptInvitation: routeState.autoAcceptInvitation,
              },
            }
          : {}),
      });
    } catch (err) {
      if (err instanceof ApiError && err.code === 'ROLE_NOT_ACTIVE') {
        setShowStaffPrompt(true);
        setError('This account does not have Participant access. Staff and Administrators can use Staff & Administration Sign In.');
      } else {
        setError(formatApiErrorMessage(err, 'Incorrect email address or password.'));
      }
    } finally {
      setSubmitting(false);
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
          <h1 className="font-headline text-headline-lg text-light-on-surface">Participant Sign In</h1>
          <p className="font-body text-body-md text-light-on-surface-variant mt-1">
            Sign in to view your workshop registrations, generate check-in codes, and track attendance.
          </p>
        </div>

        {error && (
          <Alert variant="error">
            <div className="flex flex-col gap-2">
              <span>{error}</span>
              {showStaffPrompt && (
                <Link
                  to="/staff/login"
                  state={routeState ?? undefined}
                  className="font-label text-label-sm text-light-primary hover:underline w-fit"
                >
                  Go to Staff &amp; Administration Sign In
                </Link>
              )}
            </div>
          </Alert>
        )}

        <form onSubmit={handleSubmit} className="flex flex-col gap-4">
          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Email address</span>
            <input
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
            />
          </label>

          <label className="flex flex-col gap-1">
            <span className="font-label text-label-sm text-light-on-surface-variant">Password</span>
            <input
              type="password"
              required
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Enter your password"
              className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
            />
          </label>

          <Button type="submit" disabled={submitting} className="w-full">
            {submitting ? 'Signing in...' : 'Sign In as Participant'}
          </Button>
          <div className="text-right">
            <Link to="/forgot-password" className="font-label text-label-sm text-light-primary hover:underline">
              Forgot password?
            </Link>
          </div>
        </form>

        <div className="pt-3 border-t border-light-outline-variant flex flex-col gap-2.5 text-body-sm text-light-on-surface-variant">
          <div className="flex items-center justify-between gap-2">
            <span>New to EventSync?</span>
            <Link
              to="/signup"
              state={routeState ?? undefined}
              className="font-label text-light-primary hover:underline"
            >
              Create Participant Account
            </Link>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span>Volunteer Checker, Organizer, or Admin?</span>
            <Link
              to="/staff/login"
              state={routeState ?? undefined}
              className="font-label text-light-primary hover:underline text-right"
            >
              Staff &amp; Administration Sign In
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
