# VolunteerConnect QA Environment & Manual Testing Guide

This guide explains how to configure an isolated **PostgreSQL QA database** (`volunteerconnect_qa`), seed reproducible QA scenarios (**QA-A through QA-N**), execute the **two-browser live polling demonstration**, and run the **mentor challenge verifications** without ever risking development or production data.

---

## 1. Safety Rules (Avoid Development or Production Databases)

Both `config.settings_qa` and all QA management commands (`seed_qa_data`, `list_qa_scenarios`, `cleanup_qa_data`) enforce four strict safety checks and refuse to run if **any** check fails:

1. **Explicit QA environment marker:** `VOLUNTEERCONNECT_ENV` must be `QA`.
2. **PostgreSQL backend only:** Database engine must be `django.db.backends.postgresql`.
3. **Exact QA database name:** Connected database `NAME` must match `QA_DB_NAME` (defaults to `volunteerconnect_qa`; reserved names such as `defaultdb`, `volunteerconnect`, and `postgres` are always blocked).
4. **Never development or production:** Connected `(HOST, PORT, NAME)` must not match `DATABASE_URL`, `PGDATABASE`, `DEV_DATABASE_URL`, or `PROD_DATABASE_URL`. There is **no silent fallback** to development/production settings.

---

## 2. Configure the Isolated QA Database

### A. Create the PostgreSQL database

Create a dedicated database named `volunteerconnect_qa` on your PostgreSQL instance:

```sql
CREATE DATABASE volunteerconnect_qa;
```

### B. Configure QA environment variables

Copy `.env.qa.example` to `.env.qa` (`.env.qa` is gitignored — never commit credentials):

```powershell
Copy-Item .env.qa.example .env.qa
```

Edit `.env.qa` with your QA database credentials:

```env
VOLUNTEERCONNECT_ENV=QA
QA_DB_NAME=volunteerconnect_qa
QA_DATABASE_URL=postgresql://postgres:your_qa_password@localhost:5432/volunteerconnect_qa
QA_DB_SSL_REQUIRE=False
QA_DB_CONN_MAX_AGE=0
QA_USER_PASSWORD=QaTestPass!2026
```

Or export them directly in your PowerShell session:

```powershell
$env:DJANGO_SETTINGS_MODULE = "config.settings_qa"
$env:VOLUNTEERCONNECT_ENV = "QA"
$env:QA_DB_NAME = "volunteerconnect_qa"
$env:QA_DATABASE_URL = "postgresql://postgres:your_qa_password@localhost:5432/volunteerconnect_qa"
```

---

## 3. Apply Migrations & Seed QA Data

Run migrations and seed the reproducible dataset strictly with `config.settings_qa`:

```powershell
.\.venv\Scripts\python.exe manage.py migrate --settings=config.settings_qa
.\.venv\Scripts\python.exe manage.py seed_qa_data --settings=config.settings_qa
.\.venv\Scripts\python.exe manage.py list_qa_scenarios --settings=config.settings_qa
```

- `seed_qa_data` is **idempotent**: running it multiple times adds zero duplicate accounts, shifts, signups, tasks, or reports, and never deletes unrelated records.
- `list_qa_scenarios` prints every scenario identifier, Event/Zone/Shift, timestamps, involved usernames, current signup statuses, and testing purpose (never displays passwords).

### Safely Cleaning Up QA Data

To remove only QA-seeded events, operational records, and `qa_*` accounts from the QA database:

```powershell
.\.venv\Scripts\python.exe manage.py cleanup_qa_data --confirm "CLEANUP QA DATA" --settings=config.settings_qa
```

---

## 4. Synthetic QA Test Accounts

All seeded QA accounts use Django's PBKDF2 password hashing with the password configured in `QA_USER_PASSWORD` (default: `QaTestPass!2026`). Existing production/development Admin credentials are never modified.

