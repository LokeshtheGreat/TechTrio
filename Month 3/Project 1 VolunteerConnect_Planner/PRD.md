# Product Requirements Document (PRD): VolunteerConnect – Live Shift Planner

| Metadata | Details |
| :--- | :--- |
| **Project Name** | VolunteerConnect – Live Shift Planner |
| **Program / Track** | TechTrio Internship — Month 3, Project 1 |
| **Project Root** | `Month 3/Project 1 VolunteerConnect/` |
| **Document Version** | 1.1.1 (Finalized with Stakeholder & Specification Corrections) |
| **Date** | November 25, 2026 |
| **Target MVP Completion** | December 6, 2026 (11–22 hours estimated effort @ 1–2 hrs/day) |
| **Primary Spec Source** | User Project Brief & Stakeholder Decisions (no pre-existing SRS file in repository) |
| **Status** | Finalized v1.1.1 — Pending Implementation Approval |

---

## 1. Project Overview and Objectives

### 1.1 Overview
**VolunteerConnect – Live Shift Planner** is a multi-user, web-based volunteer coordination and live shift scheduling platform built with Django and PostgreSQL. It organizes volunteer operations hierarchically around **Events**, event-scoped **Zones**, and **Shifts**, separating event planning (Organizers) from zone-level roster approval and attendance tracking (Zone Leads) and self-service shift discovery (Volunteers), governed by an **Admin** oversight and emergency-override layer.

### 1.2 Objectives
1. **Structure Event Operations:** Enable Organizers to create events, define event-scoped zones, manage shift lifecycles (`DRAFT`, `PUBLISHED`, `CANCELLED`), and broadcast announcements.
2. **Deliver Self-Service Volunteer Scheduling:** Allow Volunteers to search/filter published shifts, submit requests, withdraw `PENDING` requests anytime, cancel `CONFIRMED` signups before shift start, and track their schedule.
3. **Ensure Zone-Level Accountability:** Restrict each Zone Lead to a single assigned zone (1:1 in MVP) for approving/rejecting requests and recording attendance.
4. **Enforce Transactional Integrity:** Guarantee via PostgreSQL constraints and row-locked transactions that shift capacity is never exceeded, overlapping confirmed shifts are prevented, and cancelled records remain intact for history.
5. **Maintain Tamper-Resistant Auditing:** Persist atomic audit entries for all state transitions, ensure failed approval audit logs survive transaction rollbacks, and enforce mandatory reasons on rejections, shift cancellations, and Admin overrides (while keeping volunteer signup withdrawal/cancellation reasons optional).
6. **Ship a Publicly Deployed MVP Within 11–22 Hours:** Prioritize core end-to-end workflows (**P0**) and public Render + Aiven PostgreSQL deployment before layering **P1** live polling, announcement enhancements, and admin analytics.

---

## 2. Problem Statement

Coordinating volunteers across multi-zone events frequently depends on spreadsheets, group chats, and manual forms, leading to critical operational gaps:

- **Overbooking & Race Conditions:** Concurrent approvals can push a shift beyond its safe headcount.
- **Double-Booked Volunteers:** Volunteers can accidentally get confirmed into overlapping shifts across different zones or events.
- **Lost Auditability on Withdrawals & Cancellations:** Deleting rows or overwriting cells erases who withdrew, who cancelled a shift, or why an override occurred.
- **Stale Vacancy Counts & Opaque Statuses:** Without centralized status tracking and periodic refreshes, volunteers apply to full shifts or miss cancellation notices.
- **Weak Access Boundaries:** Shared tools expose sensitive volunteer contact information and fail to isolate Zone Lead authority to their assigned zone.

VolunteerConnect addresses these issues through strict server-side RBAC, non-destructive signup states, atomic PostgreSQL locking, automatic cancellation announcements, and rollback-resilient audit logging.

---

## 3. Target Users and Role Descriptions

The system defines **four application roles** on a single custom `User` model (`AUTH_USER_MODEL`), with no duplicate identity tables.

| Role | Description | Primary Responsibilities |
| :--- | :--- | :--- |
| **Admin** | Platform governance and escalation administrator. | Manage users, assign roles, assign/reassign Zone Leads (1:1), view platform-wide audit history, access all events/zones/shifts, and perform **emergency signup approvals/rejections or attendance recording with a mandatory reason** (subject to all capacity and overlap rules). |
| **Organizer** | Event planner managing end-to-end event setup. | Create/update events, create/manage event-scoped zones, create/update/publish/cancel shifts (with mandatory shift cancellation reason, triggering signup cascades + announcements), view volunteer registrations, publish announcements, and inspect event-scoped audit records. |
| **Zone Lead** | On-site supervisor assigned to exactly one zone within an event. | View their assigned zone and its roster, approve or reject `PENDING` signup requests in their zone (mandatory rejection reason), record volunteer attendance, and view relevant announcements and zone audit records. |
| **Volunteer** | End-user contributor (the **only** role allowed to submit shift signups in MVP). | Register/log in, search/filter published shifts, submit signup requests, withdraw `PENDING` requests anytime, cancel `CONFIRMED` signups before `shift.start_time`, view personal schedule/statuses, read announcements, and manage profile. |

---

## 4. Functional Requirements

### FR-01: User Management
- Self-service registration (strictly assigning the `VOLUNTEER` role), login, and logout using Django's built-in session authentication.
- Profile management for authenticated users (name, phone, skills/bio).
- Admin management of user accounts (activate/deactivate), role assignments, and 1:1 Zone Lead assignments.

### FR-02: Database Management
- Normalized PostgreSQL schema managed exclusively via Django migrations.
- Custom `User` model established before the initial migration.
- Enforce relational integrity (`Zone.event` required FK, `Zone.zone_lead` `OneToOneField`, `Shift.event == Shift.zone.event`), unique `(volunteer, shift)` signups, check constraints, and non-destructive `CANCELLED` state preservation.

