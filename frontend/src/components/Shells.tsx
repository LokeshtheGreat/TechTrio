import React, { useEffect, useRef, useState } from 'react';
import { Link, NavLink, useNavigate } from 'react-router-dom';
import { roleHomePath, useAuth } from '../auth/AuthContext';
import type { Role } from '../api/types';
import { ADMIN_NAV_GROUPS } from '../pages/admin/adminNavigation';
import { formatRoleLabel } from '../utils/labels';
import { Badge, Button } from './ui';

interface NavItem {
  to: string;
  label: string;
  icon: string;
  badgeCount?: number;
  statusHint?: string;
}

interface NavGroup {
  id: string;
  label: string;
  items: NavItem[];
}

function RoleSwitcherDropdown() {
  const { user, switchRole } = useAuth();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);

  if (!user || user.active_roles.length <= 1) return null;

  return (
    <div className="flex items-center gap-1.5">
      <label htmlFor="active-role-switcher" className="sr-only">
        Active Role
      </label>
      <select
        id="active-role-switcher"
        disabled={busy}
        value={user.active_role ?? ''}
        onChange={async (e) => {
          const targetRole = e.target.value as Role;
          if (!targetRole || targetRole === user.active_role) return;
          setBusy(true);
          try {
            const updated = await switchRole(targetRole);
            navigate(roleHomePath(updated.active_role));
          } finally {
            setBusy(false);
          }
        }}
        className="rounded border border-light-outline-variant bg-light-surface-container-low px-2.5 py-1.5 font-label text-label-sm text-light-on-surface focus:border-light-primary focus:ring-1 focus:ring-light-primary"
      >
        {user.active_roles.map((r) => (
          <option key={r} value={r}>
            View as: {formatRoleLabel(r)}
          </option>
        ))}
      </select>
    </div>
  );
}

export function PublicShell({ children }: { children: React.ReactNode }) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();

  return (
    <div className="min-h-screen bg-light-surface text-light-on-surface flex flex-col">
      <header className="bg-light-surface-container-lowest border-b border-light-outline-variant sticky top-0 z-20">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-4">
          <div className="flex items-center gap-6">
            <Link to="/events" className="flex items-center gap-2 text-light-on-surface">
              <span className="w-8 h-8 rounded bg-light-primary text-light-on-primary flex items-center justify-center">
                <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                  sync_alt
                </span>
              </span>
              <span className="font-headline text-headline-md tracking-tight">EventSync</span>
            </Link>
            <nav aria-label="Public navigation" className="hidden md:flex items-center gap-1">
              <NavLink
                to="/events"
                className={({ isActive }) =>
                  `px-3 py-1.5 rounded font-label text-label-lg ${
                    isActive
                      ? 'bg-light-surface-variant text-light-primary'
                      : 'text-light-on-surface-variant hover:bg-light-surface-container-low'
                  }`
                }
              >
                Discover Events
              </NavLink>
            </nav>
          </div>

          <div className="flex items-center gap-2">
            {user ? (
              <>
                <RoleSwitcherDropdown />
                <Link
                  to={roleHomePath(user.active_role)}
                  className="inline-flex items-center justify-center px-3.5 py-1.5 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
                >
                  My Workspace
                </Link>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={async () => {
                    await logout();
                    navigate('/events');
                  }}
                >
                  Sign Out
                </Button>
              </>
            ) : (
              <>
                <Link
                  to="/login"
                  className="inline-flex items-center justify-center px-3 py-1.5 rounded bg-light-surface-container-lowest text-light-on-surface border border-light-outline-variant hover:bg-light-surface-container-low font-label text-label-lg"
                >
                  Sign In
                </Link>
                <Link
                  to="/signup"
                  className="inline-flex items-center justify-center px-3.5 py-1.5 rounded bg-light-primary text-light-on-primary hover:bg-light-primary-container font-label text-label-lg"
                >
                  Create Account
                </Link>
              </>
            )}
          </div>
        </div>
      </header>
      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 py-6 flex flex-col gap-6">{children}</main>
    </div>
  );
}

