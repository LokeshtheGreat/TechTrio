# EventSync — Architecture Corrections & Implementation Decisions (V2.2)

This document records Milestone 1: reconciling the V2.1 database architecture against the backend engineering requirements prior to implementing the Flask backend and OpenAPI contract.

---

## 1. Concise Architecture Change Log (V2.1 → V2.2)

1. **Unified Global Lock Hierarchy Across All 10 Workflows:**
   - Reconciled V2.1's lock ordering (`users → sessions → registrations → ...`), which previously omitted `user_roles`, `events`, and `volunteer_assignments` and left authorization checks unlocked against concurrent revocation.
   - New unified order:
     `users (ascending id)` → `user_roles (ascending id)` → `events` → `sessions` → `volunteer_assignments` → `registrations` → `correction_requests` → `checkin_tokens` → `checkins`.
   - Uses `FOR SHARE` on shared authorization/parent rows (`user_roles`, `events`, `sessions` on read-only checks, `volunteer_assignments` on check-in) so parallel check-ins by different volunteers or for different participants do **not** block each other, while still strictly serializing against `FOR UPDATE` revocations/deactivations.
2. **Authorization & Revocation Race Serialization:**
   - Volunteer check-in locks the volunteer's `users` (`FOR SHARE`), `user_roles` (`'volunteer'`, `FOR SHARE`), `sessions` (`FOR SHARE`), and `volunteer_assignments` (`FOR SHARE`) before locking `registrations` (`FOR UPDATE`).
   - Account deactivation (`users` `FOR UPDATE`), role revocation (`user_roles` `FOR UPDATE`), and assignment revocation (`volunteer_assignments` `FOR UPDATE`) block until in-flight operations commit, and subsequent operations read the committed `is_active = FALSE` state and reject.
3. **Correction Revalidation & Stale Rejection:**
   - On approval of a `pending` correction, the locked transaction revalidates `registrations.status == 'confirmed'` and current `checkins` state:
     - `mark_present` rejects (`409 CORRECTION_NO_LONGER_APPLICABLE`) if an active check-in already exists.
     - `mark_absent` rejects (`409 CORRECTION_NO_LONGER_APPLICABLE`) if `target_checkin_id` is already `is_active = FALSE`.
4. **Multi-Worker Outbox & SSE Architecture:**
   - Delivery guarantee explicitly defined as **at-least-once** with stable `outbox_events.id` for client deduplication.
   - Added multi-worker distribution support: PostgreSQL `LISTEN/NOTIFY` (and optional Redis Pub/Sub) acts as a wakeup signal; an outbox relay / polling fallback handles missed notifications; SSE reconnects fetch an authoritative database `snapshot` (not full history replay) and emit `connection_status` / stale-stream health events.
5. **Cookie Session + CSRF Authentication Strategy:**
   - Signed/server-verified `HttpOnly`, `SameSite=Lax` (configurable) session cookie storing `user_id` and UI `active_role`.
   - Double-submit / session-bound CSRF token (`X-CSRF-Token`) required on all state-changing routes (`POST`, `PUT`, `PATCH`, `DELETE`).
   - Every protected request re-verifies `users.is_active` and active `user_roles` from PostgreSQL.

---

## 2. Reconciled Workflow-by-Workflow Locking Matrix

Global lock hierarchy:
`users (ORDER BY id ASC) → user_roles (ORDER BY id ASC) → events → sessions → volunteer_assignments → registrations → correction_requests → checkin_tokens → checkins`

