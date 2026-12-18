# EventSync — Architecture Expansion Impact Report & Implementation Plan (4-Role Model + Amendment)

**Status:** Phase 1 (Schema & Migration), Phase 2 (Identity, Activation, Unified Email Invitations & Role-Based Login), and Phase 3 (Administrator Operational Privileges & OpenAPI Integration) Implemented — Static Review Complete; Phase 4 Admin Console & Runtime Tests Deferred Pending Review  
**Scope:** Introduces **Administrator**, **Organizer**, **Volunteer Checker**, and **Participant** under one shared identity system, adds **Admin + Organizer invitation rules (including Admin Volunteer Checker invitations)**, enforces **Participant account activation**, and adds the **Admin Console**.

---

## 0. Mandatory Safeguards (Non-Negotiable Engineering Controls)

1. **Legacy Account Activation & Suspension Backfill Policy:** Migration `0002` backfills `email_verified_at = COALESCE(created_at, CURRENT_TIMESTAMP)` and `verification_source = 'legacy_backfill'` strictly for already-active users (`WHERE is_active = true AND email_verified_at IS NULL`), while backfilling `suspended_at = COALESCE(updated_at, created_at, CURRENT_TIMESTAMP)` for disabled users (`WHERE is_active = false AND suspended_at IS NULL`). Users record `verification_source` (`legacy_backfill`, `email_token`, `admin_bootstrap`) and enforce `chk_users_active_suspended` (`(is_active = true AND suspended_at IS NULL) OR (is_active = false AND suspended_at IS NOT NULL)`). New Participant accounts created via signup must verify via single-use hashed activation tokens (`verification_source = 'email_token'`) before accessing protected routes or accepting invitations. Account activation **never** reactivates a disabled/suspended account (`is_active = false`).
2. **Role-Scoped Authorization:** Platform-wide account deactivation/suspension and global role revocation are exclusively Administrator capabilities under `/api/v1/admin/`. Ordinary Organizers can manage only their owned events/sessions and Volunteer Checker invitations/assignments—never global user deactivation or global role revocation.
3. **Trusted `acting_role` Attribution:** Any `acting_role` passed to core services must be derived solely from the authenticated server-side database identity and decorator authorization (`load_current_identity()`). Client-supplied roles or headers are never trusted to elevate scope. All Administrator actions preserve the real Administrator `user.id` and `actor_role = 'admin'` in `audit_logs` and attendance records (zero impersonation).
4. **Invitation Migration Preservation:** `volunteer_invitations` is evolved in-place via `ALTER TABLE ... RENAME TO role_invitations`, preserving 100% of existing invitation records, IDs, `token_hash` values, expirations, revocations, acceptance timestamps, and foreign-key integrity—never discarding historical data or duplicating invitation systems.
5. **One-Time Atomic Admin Bootstrap:** `flask --app wsgi bootstrap-admin` fails cleanly if any Administrator role already exists (`UserRole.role == 'admin'`), reads credentials safely via hidden prompt/stdin or `EVENTSYNC_BOOTSTRAP_ADMIN_PASSWORD` environment variable (avoiding CLI history/log exposure), creates user + verified `email_verified_at` + `'admin'` role atomically in one transaction, and has zero HTTP endpoints.
6. **Invitation Authorization Matrix Enforcement:** Server enforces Administrator → (`organizer`, `volunteer`); Organizer → (`volunteer` only); Volunteer Checker & Participant → none; Administrator invitations forbidden everywhere.
7. **Data Preservation & DB Isolation:** Existing EventSync workflows, historical attendance/audit records, and user identities remain intact. VolunteerConnect and `defaultdb` remain strictly untouched.
8. **Deferred Testing Policy:** Tests are tracked in `FINAL_TEST_REGISTER.md` and executed **only** during the approved final verification milestone (`pytest`, `alembic`, DB commands, and servers are not executed during implementation).

---

## 1. Existing Architecture Impact Report (Codebase Inspection Findings)

Inspecting the actual codebase (`eventsync/` and `frontend/src/`) identified seven architectural impacts that must be addressed explicitly:

1. **Missing Account Activation / Verification Process (Critical Gap Found):**
   - *Actual Code State:* `eventsync/models/user.py` has only `is_active` (default `True`), and `auth_service.signup_participant()` sets `is_active=True` and signs the user in immediately with **no** email verification / activation step.
   - *Target Requirement:* New Participant accounts must complete account activation/verification before accessing EventSync, and invitation acceptance requires account activation + authentication before granting an additional role.
   - *Design Impact:* Add email verification tracking (`users.email_verified_at` or `is_verified`) and single-use hashed `account_activation_tokens`, gated cleanly so existing provisioned/test users are backfilled as verified during migration, while newly created unactivated Participant accounts cannot access protected routes or accept invitations until activated.

