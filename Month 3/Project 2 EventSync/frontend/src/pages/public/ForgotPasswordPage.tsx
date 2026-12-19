import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import { Alert, Button } from '../../components/ui';

export function ForgotPasswordPage() {
  const [email, setEmail] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [submittedMessage, setSubmittedMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const res = await apiRequest<{ message: string }>('/auth/forgot-password', {
        method: 'POST',
        body: { email: email.trim() },
        skipAuthRedirect: true,
      });
      setSubmittedMessage(res.message);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Unable to send reset instructions right now.'));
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
            Back to Sign In
          </Link>
        </div>

        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Reset Password</h1>
          <p className="font-body text-body-md text-light-on-surface-variant mt-1">
            Enter your verified account email address and we will send a single-use password reset link.
          </p>
        </div>

        {submittedMessage ? (
          <div className="flex flex-col gap-4">
            <Alert variant="success">{submittedMessage}</Alert>
            <Link
              to="/login"
              className="inline-flex items-center justify-center px-4 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
            >
              Return to Sign In
            </Link>
          </div>
        ) : (
          <>
            {error && <Alert variant="error">{error}</Alert>}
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
              <Button type="submit" disabled={submitting} className="w-full">
                {submitting ? 'Sending...' : 'Send Reset Link'}
              </Button>
            </form>
          </>
        )}
      </div>
    </div>
  );
}
