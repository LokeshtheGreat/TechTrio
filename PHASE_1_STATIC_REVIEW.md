# EventSync — Phase 1 Static Review Report

**Review Date:** 2026-12-16  
**Correction Pass Applied:** 2026-12-16 (All Approved Phase 1 Fixes Applied; Phase 2 Not Started)  
**Scope Inspected:** Phase 1 model updates (`eventsync/models/user.py`, `eventsync/models/volunteer.py`, `eventsync/models/audit.py`, `eventsync/models/__init__.py`), account deactivation (`eventsync/services/auth_service.py`), lock helpers (`eventsync/repositories/locks.py`), Alembic migration (`migrations/versions/0002_admin_invitations_activation.py`), test isolation (`tests/conftest.py`), and all callers across `eventsync/` and `tests/`.  
**Execution Policy Compliance:** Zero tests, Alembic commands, DB queries, or servers were executed. Only approved Phase 1 corrections were applied; Phase 2 implementation has not begun.

---

## Executive Summary

Phase 1 introduces clean foundations for 4-role support (`'admin'`), account activation (`account_activation_tokens` + `users.email_verified_at`), and in-place invitation evolution (`role_invitations`). However, static inspection identified **9 concrete findings** (**2 Critical**, **2 High**, **3 Medium**, **2 Low**) that should be reviewed and resolved cleanly before running migrations or advancing through Phase 2:

- **Critical findings** affect `0002` downgrade safety (mid-downgrade constraint violations and silent loss of Admin/Organizer invitation data).
- **High findings** affect `users.is_active` vs `users.suspended_at` state consistency and hidden semantic incompatibilities behind the temporary `VolunteerInvitation = RoleInvitation` alias.

---

## Findings Register

### [CRITICAL-1] Unsafe `downgrade()` Can Fail Mid-Migration & Silently Lose Data (`migrations/versions/0002_admin_invitations_activation.py` L125–182)

- **Exact Location:** `migrations/versions/0002_admin_invitations_activation.py` lines 125–182.
- **Issue Details:**
  1. `downgrade()` unconditionally drops `target_role`, `invited_by_role`, `resent_count`, and `last_resent_at` (`L131–138`), silently destroying historical distinction between Organizer invitations and Volunteer invitations before renaming back to `volunteer_invitations`.
  2. If the same email holds both a pending `organizer` invite and a pending `volunteer` invite, recreating the narrower partial unique index `uq_pending_invite_email_lower` on `(LOWER(email))` (`L141–148`) will raise `UniqueViolation` mid-downgrade after columns were already dropped.
  3. If any row exists in `user_roles` with `role = 'admin'` or in `audit_logs` with `actor_role = 'admin'`, `op.create_check_constraint` (`L152–175`) will abort with `CheckViolation` mid-downgrade.
  4. `op.drop_table("account_activation_tokens")` (`L178`) and `batch_op.drop_column("suspended_at")` / `email_verified_at` (`L181–182`) silently discard activation tokens, suspension timestamps, and verification timestamps.
  5. *Note on `tests/conftest.py` (`L47`):* `conftest.py` runs `command.downgrade(alembic_cfg, "base")` at test-session teardown after PostgreSQL tests populate `admin` and `role_invitations` rows.
- **Blocks Phase 2?** **No for Phase 2 code edits, YES before executing production/staging downgrades** (and affects test teardown in `conftest.py` once `EXP-*` tests create `admin` rows!).
- **Recommended Correction:**
  - Add pre-flight guard checks at the top of `downgrade()` (before any DDL mutations) that abort cleanly with an explicit `RuntimeError` if `'admin'` roles, `'admin'` audit logs, non-volunteer/admin-issued `role_invitations`, `account_activation_tokens`, or `suspended_at` rows exist—unless an explicit non-production cleanup context clears tables first (and update `conftest.py` teardown at verification time rather than silently deleting production history).

---

### [CRITICAL-2] Missing `NULL` & Account-Status Semantics on Downgrade of `role_invitations` Dual-Invite Index + Constraint Recreate Order (`0002_admin_invitations_activation.py` L88–122 & L129–163)

