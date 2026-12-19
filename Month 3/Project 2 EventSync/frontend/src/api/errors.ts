import type { ApiErrorPayload } from './types';

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId?: string;
  readonly fieldErrors?: Record<string, string[]>;
  readonly details?: Record<string, unknown>;

  constructor(status: number, payload: ApiErrorPayload) {
    super(payload.message || 'Something went wrong. Please try again.');
    this.name = 'ApiError';
    this.status = status;
    this.code = payload.code || 'INTERNAL_ERROR';
    this.requestId = payload.request_id;
    this.fieldErrors = payload.field_errors;
    this.details = payload.details;
  }
}

const FRIENDLY_ERROR_MESSAGES: Record<string, string> = {
  UNAUTHORIZED: 'Please sign in to continue.',
  INVALID_CREDENTIALS: 'Incorrect email or password.',
  EMAIL_ALREADY_EXISTS: 'An account with this email already exists.',
  FORBIDDEN: 'You do not have permission to perform this action.',
  ROLE_NOT_ACTIVE: 'Your account does not have permission for the selected workspace.',
  ACCOUNT_NOT_ACTIVATED:
    'Please verify your email address using the activation link sent to your inbox before signing in.',
  INVALID_ACTIVATION_TOKEN: 'This email verification link is invalid or is no longer active.',
  ACTIVATION_TOKEN_ALREADY_USED: 'This email verification link has already been used. You can sign in now.',
  ACTIVATION_TOKEN_REVOKED:
    'This verification link is no longer valid because a newer email was sent. Open your most recent email instead.',
  ACTIVATION_TOKEN_EXPIRED: 'This email verification link has expired. Request a new verification email below.',
  ACCOUNT_ALREADY_VERIFIED: 'Your email address is already verified. Sign in to continue.',
  ACCOUNT_INACTIVE: 'Your account has been suspended. Contact an EventSync administrator for assistance.',
  CANNOT_DEACTIVATE_SELF: 'You cannot suspend your own account while signed in.',
  CANNOT_SUSPEND_SELF: 'You cannot suspend your own account while signed in.',
  CANNOT_SUSPEND_LAST_ADMIN: 'The last active administrator account cannot be suspended.',
  CANNOT_REVOKE_LAST_ADMIN: 'The last active administrator role cannot be removed.',
  CANNOT_REVOKE_SELF_ADMIN: 'You cannot remove your own administrator role while signed in.',
  USER_NOT_FOUND: 'User account not found.',
  ROLE_NOT_FOUND: 'That role assignment was not found.',
  CSRF_INVALID: 'Your session expired. Please try your action again.',
  VALIDATION_ERROR: 'Please review the information you entered and try again.',
  INTERNAL_ERROR: 'Something went wrong on our end. Please try again in a moment.',
  HTTP_ERROR: 'Something went wrong while saving your request. Please try again.',
  EVENT_NOT_FOUND: 'Event not found.',
  SESSION_NOT_FOUND: 'Session not found.',
  REGISTRATION_NOT_FOUND: 'Registration not found.',
  SESSION_FULL: 'This workshop session is now full.',
  TIME_CONFLICT: 'You are already registered for another session during this time.',
  DUPLICATE_REGISTRATION: 'You are already registered for this session.',
  EVENT_NOT_PUBLISHED: 'This event is not open for registration right now.',
  EVENT_CANCELLED: 'This event has been cancelled.',
  SESSION_NOT_OPEN: 'This session is no longer open for registration.',
  SESSION_CLOSED: 'This session is closed.',
  CANCELLATION_CUTOFF_PASSED: 'The cancellation deadline has already passed for this session.',
  CANCELLATION_BLOCKED_ACTIVE_CHECKIN:
    'You have already checked in to this session. Please ask a volunteer or organizer if your attendance record needs an update.',
  CANCELLATION_BLOCKED_PENDING_CORRECTION:
    'Your attendance is currently being reviewed by an organizer, so this registration cannot be cancelled right now.',
  REGISTRATION_ALREADY_CANCELLED: 'This registration has already been cancelled.',
  REGISTRATION_CANCELLED: 'This registration has been cancelled.',
  REGISTRATION_NOT_CONFIRMED: 'This action requires a confirmed registration.',
  ALREADY_CHECKED_IN: 'This participant is already checked in.',
  DUPLICATE_CHECKIN: 'This participant has already been checked in for this session.',
  TOKEN_EXPIRED: 'This check-in code has expired. Ask the participant to generate a new code.',
  TOKEN_ALREADY_USED: 'This check-in code has already been used.',
  TOKEN_REVOKED: 'This check-in code is no longer valid. Ask the participant to generate a fresh code.',
  INVALID_TOKEN: 'Check-in code not recognized. Verify the code and try again.',
  CHECKIN_WINDOW_NOT_OPEN: 'Check-in has not opened yet for this session.',
  CHECKIN_WINDOW_CLOSED: 'Check-in has closed for this session.',
  VOLUNTEER_NOT_ASSIGNED: 'You are not assigned as a volunteer for this session.',
  VOLUNTEER_NOT_FOUND: 'Volunteer account was not found or is inactive.',
  INVALID_VOLUNTEER_ROLE: 'This user does not have active volunteer access.',
  ALREADY_ASSIGNED: 'This volunteer is already assigned to the session.',
  ASSIGNMENT_NOT_FOUND: 'Active volunteer assignment not found.',
  PENDING_CORRECTION_EXISTS: 'An attendance correction request is already pending for this participant.',
  CORRECTION_WINDOW_CLOSED: 'The window for attendance corrections on this session has closed.',
  CORRECTION_NO_LONGER_APPLICABLE:
    'This participant’s attendance changed while the request was pending. Please refresh to see their current status.',
  CAPACITY_REDUCTION_REJECTED:
    'Capacity cannot be lower than the number of participants already registered.',
  ACTIVE_SESSIONS_EXIST: 'Cancel or complete all active sessions before cancelling this event.',
  ALREADY_VOLUNTEER: 'This user already has volunteer access.',
  ROLE_ALREADY_ACTIVE: 'Your account already holds this role.',
  INVITATION_ALREADY_PENDING: 'A pending invitation has already been sent to this email address.',
  INVITATION_NOT_PENDING: 'This invitation can no longer be modified.',
  INVITATION_NOT_RESENDABLE: 'This invitation has already been completed or cancelled and cannot be resent.',
  INVITATION_NOT_FOUND: 'This invitation could not be found.',
  INVITATION_NOT_ACTIVE: 'This invitation is no longer active.',
  EXISTING_ACCOUNT_VERIFICATION_REQUIRED:
    'An account already exists for this email. Sign in first to accept this invitation.',
  SIGNUP_AND_ACTIVATION_REQUIRED:
    'Create and verify a Participant account using the invited email address before accepting this invitation.',
  EMAIL_MISMATCH:
    'You are signed in with a different email address. Sign out and sign in with the invited email address to continue.',
  INVALID_INVITATION_TOKEN: 'This invitation link is invalid.',
  INVITATION_EXPIRED: 'This invitation has expired. Ask the person who invited you to send a new invitation.',
  INVITATION_REVOKED: 'This invitation has been cancelled and is no longer valid.',
  INVITATION_ALREADY_ACCEPTED: 'This invitation has already been accepted.',
  INVITER_UNAUTHORIZED: 'This invitation is no longer active because the sender no longer has permission to invite this role.',
  INVALID_RESET_TOKEN: 'This password reset link is invalid.',
  RESET_TOKEN_ALREADY_USED: 'This password reset link has already been used.',
  RESET_TOKEN_REVOKED: 'This password reset link is no longer valid because a newer reset email was sent.',
  RESET_TOKEN_EXPIRED: 'This password reset link has expired. Request a new reset email.',
};

