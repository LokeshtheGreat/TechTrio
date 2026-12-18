# EventSync — Operations & Deployment Runbook

> **Database Isolation Warning:** EventSync shares an Aiven PostgreSQL service with VolunteerConnect. Never target `defaultdb` or VolunteerConnect's database. EventSync must run strictly against `eventsync` (application) and `eventsync_test` (automated tests). Never print, commit, or expose `.env` credentials.

---

## 1. Environment Configuration Requirements

Copy `.env.example` to `.env` and populate every required variable before starting the application:

| Variable | Purpose | Development Default / Guidance |
| :--- | :--- | :--- |
| `FLASK_ENV` | Flask runtime mode | `development` (local) / `production` (prod) |
| `SECRET_KEY` | Session cookie signing key | Cryptographically random 64+ char secret in production |
| `DATABASE_URL` | Primary application DB URI (`eventsync`) | `postgresql+psycopg2://...sslmode=require.../eventsync` |
| `TEST_DATABASE_URL` | Isolated test DB URI (`eventsync_test`) | Must target `eventsync_test` (enforced by safety guard in `tests/conftest.py`) |
| `SESSION_COOKIE_HTTPONLY` | Prevent JS cookie access | `true` |
| `SESSION_COOKIE_SECURE` | Require HTTPS for cookies | `false` on HTTP `localhost`; **`true` in HTTPS production** |
| `SESSION_COOKIE_SAMESITE` | Cross-site cookie protection | `Lax` (when behind same-origin proxy / Vite proxy); `None` only if cross-origin with HTTPS `Secure=true` |
| `CORS_ALLOWED_ORIGINS` | Allowed browser origins | `http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173,http://127.0.0.1:5173` |
| `CHECKIN_TOKEN_TTL_SECONDS` | Short-lived check-in code lifetime | Configurable (default `900` = 15 min) |
| `CHECKIN_WINDOW_OPEN_MINUTES_BEFORE` | Check-in opening offset before `starts_at` | Configurable (default `30` min) |
| `CHECKIN_WINDOW_CLOSE_MINUTES_AFTER` | Check-in closing grace after `ends_at` | Configurable (default `0` min) |
| `ALLOW_TOKEN_REFRESH_BEFORE_CHECKIN_WINDOW` | Allow code rotation prior to window | Configurable (`true` default) |
| `VOLUNTEER_INVITE_TTL_HOURS` | Volunteer invitation expiry | Configurable (`72` hours) |
| `CORRECTION_WINDOW_HOURS_AFTER_SESSION` | Correction cutoff after `ends_at` | Blank = unrestricted while organizer manages event |
| `VOLUNTEER_SSE_MASK_EMAIL` | Mask participant email for volunteers | `true` (recommended) |
| `EVENT_CANCELLATION_MODE` | Event cancellation child check | `require_sessions_cancelled` |
| `FRONTEND_BASE_URL` | Frontend base URL used in verification and invitation links | `http://localhost:5173` |
| `BREVO_API_KEY` | Brevo transactional HTTP v3 API key (`xkeysib-...`, backend-only) | Required in `.env` for live email dispatch |
| `BREVO_SENDER_EMAIL` | Verified Brevo sender email address | Verified sender from your Brevo account |
| `BREVO_SENDER_NAME` | Display name shown to email recipients | `EventSync` |
| `BREVO_TIMEOUT_SECONDS` | HTTP request timeout for Brevo calls | `10.0` |
| `BREVO_MAX_RETRIES` | Bounded retries for transient timeout / `429` / `5xx` errors | `2` |
| `BREVO_RETRY_BACKOFF_SECONDS` | Linear retry delay multiplier between transient retries | `0.5` |
| `OUTBOX_POLL_INTERVAL_SECONDS` | Outbox relay polling interval | `0.5` |
| `SSE_HEARTBEAT_SECONDS` | SSE heartbeat & auth recheck interval | `15` |
| `SSE_RETRY_MS` | SSE client `EventSource` retry delay | `3000` |
| `REDIS_URL` | Optional multi-worker SSE pub/sub channel | Blank uses PostgreSQL `LISTEN/NOTIFY` + DB polling |

Secret handling verification: `.gitignore` ignores `.env`, `*.db`, `*.sqlite`, `.venv/`, `venv/`, `node_modules/`, and `dist/`.

---

## 2. Database Initialization & Provisioning (First-Time Setup)

1. Confirm `.env` `DATABASE_URL` points to `eventsync` (and `TEST_DATABASE_URL` to `eventsync_test`).
2. Apply Alembic schema migrations to the target `eventsync` database:
   ```powershell
   alembic upgrade head
   ```