| Username | Role | Password | Intended Use |
| :--- | :--- | :--- | :--- |
| `qa_admin` | `ADMIN` | `QaTestPass!2026` | Admin dashboard, global Pending Signup Requests overrides (`QA-N-ADMIN`), System Data Reset testing |
| `qa_organizer` | `ORGANIZER` | `QaTestPass!2026` | Owns QA events/shifts; capacity reduction (`QA-J`), shift edits/live polling (`QA-A`), report reviews (`QA-L1..L3`) |
| `qa_organizer_other` | `ORGANIZER` | `QaTestPass!2026` | Cross-organizer 403 isolation testing against `qa_organizer`'s events/shifts |
| `qa_lead_north` | `ZONE_LEAD` | `QaTestPass!2026` | Assigned 1:1 to **QA Alpha Gate** (`QA-A`..`QA-G`, `QA-M`, notifications `QA-N`, two-browser review) |
| `qa_lead_south` | `ZONE_LEAD` | `QaTestPass!2026` | Assigned 1:1 to **QA Beta Pier** (`QA-H`/`QA-H2`, `QA-I`, `QA-J`, `QA-K` tasks, `QA-L` reports, cross-zone 403) |
| `qa_lead_unassigned` | `ZONE_LEAD` | `QaTestPass!2026` | Unassigned Zone Lead empty-state dashboard check |
| `qa_vol_alex` | `VOLUNTEER` | `QaTestPass!2026` | Primary volunteer for `QA-B`, `QA-C`, `QA-D`, `QA-E`, `QA-F`, `QA-I1` overlap anchor, `QA-J`, `QA-K`, `QA-M` |
| `qa_vol_maya` | `VOLUNTEER` | `QaTestPass!2026` | Second volunteer for `QA-E` (Zone Lead cancelled), `QA-G` (past pending), `QA-H`/`QA-H2`, `QA-J`, `QA-K`, `QA-L2`, `QA-M` |
| `qa_vol_sam` | `VOLUNTEER` | `QaTestPass!2026` | Clean-slate volunteer for `QA-A` apply, `QA-H` full block, `QA-H2` competition, `QA-N-ADMIN`, `QA-N-CANCEL` |

---

## 5. QA Scenarios Reference (`QA-A` to `QA-N`)

| Scenario | Shift Title | Key Accounts | What It Tests |
| :--- | :--- | :--- | :--- |
| **QA-A** | `[QA-A] Open Capacity Greeter Shift` | `qa_organizer`, `qa_lead_north`, `qa_vol_sam` | Open upcoming shift apply flow & two-browser live polling demo |
| **QA-B** | `[QA-B] Pending Pre-Start Request Shift` | `qa_vol_alex`, `qa_lead_north` | `PENDING` before start: **Withdraw** button + Zone Lead approve/reject + unread notification |
| **QA-C** | `[QA-C] Confirmed Pre-Start Shift` | `qa_vol_alex`, `qa_lead_north` | `CONFIRMED` before start: volunteer **Cancel Signup** & Zone Lead cancel |
| **QA-D** | `[QA-D] Rejected Signup With Prior History Shift` | `qa_vol_alex`, `qa_lead_north` | `REJECTED` w/ rejection reason + prior withdrawn attempt: **Apply Again** & Zone Lead history |
| **QA-E** | `[QA-E] Withdrawn Signup History Shift` | `qa_vol_alex`, `qa_vol_maya`, `qa_lead_north` | `VOLUNTEER_WITHDRAWN` (`alex`) & `ZONE_LEAD_CANCELLED` (`maya`) metadata + reapplication |
| **QA-F** | `[QA-F] Past-Start Confirmed No Attendance Shift` | `qa_vol_alex`, `qa_lead_north` | Started `CONFIRMED` signup (no attendance): locked **Cancel Signup** + attendance recording |
| **QA-G** | `[QA-G] Past-Start Pending Application Shift` | `qa_vol_maya`, `qa_lead_north` | Started `PENDING` signup: post-start **Withdraw** allowed; post-start **Approve** & reapplication blocked |
| **QA-H** | `[QA-H] Full Capacity Shift` | `qa_vol_maya`, `qa_vol_sam` | Full shift (`1/1` confirmed): rejects new applications from `qa_vol_sam` |
| **QA-H2** | `[QA-H2] Last Seat Competition Shift` | `qa_lead_south`, `qa_vol_maya`, `qa_vol_sam` | `capacity=1` with 2 `PENDING` requests (`maya` & `sam`) for last-seat challenge |
| **QA-I** | `[QA-I1]` / `[QA-I2]` / `[QA-I3]` | `qa_vol_alex`, `qa_lead_south` | `QA-I1` (09:00–12:00 confirmed) overlaps `QA-I2` (10:30–13:30, blocked) and abuts `QA-I3` (12:00–14:00, allowed) |
| **QA-J** | `[QA-J] Multi-Confirmed Capacity Reduction Shift` | `qa_organizer`, `qa_vol_*` | `capacity=3` with 3 confirmed volunteers; blocks reducing capacity below 3 |
| **QA-K** | `[QA-K] Task Workflow Shift` | `qa_lead_south`, `qa_vol_*` | Tasks in `PENDING`, `IN_PROGRESS`, `AWAITING_VERIFICATION`, `VERIFIED` + collaborators |
| **QA-L** | `[QA-L1]` / `[QA-L2]` / `[QA-L3]` | `qa_organizer`, `qa_lead_south` | `COMPLETED` (Acknowledged), `PARTIALLY_COMPLETED` (Pending Review), `NOT_COMPLETED` (Revision Requested) reports |
| **QA-M** | `[QA-M] Completed Attendance Shift` | `qa_lead_north`, `qa_vol_*` | Ended shift with locked 1:1 `Attendance` (`PRESENT`, `LATE`, `ABSENT`) |
| **QA-N** | `QA-UNASSIGNED`, `QA-CANCELLED`, `QA-DRAFT` | `qa_admin`, `qa_lead_*`, `qa_vol_sam` | Read & unread notifications, unassigned zone Admin queue, `SHIFT_CANCELLED` block, `DRAFT` 403 block, announcements |