2. **Database Role Constraints Block `'admin'`:**
   - `user_roles.chk_user_roles_role` (`eventsync/models/user.py` L62, `migrations/versions/0001_initial_schema.py` L54) allows only `('participant', 'volunteer', 'organizer')`.
   - `audit_logs.chk_audit_logs_actor_role` (`eventsync/models/audit.py` L36) allows only `('participant', 'volunteer', 'organizer')`.
   - `SwitchRoleRequest` (`eventsync/schemas/auth.py` L45) restricts `role` via regex to `^(participant|volunteer|organizer)$`.
   - These must expand to include `'admin'`.

3. **Existing Over-Permissive Organizer User/Role Controls (`eventsync/api/organizer.py` L315–330):**
   - `POST /api/v1/organizer/users/{user_id}/deactivate` and `POST /api/v1/organizer/users/{user_id}/roles/{role}/revoke` currently allow any Organizer to deactivate **any** platform user (including other Organizers) and revoke **any** role platform-wide.
   - Under the 4-role model, platform user lifecycle & Organizer revocation belong strictly to **Administrator** (`/api/v1/admin/users/...`, `/api/v1/admin/organizers/...`). Leaving platform-wide user deactivation open to ordinary Organizers violates the new authorization boundary and must be restricted/retired from Organizer access (retaining session-level volunteer assignment revocation under Organizer).

4. **Invitations Table & Service Reuse (`eventsync/models/volunteer.py` & `volunteer_service.py`):**
   - `volunteer_invitations` already implements cryptographically random single-use URL-safe tokens, 64-char SHA-256 `token_hash` uniqueness, explicit expiry (`expires_at > created_at`), single-pending-per-email uniqueness, and `accepted`/`revoked`/`expired` state constraints.
   - *Amendment Impact:* Rather than duplicating tables/services with a separate `organizer_invitations` table, generalize `volunteer_invitations` into a unified `role_invitations` table (adding `target_role` IN `('organizer', 'volunteer')` and `invited_by_role` IN `('admin', 'organizer')`, scoping pending-email uniqueness to `(LOWER(email), target_role)`). Refactor invitation security helpers (`invite`, `preview`, `accept`, `resend` via token rotation, `revoke`, list filters) into a shared `invitation_service.py` while enforcing the Invitation Authorization Matrix per role.

5. **Hardcoded Ownership & Volunteer Assignment Checks in Core Services:**
   - `event_service.py`, `dashboard_service.py`, `volunteer_service.py`, `checkin_service.py`, and `correction_service.py` hardcode `actor_role="organizer"` or `"volunteer"`, check `event.organizer_id == organizer_id`, and require a `VolunteerAssignment` row in PostgreSQL for every check-in/correction.
   - *Impact:* Core transactional services should accept explicit `acting_user_id` + `acting_role` parameters so Admin Console endpoints (`/api/v1/admin/...`) can reuse the exact same lock hierarchy, check-in validation, overlap/capacity rules, and correction state revalidation **without requiring row-level ownership or volunteer assignment**—while preserving truthful attribution (`actor_user_id = admin.id`, `actor_role = 'admin'`, `checked_in_by = admin.id`).

6. **Bootstrap CLI (`eventsync/__init__.py` L50–78):**
   - `bootstrap-organizer` currently creates initial Organizers. Add `bootstrap-admin` (`flask --app wsgi bootstrap-admin`) so the first Administrator can be provisioned securely outside invitations, and block `'admin'` from every signup or invitation endpoint.

7. **Audit Log Filtering & Truthful Attribution:**
   - `dashboard_service.list_audit_logs()` filters by `organizer_id` ownership across tables. Platform Audit History under `/api/v1/admin/audit-logs` must query across all events, users, roles, and invitations for `'admin'` only (with optional filters for `event_id`, `actor_user_id`, `actor_role`, `entity_type`, `action`, `result`).

---

## 2. Proposed Revised Role, Capability & Invitation Authorization Matrix

### A. Platform Capabilities Matrix

| Capability | Participant | Volunteer Checker | Organizer | Administrator |
| :--- | :---: | :---: | :---: | :---: |
| Self-signup + Account Activation | Allowed (creates `participant`) | Links via Invite | Links via Invite | Blocked (`bootstrap-admin` only) |
| Discover & register/cancel sessions | Own account (`participant`) | Own account if holds `participant` | Own account if holds `participant` | Own account (via `participant` role/UI) |
| Check in participants & submit corrections | Denied | Assigned sessions only (never self) | Denied (unless also assigned Volunteer) | **All sessions** (no assignment row needed; never self; logged as `actor_role='admin'`) |
| Create/manage events & sessions, roster, approve corrections | Denied | Denied | Owned events only (`organizer_id == self`) | **All events & sessions platform-wide** (logged as `actor_role='admin'`) |
| Assign/revoke Volunteers on sessions | Denied | Denied | Owned sessions only | **All sessions** |
| Manage all users (activate/suspend/deactivate/role revoke) | Denied | Denied | Denied *(moved out of Organizer)* | **Allowed platform-wide** (never self-deactivate / self-remove last admin) |
| Platform-wide Audit History | Denied | Denied | Owned entities only | **Allowed platform-wide** |

