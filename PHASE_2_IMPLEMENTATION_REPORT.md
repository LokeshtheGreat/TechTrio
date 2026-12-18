# EventSync — Phase 2 Implementation & Correction Report

**Phase:** Phase 2 — Identity, Activation, Unified Email Invitations, Role-Based Login, Bootstrap & User Lifecycle  
**Status:** Corrected & Static-Reviewed (`python -m py_compile` passed exit `0`; `npx tsc --noEmit` passed exit `0`; runtime tests & Alembic migration deferred pending approval)  
**Target Environment Safety:** VolunteerConnect's `defaultdb` untouched; no `pytest`, `alembic`, SQL queries, or application servers were executed.

---

## 1. Summary of Phase 2 Deliverables

Phase 2 implements the complete authentication, account activation, unified invitation engine, one-time Administrator bootstrap, and Administrator user-lifecycle backend layers on top of the Phase 1 (`0002_admin_invitations_activation.py`) schema:

1. **Participant Email Activation (Phase 2A)**
   - Public signup (`POST /api/v1/auth/signup`) creates unverified Participant accounts (`email_verified_at=None`, `verification_source=None`), generates a cryptographically opaque token stored solely as a SHA-256 hash in `account_activation_tokens`, dispatches an activation email via `email_service.py`, returns `201` with `activation_required=True`, and opens **no** authenticated session.
   - `POST /api/v1/auth/activate` performs a non-locking hash lookup, resets session transaction, locks `users` (`FOR UPDATE`), rejects disabled accounts (`is_active=False` -> `403`, never reactivating suspended accounts), locks `account_activation_tokens` (`FOR UPDATE`), validates single-use/expiry/revocation, revokes any sibling unused tokens, sets `email_verified_at` and `verification_source='email_token'`, and writes an `AuditLog` entry.
   - `POST /api/v1/auth/resend-activation` enforces configurable resend cooldown throttling (`ACTIVATION_RESEND_COOLDOWN_SECONDS`), revokes previous unused tokens before issuing a replacement, and returns a constant non-enumerating `200` payload regardless of whether the address exists or is already verified.
   - Every authentication and live-stream entry point (`login_user()`, `load_current_identity()`, `verify_stream_authorization()`) verifies `is_active=True` and `email_verified_at IS NOT NULL`.

2. **One-Time Atomic Administrator Bootstrap (Phase 2B)**
   - CLI command `flask --app wsgi bootstrap-admin --email <email> --full-name <name>` invokes `admin_service.bootstrap_initial_admin()`.
   - Never accepts a `--password` CLI flag (avoiding shell history and process-list leaks); reads password from `EVENTSYNC_BOOTSTRAP_ADMIN_PASSWORD` or hidden confirmed prompt (`click.prompt(..., hide_input=True, confirmation_prompt=True)`).
   - Enforces a minimum 12-character password and hashes it using the project's established `hash_password()` helper.
   - On PostgreSQL, acquires transaction-scoped advisory lock `pg_advisory_xact_lock(730219481203)` to serialize concurrent CLI executions.
   - Fails cleanly and rolls back if any `admin` role already exists or if the target email already belongs to an existing account (never silently promoting or overwriting passwords).
   - Atomically creates the verified user (`verification_source='admin_bootstrap'`), active `admin` row in `user_roles`, and `ADMIN_BOOTSTRAP` audit log entry.
   - **Zero** public signup or HTTP endpoints can create or invite an `admin` role.