3. **Provision the Initial Administrator (One-Time Only):**
   Use whichever workflow fits your database state (both serialize under a PostgreSQL transaction advisory lock and fail once any Administrator role exists):
   - **Option A — Create a brand-new initial Administrator account** *(refuses existing email addresses; reads password from `EVENTSYNC_BOOTSTRAP_ADMIN_PASSWORD` or hidden interactive prompt; never accepts `--password` flags)*:
     ```powershell
     flask --app wsgi bootstrap-admin --email admin@example.com --full-name "Platform Admin"
     ```
   - **Option B — Promote an existing, active, email-verified account** *(assigns `admin` alongside existing roles without creating a duplicate user or overwriting its password)*:
     ```powershell
     flask --app wsgi promote-existing-admin --email lokeshwar6248@gmail.com
     ```
     - **Prerequisites & Security:** Target account must exist unambiguously, be active (`is_active = true`), and be email-verified (`email_verified_at IS NOT NULL`). The CLI prompts for the account's **existing password** using hidden terminal input (`hide_input=True`; no `--password` CLI flag is accepted) and verifies it against the stored hash before assigning `admin`.
     - **Database Safety & Failure Conditions:** Verifies `SELECT current_database()` is `eventsync` (aborting on `defaultdb`, `eventsync_test`, or non-PostgreSQL backends), refuses promotion on incorrect password, missing/duplicate/unverified/suspended accounts, or if any `admin` role already exists, and writes an atomic `ADMIN_BOOTSTRAP` audit record with zero secrets.
4. *(Optional)* Provision a preconfigured Event Organizer account (only if no preconfigured organizer exists):
   ```powershell
   flask --app wsgi bootstrap-organizer --email organizer@example.com --password "<STRONG_PASSWORD>" --full-name "Admin Organizer"
   ```

---

## 3. Local Development Startup (Windows PowerShell)

EventSync runs as two local processes: Flask (`:5000`) and Vite (`:5173`) proxying `/api` requests so `SameSite=Lax` cookies stay same-origin.

1. **Terminal 1 — Start Flask Backend:**
   ```powershell
   flask --app wsgi run --host 127.0.0.1 --port 5000
   ```
2. **Terminal 2 — Start React / Vite Frontend:**
   ```powershell
   cd frontend
   npm run dev
   ```
   Open `http://localhost:5173` in your browser.
3. *(Optional)* **Terminal 3 — Outbox Relay (for multi-process/local relay testing):**
   ```powershell
   flask --app wsgi outbox-relay
   ```

---

## 4. Production Deployment Architecture & Startup (Linux / Container / WSL2)

> **Important Note:** `create_app()` in `eventsync/__init__.py` serves `/api/v1/*` routes only; it does not serve static SPA assets directly. In production, place a reverse proxy (e.g., Nginx or Caddy) in front of the built `frontend/dist/` bundle and Gunicorn.

1. **Build the Frontend Static Bundle:**
   ```bash
   cd frontend
   npm ci
   npm run build
   ```
   Serve `frontend/dist/` statically with SPA history fallback (`try_files $uri $uri/ /index.html;`).

2. **Proxy `/api/` (including SSE) to Gunicorn:**
   - Proxy `/api/` to `http://127.0.0.1:8000`.
   - For `/api/v1/sse/`, disable proxy response buffering (`proxy_buffering off;`, `proxy_read_timeout 3600s;`, HTTP/1.1 keep-alive) so SSE heartbeats and domain events flush immediately.
   - Set HTTPS `SESSION_COOKIE_SECURE=true`, `SESSION_COOKIE_HTTPONLY=true`, `SESSION_COOKIE_SAMESITE=Lax`, and production `SECRET_KEY`.

3. **Start Multi-Worker Gunicorn Application Server (Linux / WSL2):**
   ```bash
   gunicorn -w 4 -k gthread --threads 4 --timeout 120 --bind 127.0.0.1:8000 wsgi:app
   ```
   *(Use threaded `gthread` or async workers so long-lived SSE connections do not exhaust sync worker processes.)*

4. **Start Dedicated Outbox Relay Process:**
   ```bash
   flask --app wsgi outbox-relay
   ```

---

## 5. Health Check & Graceful Shutdown

- **Health Probe:** `GET /api/v1/health` executes `SELECT 1` against PostgreSQL and returns `200 {"status": "ok"}`.
- **Development Shutdown:** Press `Ctrl+C` in each active terminal (`npm run dev`, `flask run`, and `outbox-relay`).
- **Production Shutdown:** Send `SIGTERM` to Gunicorn (`kill -TERM <gunicorn_master_pid>`) and the `outbox-relay` process. Active SSE streams disconnect cleanly; connected browser clients automatically attempt `EventSource` reconnection and resync authoritative database state upon restart.

---

## 6. Final Verification Command Reference *(Execute Only During Approved Verification Milestone)*

```powershell
# Functional + Concurrency PostgreSQL Suite (requires TEST_DATABASE_URL -> eventsync_test)
pytest -v

# Static Frontend Build Check
cd frontend; npm run build
```
