# EventSync API Guide

Base prefix: `/api/v1` (all timestamps are ISO-8601 UTC / timezone-aware).

## 1. Authentication & Identity
- `GET /api/v1/auth/csrf` — Returns `{ "csrf_token": "..." }` and sets the session cookie. Call before the first `POST`/`PATCH` request.
- `POST /api/v1/auth/signup` — Public participant signup. Creates an unverified `users` + active `participant` role record, dispatches a hashed single-use activation email (`/activate?token=...`), and returns `201` with `activation_required: true` (does **not** open a session prior to email activation).
- `POST /api/v1/auth/activate` — Validates and atomically consumes an activation token (`{ "token": "..." }`) to verify the Participant account. Never reactivates suspended accounts.
- `POST /api/v1/auth/resend-activation` — Cooldown-throttled verification email resend returning a non-enumerating response.
- `POST /api/v1/auth/login` — Shared-identity login (`{ email, password, requested_role? }`) across `participant`, `volunteer`, `organizer`, and `admin`. Validates `is_active`, `email_verified_at`, and server-side `requested_role` ownership (`403 ROLE_NOT_ACTIVE`).
- `POST /api/v1/auth/logout` — Terminates server session.
- `GET /api/v1/auth/me` — Returns current user profile, `is_verified`, `active_roles`, `active_role`, `is_active`, and `csrf_token`.
- `GET /api/v1/auth/roles` — Returns detailed `user_roles` rows for the current user.
- `POST /api/v1/auth/switch-role` — Switches UI `active_role` after verifying the role is active in PostgreSQL.

## 1B. Unified Role Invitations
- `GET /api/v1/invitations/preview` *(Public query `?token=`)* — Non-mutating validation of an Organizer or Volunteer Checker invitation link returning `{ email, target_role, inviter_name, invited_by_role, expires_at, has_existing_account, account_verified, requires_signup, requires_activation, next_step }`. Rejects mismatched signed-in callers (`403 EMAIL_MISMATCH`) without disclosing details.
- `POST /api/v1/invitations/accept` *(Authenticated matching verified account)* — Accepts `{ "token": "..." }` and adds `organizer` or `volunteer` to the existing verified user without duplicate accounts or automatic session assignments.

## 2. Participant Operations
- `GET /api/v1/events` *(Public)* — Lists published events and their sessions with `confirmed_registrations`, `remaining_capacity`, and `active_checkins`. Supports `?q=&page=&page_size=`.
- `GET /api/v1/sessions/{session_id}` *(Public)* — Detailed availability for one published session.
- `POST /api/v1/sessions/{session_id}/registrations` — Registers the participant for an individual session. Enforces `[starts_at, ends_at)` overlap detection (back-to-back allowed), capacity, and duplicate prevention. Returns `registration_code` and initial short-lived `checkin_token.token`.
- `GET /api/v1/me/registrations` — Lists the user's confirmed and cancelled registrations.
- `GET /api/v1/me/registrations/{registration_id}` — Detailed view of one registration including latest token metadata (never returns raw token after initial issuance/refresh).
- `POST /api/v1/me/registrations/{registration_id}/cancel` — Cancels a confirmed registration before `cancellation_deadline` if no pending correction and no active check-in exist. Revokes unused tokens and frees the seat. Re-registering later creates a new registration row.
- `POST /api/v1/me/registrations/{registration_id}/token` — Rotates/refreshes a new short-lived check-in token (superseding prior unused tokens).
- `GET /api/v1/me/attendance` — Lists the participant's historical check-in records (`is_active` shows whether a check-in is currently valid or reversed).