- **Exact Location:** `migrations/versions/0002_admin_invitations_activation.py` lines 88–122 (upgrade) and lines 129–175 (downgrade), specifically comparing PostgreSQL vs SQLite paths.
- **Issue Details:**
  - On **SQLite**, `op.batch_alter_table("role_invitations")` (`L91`) and `batch_alter_table("user_roles")` / `audit_logs` (`L74–85`) recreate tables from SQLite schema reflection. `0001_initial_schema.py` created `idx_volunteer_invites_accepted_user` (`L181`) with `sqlite_where=sa.text("accepted_user_id IS NOT NULL")`, and `volunteer_invitations` has inline `unique=True` on `token_hash` (unnamed in SQLite). During Alembic SQLite batch rebuilds without naming conventions or explicit index handling, SQLite `batch_alter_table` can strip `sqlite_where` partial clauses or emit reflection mismatches on constraints.
  - On **PostgreSQL**, `op.rename_table("volunteer_invitations", "role_invitations")` preserves existing PK (`volunteer_invitations_pkey`), FK names (`volunteer_invitations_invited_by_fkey`, `volunteer_invitations_accepted_user_id_fkey`), and index (`idx_volunteer_invites_accepted_user`) intact—which works safely with PostgreSQL `ALTER TABLE` (no batch copy needed) — whereas using `op.batch_alter_table("role_invitations")` triggers batch reflection cleanly on PG only for `add_column`/`create_check_constraint`, though naming inconsistency remains (`volunteer_invitations_pkey` on table `role_invitations`).
- **Blocks Phase 2?** **Medium impact now; recommended fix before migration execution.**
- **Recommended Correction:**
  - Replace `with op.batch_alter_table("role_invitations")` on PostgreSQL with direct `op.add_column` / `op.create_check_constraint` inside `if is_pg:`, reserving `batch_alter_table` strictly for `else:` (SQLite), and explicitly specify naming/partial indexes during SQLite batch rebuilds if needed.

---

### [HIGH-1] Inconsistent Account-State Coupling Between `users.is_active` and `users.suspended_at` (`eventsync/models/user.py` L21–23, `auth_service.py` L260, `0002` L27–33)

- **Exact Location:**
  - `eventsync/models/user.py` lines 21–23 (`is_active`, `email_verified_at`, `suspended_at`)
  - `eventsync/services/auth_service.py` line 260 (`target.is_active = False` without setting `suspended_at`)
  - `migrations/versions/0002_admin_invitations_activation.py` lines 27–33
- **Issue Details:**
  - Unlike `user_roles` (`chk_user_roles_active_revoked`) and `registrations` (`chk_registrations_cancel_ts`), `users` lacks any `CHECK` constraint linking `is_active` and `suspended_at`.
  - Existing disabled accounts (`is_active = false`) and `auth_service.deactivate_user_account()` leave `suspended_at = NULL`.
  - Without defining whether `is_active = false` always requires `suspended_at IS NOT NULL` (and `is_active = true` always requires `suspended_at IS NULL`), Phase 2 could produce mixed states (`is_active = false, suspended_at = NULL` vs `is_active = false, suspended_at = <ts>`, or `is_active = true` with stale `suspended_at`!).
- **Blocks Phase 2?** **Yes — must resolve state definition before implementing Admin `suspend` / `reactivate` in Phase 2.**
- **Recommended Correction:**
  - Adopt the same clean invariant already used in `user_roles` and `volunteer_assignments`:
    `(is_active = true AND suspended_at IS NULL) OR (is_active = false AND suspended_at IS NOT NULL)` (`chk_users_active_suspended`).
  - In `0002` backfill: set `suspended_at = COALESCE(updated_at, created_at, CURRENT_TIMESTAMP)` for any legacy row with `is_active = false` before adding `chk_users_active_suspended`.
  - Ensure Phase 2 `suspend` sets both `is_active = False, suspended_at = now` and `reactivate` clears `is_active = True, suspended_at = NULL`, while account activation strictly checks `is_active == True` and never touches `is_active` or `suspended_at`.

---

### [HIGH-2] Temporary Alias `VolunteerInvitation = RoleInvitation` Conceals Breaking Mixed-Role Semantics (`eventsync/models/volunteer.py` L89, `eventsync/services/volunteer_service.py` L105–360)

- **Exact Location:**
  - `eventsync/models/volunteer.py` line 89 (`VolunteerInvitation = RoleInvitation`)
  - `eventsync/services/volunteer_service.py` lines 105–109, 180–193, 225–249, 266–360
  - `eventsync/services/dashboard_service.py` line 291
