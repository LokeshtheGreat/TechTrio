# EventSync — Application Readiness Report (Pre-Verification Static Integration Review)

**Date:** 2026-12-16  
**Scope:** Full static contract, workflow, security, and UI consistency audit across the React + TypeScript + Vite frontend (`frontend/src/`), Flask backend (`eventsync/`), and OpenAPI contract (`frontend-handoff/openapi.yaml`).  
**Verification Policy:** No tests (`pytest`), Alembic commands, database verification queries, or servers were executed during this review. All runtime behaviors remain **Pending Final Verification** in `FINAL_TEST_REGISTER.md`.

---

## 1. Overall Readiness Assessment

**Assessment:** **Code-Ready for Final End-to-End Verification** (conditional on executing all pending suites in `FINAL_TEST_REGISTER.md` against Flask + Aiven PostgreSQL `eventsync` / `eventsync_test`).

Static inspection across all frontend API calls, backend Blueprint routes, Pydantic request validators, service serializers, and SSE payloads surfaced **7 concrete integration defects** (all fixed in this review):
- Missing/mismatched identifiers (`registration_id` vs `id`) on Organizer Roster & Direct Correction flows.
- Incompatible `?status=` roster filter handling (`checked_in`, `absent`).
- Missing `latest_token_metadata.status` in registration detail serializers.
- SSE listener mismatch on `connection_status` revocation/stale events, missing domain event subscriptions, and slim participant/organizer `snapshot` payload shapes overwriting/omitting UI fields.
- Dotted lowercase audit-log action filter values instead of exact backend uppercase action keys.
- Incomplete `UserProfile` fields on volunteer invite acceptance and missing error code mappings in `errors.ts`.

---

## 2. Confirmed Issues & Fixes Applied

| ID | Severity | Component(s) | Exact Issue Found | Fix Implemented |
|---|---|---|---|---|
| **ST-01** | **CRITICAL** | `frontend/src/api/types.ts`, `OrganizerRosterPage.tsx`, `OrganizerCorrectionsPage.tsx` | Backend `list_session_registrations_and_attendance` returns `registration_id`, whereas `OrganizerRegistrationRow` typed `id`. Roster `Details` links built `/organizer/registrations/undefined` and Direct Correction submitted `registration_id: undefined` (`422`). | Updated `OrganizerRegistrationRow` to use `registration_id` and updated all keys, route links, selectors, and `POST /organizer/corrections/direct` payloads in `OrganizerRosterPage.tsx` and `OrganizerCorrectionsPage.tsx`. |
| **ST-02** | **CRITICAL** | `frontend/src/sse/useEventStream.ts`, `MyRegistrationsPage.tsx`, `VolunteerCheckinPage.tsx`, `eventsync/services/outbox_service.py` | 1) Backend emits authorization revocation as `event: connection_status` with `{status: "disconnected", reason: "authorization_revoked"}` rather than a separate event name; `useEventStream.ts` ignored this reason and missed `event.updated`, `session.created`, `session.updated`, `volunteer.assigned`. 2) `MyRegistrationsPage` replaced full `RegistrationResponse[]` with slim `participant` snapshot items lacking `session_title`/`starts_at`/`ends_at`. 3) `outbox_service.build_authoritative_snapshot("organizer")` omitted `venue`, `starts_at`, `ends_at`, and `remaining_capacity`. 4) `VolunteerCheckinPage` looked for `snap.session` instead of top-level volunteer snapshot counts. | Rewrote `useEventStream.ts` to inspect `connection_status` (`authorization_revoked`, `disconnected`, `stale`) and subscribe to all 13 backend event types; switched `MyRegistrationsPage` `onSnapshot` to call `loadRegistrations()`; enriched `organizer` snapshot session items in `outbox_service.py` with `venue`, `starts_at`, `ends_at`, `remaining_capacity`; updated `VolunteerCheckinPage` `onSnapshot` to read top-level counts and refresh eligible participants. |
| **ST-03** | **MAJOR** | `eventsync/services/dashboard_service.py` | `OrganizerRosterPage.tsx` sends `?status=checked_in` and `?status=absent`, which `list_session_registrations_and_attendance` compared literally against `Registration.status` (`confirmed`/`cancelled`), returning 0 rows. | Added explicit handling for `status == "checked_in"` and `status == "absent"` inside `list_session_registrations_and_attendance` while preserving `confirmed` and `cancelled`. |
| **ST-04** | **MAJOR** | `eventsync/services/dashboard_service.py`, `eventsync/services/registration_service.py` | `get_organizer_registration_detail` and `get_my_registration_detail` omitted `latest_token_metadata.status`, leaving token lifecycle badges blank (`undefined`). | Added UTC-safe computed `status` (`used` / `revoked` / `expired` / `active`) to `latest_token_metadata` in both services. |
| **ST-05** | **MAJOR** | `frontend/src/pages/organizer/OrganizerAuditLogsPage.tsx`, `frontend/src/utils/labels.ts` | Action filter dropdown and humanizer used lowercase dotted keys (`event.create`, `registration.create`) while backend `audit_logs` records uppercase snake-case actions (`EVENT_CREATE`, `REGISTRATION_CREATE`, etc.). | Updated `formatAuditAction` in `labels.ts` and filter `<option>` values in `OrganizerAuditLogsPage.tsx` to match all 24 exact backend action keys. |
| **ST-06** | **MINOR** | `eventsync/services/volunteer_service.py`, `frontend/src/api/errors.ts` | `accept_volunteer_invitation` omitted `is_active` and `created_at` from `res.user`; several backend error codes (`EXISTING_ACCOUNT_VERIFICATION_REQUIRED`, `CAPACITY_REDUCTION_REJECTED`, etc.) fell back to generic messages. | Added `is_active` and `created_at` to `accept_volunteer_invitation` response user payload; added comprehensive error-code coverage to `FRIENDLY_ERROR_MESSAGES` in `errors.ts`. |
| **ST-07** | **MINOR** | `eventsync/config.py`, `.env.example` | Default `CORS_ALLOWED_ORIGINS` listed only port `3000`, omitting Vite default port `5173`. | Added `http://localhost:5173,http://127.0.0.1:5173` to default `CORS_ALLOWED_ORIGINS` alongside `vite.config.ts`'s `/api` proxy. |