## 3. Volunteer Checker Operations
- `GET /api/v1/volunteer/invitations/preview` *(Volunteer-only compatibility path; query `?token=`)* — Non-mutating validation restricted to Volunteer Checker invitations.
- `POST /api/v1/volunteer/invitations/accept` *(Volunteer-only compatibility path; authenticated matching verified account)* — Delegates to the unified invitation engine with `expected_target_role=volunteer`.
- `GET /api/v1/volunteer/sessions` — Lists sessions actively assigned to this volunteer along with `confirmed_registrations`, `remaining_capacity`, and `active_checkins`.
- `GET /api/v1/volunteer/sessions/{session_id}/participants` — Lists confirmed participants eligible for check-in in an assigned session (`has_pending_correction`, email masked when `VOLUNTEER_SSE_MASK_EMAIL=true`). Supports `?q=&page=&page_size=`.
- `POST /api/v1/volunteer/checkins` — Validates `{ "token": "..." }` against assigned session, expiry, revocation, single-use, and confirmed registration; atomically marks token used and records check-in.
- `POST /api/v1/volunteer/corrections` — Submits a `mark_present` or `mark_absent` correction request for an assigned session's confirmed registration.
- `GET /api/v1/volunteer/corrections` — Lists correction requests submitted by this volunteer and their status (`pending`, `approved`, `rejected`).

## 4. Event Organizer Operations
- `GET /api/v1/organizer/events` — Lists events owned by the organizer with child sessions. Supports `?q=&status=&page=&page_size=`.
- `POST /api/v1/organizer/events` — Creates a draft event.
- `PATCH /api/v1/organizer/events/{event_id}` — Updates title/description/status (`draft` → `published` → `completed` / `cancelled`).
- `POST /api/v1/organizer/events/{event_id}/sessions` — Creates a session with `capacity` and `cancellation_deadline`.
- `PATCH /api/v1/organizer/sessions/{session_id}` — Updates session details or status.
- `PATCH /api/v1/organizer/sessions/{session_id}/capacity` — Adjusts `capacity`; rejects reductions below current `confirmed_registrations`.
- `GET /api/v1/organizer/sessions/{session_id}/registrations` — Full registration and attendance roster for a managed session (`session_title`, `cancellation_deadline`, `checkin_source`, `checked_in_at`). Supports `?q=&status=&page=&page_size=`.
- `GET /api/v1/organizer/registrations/{registration_id}` — Full registration, check-in, pending correction, and token lifecycle metadata for an owned session (never exposes raw check-in token or `token_hash`).
- `GET /api/v1/organizer/volunteers` — Lists active users holding the `volunteer` role for assignment selection (`?q=&page=&page_size=`).
- `POST /api/v1/organizer/volunteer-invitations` — Invites a volunteer by email (dispatches email and returns `invitation_token` for programmatic callers).
- `GET /api/v1/organizer/volunteer-invitations` — Lists invitations issued by this organizer with effective `expired` computation (`?q=&status=&page=&page_size=`).
- `POST /api/v1/organizer/volunteer-invitations/{invitation_id}/resend` — Rotates token and extends expiry on an owned pending or expired invitation.
- `POST /api/v1/organizer/volunteer-invitations/{invitation_id}/revoke` — Revokes a pending invitation.
- `GET /api/v1/organizer/sessions/{session_id}/volunteers` — Lists volunteer assignments (active and revoked) for an owned session.
- `POST /api/v1/organizer/sessions/{session_id}/volunteers` — Assigns an active volunteer user to a session.
- `POST /api/v1/organizer/sessions/{session_id}/volunteers/{volunteer_id}/revoke` — Revokes a volunteer's assignment (serialized against in-flight check-ins).
- `GET /api/v1/organizer/corrections` — Lists correction requests across managed events (`?event_id=&status=&page=&page_size=`) enriched with `registration_code`, `session_id`, `session_title`, `participant_name`, and `requester_name`.
- `POST /api/v1/organizer/corrections/{correction_id}/approve` — Approves and applies a pending correction after revalidating current attendance state.
- `POST /api/v1/organizer/corrections/{correction_id}/reject` — Rejects a pending correction request.
- `POST /api/v1/organizer/corrections/direct` — Executes an immediate organizer correction with mandatory `reason`.
- `GET /api/v1/organizer/audit-logs` — Queries immutable audit history (`accepted` and `rejected` actions), scoped strictly at SQL level to organizer-owned entities (`?event_id=&entity_type=&result=&action=&limit=&page=&page_size=`).
- `GET /api/v1/organizer/events/{event_id}/stats` — Returns authoritative event/session counts including `active_volunteer_assignments_count`.
- `POST /api/v1/organizer/users/{user_id}/deactivate` — **Retired (`403 FORBIDDEN`)**. Global account suspension moved exclusively to `/api/v1/admin/users/{user_id}/suspend`.
- `POST /api/v1/organizer/users/{user_id}/roles/{role}/revoke` — **Retired (`403 FORBIDDEN`)**. Global role revocation moved exclusively to `/api/v1/admin/users/{user_id}/roles/{role}/revoke`.

