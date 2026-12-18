# EventSync — Pre-Deployment Audit & Preparation Report (Phases 1, 2, 3A & 3B)

**Status:** Phase 1 (production foundations), Phase 2 (Git isolation), and Phase 3A (`eventsync_prod` provisioning & verification) are complete. **Phase 3B stopped at Step 1 (pre-migration safety checks)** because `eventsync_prod_app`'s production password is not configured in the non-interactive environment and Aiven Console backup status cannot be queried locally. **Zero migrations were executed.**

---

## 1. Git Isolation Result (Phase 2)

- **Dedicated Repository Initialized:** `D:/TechTrio/Month 3/Project 2 EventSync/.git/` (`git init`).
- **Resolution Verification:** Running `git rev-parse --show-toplevel` inside the EventSync directory resolves strictly to `D:/TechTrio/Month 3/Project 2 EventSync` (not the parent `D:/TechTrio` repository).
- **Parent Repository Isolation:** Zero commits, remotes, or pushes were created; nothing in `D:/TechTrio` (including VolunteerConnect or `Month%203/`) was modified, staged, or committed.
- **Tracked Scope Inspection:** `git status --short --untracked-files=all` inside EventSync lists only EventSync source, configuration, migration, test, and documentation files—zero unrelated TechTrio files appear.

---

## 2. `.gitignore` & Secret-Exclusion Status

Updated `.gitignore` to exclude:
- **Secrets & Environment Files:** `.env`, `.env.*` (with `!.env.example` kept trackable), `*.pem`, `*.key`, `*.crt`, `*.p12`.
- **Local Databases:** `*.db`, `*.sqlite`, `*.sqlite3`.
- **Python Environments, Caches & Build Artifacts:** `.venv/`, `venv/`, `env/`, `ENV/`, `__pycache__/`, `*.py[cod]`, `*$py.class`, `*.egg-info/`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `.coverage`, `htmlcov/`, `instance/`, `build/`.
- **Frontend Dependencies & Build Outputs:** `node_modules/`, `dist/`, `*.tsbuildinfo`, `.vercel/`.
- **Logs & OS Files:** `*.log`, `logs/`, `.DS_Store`, `Thumbs.db`.

**Secret Scan Result:**
- All `.env`, `node_modules/`, `dist/`, `frontend/tsconfig.tsbuildinfo`, `.pytest_cache/`, and `__pycache__/` paths are ignored by `git status`.
- Static scan across non-`.env` repository files found zero live Brevo keys, database passwords, or private keys (`test_brevo_email_service.py` contains only mock test strings).

---

## 3. Database Provider Recommendation & Trade-Offs

### Existing Context
- The existing Aiven PostgreSQL service (`volunteerconnect-db-volunteerconnect.i.aivencloud.com:20319`) currently hosts:
  - `defaultdb` (VolunteerConnect — **never access or modify**)
  - `eventsync` (EventSync development database)
  - `eventsync_test` (EventSync automated test database)
- TLS (`sslmode=require`) is required, and EventSync requires **direct / session-mode** PostgreSQL connectivity (`LISTEN/NOTIFY` in `outbox_service.py` + `SELECT ... FOR UPDATE`/`FOR SHARE` in `repositories/locks.py`).

### Options Comparison
| Option | Monthly Cost | Isolation & Reliability | Trade-Offs |
| :--- | :--- | :--- | :--- |
| **A. Dedicated logical DB (`eventsync_prod`) on existing Aiven PostgreSQL service** | **$0 incremental** | Logical database isolation (`eventsync_prod` != `defaultdb` / `eventsync` / `eventsync_test`), enforced by `EXPECTED_DATABASE_NAME` | Shares CPU, RAM, storage, and `max_connections` (small Aiven tiers typically cap around ~20–25 connections total) with VolunteerConnect and dev/test DBs; limited free-tier backup/PITR retention. |
| **B. Separate Aiven Free PostgreSQL service (if account quota permits)** | **$0** | Separate compute/connections from VolunteerConnect | Subject to Aiven free-tier limits (single free Postgres limit per org on some accounts) and limited backup retention. |
| **C. Render Managed PostgreSQL (Free vs Paid Starter/Basic)** | **$0 (Free) / ~$7+/mo (Paid)** | Full compute, network, and connection isolation in Render's region | **Render Free Postgres expires/deletes after 30 days** (unsuitable for production); paid tier adds monthly cost for durable storage and automated backups. |