---

## 3. Unresolved Issues / Configuration & Deployment Notes

1. **Deployment Serving Mode (`vite.config.ts` vs Flask static serving):** In local development, Vite proxies `/api` to `http://127.0.0.1:5000` so `SameSite=Lax` cookies remain first-party. For production deployment, a reverse proxy (or serving `frontend/dist/` from the same origin as Flask) must route `/api/*` and SPA history routes cleanly to preserve HttpOnly cookies and client-side routing on browser refresh.
2. **Unresolved Runtime Policy Settings:** `CHECKIN_TOKEN_TTL_SECONDS`, `VOLUNTEER_INVITE_TTL_HOURS`, `CHECKIN_WINDOW_OPEN_MINUTES_BEFORE`, `CHECKIN_WINDOW_CLOSE_MINUTES_AFTER`, `ALLOW_TOKEN_REFRESH_BEFORE_CHECKIN_WINDOW`, `CORRECTION_WINDOW_HOURS_AFTER_SESSION`, `VOLUNTEER_SSE_MASK_EMAIL`, and `EVENT_CANCELLATION_MODE` remain environment-driven settings for final operational sign-off.
3. **Browser Camera QR Scanner Compatibility:** `VolunteerCheckinPage.tsx` uses the browser's `BarcodeDetector` API when supported and displays a clean prompt to enter/paste the check-in code manually in unsupported browsers.

---

## 4. Complete 17-Workflow Static Integration Status

Every workflow below has been traced end-to-end across UI components, `apiRequest` payloads, Flask route signatures, Pydantic validators, and PostgreSQL service functions. All runtime execution remains **Pending Final Verification**.