function isLikelyTechnicalMessage(msg: string): boolean {
  return /(traceback|sql|postgres|psycopg|sqlalchemy|exception|http \d{3}|constraint|foreign key|payload|schema|endpoint|api )/i.test(
    msg,
  );
}

export function formatReasonCodeLabel(code: string | null | undefined): string {
  if (!code) return '';
  return FRIENDLY_ERROR_MESSAGES[code] ?? code.toLowerCase().replace(/_/g, ' ');
}

export function formatApiErrorMessage(err: unknown, fallback = 'Something went wrong. Please try again.'): string {
  if (err instanceof ApiError) {
    if (FRIENDLY_ERROR_MESSAGES[err.code]) {
      return FRIENDLY_ERROR_MESSAGES[err.code];
    }
    if (err.fieldErrors) {
      const firstFieldErr = Object.values(err.fieldErrors).flat()[0];
      if (firstFieldErr && !isLikelyTechnicalMessage(firstFieldErr)) {
        return firstFieldErr;
      }
    }
    if (err.message && !isLikelyTechnicalMessage(err.message)) {
      return err.message;
    }
    return fallback;
  }
  if (err instanceof TypeError) {
    return 'Unable to connect right now. Check your internet connection and try again.';
  }
  if (err instanceof Error && err.message && !isLikelyTechnicalMessage(err.message)) {
    return err.message;
  }
  return fallback;
}