## 4B. Administrator Identity, Operational Oversight & Audit Operations
- `GET /api/v1/admin/users` — Lists all platform user accounts (`?q=&role=&status=&page=&page_size=`).
- `GET /api/v1/admin/users/{user_id}` — Detailed user account, role history, and recent audit activity.
- `POST /api/v1/admin/users/{user_id}/suspend` — Suspends an account (`is_active=false, suspended_at=<utc>`) and revokes active volunteer assignments (last-admin and self-suspension protected).
- `POST /api/v1/admin/users/{user_id}/reactivate` — Restores a suspended account (`is_active=true, suspended_at=null`).
- `POST /api/v1/admin/users/{user_id}/roles/{role}/revoke` — Revokes a global role (last-admin and self-admin protected).
- `GET /api/v1/admin/invitations` & `POST /api/v1/admin/invitations` — Lists/creates Organizer or Volunteer Checker invitations (`admin` target role forbidden).
- `GET /api/v1/admin/invitations/{invitation_id}`, `POST .../resend`, `POST .../revoke` — Inspects, rotates/resends, or revokes invitations.
- `GET /api/v1/admin/audit-logs` — Queries platform-wide immutable audit logs (`?actor_user_id=&actor_role=&entity_type=&action=&result=&limit=&page=&page_size=`).
- `GET /api/v1/admin/events`, `POST /api/v1/admin/events`, `GET/PATCH /api/v1/admin/events/{event_id}`, `GET .../stats` — Platform-wide event listing, creation (defaults to Admin or optional verified active Organizer), editing, publishing/cancellation, and authoritative stats (`actor_role=admin`).
- `GET /api/v1/admin/sessions`, `GET/PATCH /api/v1/admin/sessions/{session_id}`, `POST /api/v1/admin/events/{event_id}/sessions`, `PATCH /api/v1/admin/sessions/{session_id}/capacity` — Platform-wide session inspection, editing, and strict confirmed-count capacity management (`actor_role=admin`).
- `GET /api/v1/admin/volunteers`, `GET/POST /api/v1/admin/sessions/{session_id}/volunteers`, `POST .../volunteers/{volunteer_id}/revoke` — Platform volunteer directory and session assignment management (`actor_role=admin`).
- `GET /api/v1/admin/registrations`, `GET /api/v1/admin/sessions/{session_id}/registrations`, `GET /api/v1/admin/registrations/{registration_id}` — Platform-wide registration roster and detail oversight (never exposes raw tokens or `token_hash`).
- `GET /api/v1/admin/checkins` — Platform-wide check-in oversight and history (`?event_id=&session_id=&registration_id=&is_active=&source=&q=&page=&page_size=`). Normal check-in execution remains strictly limited to assigned Volunteer Checkers with valid tokens on `POST /api/v1/volunteer/checkins`.
- `GET /api/v1/admin/corrections`, `POST .../approve`, `POST .../reject`, `POST /api/v1/admin/corrections/direct` — Cross-event attendance correction workflow retaining self-approval prohibition (`403`), mandatory reason on direct overrides, original check-in preservation, and `actor_role=admin`.

## 5. Live SSE Streams
- `GET /api/v1/sse/participant`
- `GET /api/v1/sse/volunteer/sessions/{session_id}`
- `GET /api/v1/sse/organizer/events/{event_id}`
- `GET /api/v1/sse/admin/events/{event_id}`
