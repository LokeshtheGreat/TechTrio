import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiRequest } from '../../api/client';
import { formatApiErrorMessage } from '../../api/errors';
import type { Role, RoleAssignment } from '../../api/types';
import { roleHomePath, useAuth } from '../../auth/AuthContext';
import { AdminShell } from '../../components/Shells';
import { Alert, Badge, Button } from '../../components/ui';
import { formatDateTime } from '../../utils/datetime';
import { formatRoleLabel } from '../../utils/labels';

function formatVerificationSource(source: string | null | undefined, isVerified: boolean): string {
  if (!isVerified) return 'Pending email verification';
  if (source === 'email_token') return 'Verified via email link';
  if (source === 'admin_bootstrap') return 'Verified during administrator setup';
  if (source === 'legacy_backfill') return 'Verified existing account';
  return 'Verified';
}

export function AdminProfilePage() {
  const { user, logout, switchRole, refreshMe } = useAuth();
  const navigate = useNavigate();

  const [roles, setRoles] = useState<RoleAssignment[]>([]);
  const [loadingRoles, setLoadingRoles] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [switchingRole, setSwitchingRole] = useState<Role | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const loadRoles = useCallback(async () => {
    setLoadingRoles(true);
    try {
      const data = await apiRequest<{ roles: RoleAssignment[] }>('/auth/roles');
      setRoles(data.roles);
      setError(null);
    } catch (err) {
      setError(formatApiErrorMessage(err, 'We could not load your role assignments right now.'));
    } finally {
      setLoadingRoles(false);
    }
  }, []);

  useEffect(() => {
    void loadRoles();
  }, [loadRoles]);

  const handleRefreshAccount = async () => {
    setRefreshing(true);
    setStatusMessage(null);
    try {
      await Promise.all([refreshMe(), loadRoles()]);
      setStatusMessage('Account details updated.');
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Could not refresh your account details.'));
    } finally {
      setRefreshing(false);
    }
  };

  const handleSwitchWorkspace = async (targetRole: Role) => {
    if (!user || targetRole === user.active_role) return;
    setSwitchingRole(targetRole);
    setError(null);
    try {
      const updated = await switchRole(targetRole);
      navigate(roleHomePath(updated.active_role));
    } catch (err) {
      setError(formatApiErrorMessage(err, 'Could not switch to that workspace right now.'));
    } finally {
      setSwitchingRole(null);
    }
  };

  const handleSignOut = async () => {
    await logout();
    navigate('/staff/login');
  };

  const activeRoles = user?.active_roles ?? [];
  const isVerified = Boolean(user?.is_verified ?? user?.email_verified_at);

  return (
    <AdminShell>
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="font-display text-headline-lg text-light-on-surface">
            Profile & Account Security
          </h1>
          <p className="text-body-md text-light-on-surface-variant">
            Review your signed-in identity, verified status, assigned roles, and active workspaces.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="secondary" size="sm" onClick={() => void handleRefreshAccount()} disabled={refreshing}>
            {refreshing ? 'Refreshing...' : 'Refresh Details'}
          </Button>
          <Button variant="danger" size="sm" onClick={() => void handleSignOut()}>
            Sign Out
          </Button>
        </div>
      </div>

      {error && (
        <Alert variant="error" onDismiss={() => setError(null)}>
          {error}
        </Alert>
      )}

      {statusMessage && (
        <Alert variant="success">{statusMessage}</Alert>
      )}

      {user && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          {/* Account Identity */}
          <section className="rounded-lg bg-light-surface-container-lowest border border-light-outline-variant p-5 shadow-elevation-1 space-y-4">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="font-headline text-title-lg text-light-on-surface">Account Identity</h2>
                <p className="text-body-sm text-light-on-surface-variant">
                  Your single EventSync account used across all authorized workspaces.
                </p>
              </div>
              <Badge variant={user.is_active ? 'success' : 'error'}>
                {user.is_active ? 'Active' : 'Suspended'}
              </Badge>
            </div>

            <dl className="divide-y divide-light-outline-variant border border-light-outline-variant rounded bg-light-surface-container-low text-body-sm">
              <div className="px-4 py-3 flex items-center justify-between gap-4">
                <dt className="font-label text-label-sm text-light-on-surface-variant">Full Name</dt>
                <dd className="font-medium text-light-on-surface text-right">{user.full_name}</dd>
              </div>
              <div className="px-4 py-3 flex items-center justify-between gap-4">
                <dt className="font-label text-label-sm text-light-on-surface-variant">Email Address</dt>
                <dd className="text-light-on-surface text-right break-all">{user.email}</dd>
              </div>
              <div className="px-4 py-3 flex items-center justify-between gap-4">
                <dt className="font-label text-label-sm text-light-on-surface-variant">Email Verification</dt>
                <dd className="text-right">
                  <Badge variant={isVerified ? 'success' : 'warning'}>
                    {isVerified ? 'Verified' : 'Unverified'}
                  </Badge>
                  <p className="text-xs text-light-on-surface-variant mt-1">
                    {formatVerificationSource(user.verification_source, isVerified)}
                  </p>
                  {user.email_verified_at && (
                    <p className="text-xs text-light-on-surface-variant">
                      {formatDateTime(user.email_verified_at)}
                    </p>
                  )}
                </dd>
              </div>
              <div className="px-4 py-3 flex items-center justify-between gap-4">
                <dt className="font-label text-label-sm text-light-on-surface-variant">Account Created</dt>
                <dd className="text-light-on-surface text-right">{formatDateTime(user.created_at)}</dd>
              </div>
            </dl>

            <p className="text-xs text-light-on-surface-variant">
              Name, email address, and password changes are not available from this screen.
            </p>
          </section>

          {/* Authorized Roles & Workspaces */}
          <section className="rounded-lg bg-light-surface-container-lowest border border-light-outline-variant p-5 shadow-elevation-1 space-y-4">
            <div>
              <h2 className="font-headline text-title-lg text-light-on-surface">
                Assigned Roles & Workspaces
              </h2>
              <p className="text-body-sm text-light-on-surface-variant">
                Every action you take is recorded under your own Administrator account, even when
                viewing other workspaces.
              </p>
            </div>

            {loadingRoles ? (
              <div className="h-24 rounded bg-light-surface-container-low animate-pulse border border-light-outline-variant" />
            ) : roles.length === 0 ? (
              <p className="text-body-sm text-light-on-surface-variant">No role assignments found.</p>
            ) : (
              <div className="divide-y divide-light-outline-variant border border-light-outline-variant rounded bg-light-surface-container-low">
                {roles.map((assignment) => {
                  const isCurrent = user.active_role === assignment.role;
                  return (
                    <div
                      key={assignment.id}
                      className="px-4 py-3 flex items-center justify-between gap-3 flex-wrap"
                    >
                      <div>
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="font-medium text-body-sm text-light-on-surface">
                            {formatRoleLabel(assignment.role)}
                          </span>
                          <Badge variant={assignment.is_active ? 'success' : 'neutral'}>
                            {assignment.is_active ? 'Active' : 'Inactive'}
                          </Badge>
                          {isCurrent && <Badge variant="info">Current Workspace</Badge>}
                        </div>
                        <p className="text-xs text-light-on-surface-variant mt-0.5">
                          Assigned {formatDateTime(assignment.assigned_at)}
                        </p>
                      </div>

                      {assignment.is_active && !isCurrent && (
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={switchingRole === assignment.role}
                          onClick={() => void handleSwitchWorkspace(assignment.role)}
                        >
                          {switchingRole === assignment.role ? 'Opening...' : 'Open Workspace'}
                        </Button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            {activeRoles.length === 1 && (
              <p className="text-xs text-light-on-surface-variant">
                You currently have access only to the Administrator workspace.
              </p>
            )}
          </section>

          {/* Session & Security Guidance */}
          <section className="lg:col-span-2 rounded-lg bg-light-surface-container-lowest border border-light-outline-variant p-5 shadow-elevation-1 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <div className="space-y-1">
              <h2 className="font-headline text-title-md text-light-on-surface">
                Account & Session Security
              </h2>
              <p className="text-body-sm text-light-on-surface-variant">
                You are signed in as an Administrator using your personal credentials. Sign out when
                stepping away from a shared device.
              </p>
            </div>
            <Button variant="secondary" size="sm" onClick={() => void handleSignOut()}>
              Sign Out of This Session
            </Button>
          </section>
        </div>
      )}
    </AdminShell>
  );
}