### B. Updated Invitation Authorization Matrix (Per Amendment)

| Inviter | Invite Organizer | Invite Volunteer Checker | Invite Administrator |
| :--- | :---: | :---: | :---: |
| **Administrator** | **Allowed** | **Allowed** | **Forbidden** (`bootstrap-admin` CLI only) |
| **Organizer** | **Forbidden** (`403`) | **Allowed** | **Forbidden** |
| **Volunteer Checker** | **Forbidden** (`403`) | **Forbidden** (`403`) | **Forbidden** |
| **Participant** | **Forbidden** (`403`) | **Forbidden** (`403`) | **Forbidden** |

- **Management Rules:** Administrators can view, filter (by `target_role`, `status`, `inviter`), inspect details, resend (rotate token), and revoke authorized invitations (`organizer` and `volunteer`). Organizers can view, resend, and revoke only `volunteer` invitations they themselves issued (`invited_by == self` and `target_role == 'volunteer'`), and Organizer UI never exposes Organizer invitations.

---

## 3. Database Migration Impact (`0002_admin_invitations_activation.py`)

Preserves all 12 core tables and existing audit triggers while applying clean backwards-safe schema updates:

1. **`users` table:**
   - Add `email_verified_at` (`TIMESTAMPTZ NULL`), `verification_source` (`VARCHAR(30) NULL`), and `suspended_at` (`TIMESTAMPTZ NULL`).
   - Add `CHECK` constraints `chk_users_active_suspended`, `chk_users_verification_source` (`IN ('legacy_backfill', 'email_token', 'admin_bootstrap')`), and `chk_users_verification_pair`.
   - Migration backfill: set `email_verified_at = COALESCE(created_at, CURRENT_TIMESTAMP)` and `verification_source = 'legacy_backfill'` strictly `WHERE is_active = true AND email_verified_at IS NULL`; set `suspended_at = COALESCE(updated_at, created_at, CURRENT_TIMESTAMP)` `WHERE is_active = false AND suspended_at IS NULL`.
   - Maintain single unique email constraint `uq_users_email_lower` (`LOWER(email)`).
