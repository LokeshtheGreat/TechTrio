import React, { useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { roleHomePath, useAuth } from '../../auth/AuthContext';
import { ApiError, formatApiErrorMessage } from '../../api/errors';
import type { Role } from '../../api/types';
import { Alert, Button } from '../../components/ui';
import { formatRoleLabel } from '../../utils/labels';

type StaffRole = Extract<Role, 'volunteer' | 'organizer' | 'admin'>;

interface StaffLoginState {
  from?: string;
  prefillEmail?: string;
  invitationToken?: string;
  autoAcceptInvitation?: boolean;
}

const STAFF_ROLES: { role: StaffRole; title: string; desc: string; icon: string }[] = [
  {
    role: 'volunteer',
    title: 'Volunteer Checker',
    desc: 'Check in participants and submit attendance corrections for assigned sessions.',
    icon: 'qr_code_scanner',
  },
  {
    role: 'organizer',
    title: 'Organizer',
    desc: 'Manage events, sessions, capacity, volunteer assignments, and live attendance.',
    icon: 'monitoring',
  },
  {
    role: 'admin',
    title: 'Administrator',
    desc: 'Oversee platform accounts, role access, invitations, and authorized operations.',
    icon: 'admin_panel_settings',
  },
];

export function StaffLoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const routeState = (location.state as StaffLoginState | null) ?? null;
  const returnTo = routeState?.from;

  const [selectedRole, setSelectedRole] = useState<StaffRole>('organizer');
  const [email, setEmail] = useState(routeState?.prefillEmail ?? '');
  const [password, setPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const profile = await login(email.trim(), password, selectedRole);
      navigate(returnTo || roleHomePath(profile.active_role), {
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
        setError(`Your account does not currently hold ${formatRoleLabel(selectedRole)} access.`);
      } else {
        setError(formatApiErrorMessage(err, 'Unable to sign in. Check your credentials and selected workspace.'));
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
          <Link to="/login" className="font-label text-label-sm text-light-primary hover:underline">
            Participant Sign In
          </Link>
        </div>

        <div>
          <h1 className="font-headline text-headline-lg text-light-on-surface">Staff &amp; Administration Sign In</h1>
          <p className="font-body text-body-md text-light-on-surface-variant mt-1">
            Use your EventSync email and password and choose the authorized workspace you want to open.
          </p>
        </div>

        {error && <Alert variant="error">{error}</Alert>}

        <form onSubmit={handleSubmit} className="flex flex-col gap-4">
          <fieldset className="flex flex-col gap-2">
            <legend className="font-label text-label-sm text-light-on-surface-variant mb-1">
              Workspace Role
            </legend>
            {STAFF_ROLES.map((item) => {
              const active = selectedRole === item.role;
              return (
                <label
                  key={item.role}
                  className={`flex items-start gap-3 p-3 rounded-md border cursor-pointer transition-colors ${
                    active
                      ? 'border-light-primary bg-light-surface-variant/50'
                      : 'border-light-outline-variant bg-light-surface-container-low hover:border-light-primary/60'
                  }`}
                >
                  <input
                    type="radio"
                    name="staff-role"
                    value={item.role}
                    checked={active}
                    onChange={() => setSelectedRole(item.role)}
                    className="mt-1 accent-light-primary"
                  />
                  <span className="w-8 h-8 rounded bg-light-surface-container-lowest border border-light-outline-variant text-light-primary flex items-center justify-center shrink-0">
                    <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                      {item.icon}
                    </span>
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="font-title text-title-sm text-light-on-surface">{item.title}</p>
                    <p className="font-body text-body-sm text-light-on-surface-variant">{item.desc}</p>
                  </div>
                </label>
              );
            })}
          </fieldset>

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
            {submitting ? 'Signing in...' : `Sign In as ${formatRoleLabel(selectedRole)}`}
          </Button>
          <div className="text-right">
            <Link to="/forgot-password" className="font-label text-label-sm text-light-primary hover:underline">
              Forgot password?
            </Link>
          </div>
        </form>

        <div className="pt-3 border-t border-light-outline-variant flex items-center justify-between text-body-sm text-light-on-surface-variant">
          <span>Attending a workshop?</span>
          <Link to="/login" state={routeState ?? undefined} className="font-label text-light-primary hover:underline">
            Participant Sign In
          </Link>
        </div>
      </div>
    </div>
  );
}