3. **Unified Email-Driven Role Invitations & Lifecycle Paths (Phase 2C — Corrected)**
   - Consolidated invitation creation, listing, detail inspection, resend token rotation (`resent_count`, `last_resent_at`), revocation, preview, and acceptance into `eventsync/services/invitation_service.py` using `RoleInvitation` (`role_invitations`).
   - Removed the temporary `VolunteerInvitation` alias cleanly and removed **all obsolete Volunteer-specific manual entry UI** (`VolunteerInviteAcceptPage.tsx`, `/volunteer/invite` route, `"Invited as a Volunteer? Accept Volunteer Invite"` on `/login`, raw code copy-paste input, and Organizer raw tokenized link box).
   - **Invitation Email Design (`email_service.py`):** Sends emails linking directly to `/invitations/accept?token=...`, specifying inviter name/role, invited role (`an Organizer` / `a Volunteer Checker`), role capabilities, human-formatted UTC expiration, and next steps without logging tokens.
   - **Three Supported Account Lifecycles (`/invitations/accept?token=...`):**
     - **Existing Verified Account:** Signs in with matching email -> accepts invitation (`POST /api/v1/invitations/accept`) -> preserves profile, registrations, attendance, and prior roles -> grants invited role with zero automatic session assignments.
     - **New Account:** Opens invite link (`next_step='signup'`) -> creates Participant account (`/signup` prefilled with invited email + return path) -> activates email via `/activate?token=...` (StrictMode-deduped single-flight activation) -> signs in -> completes invitation acceptance on `/invitations/accept` without duplicate identities or a second invitation.
     - **Existing Unverified Account:** Opens invite link (`next_step='activate'`) -> resends/verifies email first -> signs in -> completes invitation acceptance.
   - **Preview Security (`preview_invitation`):** Enforces `authenticated_user_id` matching (`403 EMAIL_MISMATCH` with zero target email/account disclosure when signed in under another email) and withholds suspended account indicators on unauthenticated previews.
   - Enforced server-side matrix (`admin` → `organizer`/`volunteer`; `organizer` → `volunteer` only; `volunteer`/`participant` forbidden; `admin` invite forbidden everywhere).

4. **Role-Based Login, Workspace Switching & Trusted Server `acting_role` (Phase 2D — Corrected)**
   - **`/login` (Default Participant Sign In):** Submits `requested_role: "participant"`, guides non-Participant accounts (`403 ROLE_NOT_ACTIVE`) cleanly to `/staff/login`, and preserves invitation return state.
   - **`/staff/login` (Staff & Administration Sign In):** Lets users choose **Volunteer Checker** (`volunteer`), **Organizer** (`organizer`), or **Administrator** (`admin`) and validates `requested_role` server-side via `login_user()` (UI selection never grants permissions).
   - **Workspace Switching & Administrator Attribution:** Updated `types.ts`, `labels.ts`, `errors.ts`, `AuthContext.tsx`, `RouteGuards.tsx`, `Shells.tsx`, and minimal `/admin` (`AdminWorkspacePage.tsx`, keeping Phase 3/4 Admin Console deferred) so multi-role accounts switch authorized workspaces cleanly while retaining `actor_role='admin'` attribution without impersonation.

5. **Administrator User Lifecycle & Organizer Boundary Lockdown (Phase 2E)**
   - Added `/api/v1/admin` blueprint (`eventsync/api/admin.py`):
     - `GET /api/v1/admin/users`, `GET /api/v1/admin/users/<user_id>`
     - `POST /api/v1/admin/users/<user_id>/suspend`, `POST /api/v1/admin/users/<user_id>/reactivate`
     - `POST /api/v1/admin/users/<user_id>/roles/<role>/revoke`
     - `POST /api/v1/admin/invitations`, `GET /api/v1/admin/invitations`, `GET /api/v1/admin/invitations/<invitation_id>`
     - `POST /api/v1/admin/invitations/<invitation_id>/resend`, `POST /api/v1/admin/invitations/<invitation_id>/revoke`
     - `GET /api/v1/admin/audit-logs`
   - Protects against self-suspension, self-admin-revocation, and revoking/suspending the last active Administrator (`409`).
   - Account suspension preserves `chk_users_active_suspended` (`is_active=False, suspended_at=<utc_now>`) and revokes active `volunteer_assignments` while publishing authoritative SSE revocation events. Reactivation restores `is_active=True, suspended_at=None` without erasing prior `verification_source`.
   - Locked down legacy Organizer global user deactivation/role revocation routes (`/api/v1/organizer/users/<id>/deactivate`, `/api/v1/organizer/users/<id>/roles/<role>/revoke`) to reject with `403 FORBIDDEN` and record a rejected audit log.
   - Added `POST /api/v1/organizer/volunteer-invitations/<id>/resend`.