| Workflow | Rows Locked & Lock Mode | Lock Order | Transaction Boundary | Possible Conflicting Operations | Deadlock / Retry Handling |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. Participant Registration** | `users` (`FOR UPDATE` on participant); `user_roles` (`FOR SHARE` on `'participant'`); `sessions` (`FOR UPDATE`) | `users` → `user_roles` → `sessions` → inserts (`registrations`, `checkin_tokens`, `audit_logs`, `outbox_events`) | Single ACID tx from lock acquisition through initial token & outbox insert | Concurrent registration by same user (overlap), concurrent registration by others (capacity), role revocation, capacity reduction | Bounded retry (`max_attempts=3`) with jittered backoff on `40P01` / `40001`; partial unique index `uq_active_registration_per_session` as backstop |
| **2. Registration Cancellation** | `users` (`FOR SHARE`); `sessions` (`FOR SHARE`); `registrations` (`FOR UPDATE`); `correction_requests` (`FOR UPDATE` pending); `checkin_tokens` (`FOR UPDATE` active); `checkins` (`FOR SHARE` active) | `users` → `sessions` → `registrations` → `correction_requests` → `checkin_tokens` → `checkins` | Single ACID tx validating deadline, no pending correction, no active check-in, updating status & revoking tokens | Concurrent check-in scan, concurrent correction submission, concurrent deadline edit | Bounded retry on `40P01` / `40001`; rejected cancellation audited in separate committed tx |
| **3. Token Generation / Refresh** | `users` (`FOR SHARE`); `sessions` (`FOR SHARE`); `registrations` (`FOR UPDATE`); `checkin_tokens` (`FOR UPDATE` unused/unrevoked); `checkins` (`FOR SHARE` active) | `users` → `sessions` → `registrations` → `checkin_tokens` → `checkins` | Single ACID tx superseding prior active tokens and inserting new hashed token | Concurrent token scan, concurrent cancellation, double-click refresh | Bounded retry on `40P01` / `40001` |
| **4. Volunteer Check-In** | Volunteer `users` (`FOR SHARE`); `user_roles` (`FOR SHARE` `'volunteer'`); `sessions` (`FOR SHARE`); `volunteer_assignments` (`FOR SHARE`); `registrations` (`FOR UPDATE`); `checkin_tokens` (`FOR UPDATE`); `checkins` (`FOR UPDATE` active check + `INSERT`) | `users` → `user_roles` → `sessions` → `volunteer_assignments` → `registrations` → `checkin_tokens` → `checkins` | Single ACID tx validating auth, assignment, registration, token, consuming token & inserting check-in | Concurrent scan from 2nd browser, assignment revocation, role revocation, user deactivation, participant cancellation | Bounded retry on `40P01`; `uq_active_checkin_per_registration` + `UNIQUE (checkin_token_id)` prevent duplicates; rejections audited in separate tx |
| **5. Volunteer Assignment & Revocation** | `[organizer_id, volunteer_id]` `users` (`FOR SHARE` in `id` order); `user_roles` (`FOR SHARE` in `id` order); `events` (`FOR SHARE`); `sessions` (`FOR SHARE` on revoke / `FOR UPDATE` on assign); `volunteer_assignments` (`FOR UPDATE`) | `users` → `user_roles` → `events` → `sessions` → `volunteer_assignments` | Single ACID tx verifying roles & event ownership and inserting or deactivating assignment | Concurrent check-in by that volunteer, concurrent role revocation | `FOR UPDATE` on `volunteer_assignments` serializes against check-in's `FOR SHARE`; bounded retry on `40P01` |
| **6. User & Role Revocation** | Target `users` (`FOR UPDATE` on user deactivation / `FOR SHARE` on role revoke); `user_roles` (`FOR UPDATE` ordered by `id`); `volunteer_assignments` (`FOR UPDATE` ordered by `id` if revoking `'volunteer'`) | `users` → `user_roles` → `volunteer_assignments` | Single ACID tx updating `is_active = FALSE, revoked_at = NOW()` and writing audit/outbox | Any active check-in, registration, or organizer operation by that user | `FOR UPDATE` blocks until in-flight `FOR SHARE` completes, then future requests see `is_active = FALSE`; bounded retry on `40P01` |
| **7. Correction Submission (Volunteer)** | Volunteer `users` (`FOR SHARE`); `user_roles` (`FOR SHARE`); `sessions` (`FOR SHARE`); `volunteer_assignments` (`FOR SHARE`); `registrations` (`FOR UPDATE`); `correction_requests` (`INSERT`); `checkins` (`FOR SHARE` on `target_checkin_id` if `mark_absent`) | `users` → `user_roles` → `sessions` → `volunteer_assignments` → `registrations` → `correction_requests` → `checkins` | Single ACID tx validating assignment, confirmed registration, and target check-in ownership | Concurrent duplicate pending correction, participant cancellation, check-in reversal | `uq_pending_correction_per_registration` prevents duplicate pending requests; bounded retry on `40P01` |
| **8. Correction Approval / Rejection** | Organizer `users` (`FOR SHARE`); `user_roles` (`FOR SHARE`); `events` (`FOR SHARE`); `sessions` (`FOR SHARE`); `registrations` (`FOR UPDATE`); `correction_requests` (`FOR UPDATE`); `checkins` (`FOR UPDATE` on `target_checkin_id` or active check-in) | `users` → `user_roles` → `events` → `sessions` → `registrations` → `correction_requests` → `checkins` | Single ACID tx revalidating current attendance state before applying or rejecting | Concurrent second organizer reviewing same request, concurrent normal check-in making `mark_present` obsolete | Rejects stale approvals with `409 CORRECTION_NO_LONGER_APPLICABLE`; bounded retry on `40P01` |
| **9. Organizer Direct Correction** | Organizer `users` (`FOR SHARE`); `user_roles` (`FOR SHARE`); `events` (`FOR SHARE`); `sessions` (`FOR SHARE`); `registrations` (`FOR UPDATE`); `correction_requests` (`FOR UPDATE` pending check + `INSERT` approved); `checkins` (`FOR UPDATE` / `INSERT`) | `users` → `user_roles` → `events` → `sessions` → `registrations` → `correction_requests` → `checkins` | Single ACID tx validating confirmed registration, mandatory reason, no pending conflict, applying check-in change | Concurrent volunteer scan, concurrent volunteer correction submission | Bounded retry on `40P01`; `UNIQUE` correction FKs prevent double application |
| **10. Session Capacity Modification** | Organizer `users` (`FOR SHARE`); `user_roles` (`FOR SHARE`); `events` (`FOR SHARE`); `sessions` (`FOR UPDATE`); reads `COUNT(*)` confirmed `registrations` | `users` → `user_roles` → `events` → `sessions` → (`registrations` read) | Single ACID tx verifying `new_capacity >= confirmed_count` before `UPDATE sessions` | Concurrent participant registrations | Serialized via `sessions FOR UPDATE`; bounded retry on `40P01` |

