import React, { useEffect, useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import { useAuth } from '../../auth/AuthContext';
import { Alert, Button } from '../../components/ui';

export function ResetPasswordPage() {
  const [searchParams] = useSearchParams();
  const location = useLocation();
  const { refreshMe } = useAuth();
  const [rawToken] = useState(() => (searchParams.get('token') ?? '').trim());

  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [completedMessage, setCompletedMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(
    rawToken ? null : 'This password reset link is incomplete. Request a new reset link below.',
  );

  useEffect(() => {
    if (searchParams.has('token')) {
      window.history.replaceState(window.history.state, '', location.pathname);
    }
  }, [location.pathname, searchParams]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!rawToken) return;
    setError(null);

    if (password.trim().length < 8) {
      setError('Password must be at least 8 characters.');
      return;
    }
    if (new TextEncoder().encode(password.trim()).length > 72) {
      setError('Password must be 72 bytes or fewer.');
      return;
    }
    if (password !== confirmPassword) {
      setError('Password confirmation does not match.');
      return;
    }

    setSubmitting(true);
    try {
      const res = await apiRequest<{ reset: boolean; message: string }>('/auth/reset-password', {
        method: 'POST',
        body: { token: rawToken, password },
        skipAuthRedirect: true,
      });
      await refreshMe();
      setCompletedMessage(res.message);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to reset your password right now.'));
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
          <Link to="/login" className="font-label text-label-sm text-light-primary hover:underline">
            Sign In
          </Link>
        </div>

        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Choose a New Password</h1>
          <p className="font-body text-body-md text-light-on-surface-variant mt-1">
            Set a new password for your EventSync account.
          </p>
        </div>

        {completedMessage ? (
          <div className="flex flex-col gap-3">
            <Alert variant="success">{completedMessage}</Alert>
            <Link
              to="/login"
              className="inline-flex items-center justify-center px-4 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
            >
              Sign In as Participant
            </Link>
            <Link
              to="/staff/login"
              className="font-label text-label-sm text-light-primary hover:underline text-center"
            >
              Staff &amp; Administration Sign In
            </Link>
          </div>
        ) : (
          <>
            {error && <Alert variant="error">{error}</Alert>}
            {rawToken ? (
              <form onSubmit={handleSubmit} className="flex flex-col gap-4">
                <label className="flex flex-col gap-1">
                  <span className="font-label text-label-sm text-light-on-surface-variant">
                    New Password (minimum 8 characters)
                  </span>
                  <input
                    type="password"
                    required
                    minLength={8}
                    maxLength={72}
                    autoComplete="new-password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="At least 8 characters"
                    className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
                  />
                </label>
                <label className="flex flex-col gap-1">
                  <span className="font-label text-label-sm text-light-on-surface-variant">Confirm New Password</span>
                  <input
                    type="password"
                    required
                    minLength={8}
                    maxLength={72}
                    autoComplete="new-password"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    placeholder="Re-enter password"
                    className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
                  />
                </label>
                <Button type="submit" disabled={submitting} className="w-full">
                  {submitting ? 'Updating Password...' : 'Update Password'}
                </Button>
              </form>
            ) : (
              <Link
                to="/forgot-password"
                className="inline-flex items-center justify-center px-4 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
              >
                Request Reset Link
              </Link>
            )}
          </>
        )}
      </div>
    </div>
  );
}