---

## 6. Two-Browser Live Demonstration

Start the server strictly pointed at the QA settings:

```powershell
.\.venv\Scripts\python.exe manage.py runserver --settings=config.settings_qa
```

### Opening Two Independent Browser Sessions

Because browser cookies are shared across tabs in the same profile, open two isolated sessions:

- **Browser Session 1 (Normal Window):** Log in as `qa_organizer` (or `qa_lead_north` when reviewing requests).
- **Browser Session 2 (Incognito / Private Window or second browser profile):** Log in as `qa_vol_sam`.

### Live Polling Walkthrough

1. **Organizer changes shift capacity (Update 1):**
   - Session 1 (`qa_organizer`) → **Shift Management** → open **`[QA-A] Open Capacity Greeter Shift`** → Edit capacity from `4` to `6`.
   - Session 2 (`qa_vol_sam`) → open **Find Shifts** (`volunteer/shifts/`) without refreshing. Within 5 seconds, the table updates to `6 / 6 open` and the live pill advances `Live · Updated HH:MM:SS`.
2. **Volunteer submits a signup (Update 2):**
   - Session 2 (`qa_vol_sam`) clicks **Apply** on `[QA-A] Open Capacity Greeter Shift`.
   - Now switch Session 1 to `qa_lead_north` (or log in as `qa_lead_north` on **Zone Lead Dashboard** / **Signup Requests**) and keep **Signup Requests** open. `qa_vol_sam`'s pending request and unread sidebar badge appear within 5 seconds.
3. **Zone Lead approves or rejects it (Update 3):**
   - Session 1 (`qa_lead_north`) opens `qa_vol_sam`'s request and clicks **Approve & Confirm** (or **Reject Request**).
   - Session 2 (`qa_vol_sam`) on **Find Shifts** observes seat availability decrement to `5 / 6 open` and status badge transition cleanly without manual page reload, completing three timestamped live updates.
4. **Stale / Disconnected-State Observation:**
   - Open Chrome/Edge DevTools (**Network** tab → **Offline** preset, or temporarily stop `runserver`).
   - Within 5–10 seconds, the live status pill transitions to the warning `Stale` state instead of silently failing.
   - Re-enable network / restart `runserver`; the next poll recovers cleanly to `Reconnected` / `Live · Updated HH:MM:SS`.

---

## 7. Mentor Challenge Preparation

Use the scenarios below to demonstrate each mentor challenge live, noting the **automated PostgreSQL concurrency distinction**:

