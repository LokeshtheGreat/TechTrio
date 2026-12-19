import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { ApiError, formatApiErrorMessage } from '../../api/errors';
import type { RoleInvitationPreview, UserProfile } from '../../api/types';
import { roleHomePath, useAuth } from '../../auth/AuthContext';
import { Alert, Badge, Button } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import { formatRoleLabel } from '../../utils/labels';

interface InviteAcceptRouteState {
  invitationToken?: string;
  autoAcceptInvitation?: boolean;
}

export function InviteAcceptPage() {
  const [searchParams] = useSearchParams();
  const location = useLocation();
  const routeState = (location.state as InviteAcceptRouteState | null) ?? null;
  const [rawToken] = useState(() => (searchParams.get('token') ?? routeState?.invitationToken ?? '').trim());
  const navigate = useNavigate();
  const { user, logout, setAuthenticatedUser } = useAuth();
  const autoAcceptedRef = useRef(false);

  const [preview, setPreview] = useState<RoleInvitationPreview | null>(null);
  const [loading, setLoading] = useState<boolean>(Boolean(rawToken));
  const [previewError, setPreviewError] = useState<string | null>(
    rawToken ? null : 'This invitation link is missing or incomplete. Open the link from your invitation email to continue.',
  );
  const [isEmailMismatch, setIsEmailMismatch] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [acceptedUser, setAcceptedUser] = useState<UserProfile | null>(null);

  const [resendingActivation, setResendingActivation] = useState(false);
  const [activationNotice, setActivationNotice] = useState<string | null>(null);

  const returnPath = location.pathname;

  useEffect(() => {
    if (searchParams.has('token')) {
      window.history.replaceState(window.history.state, '', location.pathname);
    }
  }, [location.pathname, searchParams]);

  const loadPreview = useCallback(async () => {
    if (!rawToken) return;
    setLoading(true);
    setPreviewError(null);
    setIsEmailMismatch(false);
    try {
      const data = await apiRequest<RoleInvitationPreview>('/invitations/preview', {
        method: 'POST',
        body: { token: rawToken },
        skipAuthRedirect: true,
      });
      setPreview(data);
    } catch (err) {
      setPreview(null);
      if (err instanceof ApiError && err.code === 'EMAIL_MISMATCH') {
        setIsEmailMismatch(true);
      }
      setPreviewError(formatApiErrorMessage(err, 'Unable to open this invitation link.'));
    } finally {
      setLoading(false);
    }
  }, [rawToken]);

  useEffect(() => {
    if (rawToken) {
      void loadPreview();
    }
  }, [rawToken, loadPreview, user?.id]);

  const handleSignOutToSwitch = async () => {
    await logout();
  };

  const handleResendActivation = async () => {
    if (!preview) return;
    setActivationNotice(null);
    setSubmitError(null);
    setResendingActivation(true);
    try {
      const res = await apiRequest<{ message: string }>('/auth/resend-activation', {
        method: 'POST',
        body: { email: preview.email },
        skipAuthRedirect: true,
      });
      setActivationNotice(res.message);
    } catch (err) {
      setSubmitError(formatApiErrorMessage(err, 'Unable to resend verification email.'));
    } finally {
      setResendingActivation(false);
    }
  };

  const handleAccept = useCallback(
    async (redirectAfterAccept = false) => {
      if (!rawToken) return;
      setSubmitError(null);
      setSubmitting(true);
      try {
        const res = await apiRequest<{ user: UserProfile; csrf_token?: string }>('/invitations/accept', {
          method: 'POST',
          body: { token: rawToken },
          skipAuthRedirect: true,
        });
        const updatedUser: UserProfile = {
          ...res.user,
          csrf_token: res.csrf_token,
        };
        setAuthenticatedUser(updatedUser);
        setAcceptedUser(updatedUser);
        if (redirectAfterAccept) {
          navigate(roleHomePath(updatedUser.active_role), { replace: true });
        }
      } catch (err) {
        setSubmitError(formatApiErrorMessage(err, 'Unable to accept this invitation right now.'));
      } finally {
        setSubmitting(false);
      }
    },
    [navigate, rawToken, setAuthenticatedUser],
  );

  useEffect(() => {
    if (
      routeState?.autoAcceptInvitation &&
      preview?.next_step === 'accept' &&
      user &&
      !acceptedUser &&
      !autoAcceptedRef.current
    ) {
      autoAcceptedRef.current = true;
      void handleAccept(true);
    }
  }, [acceptedUser, handleAccept, preview?.next_step, routeState?.autoAcceptInvitation, user]);

  const invitedRoleLabel = preview ? formatRoleLabel(preview.target_role) : 'Role';
  const inviterRoleLabel = preview ? formatRoleLabel(preview.invited_by_role) : '';

  return (
    <div className="min-h-screen bg-light-surface flex flex-col justify-center items-center px-4 py-10">
      <div className="w-full max-w-lg bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-6 flex flex-col gap-5">
        <div className="flex items-center justify-between">
          <Link to="/events" className="flex items-center gap-2 text-light-on-surface">
            <span className="w-8 h-8 rounded bg-light-primary text-light-on-primary flex items-center justify-center">
              <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                sync_alt
              </span>
            </span>
            <span className="font-headline text-headline-md">EventSync</span>
          </Link>
          {preview && <Badge variant="info">{invitedRoleLabel} Invitation</Badge>}
        </div>

        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">
            {acceptedUser
              ? `${invitedRoleLabel} Access Added`
              : preview
                ? `Accept ${invitedRoleLabel} Invitation`
                : 'Invitation Verification'}
          </h1>
          <p className="font-body text-body-md text-light-on-surface-variant mt-1">
            {acceptedUser
              ? 'Your existing EventSync account details, registrations, and attendance records remain intact.'
              : 'Your invitation email contains everything needed to verify and add this role to your EventSync account.'}
          </p>
        </div>

        {loading && (
          <div className="flex items-center gap-3 text-light-on-surface-variant font-body text-body-md py-3">
            <span className="material-symbols-outlined animate-spin text-light-primary">progress_activity</span>
            <span>Checking invitation details...</span>
          </div>
        )}

        {!loading && acceptedUser && (
          <div className="flex flex-col gap-4">
            <Alert variant="success">
              You now hold <strong>{invitedRoleLabel}</strong> access under <strong>{acceptedUser.email}</strong>.
            </Alert>
            <div className="flex flex-wrap gap-2.5">
              <Button onClick={() => navigate(roleHomePath(acceptedUser.active_role), { replace: true })}>
                Open {formatRoleLabel(acceptedUser.active_role)} Workspace
              </Button>
              {acceptedUser.active_roles.includes('participant') && acceptedUser.active_role !== 'participant' && (
                <Link
                  to="/me/registrations"
                  className="inline-flex items-center justify-center px-3.5 py-2 rounded bg-light-surface-container-lowest text-light-on-surface border border-light-outline-variant hover:bg-light-surface-container-low font-label text-label-lg"
                >
                  Participant Portal
                </Link>
              )}
            </div>
          </div>
        )}

        {!loading && !acceptedUser && previewError && (
          <div className="flex flex-col gap-4">
            <Alert variant={isEmailMismatch ? 'warning' : 'error'}>{previewError}</Alert>
            {isEmailMismatch && user && (
              <div className="flex flex-col gap-3 bg-light-surface-container-low border border-light-outline-variant rounded-md p-4">
                <p className="font-body text-body-sm text-light-on-surface-variant">
                  Currently signed in as <strong>{user.email}</strong>.
                </p>
                <Button variant="secondary" onClick={handleSignOutToSwitch}>
                  Sign Out &amp; Switch Account
                </Button>
              </div>
            )}
          </div>
        )}

        {!loading && !acceptedUser && preview && (
          <div className="flex flex-col gap-4 border-t border-light-outline-variant pt-4">
            <div className="bg-light-surface-container-low border border-light-outline-variant rounded-md p-3.5 flex flex-col gap-1.5 text-body-sm">
              <div className="flex justify-between gap-2">
                <span className="text-light-on-surface-variant shrink-0">Invited Role</span>
                <span className="font-medium text-light-on-surface text-right">{invitedRoleLabel}</span>
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-light-on-surface-variant shrink-0">Invited Email</span>
                <span className="font-mono text-light-on-surface min-w-0 break-all text-right">{preview.email}</span>
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-light-on-surface-variant shrink-0">Invited By</span>
                <span className="text-light-on-surface font-medium min-w-0 break-words text-right">
                  {preview.inviter_name} ({inviterRoleLabel})
                </span>
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-light-on-surface-variant shrink-0">Expires At</span>
                <span className="font-mono text-light-on-surface tabular-nums text-right">
                  {formatDateTime(preview.expires_at)}
                </span>
              </div>
            </div>

            {activationNotice && <Alert variant="success">{activationNotice}</Alert>}
            {submitError && <Alert variant="error">{submitError}</Alert>}

            {preview.next_step === 'signup' && (
              <div className="flex flex-col gap-3">
                <Alert variant="info">
                  No EventSync account exists for <strong>{preview.email}</strong> yet. Create and verify a Participant
                  account using this email address to accept your {invitedRoleLabel} role.
                </Alert>
                <Link
                  to="/signup"
                  state={{
                    from: returnPath,
                    invitedEmail: preview.email,
                    invitedRoleLabel,
                    invitationToken: rawToken,
                  }}
                  className="inline-flex items-center justify-center px-4 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
                >
                  Create Participant Account
                </Link>
              </div>
            )}

            {preview.next_step === 'activate' && (
              <div className="flex flex-col gap-3">
                <Alert variant="warning">
                  Your account for <strong>{preview.email}</strong> must verify its email address before accepting this
                  invitation. Open the verification link sent to your inbox to continue.
                </Alert>
                <div className="flex flex-wrap gap-2.5">
                  <Button variant="secondary" disabled={resendingActivation} onClick={handleResendActivation}>
                    {resendingActivation ? 'Sending...' : 'Resend Verification Email'}
                  </Button>
                  <Link
                    to="/login"
                    state={{
                      from: returnPath,
                      prefillEmail: preview.email,
                      invitationToken: rawToken,
                      autoAcceptInvitation: true,
                    }}
                    className="inline-flex items-center justify-center px-4 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
                  >
                    I&apos;ve Verified — Sign In
                  </Link>
                </div>
              </div>
            )}

            {preview.next_step === 'signin' && (
              <div className="flex flex-col gap-3">
                <Alert variant="info">
                  Sign in with <strong>{preview.email}</strong> to add the <strong>{invitedRoleLabel}</strong> role to
                  your existing EventSync account. Your existing registrations, attendance history, and roles will be
                  preserved.
                </Alert>
                <div className="flex flex-col gap-2">
                  <Link
                    to="/login"
                    state={{
                      from: returnPath,
                      prefillEmail: preview.email,
                      invitationToken: rawToken,
                      autoAcceptInvitation: true,
                    }}
                    className="inline-flex items-center justify-center px-4 py-2 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
                  >
                    Sign In to Accept Invitation
                  </Link>
                  <Link
                    to="/staff/login"
                    state={{
                      from: returnPath,
                      prefillEmail: preview.email,
                      invitationToken: rawToken,
                      autoAcceptInvitation: true,
                    }}
                    className="font-label text-label-sm text-light-primary hover:underline text-center"
                  >
                    Staff account without Participant access? Sign in here
                  </Link>
                </div>
              </div>
            )}

            {preview.next_step === 'accept' && user && (
              <div className="flex flex-col gap-3">
                <Alert variant="info">
                  Signed in as <strong>{user.full_name}</strong> ({user.email}). Accepting adds{' '}
                  <strong>{invitedRoleLabel}</strong> access while keeping all of your existing account history.
                </Alert>
                <Button disabled={submitting} onClick={() => void handleAccept(false)} className="w-full">
                  {submitting ? 'Accepting Invitation...' : `Accept ${invitedRoleLabel} Invitation`}
                </Button>
              </div>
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