### Least Expensive Safe Recommendation
- **Recommended MVP / Low-Cost Option:** Provision a dedicated logical database named **`eventsync_prod`** on the **existing Aiven PostgreSQL service** (or a second Aiven Free service if account quota allows), strictly isolated via `EXPECTED_DATABASE_NAME=eventsync_prod`, `sslmode=require`, and conservative Render pooling (`--workers 1 --worker-class gthread --threads 16`, `DB_POOL_SIZE=2`, `DB_MAX_OVERFLOW=2` => max 5 connections per instance, fitting within the observed `max_connections=20` cluster limit).
- **Recommended Upgrade for Durable Production:** Move `eventsync_prod` to a dedicated paid managed PostgreSQL instance (e.g., Render Starter/Basic or Aiven paid tier) once automated PITR backups and zero resource contention with VolunteerConnect are needed.

---

## 4. Intended Deployment Database & Connection Configuration

- **Intended Deployment Database Name:** `eventsync_prod` *(never `defaultdb`, `eventsync`, or `eventsync_test`)*.
- **Exact `DATABASE_URL` Format:**
  ```text
  postgresql+psycopg2://<db_user>:<db_password>@<db_host>:<db_port>/eventsync_prod?sslmode=require
  ```
  *(Note: `normalize_database_url()` also converts `postgres://` to `postgresql+psycopg2://`, and `assert_safe_database_url()` enforces `db_name == EXPECTED_DATABASE_NAME` while unconditionally blocking `defaultdb`, `eventsync_test`, and empty DB names.)*
- **Required Database Environment Variables (Render):**
  - `FLASK_ENV=production`
  - `DATABASE_URL=<connection-string-targeting-eventsync_prod-with-sslmode=require>`
  - `EXPECTED_DATABASE_NAME=eventsync_prod`
  - `DB_POOL_SIZE=2` *(shared Aiven tier with `max_connections=20`; `5` on dedicated DB)*
  - `DB_MAX_OVERFLOW=2` *(shared Aiven tier with `max_connections=20`; `5` on dedicated DB)*
  - `DB_POOL_RECYCLE_SECONDS=300`

---

## 5. Database Migration & Recovery Plan (Pending Approval)

1. **Provision Database (Approved Step):** Create the empty `eventsync_prod` database on the chosen PostgreSQL instance (never touching `defaultdb`, `eventsync`, or `eventsync_test`).
2. **Pre-Migration Identity Check (Read-Only):** With `FLASK_ENV=production`, `DATABASE_URL`, and `EXPECTED_DATABASE_NAME=eventsync_prod` set in the execution shell/environment, verify `SELECT current_database()` returns `eventsync_prod` and confirm no foreign tables exist.
3. **Pre-Migration Backup / Recovery Strategy:**
   - Before initial schema creation on empty `eventsync_prod`: recovery is dropping/recreating the empty database.
   - Before any future schema migration on live data: take a provider snapshot/logical `pg_dump` backup first. Migration `0002_admin_invite_activation` enforces `_assert_downgrade_safe` and refuses `alembic downgrade` once `admin` roles, `role_invitations`, `account_activation_tokens`, or post-0002 user verification/suspension records exist.
4. **Execute Migration (Target `eventsync_prod` Only):**
   ```bash
   python -m flask --app wsgi db upgrade
   ```
   *(Or via Render Pre-Deploy Command: `alembic upgrade head`, where `migrations/env.py` validates `DATABASE_URL` against `EXPECTED_DATABASE_NAME=eventsync_prod`.)*
5. **Verify Applied Revision:**
   ```bash
   python -m flask --app wsgi db current
   ```
   Confirm output reports `0002_admin_invite_activation (head)`.
6. **Provision Initial Administrator (One-Time Only):**
   - Fresh DB (new account): `flask --app wsgi bootstrap-admin --email <admin-email> --full-name "<Full Name>"`
   - Or if promoting a verified existing account later: `flask --app wsgi promote-existing-admin --email <existing-verified-email>` (enforces `current_database() == EXPECTED_DATABASE_NAME`).

---

## 6. Exact Render Configuration (Backend)