function SidebarWorkspaceShell({
  consoleTitle,
  navItems,
  navGroups,
  headerLeft,
  headerRight,
  children,
}: {
  consoleTitle: string;
  navItems?: NavItem[];
  navGroups?: NavGroup[];
  headerLeft?: React.ReactNode;
  headerRight?: React.ReactNode;
  children: React.ReactNode;
}) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const menuButtonRef = useRef<HTMLButtonElement | null>(null);
  const closeDrawerRef = useRef<HTMLButtonElement | null>(null);
  const wasOpenRef = useRef(false);

  useEffect(() => {
    if (mobileMenuOpen) {
      wasOpenRef.current = true;
      closeDrawerRef.current?.focus();
    } else if (wasOpenRef.current) {
      wasOpenRef.current = false;
      menuButtonRef.current?.focus();
    }
  }, [mobileMenuOpen]);

  useEffect(() => {
    if (!mobileMenuOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setMobileMenuOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [mobileMenuOpen]);

  const groups: NavGroup[] =
    navGroups ?? (navItems ? [{ id: 'default', label: '', items: navItems }] : []);

  const navContent = (
    <>
      <div className="h-16 px-4 flex items-center gap-2 border-b border-light-outline-variant shrink-0">
        <span className="w-8 h-8 rounded bg-light-primary text-light-on-primary flex items-center justify-center shrink-0">
          <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
            sync_alt
          </span>
        </span>
        <div className="min-w-0">
          <span className="font-headline text-headline-md text-light-on-surface block leading-none">
            EventSync
          </span>
          <span className="font-label text-label-sm text-light-on-surface-variant">{consoleTitle}</span>
        </div>
      </div>

      <nav aria-label={`${consoleTitle} navigation`} className="flex-1 p-3 flex flex-col gap-4 overflow-y-auto">
        {groups.map((group) => (
          <div key={group.id} className="flex flex-col gap-1">
            {group.label && (
              <p className="px-3 pt-1 pb-0.5 font-label text-label-sm uppercase tracking-wider text-light-on-surface-variant">
                {group.label}
              </p>
            )}
            {group.items.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                onClick={() => setMobileMenuOpen(false)}
                className={({ isActive }) =>
                  `flex items-center justify-between gap-2 px-3 py-2 rounded font-label text-label-md transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-light-primary ${
                    isActive
                      ? 'bg-light-surface-variant text-light-primary'
                      : 'text-light-on-surface-variant hover:bg-light-surface-container-low'
                  }`
                }
              >
                <span className="flex items-center gap-2.5 min-w-0">
                  <span className="material-symbols-outlined text-[18px] shrink-0" aria-hidden="true">
                    {item.icon}
                  </span>
                  <span className="truncate">{item.label}</span>
                </span>
                {typeof item.badgeCount === 'number' && item.badgeCount > 0 ? (
                  <span className="inline-flex items-center justify-center min-w-[20px] h-5 px-1.5 rounded-full bg-warning text-on-warning font-label text-label-sm tabular-nums shrink-0">
                    {item.badgeCount}
                  </span>
                ) : item.statusHint ? (
                  <span className="px-1.5 py-0.5 rounded bg-light-surface-container text-light-on-surface-variant font-label text-[10px] shrink-0">
                    {item.statusHint}
                  </span>
                ) : null}
              </NavLink>
            ))}
          </div>
        ))}
      </nav>

      <div className="p-3 border-t border-light-outline-variant flex flex-col gap-2 shrink-0">
        {user?.active_roles.includes('admin') && user.active_role !== 'admin' && (
          <div className="px-2.5 py-1.5 rounded bg-light-surface-variant/70 border border-light-outline-variant text-label-sm font-label text-light-primary">
            Signed in as Administrator
          </div>
        )}
        <RoleSwitcherDropdown />
        <div className="flex items-center justify-between gap-2">
          <div className="min-w-0">
            <p className="font-label text-label-sm text-light-on-surface truncate">{user?.full_name}</p>
            <p className="font-body text-body-sm text-light-on-surface-variant truncate">{user?.email}</p>
          </div>
          <button
            type="button"
            aria-label="Sign out"
            title="Sign out"
            onClick={async () => {
              await logout();
              navigate(user?.active_role === 'participant' ? '/login' : '/staff/login');
            }}
            className="p-1.5 rounded hover:bg-light-surface-container-low text-light-on-surface-variant cursor-pointer shrink-0"
          >
            <span className="material-symbols-outlined text-[18px]">logout</span>
          </button>
        </div>
      </div>
    </>
  );

  return (
    <div className="min-h-screen bg-light-surface text-light-on-surface flex">
      {/* Desktop persistent left sidebar */}
      <aside
        aria-label={consoleTitle}
        className="hidden lg:flex flex-col w-64 shrink-0 bg-light-surface-container-lowest border-r border-light-outline-variant sticky top-0 h-screen"
      >
        {navContent}
      </aside>

      {/* Mobile & tablet navigation drawer */}
      {mobileMenuOpen && (
        <div className="fixed inset-0 z-40 lg:hidden flex">
          <div
            className="fixed inset-0 bg-light-on-surface/40"
            onClick={() => setMobileMenuOpen(false)}
            aria-hidden="true"
          />
          <aside
            role="dialog"
            aria-modal="true"
            aria-label={`${consoleTitle} navigation menu`}
            className="relative z-50 w-72 max-w-[85vw] bg-light-surface-container-lowest border-r border-light-outline-variant flex flex-col h-full"
          >
            <div className="flex justify-end p-2 lg:hidden border-b border-light-outline-variant">
              <button
                ref={closeDrawerRef}
                type="button"
                aria-label="Close navigation menu"
                onClick={() => setMobileMenuOpen(false)}
                className="p-1.5 rounded text-light-on-surface-variant hover:bg-light-surface-container-low"
              >
                <span className="material-symbols-outlined text-[20px]">close</span>
              </button>
            </div>
            {navContent}
          </aside>
        </div>
      )}

      <div className="flex-1 flex flex-col min-w-0">
        <header className="bg-light-surface-container-lowest border-b border-light-outline-variant min-h-16 py-2 px-4 sm:px-6 flex flex-wrap items-center justify-between gap-3 sticky top-0 z-20">
          <div className="flex items-center gap-3 min-w-0">
            <button
              ref={menuButtonRef}
              type="button"
              aria-label="Open navigation menu"
              aria-expanded={mobileMenuOpen}
              onClick={() => setMobileMenuOpen(true)}
              className="lg:hidden p-2 rounded border border-light-outline-variant text-light-on-surface shrink-0"
            >
              <span className="material-symbols-outlined text-[20px]">menu</span>
            </button>
            <span className="font-title text-title-md text-light-on-surface lg:hidden">EventSync</span>
            {headerLeft}
          </div>
          <div className="flex items-center gap-3 flex-wrap justify-end flex-1">{headerRight}</div>
        </header>

        <main className="flex-1 p-4 sm:p-6 max-w-7xl w-full mx-auto flex flex-col gap-6">{children}</main>
      </div>
    </div>
  );
}

