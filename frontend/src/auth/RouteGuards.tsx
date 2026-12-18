import React from 'react';
import { Link, Navigate, useLocation } from 'react-router-dom';
import { roleHomePath, useAuth } from './AuthContext';
import type { Role } from '../api/types';
import { Alert, Button } from '../components/ui';
import { formatRoleLabel } from '../utils/labels';

function loginPathForLocation(pathname: string): string {
  if (pathname.startsWith('/admin') || pathname.startsWith('/organizer') || pathname.startsWith('/volunteer')) {
    return '/staff/login';
  }
  return '/login';
}

export function RequireAuth({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();
  const location = useLocation();

  if (loading) {
    return (
      <div className="min-h-screen bg-light-surface flex items-center justify-center p-6">
        <div className="flex items-center gap-3 text-light-on-surface-variant font-body text-body-md">
          <span className="material-symbols-outlined animate-spin text-light-primary">progress_activity</span>
          <span>Signing you in...</span>
        </div>
      </div>
    );
  }

  if (!user) {
    return (
      <Navigate
        to={loginPathForLocation(location.pathname)}
        replace
        state={{ from: location.pathname + location.search }}
      />
    );
  }

  return <>{children}</>;
}

export function RequireRole({ role, children }: { role: Role; children: React.ReactNode }) {
  const { user, loading, switchRole } = useAuth();
  const location = useLocation();
  const [switching, setSwitching] = React.useState(false);

  if (loading) {
    return null;
  }

  if (!user) {
    return (
      <Navigate
        to={loginPathForLocation(location.pathname)}
        replace
        state={{ from: location.pathname + location.search }}
      />
    );
  }

  if (user.active_role === role) {
    return <>{children}</>;
  }

  const holdsRole = user.active_roles.includes(role);
  const targetRoleLabel = formatRoleLabel(role);
  const currentRoleLabel = formatRoleLabel(user.active_role);

  return (
    <div className="min-h-screen bg-light-surface flex items-center justify-center p-6">
      <div className="max-w-md w-full bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-6 flex flex-col gap-4">
        <h1 className="font-headline text-headline-lg text-light-on-surface">
          {holdsRole ? 'Switch Workspace' : 'Access Restricted'}
        </h1>
        <Alert variant={holdsRole ? 'info' : 'error'}>
          {holdsRole ? (
            <span>
              This page belongs to the <strong>{targetRoleLabel}</strong> workspace. You are currently viewing the{' '}
              <strong>{currentRoleLabel}</strong> workspace.
            </span>
          ) : (
            <span>Your account does not have permission to open this workspace.</span>
          )}
        </Alert>
        <div className="flex flex-wrap gap-2 justify-end">
          <Link
            to={roleHomePath(user.active_role)}
            className="inline-flex items-center justify-center px-3.5 py-2 rounded bg-light-surface-container-lowest text-light-on-surface border border-light-outline-variant hover:bg-light-surface-container-low font-label text-label-lg"
          >
            Return to My Workspace
          </Link>
          {holdsRole && (
            <Button
              disabled={switching}
              onClick={async () => {
                setSwitching(true);
                try {
                  await switchRole(role);
                } finally {
                  setSwitching(false);
                }
              }}
            >
              {switching ? 'Switching...' : `Switch to ${targetRoleLabel}`}
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