| # | Workflow | Frontend Flow | Backend Path & Enforcement | Static Alignment | Verification Status |
|---|---|---|---|---|---|
| 1 | **Participant signup & login** | `SignupPage` / `LoginPage` (`AuthContext.signup` / `login`) → `ensureCsrfToken` → role switcher or workspace redirect | `POST /api/v1/auth/signup`, `POST /api/v1/auth/login` (`SignupRequest` min 8-char password, `bcrypt`, `user_roles`, session cookie + `csrf_token`) | Aligned | **Pending Runtime E2E** |
| 2 | **Public event & session discovery** | `PublicDiscoveryPage` (`?q=&page=`) & `SessionDetailsPage` | `GET /api/v1/events`, `GET /api/v1/sessions/{id}` (only `published` events visible) | Aligned | **Pending Runtime E2E** |
| 3 | **Individual session registration** | `SessionDetailsPage` → switches active role to `participant` if multi-role → `POST /sessions/{id}/registrations` → navigates to `RegistrationConfirmationPage` | `registration_service.register_for_session` locks participant & session, creates 1 confirmed registration + 1 initial check-in token | Aligned | **Pending Runtime E2E** |
| 4 | **Time-conflict & capacity handling** | `SessionDetailsPage` displays `TIME_CONFLICT` / `SESSION_FULL` / `DUPLICATE_REGISTRATION` alerts and reloads availability | Half-open `[starts_at, ends_at)` overlap query; `confirmed_count >= sess.capacity` strict check inside lock | Aligned | **Pending Runtime E2E** |
| 5 | **Registration code & check-in token generation** | `RegistrationConfirmationPage` shows persistent `registration_code`, local `QRCodeSVG`, and transient token expiry without localStorage persistence | `registration_service` stores only SHA-256 `token_hash`; `GET /me/registrations/{id}` returns metadata only | Aligned | **Pending Runtime E2E** |
| 6 | **Token refresh & expiration** | `RegistrationConfirmationPage` & `MyRegistrationsPage` (`POST /me/registrations/{id}/token`) supersede previous unused tokens and display fresh QR | `refresh_checkin_token` revokes unused tokens (`superseded`), validates session/check-in state, creates fresh token | Aligned | **Pending Runtime E2E** |
| 7 | **Cancellation & re-registration** | `MyRegistrationsPage` disables/blocks when checked in, pending correction, or past cutoff; calls `POST /me/registrations/{id}/cancel`; allows re-register on cancelled row | `cancel_registration` validates cutoff, active check-in, and pending correction; marks row `cancelled`, revokes unused tokens; re-register inserts a new row | Aligned | **Pending Runtime E2E** |
| 8 | **Volunteer invitation & acceptance** | `OrganizerVolunteersPage` (`POST /organizer/volunteer-invitations`, copy link) → `VolunteerInviteAcceptPage` (`GET /volunteer/invitations/preview`, `POST /volunteer/invitations/accept`) | `preview_volunteer_invitation` + `accept_volunteer_invitation` supports both new users and existing multi-role users via session or password proof | Aligned *(ST-06 fixed)* | **Pending Runtime E2E** |
| 9 | **Volunteer session assignment & revocation** | `OrganizerVolunteerAssignmentsPage` loads `/organizer/volunteers`, `/organizer/sessions/{id}/volunteers`, calls assign/revoke | `assign_volunteer_to_session` & `revoke_volunteer_assignment` enforce organizer ownership + volunteer role; notifies active volunteer SSE streams | Aligned | **Pending Runtime E2E** |
| 10 | **Volunteer check-in & duplicate prevention** | `VolunteerCheckinPage` submits `{ token }` via `POST /volunteer/checkins`; surfaces `DUPLICATE_CHECKIN`, `TOKEN_EXPIRED`, `TOKEN_ALREADY_USED`, `VOLUNTEER_NOT_ASSIGNED` | `checkin_service.submit_checkin` follows global lock hierarchy, consumes token atomically, inserts check-in, blocks self-check-in & duplicates | Aligned | **Pending Runtime E2E** |
| 11 | **Participant attendance history** | `AttendanceHistoryPage` (`GET /me/attendance`) displays active and updated-absent historical rows | `list_my_attendance_history` queries preserved `checkins` rows for the authenticated participant | Aligned | **Pending Runtime E2E** |
| 12 | **Volunteer correction request** | `VolunteerCheckinPage` modal & `VolunteerCorrectionsPage` submit `POST /volunteer/corrections` and list `GET /volunteer/corrections` | `submit_volunteer_correction` validates active assignment, confirmed registration, and one-pending-per-registration invariant | Aligned | **Pending Runtime E2E** |
| 13 | **Organizer correction approval & rejection** | `OrganizerCorrectionsPage` filters `?event_id=&status=&page=`, executes approve/reject modals with optional note | `approve_correction` / `reject_correction` enforce event ownership and revalidate current attendance (`CORRECTION_NO_LONGER_APPLICABLE`) | Aligned *(ST-01 fixed)* | **Pending Runtime E2E** |
| 14 | **Organizer direct attendance correction** | `OrganizerRosterPage` & `OrganizerCorrectionsPage` submit `POST /organizer/corrections/direct` with mandatory `reason` | `direct_organizer_correction` locks session/registration, checks no pending correction, preserves prior check-in rows, audits & emits outbox event | Aligned *(ST-01 fixed)* | **Pending Runtime E2E** |
| 15 | **Organizer event, session & capacity management** | `OrganizerEventsPage`, `OrganizerEventFormPage`, `OrganizerSessionsPage`, `OrganizerSessionFormPage`, `OrganizerCapacityPage`, `OrganizerRosterPage`, `OrganizerRegistrationDetailsPage` | Enforces event/session field ownership (`CreateEventRequest` / `CreateSessionRequest` / `UpdateCapacityRequest`), confirmed floor check, and owner scoping | Aligned *(ST-03, ST-04 fixed)* | **Pending Runtime E2E** |
| 16 | **Organizer audit history** | `OrganizerAuditLogsPage` (`?event_id=&entity_type=&result=&action=&page=`) displays human-formatted logs & detail change diff | `list_audit_logs` enforces SQL-level `organizer_id` ownership across all domain tables (`AuditLog` immutable via DB trigger) | Aligned *(ST-05 fixed)* | **Pending Runtime E2E** |
| 17 | **SSE updates & reconnection** | `useEventStream` in `MyRegistrationsPage`, `VolunteerCheckinPage`, `OrganizerOverviewPage`, `OrganizerRosterPage` | Outbox table + PostgreSQL `LISTEN/NOTIFY` / Redis + authoritative DB snapshot on connect/reconnect + periodic auth revalidation | Aligned *(ST-02 fixed)* | **Pending Runtime E2E** |