### FR-03: Multi-user Access
- Concurrent multi-user access to shared Events, Zones, Shifts, Signups, Attendance, and Announcements.
- Strict server-side role and object-level authorization on every HTML view and JSON endpoint, returning HTTP `403 Forbidden` (rendering the Access Denied page or JSON error) on unauthorized attempts.

### FR-04: Live Updates *(P1)*
- Vanilla JavaScript AJAX polling every **5 seconds** against Django JSON endpoints on active shift/schedule/request screens.
- Refresh shift vacancies, confirmed counts, and signup statuses in place.
- Display a visible **"Last updated: HH:MM:SS"** indicator and a clear **Stale / Disconnected** state when requests fail or time out, with automatic recovery.

### FR-05: Conflict Handling
- Restrict shift signup submission strictly to users with the `VOLUNTEER` role.
- Enforce unique `(volunteer, shift)` constraint—volunteers cannot duplicate signups or reapply to the same shift after cancellation in the MVP.
- Protect approvals (by Zone Lead or emergency Admin override) with `transaction.atomic()` and `select_for_update()` row locking to recheck:
  - Shift status is `PUBLISHED`
  - `confirmed_count < shift.capacity`
  - No overlapping `CONFIRMED` shift for that volunteer (`existing.start_time < target.end_time and existing.end_time > target.start_time`)
- Admins performing emergency approvals/rejections or attendance updates **must provide a reason** and **cannot** bypass capacity, schedule-conflict, or state-transition rules.

### FR-06: Search and Filtering
- Server-side search and filtering for shifts (keyword, event, zone, date range, status, open availability).
- Explicit UI states for **Empty**, **Loading**, **Permission Denied (403)**, and **Disconnected / Error**.

### FR-07: Audit History
- Record actor, action, timestamp, affected entity type/ID, previous state, new state, result (`SUCCESS`/`FAILURE`), and reason/details.
- Commit `SUCCESS` audit records atomically inside the same database transaction as the state change.
- Persist `FAILURE` audit records (e.g., failed approval attempts due to capacity or overlap conflict) **outside** the rolled-back business transaction so they survive rollback.
- Record **Admin emergency overrides** with Admin actor, mandatory override reason, previous state, new state, timestamp, and result.
- Protect `AuditLog` from any edit or deletion across all roles.

### FR-08: Testing and Setup
- Automated test suite covering RBAC, signup lifecycle (including withdrawal, cancellation, and shift cancellation cascade), capacity/concurrency bounds, time-overlap conflicts, and atomic/failure-resilient audit logging.
- Management command for synthetic demonstration seed data.
- Reproducible setup instructions, environment variable documentation, and public Render + Aiven PostgreSQL deployment.

---

## 5. Non-Functional Requirements

| Category | Requirement |
| :--- | :--- |
| **Security** | PBKDF2/Argon2 password hashing; `HttpOnly`, `SameSite`, and `Secure` (production) cookies; CSRF tokens on all state-changing forms/AJAX calls; strict server-side RBAC and object-ownership checks; no client-trusted role or status fields. |
| **Consistency** | PostgreSQL `UniqueConstraint` and `CheckConstraint` enforcement; `transaction.atomic()` + `select_for_update()` on approvals and shift cancellations; non-destructive status transitions (`CANCELLED` instead of `DELETE`). |
| **Performance** | Use `select_related()` / `prefetch_related()` to prevent N+1 queries; index `(status, start_time, end_time)`, `(volunteer, status)`, and `AuditLog.timestamp`; keep 5-second AJAX JSON payloads compact. |
| **Reliability** | Graceful handling of 4xx/5xx/network failures with user-visible toast/banner messages and stale-polling indicators; rollback-safe `FAILURE` audit persistence. |
| **Privacy** | Strictly synthetic demo data; volunteer contact details visible only to Admins, the Event's Organizer, and the assigned Zone Lead—never to other Volunteers. |
| **Maintainability** | Modular Django apps (`accounts`, `events`, `shifts`, `audit`, `core`) with a dedicated service layer for transactional workflows; clean, well-documented code. |
| **Testing** | Django `TestCase` and `TransactionTestCase` suites covering permissions, concurrency locking, overlap rules, cascades, and audit persistence against PostgreSQL. |
| **Deployment** | Environment-driven configuration (`SECRET_KEY`, `DATABASE_URL`, `ALLOWED_HOSTS`, `DEBUG`, `CSRF_TRUSTED_ORIGINS`); Gunicorn + WhiteNoise on Render (HTTPS) and SSL-required Aiven PostgreSQL. |

---

## 6. User Stories and Acceptance Criteria

### 6.1 Volunteer Stories
- **US-V1 (Auth & Profile):** As a Volunteer, I want to register, log in, and update my profile so that I can participate in events.
  - *AC:* Public registration creates a `VOLUNTEER` user; non-volunteers cannot use volunteer signup actions.
- **US-V2 (Search & Discover Shifts):** As a Volunteer, I want to search and filter published shifts so that I can find available placements.
  - *AC:* Server-side filters return only `PUBLISHED` shifts matching criteria and display remaining capacity.
- **US-V3 (Submit, Withdraw, and Cancel Signups):** As a Volunteer, I want to request a shift, withdraw a `PENDING` request anytime, or cancel a `CONFIRMED` signup before the shift starts so that my schedule stays accurate.
  - *AC:* Submitting creates a `PENDING` `Signup` (does not consume capacity). Withdrawing `PENDING` works anytime and sets `status=CANCELLED` with actor, timestamp, and an optional cancellation reason. Cancelling `CONFIRMED` succeeds only when `now() < shift.start_time`, sets `status=CANCELLED` with actor, timestamp, and an optional cancellation reason, frees capacity, and logs `AuditLog`. Historical rows are never deleted, and reapplying to the same shift is blocked by `(volunteer, shift)` uniqueness.