> **Deadlock Note:** Global lock ordering reduces deadlock risk across multi-table operations, **but cannot guarantee zero deadlocks** under PostgreSQL MVCC (due to index locks, FK checks, or concurrent batch updates). Every transactional service entry point executes through a bounded retry wrapper catching PostgreSQL `40P01` (`deadlock_detected`) and `40001` (`serialization_failure`).

---

## 3. Configurable Unresolved Business Settings

These settings are explicitly isolated in configuration (`eventsync/config.py` / `.env`) rather than hardcoded as permanent business rules:

- `CHECKIN_TOKEN_TTL_SECONDS`: Short-lived check-in token lifetime (default configurable, e.g. `900` seconds = 15 minutes).
- `CHECKIN_WINDOW_OPEN_MINUTES_BEFORE`: How early before `sessions.starts_at` volunteer check-ins open (e.g. `30` minutes; `None` / configurable).
- `CHECKIN_WINDOW_CLOSE_MINUTES_AFTER`: Grace window after `sessions.ends_at` (e.g. `0` minutes = closes at `ends_at`).
- `ALLOW_TOKEN_REFRESH_BEFORE_CHECKIN_WINDOW`: Whether participants can rotate tokens immediately after registration or only inside the check-in window (configurable boolean).
- `VOLUNTEER_INVITE_TTL_HOURS`: Volunteer invitation expiration (e.g. `72` hours).
- `CORRECTION_WINDOW_HOURS_AFTER_SESSION`: How long after `sessions.ends_at` attendance corrections remain permitted (`None` = unrestricted while organizer manages event).
- `VOLUNTEER_SSE_MASK_EMAIL`: Whether volunteer SSE payloads mask participant emails (`True` by default for PII minimization).
- `EVENT_CANCELLATION_MODE`: Whether cancelling an event requires child sessions to be cancelled first (`'require_sessions_cancelled'`, safe default) or cascades.
- `AUDIT_RETENTION_DAYS` / `OUTBOX_RETENTION_HOURS`: Retention windows for operational housekeeping.