---

## 5. Security & Session Review Summary

- **Authentication & CSRF (`eventsync/__init__.py`, `config.py`, `auth/security.py`, `frontend/src/api/client.ts`):** Cookies use `HttpOnly=True`, configurable `Secure`, and `SameSite=Lax`. Every state-changing request attaches `X-CSRF-Token` verified via `hmac.compare_digest` against server session state (`CSRF_INVALID` triggers one automatic CSRF refresh + retry). Unauthenticated `/api/v1/auth/signup`, `/login`, and `/volunteer/invitations/accept` are protected by `@csrf_required`.
- **Server-Side Authorization (`eventsync/auth/decorators.py`, service layer):** All protected routes invoke `load_current_identity()` reading `User.is_active` and `UserRole.is_active` directly from PostgreSQL on every request, ignoring client-supplied IDs/roles. Volunteer check-in and SSE additionally check active `VolunteerAssignment` rows under row locks.
- **Cross-Organizer & Participant Isolation:** Event, session, capacity, roster, registration detail, assignment, correction review, stats, SSE, and audit log endpoints filter strictly by `organizer_id == g.current_user.id` (or `participant_id == g.current_user.id`) in SQL.
- **Sensitive Credential Handling:** Plaintext check-in and invitation tokens are never persisted or exposed on `GET` endpoints; frontend holds transient check-in tokens strictly in React memory (`useState` / navigation state), never `localStorage`. Volunteer lookup masks participant email when `VOLUNTEER_SSE_MASK_EMAIL=true`.
- **Browser Refresh Behavior:** Cookie session + `session["active_role"]` persist across page reloads via `GET /api/v1/auth/me` inside `AuthContext`. SPA fallback routes non-matching paths cleanly once served behind matching proxy/history fallback rules.

---

## 6. UI Consistency Review

- Preserved Stitch's slate-and-cobalt design system (`Space Grotesk`, `Geist`, `Space Mono`, semantic status tokens) across all 25 screens (20 Stitch screens + 5 implemented screens).
- Unified desktop persistent sidebar and responsive mobile drawer across Participant, Volunteer, and Organizer shells, with consistent multi-role switching and Sign Out controls.
- Verified natural user-facing copy across all screens per `UI_COPY_AUDIT.md`, consistent loading/empty/error/success alerts, accessible focus outlines, and zero fabricated demo data.

---

## 7. Outstanding Final Verification Requirements

Before declaring EventSync production-ready, execute all suites tracked in [FINAL_TEST_REGISTER.md](file:///d:/TechTrio/Month%203/Project%202%20EventSync/FINAL_TEST_REGISTER.md) in the final verification milestone:
1. Run full `pytest` suite (including `GAP-01..08`, `INT-01..06`, and PostgreSQL concurrency suite against dedicated `eventsync_test`).
2. Verify multi-worker Gunicorn runtime + SSE fanout (`RT-01..02`).
3. Execute manual/automated full-stack E2E browser journeys (`FE-01..06`) against running Flask + Vite dev or built bundle (`npm run build` already verified clean statically at 66 modules).