- **Issue Details:**
  - While the alias keeps Python imports working temporarily, existing query logic in `volunteer_service.py` assumes **every** row in `role_invitations` is a Volunteer invitation:
    1. `invite_volunteer()` (`L105–109`) checks `WHERE lower(email) == normalized_email AND status == 'pending'` **without filtering `target_role == 'volunteer'`** — an Organizer inviting someone as a Volunteer would fail if an Admin already sent them an Organizer invitation.
    2. `list_organizer_invitations()` (`L180–185`) filters `invited_by == organizer_id` without filtering `target_role == 'volunteer'`.
    3. `accept_volunteer_invitation()` (`L321–325`, `L341–343`, `L376`) ignores `inv.target_role` and hardcodes granting `"volunteer"` + setting `session["active_role"] = "volunteer"`, which would grant the wrong role if fed an `organizer` token.
    4. `dashboard_service.list_audit_logs()` (`L291`) queries `VolunteerInvitation` by `invited_by == organizer_id` without scoping `target_role == 'volunteer'` (if an Organizer were ever promoted to Admin later, Organizer Audit Logs could surface Admin-issued invitations).
- **Blocks Phase 2?** **This IS the primary refactor required inside Phase 2** (must not expose Admin invitations while legacy `volunteer_service.py` uses unfiltered queries).
- **Recommended Correction:**
  - Proceed cleanly in Phase 2: refactor `volunteer_service.py` to delegate to unified `invitation_service.py`, scoping Organizer operations strictly to `target_role == 'volunteer'` and `invited_by == organizer_id`, and having `accept_invitation` honor `inv.target_role` (`'organizer' | 'volunteer'`) and `email_verified_at IS NOT NULL`. Remove the temporary `VolunteerInvitation` alias once refactored (or keep only with explicit deprecation comment).

---

### [MEDIUM-1] Legacy `email_verified_at` Backfill Conflates Grandfathered Accounts With Genuine Email Verification (`0002_admin_invitations_activation.py` L31–33)

- **Exact Location:** `migrations/versions/0002_admin_invitations_activation.py` line 33:
  `UPDATE users SET email_verified_at = created_at WHERE email_verified_at IS NULL`
- **Issue Details:**
  1. Setting `email_verified_at = created_at` makes legacy accounts look as though their email addresses were verified at account creation, hiding the fact that they were grandfathered during migration `0002`.
  2. Backfilling disabled rows (`is_active = false`) sets `email_verified_at` on accounts that were deactivated prior to `0002` (though `is_active` remains `false`).
  3. Although `users.created_at` is `NOT NULL` in schema, `COALESCE(created_at, CURRENT_TIMESTAMP)` is safer against edge cases.
- **Blocks Phase 2?** **No, but recommended improvement before running `0002`.**
- **Recommended Correction:**
  - Add an explicit nullable/string `verification_source` column (`VARCHAR(30)`, `'legacy_backfill' | 'email_token' | 'admin_bootstrap'`) on `users` — or restrict the `UPDATE` explicitly to `WHERE email_verified_at IS NULL AND is_active = true` (leaving disabled accounts unverified and disabled, or marking `verification_source = 'legacy_backfill'` cleanly with `COALESCE(created_at, CURRENT_TIMESTAMP)`). Doing so accurately distinguishes legacy usability from genuine token verification without locking out any existing active user.

---

### [MEDIUM-2] Lock Ordering Hazard on `account_activation_tokens` & Legacy `accept_volunteer_invitation` (`eventsync/repositories/locks.py` L245–290, `volunteer_service.py` L266–310)

- **Exact Location:**
  - `eventsync/repositories/locks.py` lines 245–290 (`lock_activation_token_by_hash`, `lock_unused_activation_tokens_for_user`, `lock_role_invitation_by_id`, `lock_role_invitation_by_hash`)
  - `eventsync/services/volunteer_service.py` lines 266–310 (`accept_volunteer_invitation`)
- **Issue Details:**
  1. In `accept_volunteer_invitation()` (`L267`), the existing code acquires an exclusive lock on `role_invitations` (`FOR UPDATE`) **before** locking `users` (`L308`) and `user_roles` (`L321`). Meanwhile, `invite_volunteer()` (`L75`) locks `users` → `user_roles` → `role_invitations`. Calling `lock_role_invitation_by_hash()` directly before `lock_users()` creates a lock-order inversion risk (`40P01` deadlock) against concurrent user suspension or invitation resend/revoke.
  2. Similarly, `lock_activation_token_by_hash()` must **not** be called first during account activation before locking `users` (`FOR UPDATE`), because resending activation (`users` → `account_activation_tokens`) or suspending a user (`users` → `account_activation_tokens`) locks `users` first!
  3. Notice also: `account_activation_tokens` and `role_invitations` lock ordering must be formalized in `locks.py` docstrings:
     `users (id ASC) -> account_activation_tokens (id ASC) -> user_roles (id ASC) -> role_invitations (id ASC) -> events -> sessions -> volunteer_assignments -> registrations -> correction_requests -> checkin_tokens -> checkins`.