### 6.2 Zone Lead Stories
- **US-Z1 (Assigned Zone Scope):** As a Zone Lead, I want to view my single assigned zone's shifts, roster, and pending requests so that I can coordinate my team.
  - *AC:* Requests for shifts outside `request.user`'s assigned zone return `403 Forbidden`.
- **US-Z2 (Approve / Reject Signups):** As a Zone Lead, I want to approve or reject `PENDING` requests with a mandatory rejection reason so that staffing stays safe and transparent.
  - *AC:* Approval checks `PUBLISHED`, capacity, and volunteer time overlaps atomically. Failure rolls back the signup change while persisting a `FAILURE` `AuditLog` entry.
- **US-Z3 (Record Attendance):** As a Zone Lead, I want to mark attendance (`PRESENT`, `ABSENT`, `LATE`, `EXCUSED`) for `CONFIRMED` volunteers in my zone.
  - *AC:* Attendance cannot be recorded for `PENDING`, `REJECTED`, or `CANCELLED` signups; changes create an `AuditLog`.

### 6.3 Organizer Stories
- **US-O1 (Event & Zone Management):** As an Organizer, I want to create events and event-scoped zones so that staffing areas map cleanly to each event.
  - *AC:* Every `Zone` is linked to a single required `Event`; `Shift.zone.event` must match `Shift.event`.
- **US-O2 (Shift Lifecycle & Cancellation Cascade):** As an Organizer, I want to create, update, publish, and cancel shifts so that staffing matches real event needs.
  - *AC:* Cancelling a shift requires a non-empty cancellation reason and atomically sets `Shift.status = CANCELLED`, transitions all `PENDING` and `CONFIRMED` signups on that shift to `CANCELLED` (recording the initiating Organizer/Admin as actor and preserving the supplied shift cancellation reason), creates an event-scoped `Announcement`, and records `AuditLog` entries.
- **US-O3 (Registrations, Announcements & Audit):** As an Organizer, I want to view registrations, publish announcements, and review event-scoped audit logs.
  - *AC:* Organizers see only registrations and audit records tied to their events.

### 6.4 Admin Stories
- **US-A1 (Users, Roles & 1:1 Zone Leads):** As an Admin, I want to manage users, assign roles, and assign/reassign Zone Leads (one Zone Lead ↔ one Zone).
  - *AC:* Only `ZONE_LEAD` users can be assigned to a `Zone`; `OneToOneField` enforces 1:1 mapping; all changes write `AuditLog`.
- **US-A2 (Emergency Override with Reason):** As an Admin, I want to approve/reject a signup or record attendance in an emergency when a Zone Lead is unavailable, while still respecting all safety rules.
  - *AC:* Admin must supply a non-empty override reason; capacity, `PUBLISHED` status, and overlap rules remain strictly enforced; `AuditLog` records Admin actor, override reason, previous state, new state, timestamp, and result.
- **US-A3 (Platform Audit History):** As an Admin, I want to search and inspect platform-wide `AuditLog` entries across all actors and outcomes (`SUCCESS` and `FAILURE`).
  - *AC:* Audit entries are read-only and filterable.

---

## 7. Role and Permission Matrix

| Capability / Resource | Volunteer | Zone Lead | Organizer | Admin |
| :--- | :---: | :---: | :---: | :---: |
| Register account & manage own profile | Yes | Yes | Yes | Yes |
| View published events & shifts | Yes | Yes | Yes | Yes |
| Search & filter shifts | Yes | Yes | Yes | Yes |
| Submit shift signup request | **Yes** | **No** | **No** | **No** |
| Withdraw own `PENDING` signup (anytime) | Yes | No | No | No |
| Cancel own `CONFIRMED` signup (`now < start_time`) | Yes | No | No | No |
| View own schedule & statuses | Yes | No | No | No |
| View announcements | Yes | Yes | Yes | Yes |
| Create / edit events | No | No | Yes (Own) | Yes (All) |
| Create / edit event-scoped zones | No | No | Yes (Own events) | Yes (All) |
| Create / edit / publish / cancel shifts | No | No | Yes (Own events; cancel reason required) | Yes (All; cancel reason required) |
| View zone roster | No | Yes (Assigned zone) | Yes (Own events) | Yes (All) |
| Approve / reject `PENDING` signups | No | Yes (Assigned zone) | No | **Yes (Emergency, reason required; rules enforced)** |
| Record volunteer attendance | No | Yes (Assigned zone) | View only | **Yes (Emergency, reason required)** |
| Publish announcements | No | No | Yes (Own events) | Yes (Platform / Event) |
| View audit history | No | Yes (Zone-scoped) | Yes (Event-scoped) | Yes (Platform-wide) |
| Manage users, roles & 1:1 Zone Lead assignments | No | No | No | Yes |

---

## 8. Signup, Cancellation, and Approval Workflows

### 8.1 Signup State Machine

```mermaid
stateDiagram-v2
    [*] --> PENDING : Volunteer submits request (unique per shift)
    PENDING --> CONFIRMED : Zone Lead or Emergency Admin approves\n(Atomic: PUBLISHED + capacity + no overlap)
    PENDING --> REJECTED : Zone Lead or Emergency Admin rejects\n(Mandatory reason)
    PENDING --> CANCELLED : Volunteer withdraws (anytime, reason optional)\nOR Shift cancelled by Organizer/Admin (mandatory reason)
    CONFIRMED --> CANCELLED : Volunteer cancels (before start_time, reason optional)\nOR Shift cancelled by Organizer/Admin (mandatory reason)
    note right of CONFIRMED
        Attendance is recorded separately via the
        Attendance entity (OneToOneField to Signup);
        recording attendance does not change Signup.status.
    end note
    REJECTED --> [*] : Terminal (historical record preserved)
    CANCELLED --> [*] : Terminal in MVP (no re-apply)
```