Using the isolated EventSync repository root (`D:/TechTrio/Month 3/Project 2 EventSync`):
- **Service Type:** Web Service (Python)
- **Root Directory:** `.`
- **Build Command:** `pip install -r requirements.txt`
- **Pre-Deploy Command:** `alembic upgrade head`
- **Start Command:**
  ```bash
  gunicorn --workers 1 --worker-class gthread --threads 16 --timeout 120 --keep-alive 5 --bind 0.0.0.0:$PORT wsgi:app
  ```
  *(Uses `gthread` so long-lived SSE connections do not exhaust sync workers; omits `--preload` so `start_pg_outbox_listener(app)` starts inside the worker process after `fork()`.)*
- **Health Check Path:** `/api/v1/health`

### Required Render Environment Variables
- `PYTHON_VERSION` (`3.12.8` or `3.13.x`)
- `FLASK_ENV=production`
- `SECRET_KEY` (random 64+ chars)
- `DATABASE_URL` (targeting `eventsync_prod` with `?sslmode=require`, direct/session mode)
- `EXPECTED_DATABASE_NAME=eventsync_prod`
- `DB_POOL_SIZE` (`2`), `DB_MAX_OVERFLOW` (`2`), `DB_POOL_RECYCLE_SECONDS` (`300`)

#### Maximum Connection Budget (Current Production Configuration)
- **Dedicated `LISTEN` connection:** `1` unpooled `psycopg2` connection per Render worker (`--workers 1`).
- **SQLAlchemy `QueuePool`:** `DB_POOL_SIZE=2` base connections + `DB_MAX_OVERFLOW=2` overflow connections.
- **Peak per Render worker:** `5` total PostgreSQL connections (`1` LISTEN + `2` pool + `2` overflow).
- **Two-instance deployment overlap:** Potentially `10` total EventSync connections concurrently during rolling cutover on the shared Aiven `max_connections=20` tier (prior to any pre-deploy step, Alembic runs `1` short-lived `NullPool` migration connection).
- `CORS_ALLOWED_ORIGINS` (exact `https://` Vercel frontend origin(s), no `*`, no trailing slash)
- `FRONTEND_BASE_URL` (exact `https://` Vercel frontend origin, no trailing slash)
- `SESSION_COOKIE_HTTPONLY=true`
- `SESSION_COOKIE_SECURE=true`
- `SESSION_COOKIE_SAMESITE` (`None` for separate `*.vercel.app` + `*.onrender.com` domains; `Lax` for custom subdomains under one root domain)
- `SESSION_COOKIE_DOMAIN` (blank unless sharing custom subdomains under one root domain)
- `TRUSTED_PROXY_COUNT=1`
- `CSRF_ENFORCED=true`
- `BREVO_API_KEY`, `BREVO_SENDER_EMAIL`, `BREVO_SENDER_NAME=EventSync`

---

## 7. Exact Vercel Configuration (Frontend)

Using the isolated EventSync repository root (`D:/TechTrio/Month 3/Project 2 EventSync`):
- **Framework Preset:** `Vite`
- **Root Directory:** `frontend`
- **Install Command:** `npm ci`
- **Build Command:** `npm run build` *(`tsc -b && vite build`)*
- **Output Directory:** `dist`
- **SPA Routing & API Proxy:** Configured via `frontend/vercel.json` (`/api/v1/:path*` -> `https://techtrio-i6ha.onrender.com/api/v1/:path*` before `/(.*)` -> `/index.html`).

### Required Vercel Environment Variables
- `VITE_API_BASE_URL=/api/v1` *(same-origin Vercel proxy path; only frontend env var; no backend secrets in Vercel)*

---

## 8. Phase 1 Summary & Remaining Blockers Requiring Approval

### Phase 1 Verified Fixes Already Applied
- `requirements.txt` (`requests==2.34.2`), `frontend/vercel.json`, `frontend/src/api/types.ts`.
- `eventsync/config.py`, `eventsync/__init__.py`, `eventsync/services/admin_service.py`, `migrations/env.py`, `.env.example`.
- `eventsync/services/outbox_service.py`, `eventsync/services/invitation_service.py`, and test updates in `tests/test_auth_and_roles.py` & `tests/test_phase2_activation_bootstrap_invitations.py`.