6. **Environment Initialization & Database Safety Guards (Config Fix)**
   - `eventsync/config.py`: Added `assert_safe_database_url()` and `resolve_database_url()`, blocking missing `DATABASE_URL` and rejecting VolunteerConnect's `defaultdb`; deferred `BaseConfig.SQLALCHEMY_DATABASE_URI = None` until `.env` is loaded.
   - `eventsync/__init__.py` & `migrations/env.py`: Load `.env` (outside active `pytest` runs) before resolving or validating database URIs, removing unsafe localhost fallback.
   - `.env.example`: Documented `ACTIVATION_TOKEN_TTL_HOURS`, `ACTIVATION_RESEND_COOLDOWN_SECONDS`, `ROLE_INVITE_TTL_HOURS`, `FRONTEND_BASE_URL`, and SMTP configuration settings.

---

## 2. Modified & Created Files

| Category | File Path | Summary of Changes |
|---|---|---|
| **Config & Bootstrap** | `eventsync/config.py` | Safe URI guard (`assert_safe_database_url`), `resolve_database_url`, deferred `BaseConfig.SQLALCHEMY_DATABASE_URI`, activation/invite TTLs, SMTP settings |
| | `eventsync/__init__.py` | `.env`-first load, URI resolution, `admin_bp` & `invitations_bp` registration, `bootstrap-admin` CLI, updated `bootstrap-organizer` verification fields |
| | `migrations/env.py` | `.env`-first load outside `pytest` + `assert_safe_database_url()` validation |
| | `.env.example` | Documented activation, role invitation TTL, frontend URL, and SMTP settings |
| **Auth & Security** | `eventsync/auth/decorators.py` | `resolve_acting_role()`, unverified account blocking (`403 ACCOUNT_NOT_ACTIVATED`), trusted `g.acting_role` |
| | `eventsync/auth/__init__.py` | Exported `resolve_acting_role` |
| **Models & Schemas** | `eventsync/models/volunteer.py`, `eventsync/models/__init__.py` | Removed temporary `VolunteerInvitation` compatibility alias after updating all services |
| | `eventsync/schemas/auth.py`, `eventsync/schemas/volunteer.py`, `eventsync/schemas/__init__.py` | Added `ActivateAccountRequest`, `ResendActivationRequest`, `LoginRequest.requested_role`, 4-role `SwitchRoleRequest`, `InviteRoleRequest`, token-only `AcceptInvitationRequest` |
| **Services** | `eventsync/services/email_service.py` | **New.** Stdlib SMTP / safe local-noop email dispatcher masking recipients in logs and never logging tokens |
| | `eventsync/services/auth_service.py` | Activation signup/consume/resend, `requested_role` login validation, verified multi-role switch & logout |
| | `eventsync/services/invitation_service.py` | **New.** Unified 4-role `RoleInvitation` service, matrix validation, resend rotation, revoke, preview, authenticated verified acceptance |
| | `eventsync/services/admin_service.py` | **New.** Advisory-locked `bootstrap_initial_admin()`, user listing/detail/suspend/reactivate/role-revocation, platform audit logs |
| | `eventsync/services/volunteer_service.py` | Replaced duplicate invitation logic with thin Organizer-scoped delegates to `invitation_service`; added resend wrapper |
| | `eventsync/services/dashboard_service.py` | Migrated Organizer audit query from legacy alias to `RoleInvitation` (`invited_by == organizer_id` & `target_role == 'volunteer'`) |
| | `eventsync/services/outbox_service.py` | Blocked unverified accounts in `verify_stream_authorization()` |
| **API Blueprints** | `eventsync/api/auth.py` | Added `/activate`, `/resend-activation`, `requested_role` login, validated logout role |
| | `eventsync/api/invitations.py` | **New.** `/api/v1/invitations/preview` & `/api/v1/invitations/accept` |
| | `eventsync/api/admin.py` | **New.** `/api/v1/admin/*` user management, invitations, and platform audit routes |
| | `eventsync/api/organizer.py` | Added volunteer invitation resend route; locked legacy user deactivation/role-revoke routes to `403` |
| | `eventsync/api/volunteer.py` | Removed inline password/full_name acceptance flow |
| | `eventsync/api/__init__.py` | Exported `admin_bp` & `invitations_bp` |
| **Frontend** | `frontend/src/api/types.ts`, `errors.ts`, `utils/labels.ts` | Added `'admin'` role, `SignupResponse`, `ActivateAccountResponse`, `RoleInvitationPreview`, and natural non-technical error/role labels |
| | `frontend/src/auth/AuthContext.tsx`, `RouteGuards.tsx`, `components/Shells.tsx` | Added `requestedRole` login param, non-auto-login signup response, `'admin'` home routing, staff login redirects (`/staff/login`), and Administrator workspace indicator |
| | `frontend/src/pages/public/LoginPage.tsx`, `SignupPage.tsx` | Updated `/login` to Participant sign-in (removed `/volunteer/invite` link, added `/staff/login` link); updated `/signup` to email-verification screen + resend |
| | `frontend/src/pages/public/StaffLoginPage.tsx`, `ActivateAccountPage.tsx`, `InviteAcceptPage.tsx` | **New.** Dedicated role-based Staff/Admin login, email activation consumer (`/activate`), and unified email-driven invitation page (`/invitations/accept`) |
| | `frontend/src/pages/admin/AdminWorkspacePage.tsx`, `organizer/OrganizerVolunteersPage.tsx`, `App.tsx` | Minimal `/admin` landing & workspace switcher; email-only Organizer invite + Resend/Revoke buttons (raw token copy box removed); deleted `VolunteerInviteAcceptPage.tsx` |
| **Tests & Docs** | `tests/test_auth_and_roles.py`, `tests/test_postgres_concurrency.py`, `tests/test_phase2_activation_bootstrap_invitations.py` | Updated & added deferred Phase 2 tests including existing verified, existing unverified, email mismatch, preview privacy, email links, and role-based login |
| | `frontend-handoff/openapi.yaml`, `API_GUIDE.md`, `AUTH_FLOW.md`, `ARCHITECTURE_EXPANSION_PLAN.md`, `FINAL_TEST_REGISTER.md` | Synced OpenAPI & auth specs; updated phase progress & `FINAL_TEST_REGISTER.md` to **`43`** Pending Final Execution cases (`EXP-01` .. `EXP-24`) |