- **Blocks Phase 2?** **No for Phase 1 code; MUST be followed when writing Phase 2 `activate_account` and `accept_invitation` services.**
- **Recommended Correction:**
  - Update `locks.py` docstrings to state the canonical lock order explicitly, and implement Phase 2 token-consumption endpoints (`activate_account`, `accept_invitation`) using the **non-locking lookup → `db.session.rollback()` → lock `users` first → lock token/invitation (`FOR UPDATE`)** pattern already proven in `checkin_service.submit_checkin()`.

---

### [MEDIUM-3] `role_invitations` Historical Column Defaults & Self-Invitation / Account-Activation Constraints (`0002` L92–113, `models/volunteer.py` L17–32)

- **Exact Location:** `eventsync/models/volunteer.py` lines 17–32 and `0002` lines 92–113.
- **Issue Details:**
  - `RoleInvitation` sets `server_default="volunteer"` on `target_role` and `server_default="organizer"` on `invited_by_role`. While appropriate for backfilling existing `volunteer_invitations` rows during `0002`, keeping `server_default` permanently allows raw SQL inserts omitting `target_role`/`invited_by_role` to silently default to Organizer inviting Volunteer. Dropping the `server_default` on those two columns after the backfill step (or keeping explicit application assignment) prevents accidental misattribution.
  - There is no missing `CHECK` constraint issue on `account_activation_tokens`, though adding a `CHECK` constraint `invited_by <> accepted_user_id`? Wait: can an existing Admin invite *themselves* as Volunteer or Organizer? Checking that in service logic vs DB constraint: better in service logic (`Self-invitation forbidden` or allowed if Admin wants Organizer role — leaving DB flexible and validating cleanly in service!).
- **Blocks Phase 2?** **No.**
- **Recommended Correction:** Keep explicit `target_role` and `invited_by_role` required on every service insert (no reliance on DB defaults in Python); optionally `alter_column` removing `server_default` after migration `0002` populates legacy rows.

---

### [LOW-1] Legacy PostgreSQL Index/Constraint Names Left Behind After Table Rename (`0002` L89, `models/volunteer.py` L61–85)

- **Exact Location:** `migrations/versions/0002_admin_invitations_activation.py` lines 88–89 and `eventsync/models/volunteer.py` lines 61–85.
- **Issue Details:**
  - After renaming `volunteer_invitations` → `role_invitations`, constraints `chk_volunteer_invites_status`, `chk_volunteer_invites_expiry`, `chk_volunteer_invites_state`, `idx_volunteer_invites_accepted_user`, and PostgreSQL auto-named PK/FK constraints (`volunteer_invitations_pkey`, `volunteer_invitations_token_hash_key`, etc.) keep the `volunteer_invites` prefix alongside new `chk_role_invites_*` and `uq_pending_role_invite_email_role`.
  - Code functionality is unaffected (models match constraint names identically), though naming is slightly mixed in schema inspections.
- **Blocks Phase 2?** **No.**
- **Recommended Correction:** Optional cosmetic normalization (rename `idx_volunteer_invites_*` and `chk_volunteer_invites_*` in PostgreSQL or document preserved legacy constraint names cleanly to avoid unnecessary `ALTER` churn on existing constraints).

---

### [LOW-2] Missing Performance Indexes for Admin Platform Queries (`models/user.py`, `models/volunteer.py`)

- **Exact Location:** `eventsync/models/user.py` (`AccountActivationToken`), `eventsync/models/volunteer.py` (`RoleInvitation`).
- **Issue Details:**
  - `Admin` Overview & Invitation Management filter `role_invitations` by `target_role`, `status`, and `invited_by` (`GET /api/v1/admin/invitations?target_role=&status=&inviter_id=`). Currently only `uq_pending_role_invite_email_role` and `idx_volunteer_invites_accepted_user` exist.
- **Blocks Phase 2?** **No.**
- **Recommended Correction:** Add composite index `idx_role_invites_role_status_created` on `(target_role, status, created_at)` and `idx_role_invites_invited_by` on `(invited_by, created_at)` cleanly if desired before migration execution.

