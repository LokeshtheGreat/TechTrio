import type {
  CorrectionType,
  EventStatus,
  InvitationStatus,
  RegistrationStatus,
  Role,
  SessionStatus,
} from '../api/types';

export function formatRoleLabel(role: Role | string | null | undefined): string {
  if (role === 'admin') return 'Administrator';
  if (role === 'participant') return 'Participant';
  if (role === 'volunteer') return 'Volunteer Checker';
  if (role === 'organizer') return 'Organizer';
  return 'Guest';
}

export function formatEventStatus(status: EventStatus | string): string {
  switch (status) {
    case 'draft':
      return 'Draft';
    case 'published':
      return 'Published';
    case 'completed':
      return 'Completed';
    case 'cancelled':
      return 'Cancelled';
    default:
      return status;
  }
}

export function formatSessionStatus(status: SessionStatus | string, publicView = false): string {
  switch (status) {
    case 'scheduled':
      return publicView ? 'Open' : 'Scheduled';
    case 'ongoing':
      return 'In Progress';
    case 'completed':
      return 'Completed';
    case 'cancelled':
      return 'Cancelled';
    default:
      return status;
  }
}

export function formatRegistrationStatus(status: RegistrationStatus | string): string {
  if (status === 'confirmed') return 'Confirmed';
  if (status === 'cancelled') return 'Cancelled';
  return status;
}

export function formatInvitationStatus(status: InvitationStatus | string): string {
  switch (status) {
    case 'pending':
      return 'Pending';
    case 'accepted':
      return 'Accepted';
    case 'expired':
      return 'Expired';
    case 'revoked':
      return 'Revoked';
    default:
      return status;
  }
}

export function formatCorrectionType(type: CorrectionType | string): string {
  if (type === 'mark_present') return 'Mark Present';
  if (type === 'mark_absent') return 'Mark Absent';
  return type;
}

export function formatCheckinSource(source: string | null | undefined): string {
  if (source === 'volunteer_scan') return 'Volunteer Check-In';
  if (source === 'correction') return 'Attendance Correction';
  return 'Checked In';
}

export function formatTokenStatus(status: string): string {
  switch (status) {
    case 'active':
      return 'Active';
    case 'used':
      return 'Used';
    case 'revoked':
      return 'Replaced or Cancelled';
    case 'expired':
      return 'Expired';
    default:
      return status;
  }
}

export function formatAuditEntityType(entityType: string): string {
  switch (entityType) {
    case 'event':
      return 'Event';
    case 'session':
      return 'Session';
    case 'registration':
      return 'Registration';
    case 'checkin':
      return 'Check-In';
    case 'checkin_token':
      return 'Check-In Code';
    case 'correction_request':
      return 'Attendance Correction';
    case 'volunteer_assignment':
      return 'Volunteer Assignment';
    case 'volunteer_invitation':
    case 'role_invitation':
      return 'Invitation';
    case 'account_activation_token':
      return 'Email Verification';
    case 'user':
      return 'User Account';
    case 'user_role':
      return 'Account Role';
    default:
      return entityType.replace(/_/g, ' ');
  }
}

export function formatAuditAction(action: string): string {
  const known: Record<string, string> = {
    PARTICIPANT_SIGNUP: 'Participant Account Created',
    AUTH_LOGIN: 'Account Sign-In',
    AUTH_LOGOUT: 'Account Sign-Out',
    AUTH_SWITCH_ROLE: 'Switched Workspace Role',
    EVENT_CREATE: 'Event Created',
    EVENT_UPDATE: 'Event Updated',
    SESSION_CREATE: 'Session Created',
    SESSION_UPDATE: 'Session Updated',
    SESSION_CAPACITY_UPDATE: 'Session Capacity Updated',
    REGISTRATION_CREATE: 'Session Registration Confirmed',
    REGISTRATION_CANCEL: 'Registration Cancelled',
    CHECKIN_TOKEN_REFRESH: 'Check-In Code Generated',
    CHECKIN_EXECUTE: 'Participant Checked In',
    VOLUNTEER_INVITE: 'Volunteer Invited',
    VOLUNTEER_INVITE_REVOKE: 'Volunteer Invitation Revoked',
    VOLUNTEER_INVITE_ACCEPT: 'Volunteer Invitation Accepted',
    ROLE_INVITE_CREATE: 'Invitation Sent',
    ROLE_INVITE_RESEND: 'Invitation Resent',
    ROLE_INVITE_REVOKE: 'Invitation Cancelled',
    ROLE_INVITE_ACCEPT: 'Invitation Accepted',
    ACCOUNT_ACTIVATE: 'Account Email Verified',
    ACTIVATION_RESEND: 'Verification Email Resent',
    ADMIN_BOOTSTRAP: 'Administrator Provisioned',
    VOLUNTEER_ASSIGN: 'Volunteer Assigned to Session',
    VOLUNTEER_ASSIGNMENT_REVOKE: 'Volunteer Assignment Revoked',
    CORRECTION_REQUEST_CREATE: 'Correction Requested',
    CORRECTION_APPROVE: 'Correction Approved',
    CORRECTION_REJECT: 'Correction Rejected',
    CORRECTION_DIRECT: 'Direct Attendance Correction',
    USER_DEACTIVATE: 'User Account Deactivated',
    USER_SUSPEND: 'User Account Suspended',
    USER_REACTIVATE: 'User Account Reactivated',
    USER_ROLE_REVOKE: 'Account Role Removed',
  };
  if (known[action]) return known[action];
  return action
    .split(/[._]/)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1).toLowerCase())
    .join(' ');
}

export function formatAuditFieldKey(key: string): string {
  return key
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}
