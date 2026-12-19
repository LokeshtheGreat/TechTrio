export type Role = 'participant' | 'volunteer' | 'organizer' | 'admin';

export type EventStatus = 'draft' | 'published' | 'cancelled' | 'completed';
export type SessionStatus = 'scheduled' | 'ongoing' | 'completed' | 'cancelled';
export type RegistrationStatus = 'confirmed' | 'cancelled';
export type CorrectionType = 'mark_present' | 'mark_absent';
export type CorrectionStatus = 'pending' | 'approved' | 'rejected';
export type InvitationStatus = 'pending' | 'accepted' | 'revoked' | 'expired';

export interface PaginationMeta {
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export interface ApiErrorPayload {
  code: string;
  message: string;
  request_id?: string;
  field_errors?: Record<string, string[]>;
  details?: Record<string, unknown>;
}

export interface UserProfile {
  id: number;
  email: string;
  full_name: string;
  is_active: boolean;
  is_verified?: boolean;
  email_verified_at?: string | null;
  verification_source?: string | null;
  active_roles: Role[];
  active_role: Role | null;
  created_at: string;
  csrf_token?: string;
}

export interface SignupResponse {
  user: UserProfile;
  activation_required: boolean;
  pending_invitation_role?: Role | null;
  message: string;
}

export interface ActivateInvitationOutcome {
  status: 'accepted' | 'error';
  target_role?: Role;
  code?: string;
  message?: string;
  active_roles?: Role[];
}

export interface ActivateAccountResponse {
  activated: boolean;
  email: string;
  message: string;
  user?: UserProfile;
  csrf_token?: string;
  invitation?: ActivateInvitationOutcome | null;
}

export interface RoleAssignment {
  id: number;
  role: Role;
  is_active: boolean;
  assigned_at: string;
  assigned_by: number | null;
}

export interface SessionSummary {
  id: number;
  event_id: number;
  title: string;
  description: string | null;
  venue: string | null;
  starts_at: string;
  ends_at: string;
  capacity: number;
  cancellation_deadline: string;
  status: SessionStatus;
  confirmed_registrations: number;
  remaining_capacity: number;
  active_checkins: number;
  created_at: string;
}

export interface EventWithSessions {
  id: number;
  organizer_id: number;
  title: string;
  description: string | null;
  status: EventStatus;
  created_at: string;
  sessions: SessionSummary[];
}

export interface IssuedCheckinToken {
  id: number;
  token: string;
  issued_at: string;
  expires_at: string;
  registration_id?: number;
  registration_code?: string;
}

export interface TokenMetadata {
  id: number;
  status: 'active' | 'used' | 'revoked' | 'expired';
  issued_at: string;
  expires_at: string;
  used_at: string | null;
  revoked_at: string | null;
}

export interface RegistrationResponse {
  id: number;
  registration_code: string;
  participant_id: number;
  session_id: number;
  session_title: string;
  event_id: number;
  starts_at: string;
  ends_at: string;
  cancellation_deadline: string;
  status: RegistrationStatus;
  registered_at: string;
  cancelled_at: string | null;
  checked_in: boolean;
  has_pending_correction: boolean;
  checkin_token?: IssuedCheckinToken;
  latest_token_metadata?: TokenMetadata | null;
}

export interface AttendanceHistoryItem {
  checkin_id: number;
  registration_id: number;
  registration_code: string;
  session_id: number;
  session_title: string;
  source: 'volunteer_scan' | 'correction';
  is_active: boolean;
  checked_in_at: string;
}

export interface RoleInvitationPreview {
  email: string;
  target_role: 'organizer' | 'volunteer';
  inviter_name: string;
  invited_by_role: 'admin' | 'organizer';
  expires_at: string;
  has_existing_account: boolean;
  account_verified: boolean;
  requires_signup: boolean;
  requires_activation: boolean;
  next_step: 'accept' | 'signin' | 'activate' | 'signup';
}

export interface VolunteerAssignedSession {
  assignment_id: number;
  session_id: number;
  event_id: number;
  event_title: string;
  session_title: string;
  venue: string | null;
  starts_at: string;
  ends_at: string;
  capacity: number;
  confirmed_registrations: number;
  remaining_capacity: number;
  active_checkins: number;
  status: SessionStatus;
  assigned_at: string;
}

export interface VolunteerEligibleParticipant {
  registration_id: number;
  registration_code: string;
  participant_id: number;
  full_name: string;
  email: string;
  checked_in: boolean;
  active_checkin_id: number | null;
  has_pending_correction: boolean;
}

export interface CheckinResult {
  checkin_id: number;
  registration_id: number;
  registration_code: string;
  session_id: number;
  participant_id: number;
  source: 'volunteer_scan' | 'correction';
  is_active: boolean;
  checked_in_at: string;
}

export interface CorrectionRecord {
  id: number;
  registration_id: number;
  target_checkin_id: number | null;
  correction_type: CorrectionType;
  reason: string;
  requested_by: number;
  status: CorrectionStatus;
  is_direct: boolean;
  reviewed_by: number | null;
  requested_at: string;
  reviewed_at: string | null;
  review_note: string | null;
  registration_code?: string | null;
  event_id?: number | null;
  event_title?: string | null;
  session_id?: number | null;
  session_title?: string | null;
  participant_name?: string | null;
  requester_name?: string | null;
}

export interface OrganizerRegistrationRow {
  registration_id: number;
  registration_code: string;
  participant_id: number;
  full_name: string;
  email: string;
  status: RegistrationStatus;
  registered_at: string;
  cancelled_at: string | null;
  checked_in: boolean;
  active_checkin_id: number | null;
  checkin_source: 'volunteer_scan' | 'correction' | null;
  checked_in_at: string | null;
  has_pending_correction: boolean;
}

export interface SessionRosterResponse {
  session_id: number;
  session_title: string;
  capacity: number;
  cancellation_deadline: string;
  confirmed_registrations: number;
  remaining_capacity: number;
  active_checkins: number;
  registrations: OrganizerRegistrationRow[];
  pagination: PaginationMeta;
}

export interface OrganizerRegistrationDetail {
  registration_id: number;
  registration_code: string;
  status: RegistrationStatus;
  registered_at: string;
  cancelled_at: string | null;
  participant: {
    id: number;
    full_name: string;
    email: string;
  };
  event: {
    id: number;
    title: string;
  };
  session: {
    id: number;
    title: string;
    venue: string | null;
    starts_at: string;
    ends_at: string;
    cancellation_deadline: string;
  };
  checked_in: boolean;
  active_checkin: {
    checkin_id: number;
    source: 'volunteer_scan' | 'correction';
    checked_in_at: string;
    checked_in_by: number;
    checked_in_by_name: string | null;
    is_active: boolean;
  } | null;
  has_pending_correction: boolean;
  pending_correction_id: number | null;
  latest_token_metadata: TokenMetadata | null;
}

export interface OrganizerVolunteerDirectoryItem {
  id: number;
  full_name: string;
  email: string;
  is_active: boolean;
  role_assigned_at: string;
}

export interface OrganizerInvitationItem {
  id: number;
  email: string;
  invited_by: number;
  status: InvitationStatus;
  expires_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
  last_resent_at?: string | null;
  created_at: string;
  email_accepted?: boolean;
  email_delivery_status?: string;
}

export interface SessionVolunteerAssignment {
  id: number;
  volunteer_id: number;
  volunteer_name: string;
  volunteer_email: string;
  volunteer_account_active: boolean;
  session_id: number;
  assigned_by: number;
  is_active: boolean;
  assigned_at: string;
  revoked_at: string | null;
}

export interface AuditLogEntry {
  id: number;
  actor_user_id: number | null;
  actor_role: string | null;
  action: string;
  entity_type: string;
  entity_id: number | null;
  result: 'accepted' | 'rejected';
  reason_code: string | null;
  old_state: Record<string, unknown> | null;
  new_state: Record<string, unknown> | null;
  created_at: string;
}

export interface EventStatsSessionItem {
  session_id: number;
  title: string;
  venue: string | null;
  starts_at: string;
  ends_at: string;
  capacity: number;
  confirmed_registrations: number;
  remaining_capacity: number;
  active_checkins: number;
  status: SessionStatus;
}

export interface EventStatsSnapshot {
  scope: 'participant' | 'volunteer' | 'organizer' | 'admin';
  event_id?: number;
  event_status?: EventStatus;
  active_volunteer_assignments_count?: number;
  latest_outbox_id: number;
  snapshot_at: string;
  sessions?: EventStatsSessionItem[];
  registrations?: RegistrationResponse[];
  session_id?: number;
  session_status?: SessionStatus;
  capacity?: number;
  confirmed_registrations?: number;
  active_checkins?: number;
  pending_corrections?: number;
}

export interface AdminEventItem extends EventWithSessions {
  organizer_name?: string | null;
  organizer_email?: string | null;
}

export interface AdminSessionItem extends SessionSummary {
  event_title: string;
  event_status: EventStatus;
  organizer_id: number;
  organizer_name?: string | null;
}

export interface AdminRoleInvitationItem {
  id: number;
  email: string;
  target_role: 'organizer' | 'volunteer';
  invited_by: number;
  invited_by_role: 'admin' | 'organizer';
  inviter_name: string;
  status: InvitationStatus;
  expires_at: string;
  accepted_user_id: number | null;
  accepted_at: string | null;
  revoked_at: string | null;
  resent_count: number;
  last_resent_at: string | null;
  created_at: string;
  email_accepted?: boolean;
  email_delivery_status?: string;
}

export interface AdminUserSummary {
  id: number;
  email: string;
  full_name: string;
  is_active: boolean;
  is_verified: boolean;
  verification_source: string | null;
  account_status: 'active' | 'suspended' | 'pending_activation';
  email_verified_at: string | null;
  suspended_at: string | null;
  active_roles: Role[];
  created_at: string;
}

export interface AdminRegistrationRow extends OrganizerRegistrationRow {
  event_id: number;
  event_title: string;
  session_id: number;
  session_title: string;
}

export interface AdminCheckinItem {
  id: number;
  registration_id: number;
  registration_code: string;
  registration_status: RegistrationStatus;
  event_id: number;
  event_title: string;
  session_id: number;
  session_title: string;
  participant_id: number;
  participant_name: string;
  participant_email: string;
  checked_in_by: number;
  checked_in_by_name: string | null;
  source: 'volunteer_scan' | 'correction';
  is_active: boolean;
  checked_in_at: string;
  created_by_correction_id: number | null;
  reversed_by_correction_id: number | null;
}

export interface AdminUserRoleHistoryItem {
  id: number;
  role: Role;
  is_active: boolean;
  assigned_at: string;
  assigned_by: number | null;
  revoked_at: string | null;
}

export interface AdminUserDetail extends AdminUserSummary {
  updated_at: string;
  role_history: AdminUserRoleHistoryItem[];
  invitations: {
    id: number;
    target_role: 'organizer' | 'volunteer';
    invited_by: number;
    invited_by_role: 'admin' | 'organizer';
    status: InvitationStatus;
    created_at: string;
    accepted_at: string | null;
    revoked_at: string | null;
  }[];
  confirmed_registrations_count: number;
  active_volunteer_assignments_count: number;
  recent_audit_logs: AuditLogEntry[];
}