---

## Summary Matrix & Resolution Status

| Finding | Severity | Summary | Resolution Status (Post-Correction) |
| :--- | :---: | :--- | :--- |
| `CRITICAL-1` | Critical | `downgrade()` fails mid-way or loses `'admin'`/`organizer` invite/activation/suspension data | **RESOLVED** — `_assert_downgrade_safe()` preflight checks 10 data conditions (empty `account_activation_tokens` allowed; non-empty/incompatible records abort with `RuntimeError` before DDL); `tests/conftest.py` cleans verified `eventsync_test` before teardown downgrade |
| `CRITICAL-2` | Critical | `0002` `batch_alter_table` used on PG `role_invitations` + SQLite partial/expression index & unnamed constraint risk | **RESOLVED** — PostgreSQL uses direct `op.add_column`/`op.create_check_constraint`/`op.drop_constraint`; SQLite explicitly uses `_SQLITE_NAMING_CONVENTION` and drops/recreates `uq_users_email_lower`, `uq_active_user_role`, `idx_user_roles_user_active`, and `idx_volunteer_invites_accepted_user` |
| `HIGH-1` | High | Missing `CHECK` & backfill tying `users.is_active` and `users.suspended_at` | **RESOLVED** — Added `chk_users_active_suspended`, backfilled disabled accounts (`COALESCE(updated_at, created_at, CURRENT_TIMESTAMP)`), and updated `auth_service.deactivate_user_account()` & `signup_participant()` |
| `HIGH-2` | High | `VolunteerInvitation = RoleInvitation` alias leaves legacy `volunteer_service.py` unfiltered by `target_role` | **DEFERRED TO PHASE 2 (Expected)** — Intentional Phase 1 compatibility bridge; Phase 2 will replace/delegate `volunteer_service.py` to `invitation_service.py` before Organizer invitations go live |
| `MEDIUM-1` | Medium | `email_verified_at = created_at` conflates legacy backfill with real email verification | **RESOLVED** — Added `users.verification_source` (`'legacy_backfill'`, `'email_token'`, `'admin_bootstrap'`), `chk_users_verification_source`, `chk_users_verification_pair`, and restricted `0002` backfill to `WHERE is_active = true AND email_verified_at IS NULL` |
| `MEDIUM-2` | Medium | `accept_volunteer_invitation` locks invite before `users`; `account_activation_tokens` needs non-locking pre-lookup rule | **RESOLVED (Docstring / Phase 2 Guardrail)** — Canonical lock order (`users -> account_activation_tokens -> user_roles -> role_invitations -> ...`) and pre-lookup pattern formalized in `eventsync/repositories/locks.py` for Phase 2 services |
| `MEDIUM-3` | Medium | `server_default` remains on `target_role`/`invited_by_role` after backfill | **DEFERRED TO PHASE 2** — Retained intentionally while unrefactored Phase 1 `volunteer_service.invite_volunteer()` omits those columns; can drop defaults once Phase 2 updates all writers |
| `LOW-1` | Low | Mixed `chk_volunteer_invites_*` vs `chk_role_invites_*` names post-rename | **ACCEPTED AS DOCUMENTED** — Preserves `0001` constraint/index names in place without unnecessary `ALTER` churn |
| `LOW-2` | Low | Missing Admin list indexes on `role_invitations` | **RESOLVED** — Added `idx_role_invites_role_status_created` and `idx_role_invites_invited_by` in `RoleInvitation` and `0002` |

---

## Remaining Risks Entering Phase 2

1. **Unrefactored `volunteer_service.py` (`HIGH-2` / `MEDIUM-2`):** Do not expose Organizer invitations or `role_invitations` rows with `target_role = 'organizer'` until Phase 2 updates `volunteer_service.py` / introduces `invitation_service.py` with explicit `target_role` scoping and `users`-first locking.
2. **Legacy Organizer User/Role Endpoints (`eventsync/api/organizer.py` L315–330):** Ordinary Organizers currently retain access to `POST /organizer/users/{id}/deactivate` and `/roles/{role}/revoke`; Phase 2 must move platform account suspension/deactivation and global role revocation strictly to `/api/v1/admin/*`.
3. **Unverified Runtime Migration & Triggers:** Both PostgreSQL (`eventsync_test`) and SQLite migration paths + `0002` preflight downgrade guard remain verified by static inspection only until final verification (`EXP-15`).