> **Attendance Note:** Attendance (`PRESENT`, `ABSENT`, `LATE`, `EXCUSED`) is tracked in the separate `Attendance` record linked via `Attendance.signup` (`OneToOneField` to a `CONFIRMED` `Signup`) and never alters `Signup.status`.

### 8.2 Key Workflow Rules

1. **Volunteer Signup Submission:**
   - Only users with `role == VOLUNTEER` can submit.
   - `Shift.status` must be `PUBLISHED`.
   - Blocked if any `Signup` row already exists for `(volunteer, shift)`—including `REJECTED` or `CANCELLED` rows (historical records preserved; no re-application in MVP).
   - Creates `Signup(status=PENDING)` + atomic `AuditLog(SIGNUP_CREATED, SUCCESS)`.
2. **Volunteer Withdrawal & Cancellation (Optional Reason):**
   - If `status == PENDING`: Volunteer can withdraw at any time → transitions to `CANCELLED`, sets `cancelled_by=volunteer`, `cancelled_at=now()`, stores an **optional** `cancellation_reason` (blank if not provided), and logs `AuditLog(SIGNUP_WITHDRAWN, SUCCESS)`.
   - If `status == CONFIRMED`: Allowed **only if** `timezone.now() < shift.start_time`. Transitions to `CANCELLED`, sets `cancelled_by=volunteer`, `cancelled_at=now()`, stores an **optional** `cancellation_reason` (blank if not provided), frees the shift seat, and logs `AuditLog(SIGNUP_CANCELLED_BY_VOLUNTEER, SUCCESS)`. Attempts at or after `shift.start_time` return an error.
3. **Approval (Zone Lead or Emergency Admin Override):**
   - Authorization: Either `shift.zone.zone_lead_id == actor.id` (for `ZONE_LEAD`) OR `actor.role == ADMIN` with a **mandatory non-empty `override_reason`**.
   - Business transaction executes inside `transaction.atomic()` with `select_for_update()` on `Shift` and the Volunteer `User` row:
     1. Verify `signup.status == PENDING` and `shift.status == PUBLISHED`.
     2. Verify `confirmed_count < shift.capacity` (`CONFIRMED` only; `PENDING`, `REJECTED`, and `CANCELLED` do not consume capacity).
     3. Verify no overlapping `CONFIRMED` shift exists for `signup.volunteer`:
        `existing.start_time < target.end_time AND existing.end_time > target.start_time`.
     4. Transition `signup.status = CONFIRMED`, record `reviewed_by`, `reviewed_at`, and commit `AuditLog` (`SIGNUP_APPROVED` or `ADMIN_OVERRIDE_SIGNUP_APPROVED` including override reason) atomically.
   - **Rollback-Safe Failure Auditing:** If any validation/capacity/conflict check fails, the `transaction.atomic()` block rolls back cleanly, and an exception handler **outside** that rolled-back atomic block writes `AuditLog(result=FAILURE)` capturing actor, target `Signup`, attempted state, failure reason, and any admin override reason.
4. **Rejection (Zone Lead or Emergency Admin Override):**
   - Zone Lead rejection requires a **mandatory non-empty `rejection_reason`**.
   - Admin emergency rejection requires both a **mandatory non-empty `rejection_reason`** and a **mandatory non-empty `override_reason`**.
   - Transitions `PENDING → REJECTED`, records `reviewed_by`, `reviewed_at`, `rejection_reason`, and commits `AuditLog` atomically.
5. **Shift Cancellation Cascade (Organizer / Admin — Mandatory Reason):**
   - Requires a **mandatory non-empty shift cancellation reason** from the initiating Organizer or Admin; cancelling a shift without a reason is rejected.
   - Executed inside `transaction.atomic()` with `select_for_update()` on the `Shift` and its active signups:
     1. Set `Shift.status = CANCELLED`, `cancelled_by = actor`, `cancelled_at = now()`, and `cancellation_reason = <supplied reason>`.
     2. Transition all `PENDING` and `CONFIRMED` signups on that shift to `CANCELLED`, setting `cancelled_by = actor` (the initiating Organizer/Admin), `cancelled_at = now()`, and preserving the supplied shift cancellation reason in `Signup.cancellation_reason`.
     3. Automatically create an `Announcement` linked to `shift.event` notifying volunteers of the cancelled shift and reason.
     4. Write `AuditLog` entries for the shift cancellation, cascaded signup cancellations, and generated announcement inside the same atomic transaction.

---

## 9. Database Entities and ER Relationship Description

> [!IMPORTANT]
> **Migration Rule:** `AUTH_USER_MODEL = 'accounts.User'` **must** be configured before running the first `makemigrations` / `migrate`.

### 9.1 Entity-Relationship Diagram

```mermaid
erDiagram
    USER ||--o{ EVENT : "organizes (organizer)"
    USER |o--o| ZONE : "leads (zone_lead, 1:1)"
    USER ||--o{ SIGNUP : "submits (volunteer)"
    USER ||--o{ SIGNUP : "reviews / cancels"
    USER ||--o{ ATTENDANCE : "records (recorded_by)"
    USER ||--o{ ANNOUNCEMENT : "publishes (created_by)"
    USER ||--o{ AUDIT_LOG : "performs (actor)"

    EVENT ||--|{ ZONE : "owns (required FK)"
    EVENT ||--o{ SHIFT : "contains"
    EVENT ||--o{ ANNOUNCEMENT : "scopes (optional)"

    ZONE ||--o{ SHIFT : "hosts (same event)"

    SHIFT ||--o{ SIGNUP : "receives"
    SIGNUP ||--o| ATTENDANCE : "tracks"
```