---

## 3. Lock Hierarchy & Concurrency Summary

1. **Email Activation (`activate_account` / `resend_activation`):**
   - Non-locking token hash lookup -> `db.session.rollback()` -> lock `users` (`FOR UPDATE`) -> lock `account_activation_tokens` (`FOR UPDATE`). Serializes cleanly with user suspension (`suspend_user_account` also locks `users` `FOR UPDATE` first) and concurrent activations (`[200, 409]`).
2. **Unified Role Invitation Acceptance (`accept_invitation`):**
   - Non-locking token hash & email lookup -> `db.session.rollback()` -> `lock_users_mixed(share_ids=..., update_ids=[target_user_id])` -> lock `user_roles` (`FOR UPDATE`) -> lock `role_invitations` (`FOR UPDATE`). Preserves the canonical `users -> user_roles -> role_invitations` hierarchy against resend, revocation, role revocation, and concurrent duplicate acceptances.
3. **Administrator Suspension & Role Revocation (`suspend_user_account`, `revoke_user_role`):**
   - Locks involved `users` sorted ascending without upgrading `FOR SHARE` to `FOR UPDATE` in PostgreSQL, verifies active Admin count before permitting self/last-admin changes, updates `user_roles` or `users.is_active`/`suspended_at`, revokes active `volunteer_assignments`, emits SSE outbox revocation events, and commits atomically.
