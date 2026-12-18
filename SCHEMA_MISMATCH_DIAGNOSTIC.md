# EventSync — PostgreSQL Schema Mismatch Diagnostic Report

**Diagnostic Date:** 2026-12-16  
**Mode:** Strictly Read-Only Investigation (Zero migrations, zero DDL/DML changes, zero `.env` or code edits, zero `defaultdb` contact)  
**Triggering Symptom:** `GET /api/v1/sse/participant` returning HTTP 500 with `psycopg2.errors.UndefinedColumn: column users.email_verified_at does not exist`

---

## 1. Root Cause Classification & Supporting Evidence

**Classification:** **Migration `0002_admin_invitations_activation` has not been applied** to the `eventsync` PostgreSQL database.

### Supporting Evidence
1. **Live Schema Inspection (`eventsync`):** `alembic_version` currently holds **`0001_initial_schema`**. The `users` table still reflects the exact 7-column `0001` schema (`id`, `email`, `password_hash`, `full_name`, `is_active`, `created_at`, `updated_at`), `account_activation_tokens` does not exist, and `volunteer_invitations` has not yet been evolved to `role_invitations`.
2. **Codebase vs Schema State:** Phase 1 updates (`eventsync/models/user.py`, `eventsync/models/volunteer.py`, `eventsync/models/audit.py`, and `migrations/versions/0002_admin_invitations_activation.py`) were added on disk while migration execution was explicitly deferred pending approval.
3. **Running Flask Process:** Two Python processes (`PID 34692` and Werkzeug child `PID 28680`) running `python -m flask --app wsgi run --host 127.0.0.1 --port 5000` were started at **20:06:24** (after the Phase 1 model updates at 19:38). Because Flask CLI automatically loads `.env` before importing `wsgi`, the running server loaded the Phase 1 `User` SQLAlchemy model (which selects `email_verified_at`, `verification_source`, and `suspended_at`) and connected to the Aiven `eventsync` database still at revision `0001_initial_schema`.
4. **Configuration Nuance Worth Noting:**
   - In [eventsync/\_\_init\_\_.py](file:///d:/TechTrio/Month%203/Project%202%20EventSync/eventsync/__init__.py#L10-L19), `from eventsync.config import BaseConfig` runs at import time **before** `load_dotenv()` inside `create_app()`.
   - When invoked via `python -m flask --app wsgi ...` (`flask run` / `flask db`), Flask CLI loads `.env` prior to importing `wsgi.py`. However, running standalone `alembic` CLI directly (`migrations/env.py` uses `os.getenv("DATABASE_URL")`) or running `python wsgi.py` directly without `.env` pre-loaded in the shell would fall back to `alembic.ini` / `BaseConfig` defaults (`localhost:5432/eventsync`) instead of Aiven `eventsync`. Always use `python -m flask --app wsgi db ...` (or preload `.env`) when running Alembic commands.

---

## 2. Effective Database Target (Credentials Redacted)

- **Configuration Source Used by Running Flask CLI Process:** `.env` (loaded automatically by Flask CLI prior to importing `wsgi`)
- **Scheme:** `postgresql`
- **Host:** `volunteerconnect-db-volunteerconnect.i.aivencloud.com`
- **Port:** `20319`
- **Database Name (URI & `SELECT current_database()`):** `eventsync`
- **SSL Mode:** `require`
- **Safety Verification:** Live `SELECT current_database()` returned `'eventsync'`. `defaultdb` (VolunteerConnect) was never accessed.

---

## 3. Alembic Revision State

- **Current Revision in `eventsync.alembic_version`:** `0001_initial_schema`
- **Expected Predecessor (`down_revision` of `0002`):** `0001_initial_schema`
- **Expected Revision (`head` matching current models):** `0002_admin_invitations_activation`

---

## 4. Schema Elements Observed in `eventsync`

### Present (Matches `0001_initial_schema`)
- `users` columns: `id`, `email`, `password_hash`, `full_name`, `is_active`, `created_at`, `updated_at`
- `users` constraints observed: `users_pkey` plus `*_not_null` constraints on the 7 columns above
- `user_roles` table
- `volunteer_invitations` table *(pre-rename name)*

### Missing (Introduced in `0002_admin_invitations_activation`)
- `users.email_verified_at` (`TIMESTAMPTZ NULL`)
- `users.verification_source` (`VARCHAR(30) NULL`)
- `users.suspended_at` (`TIMESTAMPTZ NULL`)
- `users` check constraints: `chk_users_active_suspended`, `chk_users_verification_source`, `chk_users_verification_pair`
- `account_activation_tokens` table (`uq_activation_tokens_token_hash`, `chk_activation_tokens_expiry`, `chk_activation_tokens_used_xor_revoked`, `idx_activation_tokens_active_lookup`)
- `role_invitations` table (`volunteer_invitations` rename + `target_role`, `invited_by_role`, `resent_count`, `last_resent_at`, `chk_role_invites_*`, `uq_pending_role_invite_email_role`, `idx_role_invites_role_status_created`, `idx_role_invites_invited_by`)
- Expanded `'admin'` value inside `chk_user_roles_role` and `chk_audit_logs_actor_role`

---

## 5. Flask Process Restart Assessment

- **Does the running process have stale models?** **No.** Process creation time (`20:06:24`) is after the last Phase 1 Python edit (`19:39:43`), and the `UndefinedColumn: column users.email_verified_at does not exist` error itself confirms the running process is executing the updated Phase 1 `User` model against `eventsync`.
- **Should it be restarted during remediation?** **Yes, cleanly stop and restart it around migration `0002`:**
  1. Stopping the server during DDL prevents active request/SSE worker connections from querying un-migrated columns mid-transaction and avoids `psycopg2` connection/cursor state lingering across table renames (`volunteer_invitations` → `role_invitations`).
  2. Starting it cleanly after `0002` ensures a fresh SQLAlchemy connection pool and PG `LISTEN` connection against the `0002` schema.

---

## 6. Safe Ordered Remediation Proposal (Awaiting Approval — Not Executed)

1. **Pre-check Target Safety (Read-Only):** Confirm `.env` `DATABASE_URL` resolves to `eventsync` (never `defaultdb`) and stop the running Flask dev processes (`PID 34692` / `PID 28680`).
2. **Verify Current Migration Head (Via Flask-Migrate so `.env` loads cleanly):**
   ```powershell
   python -m flask --app wsgi db current
   ```
   Confirm output shows `0001_initial_schema` against `eventsync`.
3. **Inspect Existing `users` Data Impact Before Running `0002` (Read-Only):** Check row counts on `eventsync.users` (`is_active = true` vs `is_active = false`) to confirm the deterministic `legacy_backfill` and `suspended_at` backfill scope.
4. **Apply Migration `0002` to `eventsync`:**
   ```powershell
   python -m flask --app wsgi db upgrade
   ```
   *(Note: Use `flask --app wsgi db upgrade` rather than bare `alembic upgrade head` so Flask's dotenv loading ensures `DATABASE_URL` targets Aiven `eventsync`, not `alembic.ini`'s local fallback.)*
5. **Verify Applied Revision & Schema:**
   Run read-only verification confirming `alembic_version = 0002_admin_invitations_activation`, all 3 new `users` columns + 3 `CHECK` constraints, `account_activation_tokens`, and `role_invitations` exist in `eventsync`.
6. *(Optional code hardening once approved):* Move `load_dotenv()` ahead of `from eventsync.config import BaseConfig` in `eventsync/__init__.py` (or evaluate `DATABASE_URL` lazily) and load `.env` in `migrations/env.py` so bare `python` / `alembic` invocations match `flask --app wsgi` behavior.
7. **Restart Flask Dev Server & Re-test `GET /api/v1/sse/participant`:** Confirm HTTP 200 (or expected 401 when unauthenticated) instead of HTTP 500 `UndefinedColumn`.

**Awaiting your explicit approval before executing any database migration or server restart.**