### 9.2 Entity & Constraint Specifications

#### 1. `User` (Custom User — extends `AbstractUser`)
- **Fields:** `id` (`BigAutoField` PK), `username` (unique), `email` (`EmailField(unique=True)`), `first_name`, `last_name`, `role` (`ADMIN`, `ORGANIZER`, `ZONE_LEAD`, `VOLUNTEER`; default `VOLUNTEER`), `phone`, `skills_bio`, `is_active`, `created_at`, `updated_at`.
- **Indexes:** Index on `role`.

#### 2. `Event`
- **Fields:** `id` (PK), `title`, `description`, `location`, `start_date`, `end_date`, `status` (`DRAFT`, `PUBLISHED`, `COMPLETED`, `CANCELLED`), `organizer` (`FK(User, on_delete=PROTECT)`), `created_at`, `updated_at`.
- **Constraints:** `CheckConstraint(end_date >= start_date)`.

#### 3. `Zone`
- **Fields:**
  - `id` (PK)
  - `event`: `ForeignKey(Event, on_delete=PROTECT, related_name='zones')` **(Required — every Zone belongs to exactly one Event)**
  - `name`: `CharField(150)`
  - `description`: `TextField(blank=True)`
  - `zone_lead`: `OneToOneField(User, on_delete=SET_NULL, null=True, blank=True, related_name='assigned_zone')`
  - `created_by`: `ForeignKey(User, on_delete=PROTECT, related_name='created_zones')`
  - `created_at`, `updated_at`
- **Constraints & Validation:**
  - `UniqueConstraint(fields=['event', 'name'], name='unique_zone_name_per_event')`.
  - `OneToOneField` enforces at most one Zone Lead per Zone and at most one Zone per Zone Lead.
  - Model/form validation ensures `zone_lead.role == 'ZONE_LEAD'` when assigned.

#### 4. `Shift`
- **Fields:**
  - `id` (PK)
  - `event`: `ForeignKey(Event, on_delete=PROTECT, related_name='shifts')`
  - `zone`: `ForeignKey(Zone, on_delete=PROTECT, related_name='shifts')`
  - `title`, `description`, `start_time`, `end_time`, `capacity` (`PositiveIntegerField`)
  - `status` (`DRAFT`, `PUBLISHED`, `CANCELLED`)
  - `cancelled_by` (`FK(User, on_delete=SET_NULL, null=True, blank=True)`), `cancelled_at` (`DateTimeField(null=True, blank=True)`), `cancellation_reason` (`TextField(blank=True)` — mandatory non-empty value when `status == CANCELLED`)
  - `created_by` (`FK(User, on_delete=PROTECT)`)
  - `created_at`, `updated_at`