4. **Initial Administrator Bootstrap (`bootstrap_initial_admin`):**
   - Acquires PostgreSQL `pg_advisory_xact_lock(730219481203)` before reading `UserRole` / `User`, preventing concurrent bootstrap races across processes.

---

## 4. Safe `bootstrap-admin` Operational Procedure

Before creating the initial Administrator account (after migration `0002` is approved and applied):

1. Ensure `DATABASE_URL` in `.env` targets `eventsync` (never `defaultdb`).
2. Prefer supplying the password via hidden interactive prompt, or inject it cleanly via process environment variable without CLI command arguments:
   ```powershell
   flask --app wsgi bootstrap-admin --email "admin@example.org" --full-name "EventSync Administrator"
   ```
   When `EVENTSYNC_BOOTSTRAP_ADMIN_PASSWORD` is unset, the CLI prompts interactively with masked input and confirmation (`min 12 chars`).

---

## 5. Static Review Verification & Findings Fixed

Static inspection checks executed across all modified/created files:
- **Syntax & Type Compilation:** `python -m py_compile` passed (`EXIT=0`) across modified Python modules and `npx tsc --noEmit` passed (`EXIT=0`) across `frontend/` after final edits.
- **Obsolete UI & Alias Cleanup:** `Select-String` confirmed **zero** remaining `VolunteerInvitation` / `volunteer_invitations` references inside `eventsync/` and **zero** remaining `/volunteer/invite`, `VolunteerInviteAccept`, `VolunteerInvitationPreview`, or manual `"Invitation Code"` references inside `frontend/src/` and `eventsync/`.
- **Static Defects Resolved:**
  1. In `eventsync/services/invitation_service.py` (`accept_invitation`), reordered `authenticated_user_id is None` before `user.is_active` check (`401` before `403` disclosure).
  2. In `eventsync/services/invitation_service.py` (`preview_invitation`), added `authenticated_user_id` mismatch protection (`403 EMAIL_MISMATCH` with zero target email/account disclosure) and suppressed suspended-account hints on unauthenticated previews.
  3. Removed two unused imports (`func`, `TestingConfig`) in `tests/test_phase2_activation_bootstrap_invitations.py`.
  4. Updated `email_service.py` expiration formatting to clear UTC text and corrected `"an Organizer"` / `"a Volunteer Checker"` phrasing.

## 6. Remaining Deviations / Queued Scope Before Phase 3 & Phase 4

1. **Cross-Tab Activation Context:** If a new invitee clicks `/activate?token=...` in a fresh browser tab and closes their `/signup` tab, they verify their email and sign in, then re-open their original invitation email link to complete role acceptance (preserving zero `localStorage` persistence of raw bearer tokens).
2. **Phase 3 & Phase 4 Scope Deferred:** Administrator event/session/check-in/correction operational service plumbing (Phase 3) and the 10 full Admin Console management pages (Phase 4) remain intentionally deferred pending Phase 2 approval.

---

## 7. Explicit Execution & Isolation Attestation

- **Deferred Execution Confirmed:** Zero tests (`pytest`), zero Alembic commands (`upgrade`/`downgrade`), zero SQL queries, zero database modifications, and zero Flask/Vite servers were executed during Phase 2.
- **Database Isolation Confirmed:** VolunteerConnect and `defaultdb` were untouched and are explicitly blocked by `assert_safe_database_url()`.
- **Next Gate (Requires User Approval):**
  1. User review & approval to run Alembic migration `0002` against `eventsync` (and `eventsync_test`).
  2. Progression to **Phase 3** (Admin event/session/check-in/correction operational privilege plumbing & OpenAPI update) or requested adjustments to Phase 2.