export function ParticipantShell({
  headerRight,
  children,
}: {
  headerRight?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <SidebarWorkspaceShell
      consoleTitle="Participant Portal"
      headerRight={headerRight}
      navItems={[
        { to: '/events', label: 'Discover Sessions', icon: 'explore' },
        { to: '/me/registrations', label: 'My Registrations', icon: 'confirmation_number' },
        { to: '/me/attendance', label: 'Attendance History', icon: 'fact_check' },
      ]}
    >
      {children}
    </SidebarWorkspaceShell>
  );
}

export function VolunteerShell({
  headerRight,
  children,
}: {
  headerRight?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <SidebarWorkspaceShell
      consoleTitle="Volunteer Desk"
      headerRight={headerRight}
      navItems={[
        { to: '/volunteer/sessions', label: 'Assigned Sessions', icon: 'assignment_ind' },
        { to: '/volunteer/corrections', label: 'Correction Requests', icon: 'rule' },
        { to: '/events', label: 'Browse Events', icon: 'explore' },
      ]}
    >
      {children}
    </SidebarWorkspaceShell>
  );
}

export function OrganizerShell({
  pendingCorrectionsCount,
  headerRight,
  children,
}: {
  pendingCorrectionsCount?: number;
  headerRight?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <SidebarWorkspaceShell
      consoleTitle="Organizer Console"
      headerRight={headerRight}
      navItems={[
        { to: '/organizer/overview', label: 'Live Overview', icon: 'monitoring' },
        { to: '/organizer/events', label: 'Events', icon: 'event' },
        { to: '/organizer/sessions', label: 'Sessions & Capacity', icon: 'schedule' },
        { to: '/organizer/roster', label: 'Participant Roster', icon: 'group' },
        { to: '/organizer/volunteers', label: 'Volunteers', icon: 'badge' },
        {
          to: '/organizer/corrections',
          label: 'Corrections',
          icon: 'rule',
          badgeCount: pendingCorrectionsCount,
        },
        { to: '/organizer/audit-logs', label: 'Activity History', icon: 'history' },
      ]}
    >
      {children}
    </SidebarWorkspaceShell>
  );
}

export function AdminShell({
  pendingCorrectionsCount,
  headerRight,
  children,
}: {
  pendingCorrectionsCount?: number;
  headerRight?: React.ReactNode;
  children: React.ReactNode;
}) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();

  const navGroups: NavGroup[] = ADMIN_NAV_GROUPS.map((group) => ({
    id: group.id,
    label: group.label,
    items: group.items.map((item) => ({
      to: item.to,
      label: item.label,
      icon: item.icon,
      badgeCount: item.id === 'corrections' ? pendingCorrectionsCount : undefined,
      statusHint: item.implemented ? undefined : 'Soon',
    })),
  }));

  return (
    <SidebarWorkspaceShell
      consoleTitle="Admin Console"
      navGroups={navGroups}
      headerLeft={
        <div className="hidden sm:flex items-center gap-2">
          <Badge variant="info">Administrator Workspace</Badge>
        </div>
      }
      headerRight={
        <div className="flex items-center gap-3 flex-wrap justify-end">
          {headerRight}
          {user && (
            <div className="hidden md:flex items-center gap-2 pl-3 border-l border-light-outline-variant">
              <div className="text-right leading-tight">
                <p className="font-label text-label-sm text-light-on-surface">{user.full_name}</p>
                <p className="font-body text-[11px] text-light-on-surface-variant">{user.email}</p>
              </div>
              <Link
                to="/admin/profile"
                className="p-1.5 rounded border border-light-outline-variant text-light-on-surface-variant hover:bg-light-surface-container-low"
                aria-label="Account profile and settings"
                title="Profile & account settings"
              >
                <span className="material-symbols-outlined text-[18px]">account_circle</span>
              </Link>
              <Button
                variant="secondary"
                size="sm"
                onClick={async () => {
                  await logout();
                  navigate('/staff/login');
                }}
              >
                Sign Out
              </Button>
            </div>
          )}
        </div>
      }
    >
      {children}
    </SidebarWorkspaceShell>
  );
}