- **Constraints & Validation:**
  - `CheckConstraint(end_time > start_time)` and `CheckConstraint(capacity >= 1)`.
  - Model `clean()` + service layer strictly enforce `shift.zone.event_id == shift.event_id` (Shift's Event and Zone must match). *(Note: Django/PostgreSQL single-column FKs do not enforce cross-table equality via `CheckConstraint`; enforcing `zone.event_id == event_id` in `Shift.clean()`, forms, and services—plus scoping Zone dropdowns by selected Event—guarantees invariant integrity.)*
  - Service validation requires non-empty `cancellation_reason` on shift cancellation and prevents reducing `capacity` below active `CONFIRMED` count.
  - **Deletion Policy:** Use `on_delete=PROTECT` on `Event`, `Zone`, and `Shift` relations and rely on `CANCELLED` status transitions rather than hard deletes, preventing accidental destruction of historical signups and attendance.

#### 5. `Signup`
- **Fields:**
  - `id` (PK)
  - `volunteer`: `ForeignKey(User, on_delete=PROTECT, related_name='signups')`
  - `shift`: `ForeignKey(Shift, on_delete=PROTECT, related_name='signups')`
  - `status`: `CharField(choices=[PENDING, CONFIRMED, REJECTED, CANCELLED], default=PENDING)`
  - `notes`: `TextField(blank=True)`
  - `rejection_reason`: `TextField(blank=True)` *(mandatory non-empty when `status == REJECTED`)*
  - `reviewed_by`: `ForeignKey(User, on_delete=SET_NULL, null=True, blank=True, related_name='reviewed_signups')`
  - `reviewed_at`: `DateTimeField(null=True, blank=True)`
  - `cancelled_by`: `ForeignKey(User, on_delete=SET_NULL, null=True, blank=True, related_name='cancelled_signups')` *(records the Volunteer on self-withdrawal/cancellation, or the initiating Organizer/Admin on shift cancellation cascade)*
  - `cancelled_at`: `DateTimeField(null=True, blank=True)`
  - `cancellation_reason`: `TextField(blank=True)` *(optional when Volunteer withdraws `PENDING` or cancels `CONFIRMED`; populated with the mandatory shift cancellation reason on Shift cancellation cascade)*
  - `created_at`, `updated_at`
- **Constraints:**
  - `UniqueConstraint(fields=['volunteer', 'shift'], name='unique_volunteer_shift_signup')` — prevents duplicate requests and blocks reapplication after cancellation in MVP.
  - Non-empty `rejection_reason` required for `REJECTED`; `cancelled_by` and `cancelled_at` required for `CANCELLED`; `cancellation_reason` is **optional** for Volunteer-initiated withdrawals/cancellations and **mandatory** (preserved from the Shift cancellation) for Shift-cancellation cascades.
  - Indexes on `(shift, status)` and `(volunteer, status)`.

#### 6. `Attendance`
- **Fields:** `id` (PK), `signup` (`OneToOneField(Signup, on_delete=PROTECT, related_name='attendance')`), `status` (`PRESENT`, `ABSENT`, `LATE`, `EXCUSED`), `check_in_time`, `remarks`, `recorded_by` (`FK(User, on_delete=PROTECT)`), `recorded_at`, `updated_at`.
- **Validation:** Only permitted when `signup.status == CONFIRMED`. Recording attendance does not modify `Signup.status`. If recorded via Admin emergency override, a non-empty override reason is mandatory and logged in `AuditLog`.

#### 7. `Announcement`
- **Fields:** `id` (PK), `title`, `message`, `event` (`FK(Event, on_delete=CASCADE, null=True, blank=True)`), `priority` (`NORMAL`, `IMPORTANT`, `URGENT`), `is_system_generated` (`BooleanField(default=False)`), `created_by` (`FK(User, on_delete=PROTECT)`), `is_active`, `created_at`, `updated_at`.

#### 8. `AuditLog`
- **Fields:** `id` (PK), `actor` (`FK(User, on_delete=SET_NULL, null=True)`), `actor_username_snapshot`, `actor_role_snapshot`, `action`, `entity_type`, `entity_id`, `previous_state` (`JSONField`), `new_state` (`JSONField`), `reason` (`TextField(blank=True)` — stores mandatory rejection reason, mandatory shift cancellation reason, mandatory Admin override reason, or optional volunteer withdrawal/cancellation reason), `result` (`SUCCESS`, `FAILURE`), `details` (`TextField(blank=True)`), `timestamp` (`DateTimeField(auto_now_add=True, db_index=True)`).
- **Immutability:** Append-only; no update/delete endpoints or UI actions.

---

## 10. UI/UX Requirements and Screen Inventory

### 10.1 Design Direction
- **Layout:** Light SaaS dashboard (`#F8FAFC` background, `#FFFFFF` cards) with a responsive dark navy sidebar (`#172554`), primary blue (`#2563EB`), teal accent (`#14B8A6`), `Inter` typography, and Lucide icons.
- **UI States:** Every list/action page handles **Empty**, **Loading**, **Permission Denied (403)**, and **Disconnected / Error** states, with confirmation modals for cancellations/rejections/overrides and toast notifications for feedback.

### 10.2 Scope-Aligned Screen Inventory (P0 Core vs. P1 Enhanced)

To deliver a reliable, polished MVP within **11–22 hours**, screens are prioritized into **P0 Core Workflows** (must ship and work end-to-end) and **P1 Enhancements** (added after P0 deployment/verification, or consolidated into shared views where appropriate).

| Role / Group | Screen | Priority | Implementation Strategy (11–22h Budget) |
| :--- | :--- | :---: | :--- |
| **Auth** | Login, Registration, Access Denied (403) | **P0** | Essential entry & RBAC boundary screens. |
| **Volunteer** | Find Shifts, Shift Details, My Schedule (with Withdraw/Cancel) | **P0** | Core volunteer discovery, signup, and schedule management. |
| **Volunteer** | Dashboard, Profile, Announcements | **P0 / P1** | Lightweight Dashboard + Profile in **P0**; Announcements feed & KPI polish in **P1** (auto-cancel announcements visible via banner/feed). |
| **Zone Lead** | Signup Requests, Attendance, Volunteer Roster | **P0** | Core approval/rejection, overlap/capacity feedback, and attendance recording. |
| **Zone Lead** | Dashboard, My Zone, Announcements | **P0 / P1** | Streamlined Zone Lead Dashboard combining My Zone summary in **P0**; Announcements view & extra metrics in **P1**. |
| **Organizer** | Events Management, Zone Management, Shift Management (incl. Cancel cascade) | **P0** | Core Organizer CRUD + shift cancellation cascade & auto-announcement creation. |
| **Organizer** | Volunteer Registrations, Relevant Audit History | **P0 / P1** | Event-scoped audit & registrations list in **P0** (basic table); enhanced filtering/metrics in **P1**. |
| **Organizer** | Dashboard, Manual Announcements | **P1** | Basic landing redirect/list in P0; full KPI Dashboard & manual announcement UI in **P1**. |
| **Admin** | User & Role Management, Zone Lead Assignment (1:1), Basic Audit History, Emergency Override Action | **P0** | User/role + Zone Lead assignment + read-only Audit Log + emergency approve/reject/attendance action with mandatory reason modal. |
| **Admin** | Admin Dashboard Metrics & Advanced Audit Filters | **P1** | Platform KPI cards and rich multi-facet audit filters layered in **P1**. |

---

## 11. Proposed System Architecture

### 11.1 Project Root & Django Modular Monolith
Located directly at `Month 3/Project 1 VolunteerConnect/`:

```text
Month 3/Project 1 VolunteerConnect/
├── config/                 # Django settings, root urls, wsgi
├── core/                   # Role decorators, ownership mixins, dashboard router, healthcheck
├── accounts/               # Custom User model, auth, profile, Admin user/role/zone-lead views
├── events/                 # Event, Zone, Announcement models & Organizer/Zone Lead views
├── shifts/                 # Shift, Signup, Attendance models, transactional services, live JSON APIs
├── audit/                  # AuditLog model, audit service (atomic + rollback-safe failure), audit views
├── static/                 # CSS design tokens & components, Vanilla JS (modals, toasts, P1 live polling)
├── templates/              # Base sidebar/topbar layout and role templates
├── manage.py
├── requirements.txt
├── PRD.md
└── README.md
```

### 11.2 Transactional & Failure-Resilient Audit Architecture

```mermaid
flowchart TD
    Req["POST Request (Approve Signup / Override)"] --> Outer["Service Entrypoint (outside atomic block)"]
    Outer --> Tx["with transaction.atomic()"]
    Tx --> Lock["Lock Shift + Volunteer User (select_for_update)"]
    Lock --> Check{"Valid status, capacity,\nno time overlap?"}
    Check -- "Yes" --> Mutate["Update Signup -> CONFIRMED\nWrite AuditLog (SUCCESS)"]
    Mutate --> Commit["Atomic Commit"]
    Check -- "No (Raise ConflictError)" --> Rollback["Rollback Inner Transaction"]
    Rollback --> FailAudit["Write AuditLog (FAILURE)\nin separate transaction"]
    FailAudit --> ErrResp["Return Clear Error Message"]
```

### 11.3 Live Polling Endpoints *(P1)*
- `GET /api/live/shifts/` — Live `confirmed_count`, `remaining_seats`, `status`, and current user's `signup_status`.
- `GET /api/live/my-schedule/` — Live `Signup` statuses, rejection/cancellation reasons.
- `GET /api/live/zone-requests/` — Live `PENDING` requests and remaining capacity for the Zone Lead's zone.

---

## 12. Security and Validation Requirements

1. **Authentication & Transport:** PBKDF2/Argon2 password hashing; production HTTPS (`SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `HttpOnly` session cookies).
2. **Server-Side RBAC & Ownership:**
   - Volunteer endpoints enforce `request.user.role == 'VOLUNTEER'` for shift signup/withdrawal/cancellation.
   - Zone Lead endpoints verify `shift.zone.zone_lead_id == request.user.id`.
   - Organizer endpoints verify `event.organizer_id == request.user.id` (including verifying selected `zone.event_id == event.id`).
   - Admin emergency endpoints verify `request.user.role == 'ADMIN'` and require non-empty `override_reason`.
3. **CSRF & Injection Protection:** `{% csrf_token %}` on all forms; `X-CSRFToken` on state-changing JS requests; parameterized ORM queries; Django template auto-escaping.
4. **Immutable Audit Trail:** No HTTP route or view allows modifying or deleting `AuditLog` entries.

---

## 13. Testing Strategy

Automated Django `TestCase` and `TransactionTestCase` tests (executed against PostgreSQL for locking fidelity):

1. **RBAC & Boundary Tests:**
   - Non-`VOLUNTEER` roles (`ADMIN`, `ORGANIZER`, `ZONE_LEAD`) blocked from submitting shift signups (`403`).
   - Zone Lead A blocked from Zone Lead B's requests/roster/attendance (`403`).
   - Organizer A blocked from modifying Organizer B's events/zones/shifts (`403`).
2. **Database Invariant Tests:**
   - `Zone.event` required; `Zone.zone_lead` 1:1 enforcement and `ZONE_LEAD` role validation.
   - `Shift` creation rejects `zone.event != shift.event`.
   - Unique `(volunteer, shift)` prevents duplicate signups and post-cancellation reapplications.
3. **Signup, Withdrawal & Cancellation Tests:**
   - `PENDING` withdrawal allowed anytime without requiring a cancellation reason (`→ CANCELLED`, row preserved).
   - `CONFIRMED` cancellation allowed before `shift.start_time` without requiring a cancellation reason (`→ CANCELLED`, seat freed) and blocked at/after `shift.start_time`.
   - Shift cancellation requires a non-empty reason, transitions all `PENDING` + `CONFIRMED` signups to `CANCELLED` (recording the initiating Organizer/Admin as `cancelled_by` and preserving the supplied shift cancellation reason), creates an event `Announcement`, and logs `AuditLog` entries.
   - Zone Lead rejection without a reason is blocked.
4. **Concurrency, Capacity & Overlap Tests:**
   - Concurrent approvals on the last seat via `TransactionTestCase` result in exactly 1 `CONFIRMED` and 1 capacity error.
   - Overlapping confirmed shifts blocked; adjacent non-overlapping shifts allowed.
5. **Audit & Admin Override Tests:**
   - Successful transitions commit `AuditLog(SUCCESS)` atomically.
   - Failed approval attempts roll back `Signup` while persisting `AuditLog(FAILURE)`.
   - Admin emergency approval/rejection and attendance require a non-empty reason, still enforce capacity/overlap rules, and log full override metadata.

---

## 14. Deployment Architecture

- **Web Tier:** Render Web Service (`gunicorn config.wsgi` + `whitenoise` static serving over HTTPS).
- **Database Tier:** Aiven PostgreSQL Free Tier (`sslmode=require`).
- **Environment Variables:** `SECRET_KEY`, `DEBUG`, `ALLOWED_HOSTS`, `DATABASE_URL`, `CSRF_TRUSTED_ORIGINS`, `POLL_INTERVAL_MS=5000`.
- **Database Connection Note:** Tune `CONN_MAX_AGE` safely (e.g., `0` or low value) for Aiven free-tier connection limits.

---

## 15. MVP Scope and Future Enhancements

| Priority / Tier | Scope Included |
| :--- | :--- |
| **P0 — Core End-to-End MVP** | Auth & 4-role RBAC; Custom `User` before first migration; Organizer Event, event-scoped Zone & Shift CRUD + Shift Cancellation Cascade (with auto-generated `Announcement`); Volunteer Shift Discovery, Signup, Withdrawal & Pre-Start Cancellation; Zone Lead Approve/Reject & Attendance; Admin User/Role/1:1 Zone Lead Management & Emergency Override (with reason, no rule bypass); Atomic Capacity/Overlap Locking; Atomic + Rollback-Safe Failure Audit Logs; Seed Data & Automated Tests; Render + Aiven Public HTTPS Deployment. |
| **P1 — Live & Operational Polish** | 5-second AJAX JSON polling with `"Last updated"` timestamp & Stale/Disconnected state; Full Announcements feed & Organizer broadcast UI; Admin/Organizer Dashboard KPIs & enhanced audit filtering. |
| **Future Enhancements (Post-MVP)** | Google OAuth / SSO; Volunteer reapplication or waitlists; Multi-lead zones or multi-zone leads; QR check-in; Email/SMS alerts; CSV/PDF exports; WebSockets if scaling beyond polling. |

---

## 16. Risks, Assumptions, and Resolved Decisions

### 16.1 Resolved Stakeholder Decisions (v1.1.1)
All prior unresolved decisions are now locked:
1. Every `Zone` belongs to exactly one required `Event` (`Zone.event` required FK).
2. Volunteers can withdraw `PENDING` requests at any time (`→ CANCELLED`, record preserved).
3. Volunteers can cancel `CONFIRMED` registrations only before `shift.start_time` (`→ CANCELLED`, record preserved).
4. Cancelling a `Shift` transitions all associated `PENDING` and `CONFIRMED` signups to `CANCELLED`.
5. Cancelling a `Shift` automatically generates an `Announcement` and `AuditLog` records.
6. Admins can perform emergency signup approval/rejection and attendance recording with a **mandatory reason**, without bypassing capacity, overlap, or business rules.
7. Only `VOLUNTEER` role users can submit shift requests in the MVP.
8. Single Django project root is `Month 3/Project 1 VolunteerConnect/`.

### 16.2 Assumptions & Residual Risks
- **Timezones:** Store UTC timestamps in PostgreSQL (`USE_TZ = True`) and render in a single configured event/display timezone in MVP.
- **11–22 Hour Schedule Risk:** Mitigated by prioritizing P0 end-to-end workflows and consolidating secondary dashboards/views so the platform deploys cleanly to Render + Aiven before adding P1 polling and visual enhancements.
- **PostgreSQL Parity:** Local testing of `select_for_update()` concurrency must run against PostgreSQL (not SQLite) to validate row-locking behavior accurately.

---

## 17. Prioritized Development Roadmap with Milestones

Designed for **1–2 hours/day** from **November 26 to December 6, 2026** (**11–22 hours total**), prioritizing **P0** end-to-end deployment first, followed by **P1** enhancements.

> [!IMPORTANT]
> **Delivery Principle:** **Correctness of the end-to-end workflows takes priority over completing every screen.** No core functional, security, or transactional requirement is removed; secondary screens and visual polish are sequenced into **P1** only after **P0** workflows are implemented, tested, and deployed.

### 17.1 Explicit Implementation Dependency Order

1. Django project scaffold, PostgreSQL configuration, custom `User` model (`AUTH_USER_MODEL`), and initial migrations.
2. Authentication, registration, role-based access control, and object-level authorization.
3. Organizer `Event` → `Zone` → `Shift` creation and management (plus Admin User/Role/1:1 Zone Lead assignment).
4. Volunteer shift discovery and signup submission.
5. Zone Lead approval/rejection and Admin emergency actions (with mandatory override reasons).
6. Capacity enforcement and overlapping-shift prevention (`transaction.atomic()` + `select_for_update()`).
7. Volunteer withdrawal/cancellation, shift cancellation cascade, announcements, and audit history (atomic + rollback-safe failure logging).
8. Core automated tests, synthetic seed data, and public deployment (Render + Aiven PostgreSQL).
9. **P1** AJAX polling (5-second refresh), dashboard enhancements, and UI polish—started **only after** Steps 1–8 (**P0** workflows) are verified.

### 17.2 Milestone Schedule

| Milestone | Target Dates | Tier | Deliverables |
| :--- | :--- | :---: | :--- |
| **M1: Project Root, Custom User & Schema** | Nov 26 – Nov 27 | **P0** | Dependency Steps 1–2 (part): Initialize Django in `Month 3/Project 1 VolunteerConnect/`; define Custom `User` before first migration; implement all 8 models (`Zone.event` required, `Signup` 4 statuses, `Shift` & `AuditLog` cancellation/override fields) + initial PostgreSQL migrations. |
| **M2: Auth, RBAC & Base Layout** | Nov 28 – Nov 29 | **P0** | Dependency Step 2: Login, Registration (`VOLUNTEER`), Profile, Access Denied (403); role/object-level decorators; base `#172554` sidebar + `#F8FAFC` layout with Inter & Lucide icons. |
| **M3: Admin & Organizer Core Workflows** | Nov 30 – Dec 1 | **P0** | Dependency Steps 3 & 7 (part): Admin User/Role/1:1 Zone Lead assignment; Organizer Event, event-scoped Zone, and Shift CRUD; Shift Cancellation Cascade (mandatory reason, signups → `CANCELLED` with initiator & reason, auto `Announcement`, `AuditLog`). |
| **M4: Volunteer & Zone Lead Core + Atomic Integrity** | Dec 2 – Dec 3 | **P0** | Dependency Steps 4–7: Volunteer Find Shifts (server-side search/filter), Signup, Withdraw (`PENDING`, optional reason), Cancel (`CONFIRMED` before start, optional reason); Zone Lead Roster, Approve/Reject (mandatory rejection reason) & Attendance; Admin Emergency Override (mandatory reason, rules enforced); `select_for_update()` capacity/overlap protection; atomic & rollback-safe failure `AuditLog`. |
| **M5: Automated Tests, Seed Data & Public Deploy** | Dec 4 – Dec 5 | **P0** | Dependency Step 8: Core automated test suite (RBAC, concurrency, overlap, cascade, reason rules, rollback-safe audit); synthetic seed command; `README.md` setup docs; deploy to Render + Aiven PostgreSQL and verify HTTPS live app. |
| **M6: Live Polling & Operational Enhancements** | Dec 6 | **P1** | Dependency Step 9 (only after P0 verified): 5-second AJAX polling JSON endpoints + `"Last updated"` & stale/disconnected badges; full Announcements broadcast/feed views; Admin/Organizer KPI dashboard cards & audit/UI polish. |
