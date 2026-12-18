# EventSync — User-Facing UI Copy Audit

This document records the permanent user-facing language audit across all screens, navigation shells, modals, error handlers, and live status indicators in `frontend/src`.

## 1. Files and Screens Reviewed

- **API Error & Network Messaging:** `frontend/src/api/client.ts`, `frontend/src/api/errors.ts`, `frontend/src/utils/labels.ts`
- **Authentication Guards & Navigation Shells:** `frontend/src/auth/RouteGuards.tsx`, `frontend/src/components/Shells.tsx`, `frontend/src/components/ui.tsx`
- **Public & Auth Screens:** `PublicDiscoveryPage.tsx`, `SessionDetailsPage.tsx`, `LoginPage.tsx`, `SignupPage.tsx`, `VolunteerInviteAcceptPage.tsx`
- **Participant Screens:** `RegistrationConfirmationPage.tsx`, `MyRegistrationsPage.tsx`, `AttendanceHistoryPage.tsx`
- **Volunteer Screens:** `VolunteerSessionsPage.tsx`, `VolunteerCheckinPage.tsx`, `VolunteerCorrectionsPage.tsx`
- **Organizer Screens:** `OrganizerOverviewPage.tsx`, `OrganizerEventsPage.tsx`, `OrganizerEventFormPage.tsx`, `OrganizerSessionsPage.tsx`, `OrganizerSessionFormPage.tsx`, `OrganizerCapacityPage.tsx`, `OrganizerRosterPage.tsx`, `OrganizerRegistrationDetailsPage.tsx`, `OrganizerVolunteersPage.tsx`, `OrganizerVolunteerAssignmentsPage.tsx`, `OrganizerCorrectionsPage.tsx`, `OrganizerAuditLogsPage.tsx`

---

## 2. Unwanted Technical / Developer / Implementation Wording Removed

| Area | Removed Wording | Replacement |
|---|---|---|
| Live status pill (`ui.tsx`) | `outbox #42`, `Reconnecting · Snapshot Sync`, `Stream Disconnected`, `Access Revoked` | `Live Updates On`, `Reconnecting...`, `Updates Paused`, `Access Changed` (no internal outbox IDs shown) |
| Error translator (`errors.ts`, `client.ts`) | `CSRF protection token`, `Server returned status 500`, `[start, end) window`, `short-lived token`, `consumed`, `superceded`, raw backend/HTTP/SQL wording | Natural user-oriented explanations; added `isLikelyTechnicalMessage()` guard and `TypeError` connection handling so raw exceptions, schema errors, and HTTP codes never leak |
| Route guards & shells (`RouteGuards.tsx`, `Shells.tsx`) | `Loading EventSync session...`, `active role is none`, `Public Discovery`, `Audit Logs`, `Role: ...` | `Signing you in...`, `View as: ...`, `Browse Events`, `Activity History` |
| Public Discovery & Session Details | `Schedule [start, end)`, `Time Window [starts_at, ends_at)`, `rejected by the database transaction`, `short-lived check-in credential`, `Event #1 · Session #2`, raw lowercase `scheduled`/`ongoing` | `Schedule`, `Session Time`, `Overlapping sessions cannot be booked at the same time`, `Open`, `In Progress`, clean venue/seat labels |
| Sign In, Sign Up & Volunteer Invite | `Common login`, `rotate check-in QR tokens`, `session-scoped check-in privileges`, hardcoded demo placeholders (`Alice Rao`, `Bob Volunteer`), `Volunteer Onboarding` | Natural role workspace explanations, `Enter your full name`, `you@example.com`, `Invitation Code`, `Volunteer Invitation` |
| Participant Confirmation, Registrations & History | `Cryptographic hash of your check-in token`, `never exposes raw tokens on subsequent page reloads`, `Prior unused tokens were superseded`, `Immutable log`, `Reversed (Preserved)`, `Show / Rotate Token` | `For your security, check-in codes are only displayed when generated and expire automatically.`, `Check-In Code`, `Updated (Absent)` |
| Volunteer Check-In & Corrections | `Validate Short-Lived Token`, `validated atomically and consumed immediately`, `Browser BarcodeDetector API is unavailable`, `check-in #12`, raw enums (`mark_present`, `pending`) | `Scan or Enter Check-In Code`, `Camera QR scanning is unavailable in this browser. Enter or paste the check-in code below.`, `Checked in`, `Mark Present`, `Pending` |
| Organizer Overview, Events, Sessions & Capacity | `synchronized via PostgreSQL transactional outbox and Server-Sent Events`, `Authoritative DB snapshot at ... · outbox #`, `All timestamps convert automatically to timezone-aware ISO-8601 UTC`, `Capacity is updated transactionally`, `Strict PostgreSQL locking rejects lowering capacity`, `published via outbox SSE`, raw `Event #1` / `Session #2` | `Real-time registration and attendance counts across your event sessions`, `Last updated`, `Enter dates and times in your local timezone`, `Capacity cannot be lowered below the number of participants already registered`, `Already Registered` |
| Organizer Roster, Reg Details, Volunteers & Corrections | `checkin_source`, `Active Check-in #id`, `User #7`, `Raw check-in tokens and cryptographic hashes are intentionally redacted from organizer API responses`, `Review volunteer correction requests with stale-state revalidation`, `revalidates current attendance state inside a transaction` | `Volunteer Check-In` / `Attendance Correction`, `Staff Member`, `For participant privacy and security, active check-in codes are never shown on organizer screens`, `Approving updates attendance if the participant’s status has not changed since the request was submitted` |
| Organizer Activity / Audit History | Raw `checkin_token` / `correction_request` snake_case labels, raw action keys like `registration.create`, `User #7 (anonymous)`, `JSON.stringify` dumps (`old_state` / `new_state`) | Formatted labels (`Check-In Code`, `Attendance Correction`, `Registration Confirmed`), clean key-value change list (`Previous Details` / `Updated Details`), friendly reason labels |

---

## 3. Remaining Domain Terminology (Preserved Intentionally)

The following EventSync application terms remain visible because they belong directly to the application's domain and user workflows rather than implementation internals:

- **Core entities & workflows:** `Event`, `Session`, `Registration`, `Check-in`, `Attendance`, `Volunteer`, `Organizer`, `Correction`, `Invitation`, `Registration Code`, `Check-in Code`, `Audit & Activity History`.
- **Audited reason descriptions & field keys in `AuditLogsPage`:** When viewing detailed change history in the Organizer Audit modal (`Previous Details` / `Updated Details`), field names such as `Capacity`, `Status`, `Starts At`, or `Cancellation Deadline` are shown in title-cased human form so organizers can accurately review what changed during an operational action without viewing raw JSON code.

---

## 4. Permanent Copy Rule Going Forward

All future screens, components, validation alerts, confirmation dialogs, and error handlers added to `frontend/src` must be written in plain, action-oriented application language through `src/api/errors.ts` and `src/utils/labels.ts`, with zero references to database tables/locks, internal IDs/enums, HTTP codes, schemas, or API internals.
