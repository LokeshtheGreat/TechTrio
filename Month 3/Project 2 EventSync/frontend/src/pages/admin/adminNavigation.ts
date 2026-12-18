export interface AdminNavItem {
  id: string;
  to: string;
  label: string;
  icon: string;
  /** Distinguishes completed Foundation/Stage 3 dashboard from queued Admin Console modules in code. */
  implemented: boolean;
  pageTitle: string;
  pageDescription: string;
}

export interface AdminNavGroup {
  id: 'overview' | 'operations' | 'administration' | 'account';
  label: string;
  items: AdminNavItem[];
}

export const ADMIN_NAV_GROUPS: AdminNavGroup[] = [
  {
    id: 'overview',
    label: 'Overview',
    items: [
      {
        id: 'dashboard',
        to: '/admin/dashboard',
        label: 'Dashboard',
        icon: 'dashboard',
        implemented: true,
        pageTitle: 'Platform Overview',
        pageDescription: 'Platform-wide summary of events, sessions, registrations, attendance, and administrative queues.',
      },
    ],
  },
  {
    id: 'operations',
    label: 'Operations',
    items: [
      {
        id: 'events',
        to: '/admin/events',
        label: 'Events',
        icon: 'event',
        implemented: true,
        pageTitle: 'Events',
        pageDescription: 'Create, publish, update, and monitor events hosted across the platform.',
      },
      {
        id: 'sessions',
        to: '/admin/sessions',
        label: 'Sessions',
        icon: 'schedule',
        implemented: true,
        pageTitle: 'Sessions',
        pageDescription: 'Manage workshop schedules, venues, cancellation cutoffs, and capacities.',
      },
      {
        id: 'registrations',
        to: '/admin/registrations',
        label: 'Participants & Registrations',
        icon: 'group',
        implemented: true,
        pageTitle: 'Participants & Registrations',
        pageDescription: 'Inspect confirmed and cancelled participant registrations across events and sessions.',
      },
      {
        id: 'volunteers',
        to: '/admin/volunteers',
        label: 'Volunteers & Assignments',
        icon: 'badge',
        implemented: true,
        pageTitle: 'Volunteers & Assignments',
        pageDescription: 'Review active Volunteer Checkers and manage session-specific assignments.',
      },
      {
        id: 'checkins',
        to: '/admin/checkins',
        label: 'Attendance & Check-ins',
        icon: 'fact_check',
        implemented: true,
        pageTitle: 'Attendance & Check-ins',
        pageDescription: 'Inspect participant check-in activity and attendance status across all sessions.',
      },
      {
        id: 'corrections',
        to: '/admin/corrections',
        label: 'Attendance Corrections',
        icon: 'rule',
        implemented: true,
        pageTitle: 'Attendance Corrections',
        pageDescription: 'Review pending volunteer correction requests and apply authorized attendance adjustments.',
      },
    ],
  },
  {
    id: 'administration',
    label: 'Administration',
    items: [
      {
        id: 'users',
        to: '/admin/users',
        label: 'Users & Roles',
        icon: 'manage_accounts',
        implemented: true,
        pageTitle: 'Users & Roles',
        pageDescription: 'Inspect user accounts, account lifecycle status, and active role permissions.',
      },
      {
        id: 'invitations',
        to: '/admin/invitations',
        label: 'Invitations',
        icon: 'mail',
        implemented: true,
        pageTitle: 'Invitations',
        pageDescription: 'Send, resend, track, and revoke Organizer and Volunteer Checker role invitations.',
      },
      {
        id: 'audit-logs',
        to: '/admin/audit-logs',
        label: 'Audit Log',
        icon: 'history',
        implemented: true,
        pageTitle: 'Audit Log',
        pageDescription: 'Review platform-wide accepted and rejected activity history across all actors and resources.',
      },
    ],
  },
  {
    id: 'account',
    label: 'Account',
    items: [
      {
        id: 'profile',
        to: '/admin/profile',
        label: 'Profile & Account Settings',
        icon: 'account_circle',
        implemented: true,
        pageTitle: 'Profile & Account Settings',
        pageDescription: 'View your administrator identity, verification status, and active session details.',
      },
    ],
  },
];

export const ADMIN_NAV_ITEMS: AdminNavItem[] = ADMIN_NAV_GROUPS.flatMap((group) => group.items);
