import React, { useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import { useAuth } from '../../auth/AuthContext';
import { Alert, Button } from '../../components/ui';

interface SignupRouteState {
  from?: string;
  invitedEmail?: string;
  invitedRoleLabel?: string;
  invitationToken?: string;
}

export function SignupPage() {
  const { signup } = useAuth();
  const location = useLocation();
  const routeState = (location.state as SignupRouteState | null) ?? null;

  const [fullName, setFullName] = useState('');
  const [email, setEmail] = useState(routeState?.invitedEmail ?? '');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [submittedEmail, setSubmittedEmail] = useState<string | null>(null);
  const [resending, setResending] = useState(false);
  const [resendNotice, setResendNotice] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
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

    const cleanEmail = email.trim();
    setSubmitting(true);
    try {
      await signup({
        full_name: fullName.trim(),
        email: cleanEmail,
        password,
        ...(routeState?.invitationToken ? { invitation_token: routeState.invitationToken } : {}),
      });
      setSubmittedEmail(cleanEmail);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to create account.'));
    } finally {
      setSubmitting(false);
    }
  };

  const handleResend = async () => {
    if (!submittedEmail) return;
    setResendNotice(null);
    setError(null);
    setResending(true);
    try {
      const res = await apiRequest<{ message: string }>('/auth/resend-activation', {
        method: 'POST',
        body: { email: submittedEmail },
        skipAuthRedirect: true,
      });
      setResendNotice(res.message);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to resend verification email right now.'));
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

        {submittedEmail ? (
          <div className="flex flex-col gap-4">
            <div>
              <h1 className="font-headline text-headline-lg text-light-on-surface">Verify Your Email Address</h1>
              <p className="font-body text-body-md text-light-on-surface-variant mt-1">
                We sent a verification link to <strong>{submittedEmail}</strong>. Open the link in your email to
                activate your account
                {routeState?.invitedRoleLabel
                  ? ` and automatically unlock your ${routeState.invitedRoleLabel} access`
                  : ''}
                .
              </p>
            </div>

            {resendNotice && <Alert variant="success">{resendNotice}</Alert>}
            {error && <Alert variant="error">{error}</Alert>}

            <div className="flex flex-col gap-2.5">
              <Button variant="secondary" disabled={resending} onClick={handleResend}>
                {resending ? 'Sending...' : 'Resend Verification Email'}
              </Button>
              <Link
                to="/login"
                state={{
                  from: routeState?.from,
                  prefillEmail: submittedEmail,
                  ...(routeState?.invitationToken ? { invitationToken: routeState.invitationToken, autoAcceptInvitation: true } : {}),
                }}
                className="font-label text-label-sm text-light-primary hover:underline text-center pt-1"
              >
                Already verified? Sign in
              </Link>
            </div>
          </div>
        ) : (
          <>
            <div>
              <h1 className="font-headline text-headline-lg text-light-on-surface">Create Participant Account</h1>
              <p className="font-body text-body-md text-light-on-surface-variant mt-1">
                Register once to reserve seats individually across workshop sessions.
              </p>
            </div>

            {routeState?.invitedEmail && routeState?.invitedRoleLabel && (
              <Alert variant="info">
                Create and verify your Participant account using <strong>{routeState.invitedEmail}</strong> to accept
                your <strong>{routeState.invitedRoleLabel}</strong> invitation.
              </Alert>
            )}

            {error && <Alert variant="error">{error}</Alert>}

            <form onSubmit={handleSubmit} className="flex flex-col gap-4">
              <label className="flex flex-col gap-1">
                <span className="font-label text-label-sm text-light-on-surface-variant">Full Name</span>
                <input
                  type="text"
                  required
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Enter your full name"
                  className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
                />
              </label>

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
                <span className="font-label text-label-sm text-light-on-surface-variant">
                  Password (minimum 8 characters)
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
                <span className="font-label text-label-sm text-light-on-surface-variant">Confirm Password</span>
                <input
                  type="password"
                  required
                  minLength={8}
                  autoComplete="new-password"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  placeholder="Re-enter password"
                  className="w-full rounded bg-light-surface-container-low border border-light-outline-variant px-3 py-2 font-body text-body-md text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
                />
              </label>

              <Button type="submit" disabled={submitting} className="w-full">
                {submitting ? 'Creating Account...' : 'Create Account'}
              </Button>
            </form>

            <div className="pt-3 border-t border-light-outline-variant flex items-center justify-between text-body-sm text-light-on-surface-variant">
              <span>Already have an account?</span>
              <Link
                to="/login"
                state={routeState?.from ? { from: routeState.from, prefillEmail: routeState.invitedEmail } : undefined}
                className="font-label text-light-primary hover:underline"
              >
                Sign In
              </Link>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
