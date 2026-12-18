# EventSync Screen Requirements (For Google Stitch)

Design only UI screens backed by existing `/api/v1` endpoints. Do not invent unsupported features (such as waitlists, walk-in check-ins, or capacity overrides).

## Public Screens (No Authentication Required)
1. **Public Event & Session Discovery**
   - *Data:* `GET /api/v1/events`
   - *Display:* Event title/description, child sessions, venue, `[starts_at, ends_at)` time window, `remaining_capacity`, `capacity`, `cancellation_deadline`, login/signup CTA.
2. **Session Detail View**
   - *Data:* `GET /api/v1/sessions/{session_id}`
   - *Display:* Full session metadata, remaining seats, status badge, "Register" CTA (prompts login/signup if unauthenticated).
3. **Login / Participant Signup Screen**
   - *Actions:* `POST /api/v1/auth/login`, `POST /api/v1/auth/signup` (preceded by `GET /api/v1/auth/csrf`).
4. **Volunteer Invitation Acceptance Screen**
   - *Action:* `POST /api/v1/volunteer/invitations/accept` (supports new account password setup or existing account verification).

---

## Participant Screens (Authenticated + `participant` Role)
1. **Individual Session Registration & Confirmation**
   - *Action:* `POST /api/v1/sessions/{session_id}/registrations`
   - *Display:* Persistent `registration_code` (booking reference) + initial short-lived `checkin_token.token` (QR / copyable code) + `expires_at` countdown.
2. **My Registrations**
   - *Data:* `GET /api/v1/me/registrations` + live updates from `GET /api/v1/sse/participant`
   - *Display:* Confirmed and cancelled history, re-register button for previously cancelled sessions (opens registration if seats & time remain).
3. **Token Display & Refresh Screen**
   - *Data:* `GET /api/v1/me/registrations/{registration_id}`
   - *Action:* `POST /api/v1/me/registrations/{registration_id}/token`
   - *UI Note:* Clearly distinguish the persistent `registration_code` (receipt ID) from the rotating short-lived QR `token` and its expiry countdown.
4. **Cancellation Action & Status**
   - *Action:* `POST /api/v1/me/registrations/{registration_id}/cancel`
   - *Display:* Disabled/blocked messaging when `cancellation_deadline` passed, `checked_in == true`, or `has_pending_correction == true`.
5. **Attendance History**
   - *Data:* `GET /api/v1/me/attendance`
   - *Display:* Check-in records showing `source` (`volunteer_scan` vs `correction`) and `is_active` (active vs reversed).

---

## Volunteer Checker Screens (Authenticated + `volunteer` Role)
1. **Volunteer Session Selection Dashboard**
   - *Data:* `GET /api/v1/volunteer/sessions` (+ role switcher via `POST /api/v1/auth/switch-role` if user has multiple roles).
2. **Assigned Session Check-In & Live Status**
   - *Data:* `GET /api/v1/volunteer/sessions/{session_id}/participants` + `GET /api/v1/sse/volunteer/sessions/{session_id}`
   - *Display:* Session capacity, confirmed count, active check-in count, connection health indicator (`connected`/`stale`/`disconnected`), eligible participant lookup list (`registration_code`, name, masked email, check-in status).
3. **Participant Token Check-In Scanner / Entry**
   - *Action:* `POST /api/v1/volunteer/checkins`
   - *Display:* Clear immediate success (`201`) or error feedback (`TOKEN_EXPIRED`, `TOKEN_ALREADY_USED`, `TOKEN_REVOKED`, `DUPLICATE_CHECKIN`, `VOLUNTEER_NOT_ASSIGNED`).
4. **Attendance Correction Request Form & History**
   - *Actions:* `POST /api/v1/volunteer/corrections`, `GET /api/v1/volunteer/corrections`
   - *Display:* Select confirmed registration, choose `mark_present` or `mark_absent` (with `active_checkin_id`), mandatory `reason`, and status badges (`pending`, `approved`, `rejected`).

---

## Event Organizer Screens (Authenticated + `organizer` Role)
1. **Organizer Overview & Live Attendance Dashboard**
   - *Data:* `GET /api/v1/organizer/events`, `GET /api/v1/organizer/events/{event_id}/stats`, `GET /api/v1/sse/organizer/events/{event_id}`
   - *Display:* Real-time per-session confirmed seats, capacity utilization, active check-ins, pending correction counts, stream connection status.
2. **Event Management**
   - *Actions:* `POST /api/v1/organizer/events`, `PATCH /api/v1/organizer/events/{event_id}`
3. **Session & Capacity Management**
   - *Actions:* `POST /api/v1/organizer/events/{event_id}/sessions`, `PATCH /api/v1/organizer/sessions/{session_id}`, `PATCH /api/v1/organizer/sessions/{session_id}/capacity`
4. **Participant & Registration Roster**
   - *Data:* `GET /api/v1/organizer/sessions/{session_id}/registrations`
5. **Volunteer Invitations & Session Assignments**
   - *Actions:* `GET/POST /api/v1/organizer/volunteer-invitations`, `POST .../revoke`, `POST /api/v1/organizer/sessions/{session_id}/volunteers`, `POST .../revoke`, plus user deactivation / role revocation controls.
6. **Correction Approvals & Direct Attendance Correction**
   - *Data & Actions:* `GET /api/v1/organizer/corrections`, `POST .../approve`, `POST .../reject`, `POST /api/v1/organizer/corrections/direct` (mandatory reason; confirmed registrations only).
7. **Audit History Viewer**
   - *Data:* `GET /api/v1/organizer/audit-logs` (filterable by `entity_type`, `result`, `action`, displaying accepted and rejected operations).