1. **Two volunteers competing for the last available seat (`QA-H2`):**
   - Open **`[QA-H2] Last Seat Competition Shift`** (`capacity=1`, both `qa_vol_maya` and `qa_vol_sam` `PENDING`) as `qa_lead_south`.
   - Approve `qa_vol_maya` → succeeds (`1/1` confirmed). Now try approving `qa_vol_sam` → rejected with full capacity error and logged as `FAILURE` in `AuditLog`.
   - *Concurrency proof:* Manual UI steps are sequential; true simultaneous last-seat races are proven by `shifts.tests.PostgresConcurrencyTests.test_concurrent_approvals_for_final_seat_postgresql`.
2. **Organizer reducing capacity after confirmed registrations (`QA-J`):**
   - Log in as `qa_organizer` → edit **`[QA-J] Multi-Confirmed Capacity Reduction Shift`** (`3` confirmed) → set capacity to `2` → rejected (`Capacity cannot be reduced below 3`). Set capacity to `4` → succeeds.
3. **Assigning one volunteer to overlapping shifts (`QA-I`):**
   - Log in as `qa_vol_alex` (already confirmed on **`[QA-I1]`** `14:30–17:30 IST`):
     - On **`[QA-I2]`** (`16:00–19:00 IST`), **Find Shifts** displays `Time Conflict` and server `POST` rejects with `Schedule conflict`.
     - On **`[QA-I3]`** (`17:30–19:30 IST`), **Apply** succeeds cleanly (adjacent boundary allowed).
   - *Concurrency proof:* Verified under barrier synchronization by `PostgresConcurrencyTests.test_concurrent_approvals_for_overlapping_shifts_same_volunteer_postgresql`.
4. **Duplicate signup requests (`QA-B`):**
   - With `qa_vol_alex` already `PENDING` on **`[QA-B]`**, verify duplicate `POST /volunteer/shifts/<id>/signup/` rejects cleanly, backed by PostgreSQL partial unique constraint `unique_active_volunteer_shift_signup` (`SignupReapplicationPostgresConcurrencyTests`).
5. **Unauthorized direct URL access (`QA-N-DRAFT` & role boundaries):**
   - As `qa_vol_sam`, visit `[QA-DRAFT]` detail URL → HTTP `403`.
   - As `qa_lead_north`, visit a signup or shift belonging to `QA Beta Pier` (`qa_lead_south`) → HTTP `403`.
   - As `qa_organizer` or `qa_vol_alex`, visit `/admin-panel/system/data-reset/` → HTTP `403`.
6. **Rejected or failed state changes:**
   - Reject a request with a blank reason → rejected with validation error.
   - As `qa_admin`, attempt emergency override without an override reason → rejected.
   - As `qa_vol_alex` on **`[QA-F]`**, attempt `CONFIRMED` cancel after shift start → blocked both in UI and server `POST`. As `qa_vol_maya` on **`[QA-G]`**, `PENDING` withdrawal succeeds even after start, whereas Zone Lead / Admin post-start approval is blocked.
7. **Database transaction rollback:**
   - Proven against PostgreSQL by `core.tests.SystemResetPostgresTransactionAndLockTests.test_transaction_rollback_restores_all_data_and_releases_lock_on_failure` and `shifts.tests.PostgresConcurrencyTests` (plus `FAILURE` audit persistence in independent transaction).

---

## 8. Standard Automated Test Commands (Managed Aiven PostgreSQL)

Because the managed Aiven PostgreSQL cluster has no `postgres` maintenance database, standard Django teardown (`DROP DATABASE test_defaultdb`) falls back to the currently active `test_defaultdb` connection and fails with `cannot drop the currently open database`. Use `--keepdb --noinput` as the standard Django test command so Django reuses and preserves the isolated `test_defaultdb` cleanly across runs without touching `defaultdb` or `volunteerconnect_qa`:

```powershell
.\.venv\Scripts\python.exe manage.py test --keepdb --noinput
```

To run the Playwright browser E2E suite (Stages 1–3) against the QA server (`config.settings_qa`):

```powershell
$env:E2E_ADMIN_PASSWORD = "<qa_admin_password>"
.\.venv\Scripts\python.exe -m pytest
```
