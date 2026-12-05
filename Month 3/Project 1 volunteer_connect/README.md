# VolunteerConnect – Live Shift Planner

> **Track:** TechTrio Internship — Month 3, Project 1  
> **Project Root:** `Month 3/Project 1 VolunteerConnect/`  
> **Status:** M1 Django Foundation Implemented (PRD v1.1.1)

## Overview

**VolunteerConnect – Live Shift Planner** is a web-based volunteer management and live shift scheduling platform. It enables event organizers to structure events into event-scoped operational zones and shifts, volunteers to discover and request shift placements (and track or cancel their registrations), and zone leads to review signups and record on-site attendance—backed by transactional conflict/capacity protection, role-based access control, emergency admin overrides with mandatory reasons, 5-second live AJAX status polling, and an atomic, rollback-resilient audit trail.

## Core Capabilities

- **Four-Role Access Model:** Dedicated server-side RBAC for **Admin**, **Organizer**, **Zone Lead**, and **Volunteer** (only `VOLUNTEER` accounts may submit shift requests in the MVP).
- **Full Signup Lifecycle:** `PENDING`, `CONFIRMED`, `REJECTED`, and `CANCELLED` states with non-destructive historical preservation, volunteer withdrawal/cancellation rules, and automatic cascade + announcement on shift cancellation.
- **Atomic Conflict & Capacity Protection:** Row-locked transactions (`select_for_update()`) prevent shift overbooking and overlapping confirmed shifts—including during emergency Admin overrides.
- **Accountable Audit Trail:** Success audits commit atomically with state changes; failed approval audits persist outside rolled-back transactions; Admin overrides log actor, mandatory reason, before/after state, timestamp, and result.
- **Live Updates (P1):** 5-second AJAX polling against Django JSON endpoints with last-updated timestamps and stale/disconnected indicators.

## Technology Stack

- **Backend:** Python, Django, Django ORM, Django Authentication & Sessions
- **Database:** PostgreSQL (Aiven PostgreSQL free tier for cloud hosting; no SQLite fallback)
- **Frontend:** Django Templates, HTML5, CSS3, Vanilla JavaScript, Lucide Icons, Inter Typography
- **Live Updates:** AJAX polling (5-second interval) via Django JSON endpoints
- **Hosting:** Render (HTTPS)

## Project Documentation

- See [PRD.md](./PRD.md) (v1.1.1) for the finalized Product Requirements Document, stakeholder decisions, database schema, role permission matrix, workflows, architecture, testing strategy, and P0/P1 implementation roadmap.
- See [QA_GUIDE.md](./QA_GUIDE.md) for isolated PostgreSQL QA database setup (`volunteerconnect_qa`), `seed_qa_data` / `list_qa_scenarios` / `cleanup_qa_data` commands, synthetic QA accounts, two-browser live polling walkthrough, and mentor challenge preparation.
- See [docs/GOOGLE_OAUTH_SETUP.md](./docs/GOOGLE_OAUTH_SETUP.md) for optional Email Verification / SMTP setup, Google OAuth 2.0 / OIDC configuration, explicit account linking behavior, and Google-only password management.

## Setup Instructions (M1 Foundation)

### 1. Prerequisites

- Python 3.12+ (tested on Python 3.14.4)
- A running PostgreSQL instance (local PostgreSQL or Aiven PostgreSQL cloud database)

### 2. Create Virtual Environment & Install Dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3. Configure Environment Variables

Copy `.env.example` to `.env` (never commit `.env` to Git) and fill in real values:

```powershell
Copy-Item .env.example .env
```

| Variable | Description | Example / Default |
| :--- | :--- | :--- |
| `SECRET_KEY` | Django cryptographic secret key (**required**) | Random 50+ char string |
| `DEBUG` | Enable Django debug mode | `True` (local) / `False` (prod) |
| `ALLOWED_HOSTS` | Comma-separated permitted hosts | `localhost,127.0.0.1` |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated HTTPS/HTTP origins | `http://localhost:8000,http://127.0.0.1:8000` |
| `DATABASE_URL` | PostgreSQL connection URI (**required**) | `postgresql://user:pass@host:5432/dbname?sslmode=require` |
| `DB_SSL_REQUIRE` | Force SSL mode for PostgreSQL connections | `False` (local) / `True` (Aiven) |
| `DB_CONN_MAX_AGE` | Persistent connection age in seconds | `0` |

Scheduling times are entered and displayed in **Asia/Kolkata (IST)** (`TIME_ZONE` in `config/settings.py`). All `DateTimeField` values remain timezone-aware and are stored in **UTC** (`USE_TZ = True`).

### 4. Generate & Apply Initial PostgreSQL Migrations

Ensure your PostgreSQL server is reachable via `DATABASE_URL`, then run:

```powershell
python manage.py makemigrations accounts events shifts audit
python manage.py migrate
python manage.py showmigrations
```

### 5. Run System Checks & Model Tests

```powershell
python manage.py check
python manage.py test
```
