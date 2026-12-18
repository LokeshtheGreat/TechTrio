# EventSync Sample Data

## 1. Users & Multi-Role Assignments
- **Organizer:** `org@eventsync.dev` (`id: 1`, `full_name: "Priya Nair"`, `active_roles: ["organizer"]`)
- **Multi-role Volunteer + Participant:** `bob@eventsync.dev` (`id: 2`, `full_name: "Bob Verma"`, `active_roles: ["participant", "volunteer"]`)
- **Participant:** `alice@eventsync.dev` (`id: 3`, `full_name: "Alice Rao"`, `active_roles: ["participant"]`)

## 2. Events & Back-to-Back Sessions
- **Event 1 (`published`):** `"Winter Systems Summit"` (`organizer_id: 1`)
  - **Session 10 (`scheduled`):** `"Postgres Locking Lab"`, `10:00:00Z` → `11:00:00Z`, `capacity: 30`, `cancellation_deadline: 09:00:00Z`
  - **Session 11 (`scheduled`):** `"SSE & Outbox Patterns"`, `11:00:00Z` → `12:00:00Z`, `capacity: 25`, `cancellation_deadline: 10:00:00Z` *(back-to-back with Session 10 — allowed under `[start, end)`)*

## 3. Volunteer Assignment
- `volunteer_id: 2` (`bob@eventsync.dev`) actively assigned to `session_id: 10` (`is_active: true`).

## 4. Registrations & Tokens
- Alice (`id: 3`) registered for Session 10:
  - `registration_id: 101`, `registration_code: "REG-9F12A4C80E11"`, `status: "confirmed"`
  - Short-lived token issued: `expires_at = issued_at + 15m`
- Alice previously cancelled & re-registered for Session 11:
  - `registration_id: 102`, `registration_code: "REG-1B22D3E45F66"`, `status: "cancelled"` (historical row preserved)
  - `registration_id: 103`, `registration_code: "REG-7C88A9D10E22"`, `status: "confirmed"` (new row + new token)

## 5. Attendance & Correction States
- **Normal scan check-in:** `checkin_id: 501`, `registration_id: 101`, `source: "volunteer_scan"`, `is_active: true`
- **Pending volunteer correction:** `correction_id: 201`, `registration_id: 103`, `correction_type: "mark_present"`, `status: "pending"`, `reason: "Participant QR scanner camera failed"`
- **Direct organizer reversal:** `correction_id: 202`, `registration_id: 101`, `correction_type: "mark_absent"`, `target_checkin_id: 501`, `status: "approved"`, `is_direct: true`, `reason: "Scanned wrong badge"` (sets `checkin_id: 501` `is_active = false` while keeping the original check-in record intact)