### Remaining Blockers Requiring User Approval
1. **Production Role Credential Setup:** Set a strong production password for `eventsync_prod_app` via your Aiven admin connection (`ALTER ROLE eventsync_prod_app WITH PASSWORD '<your-secret-password>';`) before configuring Render's `DATABASE_URL` (the ephemeral verification password was discarded and never logged).
2. **Git Remote & Initial Commit/Push:** Confirm target GitHub/Git remote URL and approve staging, committing, and pushing the isolated EventSync repository (keeping parent `D:/TechTrio` untouched).
3. **Migration & Admin Bootstrap Approval:** Approve running `0001`–`0002` migrations on `eventsync_prod` and provisioning the initial Administrator account.
4. **Cloud Service Creation & DNS/Cookie Decision:** Approve creating the Render + Vercel services and confirm whether to deploy on default `*.vercel.app` + `*.onrender.com` (`SameSite=None`) or custom subdomains under one root domain (`SameSite=Lax`, recommended to avoid strict third-party cookie blocking).
5. **Cluster Connection Budget:** Observed `14` active connections out of `max_connections=20` on the shared Aiven cluster; ensure idle local dev/QA connections are closed or keep `DB_POOL_SIZE=2`, `DB_MAX_OVERFLOW=2`, `--workers 1` on Render until upgraded to a dedicated PostgreSQL instance.

---

## 9. Phase 3A — `eventsync_prod` Provisioning & Verification Results

1. **Database Provisioning Result:**
   - Created dedicated PostgreSQL database **`eventsync_prod`** (`8054 kB`, `0` tables in `public` schema) on the existing Aiven PostgreSQL service.
   - Created dedicated least-privilege login role **`eventsync_prod_app`** as owner of `eventsync_prod` (`REVOKE ALL ON DATABASE eventsync_prod FROM PUBLIC; GRANT ALL PRIVILEGES ON DATABASE eventsync_prod TO eventsync_prod_app;`).
   - Zero Alembic migrations, tables, or rows were created.
2. **Aiven Service & Plan Confirmation:**
   - **Endpoint:** `volunteerconnect-db-volunteerconnect.i.aivencloud.com:20319` (`sslmode=require`)
   - **Engine:** `PostgreSQL 18.7` on `x86_64-pc-linux-gnu`
   - **Connection Capacity:** `max_connections = 20` (`14` active connections observed prior to provisioning; shared Aiven tier — `$0` incremental cost for an additional logical database).
   - **Existing Databases Confirmed Untouched:** `defaultdb` (`13 MB`), `eventsync` (`9518 kB`, Alembic `0002_admin_invite_activation`, local `.env` still targets `eventsync`), and `eventsync_test` (`9398 kB`). No existing roles or permissions were modified.
3. **Database Identity & TLS Verification:**
   - Connected directly as `eventsync_prod_app` to `eventsync_prod`:
     - `SELECT current_database()` -> `eventsync_prod`
     - `SELECT current_user` -> `eventsync_prod_app`
     - `pg_stat_ssl` -> `ssl = True`, `TLSv1.3`, `TLS_AES_256_GCM_SHA384`
     - `information_schema.tables` (`public`) -> `0` tables
4. **Application Role & Permission Status:**
   - `eventsync_prod_app` attributes: `LOGIN`, `NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`, `NOINHERIT`, `NOREPLICATION`, `NOBYPASSRLS`.
   - Verified `has_database_privilege('eventsync_prod', 'CREATE') = True`, `TEMP = True`, `has_schema_privilege('public', 'USAGE') = True`, `has_schema_privilege('public', 'CREATE') = True`.
   - Capable of executing Alembic DDL (`CREATE TABLE`, `CREATE TRIGGER`, `CREATE FUNCTION`), runtime CRUD, row locks, and `LISTEN/NOTIFY` inside `eventsync_prod` only.