2. **`account_activation_tokens` table (New #13 — justified by Account Activation requirement):**
   - Columns: `id` (PK), `user_id` (FK `users.id ON DELETE RESTRICT`), `token_hash` (`VARCHAR(64)` named `uq_activation_tokens_token_hash`), `issued_at`, `expires_at`, `used_at`, `revoked_at`.
   - `CHECK` constraints enforcing `expires_at > issued_at` and mutual exclusion (`NOT (used_at IS NOT NULL AND revoked_at IS NOT NULL)`).
3. **`user_roles` table:**
   - Alter `chk_user_roles_role` to: `role IN ('participant', 'volunteer', 'organizer', 'admin')` (preserving `uq_active_user_role` and `idx_user_roles_user_active` across both PostgreSQL direct DDL and SQLite batch rebuilds).
4. **`volunteer_invitations` → `role_invitations` (Evolved Unified Table):**
   - Rename `volunteer_invitations` to `role_invitations` (preserving existing rows with `target_role = 'volunteer'`, `invited_by_role = 'organizer'`, and `idx_volunteer_invites_accepted_user`).
   - Add columns:
     - `target_role VARCHAR(20) NOT NULL DEFAULT 'volunteer'` with `CHECK (target_role IN ('organizer', 'volunteer'))` *(never `'admin'`)*.
     - `invited_by_role VARCHAR(20) NOT NULL DEFAULT 'organizer'` with `CHECK (invited_by_role IN ('admin', 'organizer'))`.
     - `resent_count INTEGER NOT NULL DEFAULT 0` and `last_resent_at TIMESTAMPTZ NULL` (audits token-rotation resends cleanly while keeping `created_at` immutable).
   - Replace partial unique index `uq_pending_invite_email_lower` with `uq_pending_role_invite_email_role` on `(LOWER(email), target_role) WHERE status = 'pending'` and add `idx_role_invites_role_status_created` / `idx_role_invites_invited_by`.
5. **Downgrade Preflight Guard & Dialect Parity (`0002.downgrade()`):**
   - Before any DDL change in `downgrade()`, `_assert_downgrade_safe()` rejects downgrade with an explicit `RuntimeError` if any `'admin'` roles, `'admin'` audit logs, organizer-targeted / admin-issued / resent `role_invitations`, non-empty `account_activation_tokens` rows, non-null `suspended_at` values, non-legacy `verification_source` rows, or active unactivated signups exist (empty `account_activation_tokens` table alone does not block downgrade).
   - Uses direct DDL on PostgreSQL and explicit expression/partial index preservation with naming conventions on SQLite.
5. **`audit_logs` table:**
   - Alter `chk_audit_logs_actor_role` to: `actor_role IS NULL OR actor_role IN ('participant', 'volunteer', 'organizer', 'admin')`.
   - Update immutability trigger continuity cleanly (trigger checks `UPDATE`/`DELETE` on `audit_logs`, unaffected by constraint expansion).
6. **Lock Hierarchy Update:**
   - Replace `volunteer_invitations` with `role_invitations`, insert `account_activation_tokens` after `users` locking cleanly, and preserve existing lock order (`users -> user_roles -> events -> sessions -> volunteer_assignments -> registrations -> correction_requests -> checkin_tokens -> checkins`).

---

## 4. Unified & Organizer/Volunteer Invitation API Contract

Reuses one hardened `invitation_service.py` (SHA-256 hashed single-use opaque tokens, atomic `SELECT ... FOR UPDATE`, expiry/revocation/duplicate checks, audit + outbox):

### A. Issuing, Listing, Resending & Revoking Invitations

- **Admin Invitations (Organizer & Volunteer Checker):**
  - `POST /api/v1/admin/invitations` — Body: `{ email, target_role: "organizer" | "volunteer" }`. Enforces Admin role, blocks `'admin'`, checks user does not already hold `target_role`, rotates/blocks conflicting pending invite, creates `role_invitations` row with `invited_by=admin.id`, `invited_by_role='admin'`, returns `201` + one-time `invitation_token` (or registration+activation path instructions).
  - `GET /api/v1/admin/invitations` — Query: `?target_role=&status=&inviter_id=&q=&page=&page_size=`. Lists Organizer & Volunteer invitations with `inviter_name`, `invited_by_role`, effective `expired` status computation.
  - `GET /api/v1/admin/invitations/{invitation_id}` — Detailed invitation view (inviter, `invited_by_role`, email, `target_role`, timestamps, resend count, acceptance status; never exposes `token_hash`).
  - `POST /api/v1/admin/invitations/{invitation_id}/resend` — Admin resends authorized `pending` or `expired` invitation by **rotating to a fresh single-use opaque token**, resetting `expires_at` (`status='pending'`), incrementing `resent_count`, logging `ROLE_INVITE_RESEND`, and returning `{ invitation, invitation_token }`.
  - `POST /api/v1/admin/invitations/{invitation_id}/revoke` — Revokes pending invitation cleanly (`409` if already accepted/revoked).

- **Organizer Invitations (Volunteer Checker Only — preserves existing namespace):**
  - `POST /api/v1/organizer/volunteer-invitations` — Enforces `target_role = 'volunteer'` unconditionally (`invited_by_role='organizer'`). Rejects any `target_role != 'volunteer'` (`403`/`422`).
  - `GET /api/v1/organizer/volunteer-invitations` — Filters `invited_by == current_user.id AND target_role == 'volunteer'`.
  - `POST /api/v1/organizer/volunteer-invitations/{invitation_id}/resend` *(New)* — Organizer resends their own `volunteer` invitation via secure token rotation.
  - `POST /api/v1/organizer/volunteer-invitations/{invitation_id}/revoke` — Organizer revokes their own pending `volunteer` invitation.

### B. Shared Preview & Acceptance Lifecycle (`/api/v1/invitations/*` + alias compatibility)

- `GET /api/v1/invitations/preview?token=...` *(plus keeping `/api/v1/volunteer/invitations/preview` delegating to the same handler)*:
  - Returns `{ email, target_role, inviter_name, invited_by_role, expires_at, has_existing_account, account_verified }`.
- `POST /api/v1/invitations/accept` *(plus `/api/v1/volunteer/invitations/accept` delegating to the same handler)*:
  - **Rule enforcement:**
    1. **New recipient (no account exists for `inv.email`):** Does **not** bypass Participant signup/activation! Requires creating & activating a Participant account (`POST /api/v1/auth/signup` + `/api/v1/auth/activate` with matching verified email) *before* finalizing invitation acceptance, OR guides the user seamlessly from Preview → Participant Signup & Activation → Authenticate → Accept Invitation (so the invitation `token` remains pending until their email is verified & activated!).
    2. **Existing Participant (or Organizer/Volunteer) with verified & active account:** Authenticates via active verified session (`authenticated_user_id == target_user.id`) or valid password verification for `inv.email` -> links `UserRole(user_id=user.id, role=inv.target_role, is_active=True, assigned_by=inv.invited_by)` -> marks invitation `accepted` (`accepted_user_id = user.id`, `accepted_at = now`) -> preserves all prior `registrations`, `checkins`, `user_roles`, and profile fields -> does **not** auto-assign any `volunteer_assignments`!

---

## 5. Administrator API Contract (`/api/v1/admin/`)

All `/api/v1/admin/*` endpoints enforce `@auth_required(role="admin")` (with `CSRF` on all mutating calls) and audit `actor_user_id = admin.id`, `actor_role = "admin"`:

1. **Overview & Profile:**
   - `GET /api/v1/admin/overview` — Platform counts: total users (active/pending verification/suspended), role breakdown (`admin`, `organizer`, `volunteer`, `participant`), pending invitations (`organizer`, `volunteer`), total events/sessions, active check-ins today, pending corrections count.
   - `GET /api/v1/admin/security` — Current Admin profile, active roles, recent Admin sign-ins/role actions from `audit_logs` (`actor_user_id == admin.id`).
2. **User Lifecycle & Access Management:**
   - `GET /api/v1/admin/users?q=&role=&status=&page=&page_size=` — Platform user directory (`status`: `active`, `pending_activation`, `suspended`).
   - `GET /api/v1/admin/users/{user_id}` — Detailed user account, `email_verified_at`, active & historical `user_roles`, active `volunteer_assignments`, registration count (metadata only; no raw credentials).
   - `POST /api/v1/admin/users/{user_id}/suspend` (replaces organizer deactivate) — Locks user, sets `is_active=False`, revokes active `volunteer_assignments`, emits outbox revocation (`409` on self).
   - `POST /api/v1/admin/users/{user_id}/reactivate` — Re-enables suspended user (`is_active=True`, preserves non-revoked data, requires separate explicit role grant/restore if roles were revoked).
   - `POST /api/v1/admin/users/{user_id}/roles/{role}/revoke` — Revokes any non-self role (`volunteer`, `organizer`, `participant`), blocking removal of the last remaining active Administrator to prevent platform lockout.
3. **Organizer Management & Invitations:**
   - `GET /api/v1/admin/organizers?q=&status=&page=&page_size=` — Lists active and revoked Organizers with owned event counts and assigned timestamps.
   - `POST /api/v1/admin/organizers/{user_id}/suspend` / `POST /api/v1/admin/organizers/{user_id}/revoke` — Suspends or revokes `organizer` role cleanly with mandatory audit log.
   - `GET /api/v1/admin/invitations`, `POST /api/v1/admin/invitations`, `GET /api/v1/admin/invitations/{id}`, `POST /api/v1/admin/invitations/{id}/resend`, `POST /api/v1/admin/invitations/{id}/revoke`.
4. **Platform Event & Session Oversight + Admin Operational Actions (Reusing Services, No Impersonation):**
   - `GET /api/v1/admin/events?q=&status=&organizer_id=&page=&page_size=` — All events across all Organizers.
   - `PATCH /api/v1/admin/events/{event_id}` — Event updates/publishing/cancellation across any event (reuses `event_service.update_event(..., acting_role="admin")`).
   - `POST /api/v1/admin/events/{event_id}/sessions`, `PATCH /api/v1/admin/sessions/{session_id}`, `PATCH /api/v1/admin/sessions/{session_id}/capacity` — Reuses `event_service` with `acting_role="admin"`.
   - `GET /api/v1/admin/sessions?q=&event_id=&status=&page=&page_size=` — Platform-wide sessions list.
   - `GET /api/v1/admin/sessions/{session_id}/registrations` & `GET /api/v1/admin/registrations/{registration_id}` — Cross-event roster & registration detail.
   - `POST /api/v1/admin/checkins` — Admin performs Volunteer check-in across **any** session without an entry in `volunteer_assignments` (blocks self-check-in, validates token/window/duplicates identically, logs `actor_role="admin"` and `checked_in_by=admin.id`).
   - `POST /api/v1/admin/corrections/direct` & `POST /api/v1/admin/corrections/{id}/approve|reject` & `GET /api/v1/admin/corrections` — Platform-wide correction queue & direct correction (`actor_role="admin"`).
5. **Platform Audit History:**
   - `GET /api/v1/admin/audit-logs?event_id=&actor_user_id=&actor_role=&entity_type=&action=&result=&page=&page_size=` — Full unfiltered platform audit history across all actors and entities.

---

## 6. Updated Login & Account Lifecycle Flow

1. **Public Signup & Account Activation:**
   - `POST /api/v1/auth/signup` creates `users` (`is_active=True`, `email_verified_at=NULL`), grants active `participant` role, issues a single-use hashed `account_activation_tokens` row, and returns `{ activation_required: true, activation_token }` *(for local/dev verification dispatch until SMTP is configured; **never** sets an authenticated session before activation)*.
   - `POST /api/v1/auth/activate` verifies `{ token }`, verifies `users.is_active == True` (never reactivating a disabled/suspended account), sets `email_verified_at = now`, logs `ACCOUNT_ACTIVATED`, and unlocks login. `POST /api/v1/auth/resend-activation` rotates the activation token cleanly.
   - `POST /api/v1/auth/login` rejects unverified accounts with `403 ACCOUNT_NOT_ACTIVATED` and prompts activation.
2. **Dual Login Entry Points (Single Identity Backend):**
   - **Default `/login` (Participant Login):** Authenticates email/password; verifies the user holds active `participant` role (or supports optional `requested_role` validation cleanly in `LoginRequest` so Participant Login scopes directly to Participant Portal or shows clear guidance if the account is Staff-only).
   - **`/staff/login` (Staff & Administration Login):** Explicit selector for **Volunteer Checker**, **Organizer**, or **Administrator** on the UI; passes optional `requested_role` to `POST /api/v1/auth/login`, where backend strictly checks PostgreSQL `user_roles` (`403 ROLE_NOT_ACTIVE` if unselected role is not held; frontend choice never grants privileges). Multi-role accounts can switch roles anytime via `/api/v1/auth/switch-role`.
3. **Unified Invitation Acceptance Flow (`/invitations/accept` & `/volunteer/invite`):**
   - Step 1: Preview invitation (`GET /api/v1/invitations/preview?token=...`) displays invited email, target role (`Organizer` or `Volunteer Checker`), inviter, and expiry.
   - Step 2a (New User): Prompts completion of **Create & Activate Participant Account** for that email first, preserving the pending invitation token until activation + authentication complete, then accepts and adds the invited role (`active_roles = ['participant', target_role]`).
   - Step 2b (Existing Verified User): Authenticates existing account (via active session or password check), links the new `UserRole`, preserves all existing registrations, attendance, and history, and enters the new workspace (or role selector).

---

## 7. Complete Admin Console Page Specifications (`/admin/*`)

Shares EventSync's Tailwind design system, `SidebarWorkspaceShell` (`AdminShell`), `SSEStatusPill`, `Modal`, `PaginationBar`, and natural user-facing copy rules (no database/API/enum jargon):

| # | Screen & Route | Purpose & Main Sections | States & Actions | API Dependencies |
| :--- | :--- | :--- | :--- | :--- |
| 1 | **Admin Overview** (`/admin/overview`) | Platform summary KPIs (Users, Active Organizers, Events, Sessions, Pending Corrections, Pending Invitations) + quick navigation | Loading, Empty, Live overview refresh | `GET /admin/overview`, `GET /admin/corrections?status=pending` |
| 2 | **User Management** (`/admin/users`) | Searchable directory of all accounts (`?q=&role=&status=`) showing verified status, role badges, and account state | Search, Role/Status filter, Pagination, Link to details | `GET /admin/users` |
| 3 | **User Details & Access Management** (`/admin/users/:userId`) | Full user profile, verification status, active & historical role badges, session volunteer assignments, quick actions | Suspend / Reactivate account (with confirmation), Revoke individual role (blocks self-lockout) | `GET /admin/users/{id}`, `POST /admin/users/{id}/suspend`, `/reactivate`, `/roles/{role}/revoke` |
| 4 | **Organizer Management** (`/admin/organizers`) | Dedicated directory of active/revoked Organizers + integrated list of sent invitations filterable by **role (`Organizer` / `Volunteer`)**, **status**, and **inviter** | Tabs/filters (`target_role`, `status`, `inviter`), CTA `+ Invite Organizer / Volunteer`, Resend / Revoke / Details links, Suspend Organizer | `GET /admin/organizers`, `GET /admin/invitations`, `POST /admin/organizers/{id}/revoke` |
| 5 | **Create Invitation** (`/admin/invitations/new`) | Admin form with **Role Selector (`Organizer` or `Volunteer Checker`)** and recipient email; displays one-time invite link securely after creation | Role toggle, Email validation, `409` already holds role / pending invite, Copy link card | `POST /admin/invitations` |
| 6 | **Invitation Details** (`/admin/invitations/:invitationId`) | Full lifecycle card: Inviter (`invited_by_role`), Recipient email, Target role, Created/Expiry/Accepted/Revoked timestamps, Resend count | **Resend Invitation** (rotates single-use link & shows fresh copy box), **Revoke Invitation** (confirm dialog) | `GET /admin/invitations/{id}`, `POST /admin/invitations/{id}/resend`, `/revoke` |
| 7 | **Event Oversight** (`/admin/events`) | Cross-organizer list of all Events with owner name, status, session count, search/status filters, and Admin direct edit/publish/cancel actions | Filter, Edit/Publish/Cancel event, Drill into sessions & SSE stats | `GET /admin/events`, `PATCH /admin/events/{id}` |
| 8 | **Session Oversight** (`/admin/sessions`) | Platform-wide sessions across all Events with venue, time, capacity/check-ins, Admin **Cross-Session Check-In Terminal** drawer/view, Roster view, and Correction queue/direct updates | Search/Filter, Adjust Capacity, Check In Participant (`actor_role='admin'`), View Roster, Resolve Corrections | `GET /admin/sessions`, `PATCH /admin/sessions/{id}/capacity`, `GET /admin/sessions/{id}/registrations`, `POST /admin/checkins`, `GET/POST /admin/corrections/*` |
| 9 | **Platform Audit History** (`/admin/audit-logs`) | Platform-wide activity table filterable by Event, Performer, Performer Role (`Administrator`, `Organizer`, `Volunteer`, `Participant`), Category, Action, and Outcome | Filters, Pagination, Change Details Diff Modal | `GET /admin/audit-logs` |
| 10 | **Admin Profile & Security** (`/admin/security`) | Account profile, held roles (`admin`, etc.), email verification status, and recent Administrative security activity list | Read-only security log, Role switch if holding Participant/Organizer/Volunteer | `GET /admin/security`, `GET /auth/me` |

---

## 8. Existing Frontend Screens Requiring Modification

1. **[LoginPage.tsx](file:///d:/TechTrio/Month%203/Project%202%20EventSync/frontend/src/pages/public/LoginPage.tsx) & New `StaffLoginPage.tsx` (`/staff/login`):**
   - `/login` defaults to **Participant Login** cleanly, with a subtle footer link `"Staff or Administrator? Sign in here →"` routing to `/staff/login`.
   - `/staff/login` renders a role selector (`Volunteer Checker`, `Organizer`, `Administrator`), submits `{ email, password, requested_role }` to `POST /auth/login`, and never displays unauthorized role workspaces.
2. **[SignupPage.tsx](file:///d:/TechTrio/Month%203/Project%202%20EventSync/frontend/src/pages/public/SignupPage.tsx) & New `ActivateAccountPage.tsx` (`/activate`):**
   - After signup, directs the user to activate their Participant account (`/activate?token=...` or manual verification code entry) before accessing registrations, passing optional `redirectAfterActivation` (e.g., pending invitation URL) seamlessly.
3. **[VolunteerInviteAcceptPage.tsx](file:///d:/TechTrio/Month%203/Project%202%20EventSync/frontend/src/pages/public/VolunteerInviteAcceptPage.tsx) → Unified `InviteAcceptPage.tsx` (`/invitations/accept` + alias `/volunteer/invite`):**
   - Supports both `Organizer` and `Volunteer Checker` invitations.
   - Displays natural wording for target role and inviter role (`Invited by an Administrator` / `Invited by an Organizer`).
   - Enforces Participant account creation + activation first if `has_existing_account === false` (or activation reminder if `account_verified === false`), linking cleanly to the verified account once complete.
4. **[Shells.tsx](file:///d:/TechTrio/Month%203/Project%202%20EventSync/frontend/src/components/Shells.tsx), [RouteGuards.tsx](file:///d:/TechTrio/Month%203/Project%202%20EventSync/frontend/src/auth/RouteGuards.tsx), [AuthContext.tsx](file:///d:/TechTrio/Month%203/Project%202%20EventSync/frontend/src/auth/AuthContext.tsx), [App.tsx](file:///d:/TechTrio/Month%203/Project%202%20EventSync/frontend/src/App.tsx):**
   - Add `'admin'` role type, `roleHomePath('admin') -> '/admin/overview'`, `AdminShell`, and `/admin/*` route guards without duplicating the Organizer Console inside Organizer routes.
5. **[OrganizerVolunteersPage.tsx](file:///d:/TechTrio/Month%203/Project%202%20EventSync/frontend/src/pages/organizer/OrganizerVolunteersPage.tsx):**
   - Keep strictly scoped to **Volunteer Checker** invitations (`Resend` action added alongside existing `Revoke`), confirming Organizer Console never exposes Organizer or Admin invitation controls.

---

## 9. Updated `FINAL_TEST_REGISTER.md` Coverage Summary

All **14 new test scenarios (`EXP-01` .. `EXP-14`)** have been added under **Pending Final Execution** in `FINAL_TEST_REGISTER.md`, covering:
- Admin bootstrap security & prohibition of Admin via invites (`EXP-01`)
- Participant account creation, activation token verification, unactivated access blocking, and activation gate before role-invite acceptance (`EXP-02`, `EXP-03`)
- Invitation Authorization Matrix (`Admin -> Organizer`, `Admin -> Volunteer`, `Organizer -> Volunteer`, `Organizer -/-> Organizer (403)`, `Volunteer/Participant -/-> Invite (403)`) (`EXP-04`, `EXP-05`)
- Single-account preservation on invite acceptance (existing Participant registrations & history retained, zero auto-assigned sessions) (`EXP-06`)
- Resend token rotation, expiry, revocation, duplicate pending conflict, and double acceptance rejection (`EXP-07`)
- Admin user suspension/reactivation, Organizer role revocation, last-admin lockout protection, and removal of over-permissive Organizer deactivation (`EXP-08`, `EXP-09`)
- Admin cross-event & cross-session check-in/correction execution with truthful `actor_role='admin'` attribution (zero impersonation) (`EXP-10`)
- Platform audit log scope (`admin` sees all vs `organizer` strictly scoped) (`EXP-11`)
- Default Participant Login vs Staff/Admin Login (`403` when requested role missing) (`EXP-12`)
- Full Admin Console UI E2E & User-Facing Copy verification (`EXP-13`, `EXP-14`).

---

## 10. Ordered Implementation Plan & Risks

| Phase | Scope | Dependencies | Key Risks & Mitigations |
| :--- | :--- | :--- | :--- |
| **Phase 1: Schema & Migrations** | Evolve `users` (`email_verified_at`, `verification_source`, `suspended_at`, `chk_users_active_suspended`), add `account_activation_tokens`, update `user_roles` & `audit_logs` CHECK constraints, rename & evolve `volunteer_invitations` → `role_invitations` in place, update locks & safe PG test cleanup | None | **Completed (Static Review Approved).** Enforces downgrade preflight data guard, PG direct DDL vs SQLite partial-index preservation, active-only legacy verification backfill, and `eventsync_test` table-allowlist verification. Execution deferred until approval. |
| **Phase 2: Core Auth, Activation & Invitation Engine (+ Auth/Invite UI Correction)** | Implement `bootstrap-admin` CLI, activation token service + email dispatcher, unified `invitation_service.py` (supporting verified, new, and unverified account lifecycles + `EMAIL_MISMATCH` preview guard), `LoginRequest.requested_role`, `/api/v1/admin/` user lifecycle endpoints, `/api/v1/invitations/*`, Organizer deactivation `403` lockdown, OpenAPI sync, and React email-driven `/invitations/accept`, `/activate`, `/login` (Participant), and `/staff/login` (Volunteer/Organizer/Admin) replacing `/volunteer/invite` | Phase 1 | **Completed (Static Inspection, `py_compile`, & `tsc --noEmit` Verified; Runtime Tests Deferred).** Removed temporary `VolunteerInvitation` alias & manual `/volunteer/invite` UI; enforced `assert_safe_database_url()` and `.env`-first initialization across Flask & Alembic; preserved `actor_role='admin'` attribution. |
| **Phase 3: Truthful Admin Privilege Plumbing & `/api/v1/admin/` Event/Operational Oversight** | Parameterized `event_service`, `correction_service`, `dashboard_service`, and `volunteer_service` via centralized `authorization.py`; added `/api/v1/admin/` event, session, capacity, volunteer-assignment, registration oversight, check-in oversight, correction, and `/api/v1/sse/admin/events/<id>` endpoints + OpenAPI/API_GUIDE updates | Phase 2 | **Completed (Static Inspection & `py_compile` Verified; Tests Deferred).** Preserved `actor_role='admin'` attribution without impersonation, preserved `submit_checkin` token/assignment gates, and enforced self-approval prohibition (`403`). |
| **Phase 4: Admin Console Pages (10 Dedicated Views)** | Build remaining full Admin Console management views (Users, Organizers, Invitations, Event/Session Oversight, Platform Audit, Profile & Security) on top of the Phase 2 auth, `AdminShell`, and invite UX foundations | Phase 3 | **Pending Phase 3 Approval.** Risk: Technical/schema jargon slipping into new Admin screens. **Mitigation:** Route all labels/errors through `labels.ts` & `errors.ts` and extend `UI_COPY_AUDIT.md`. |
| **Phase 5: Final Verification Milestone** | Execute all tests (`BASE-*`, `GAP-*`, `INT-*`, `EXP-*`, E2E) strictly against `eventsync_test` / `eventsync` | Phase 4 + Approval | Deferred per frozen verification policy. |

**Phase 3 is complete and static-reviewed (`PHASE_3_IMPLEMENTATION_REPORT.md`). Stopping here for your review before Phase 4 or final verification.**