5. **Production Connection Configuration Requirements:**
   - Keep development `.env` unchanged (still pointing at `eventsync`).
   - Never place production credentials in source files, `.env.example`, Git, or Vercel environment variables.
   - Set on Render only (after setting `eventsync_prod_app`'s production password):
     - `FLASK_ENV=production`
     - `DATABASE_URL=postgresql+psycopg2://eventsync_prod_app:<password>@volunteerconnect-db-volunteerconnect.i.aivencloud.com:20319/eventsync_prod?sslmode=require`
     - `EXPECTED_DATABASE_NAME=eventsync_prod`
     - `DB_POOL_SIZE=2`
     - `DB_MAX_OVERFLOW=2`
     - `DB_POOL_RECYCLE_SECONDS=300`

---

## 10. Phase 3B — Pre-Migration Safety Check Stop (Zero Migrations Executed)

### Pre-Migration Checks Performed
| Check | Result | Details |
| :--- | :--- | :--- |
| **1. Production Password Retrieval** | **BLOCKED (STOP)** | Neither `.env` nor process environment contains a production password or `eventsync_prod` URI, and non-interactive agent execution cannot receive a hidden terminal prompt (`Read-Host -AsSecureString`). |
| **2. Actual Production Connection (`eventsync_prod_app` -> `eventsync_prod`)** | **BLOCKED (STOP)** | Cannot authenticate as `eventsync_prod_app` without its production password (and superuser/admin migration is prohibited). |
| **3. Schema Creation Privileges** | **Verified in Phase 3A** | Phase 3A confirmed `eventsync_prod_app` owns `eventsync_prod` with `CREATE` on DB and `USAGE`/`CREATE` on `public` (`0` tables, TLSv1.3). |
| **4. PostgreSQL Connection Capacity** | **PASS (6 slots free)** | Observed `max_connections = 20` and `14` active connections (`1` `_aiven`, `1` `defaultdb`, `1` `eventsync`, `11` background/other). |
| **5. Empty `eventsync_prod` Check** | **Verified in Phase 3A** | `0` tables in `public`; not re-verified as `eventsync_prod_app` due to missing credential. |
| **6. Provider Backup / Snapshot Confirmation** | **UNVERIFIED (STOP)** | `avn` CLI is not installed; confirm automated backup/snapshot status in Aiven Console (`Backups` tab) prior to DDL. *(Note: `eventsync_prod` currently contains `0` tables and `0` rows.)* |
| **7. `EXPECTED_DATABASE_NAME` & Fallback Prevention** | **PASS (in code)** | `migrations/env.py` + `eventsync/config.py` require `EXPECTED_DATABASE_NAME=eventsync_prod` when `FLASK_ENV=production` and reject `defaultdb`, `eventsync_test`, and empty DB names. |

### Migration Result & Schema Verification
- **Migration Result:** **Not Executed** (stopped safely at Step 1 per safety protocol).
- **Final Alembic Revision on `eventsync_prod`:** None (`0` tables; no `alembic_version` table).
- **Existing Databases (`eventsync`, `eventsync_test`, `defaultdb`):** Completely untouched.

### Exact Steps to Unblock & Run Phase 3B Safely (PowerShell, Hidden Prompt, Zero Shell History)
1. **Confirm Aiven Backups:** In Aiven Console for `volunteerconnect-db-volunteerconnect`, verify backups/point-in-time recovery status.
2. **Set `eventsync_prod_app` Production Password (one-time, if not yet set):** Run via your Aiven admin connection using a hidden prompt (`Read-Host -AsSecureString`) and `ALTER ROLE eventsync_prod_app WITH PASSWORD %s;`.
3. **Run Pre-Checks + Migration in Your Local PowerShell Session (no `.env` edits, no shell-history secrets):**
   ```powershell
   $sec = Read-Host "Enter eventsync_prod_app password" -AsSecureString
   $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
   try {
     $pw = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
     $enc = [Uri]::EscapeDataString($pw)
     $env:FLASK_ENV = "production"
     $env:EXPECTED_DATABASE_NAME = "eventsync_prod"
     $env:DATABASE_URL = "postgresql+psycopg2://eventsync_prod_app:$enc@volunteerconnect-db-volunteerconnect.i.aivencloud.com:20319/eventsync_prod?sslmode=require"
     alembic current
     alembic upgrade head
     alembic current
   } finally {
     [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
     Remove-Item Env:DATABASE_URL, Env:EXPECTED_DATABASE_NAME, Env:FLASK_ENV -ErrorAction SilentlyContinue
   }
   ```
   *(Expected final `alembic current` output: `0002_admin_invite_activation (head)`. Using `alembic` directly runs `migrations/env.py` without invoking `create_app()` or `start_pg_outbox_listener()`, while still enforcing `EXPECTED_DATABASE_NAME=eventsync_prod`.)*
4. **Remaining Blockers:**
   - Execute the `eventsync_prod` migration above (or supply `EVENTSYNC_PROD_PASSWORD` in session env if you want the agent to execute and verify Step 2 & Step 3).
   - Provision initial Admin account (`bootstrap-admin` or `promote-existing-admin`) after migration.
   - Commit/push isolated EventSync Git repo and provision Render + Vercel services.
