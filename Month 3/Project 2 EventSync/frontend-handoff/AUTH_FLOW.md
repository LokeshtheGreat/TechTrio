# EventSync Authentication & Session Flow

## 1. Session & Cookie Mechanism
- EventSync uses **cookie-based server sessions** (`eventsync_session`) with:
  - `HttpOnly = true` (not readable via `document.cookie`)
  - `SameSite = Lax` (configurable to `None` + `Secure = true` for cross-origin HTTPS)
  - `Secure = true` in production HTTPS
- Every browser `fetch` / `EventSource` request **must** include credentials (`credentials: 'include'` / `withCredentials: true`).

## 2. CSRF Protection
- All state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) require header `X-CSRF-Token`.
- Fetch a token before the first write via `GET /api/v1/auth/csrf` (or read `csrf_token` returned by `POST /auth/login`, `GET /auth/me`, or `POST /invitations/accept`).
- Store `csrf_token` in frontend memory (React state/context) — **do not store passwords, invite tokens, or session secrets in `localStorage`**.

## 3. Participant Signup & Email Activation Lifecycle
1. `POST /api/v1/auth/signup` creates a new Participant account with `email_verified_at = null`, sends an activation link (`/activate?token=...`) storing only a SHA-256 hash in `account_activation_tokens`, and returns `201` with `activation_required: true`. **No session is opened before email verification.**
2. Opening `/activate?token=...` submits `POST /api/v1/auth/activate` with `{ token }` to atomically verify the account (`verification_source = 'email_token'`).
3. `POST /api/v1/auth/resend-activation` rotates out prior unused tokens on cooldown throttling and returns a generic non-enumerating response.
4. Suspended accounts (`is_active = false`) cannot be reactivated through email verification.

## 4. Role-Based Login & Multi-Role Selection Flow
1. Call `GET /api/v1/auth/csrf` on app boot (or `GET /api/v1/auth/me` to restore an existing verified session).
2. **`/login` (Default Participant Login):** Submits `POST /api/v1/auth/login` with `{ email, password, requested_role: "participant" }`. Accounts lacking active `participant` access receive `403 ROLE_NOT_ACTIVE` and are guided to `/staff/login`.
3. **`/staff/login` (Staff & Administration Login):** Allows selecting `volunteer`, `organizer`, or `admin` and submits `requested_role`. The backend validates that `requested_role` exists in active `user_roles` (`403 ROLE_NOT_ACTIVE` otherwise). Selecting a role in the UI never grants permissions.
4. If `active_roles.length > 1`, users can switch authorized workspaces cleanly via `POST /api/v1/auth/switch-role` with `{ "role": "..." }`. Administrators retain truthful `actor_role = 'admin'` attribution without impersonating another user.
5. **Security rule:** Never gate authorization purely on client-side state. The backend re-checks `users.is_active`, `users.email_verified_at`, and `user_roles` in PostgreSQL on every request.

## 5. Email-Driven Unified Invitation Acceptance Flow (`/invitations/accept`)
- Invitations for both **Organizer** and **Volunteer Checker** roles are delivered by email as direct links (`https://<frontend>/invitations/accept?token=...`). There is no manual invitation-code form.
- Opening `/invitations/accept?token=...` calls `GET /api/v1/invitations/preview?token=...` (returning `403 EMAIL_MISMATCH` without disclosing details if signed in under another email).
- **Existing verified account:** User signs in (if not already authenticated as the invited email) and confirms acceptance (`POST /api/v1/invitations/accept`), adding the invited role while preserving all existing roles, registrations, and history.
- **New account:** Visitor clicks **Create Participant Account** (`/signup` with return path), creates and verifies their Participant account via `/activate`, signs in with the invited email, and completes acceptance on `/invitations/accept`.
- **Existing unverified account:** Page prompts the user to verify their email (offering **Resend Verification Email**) before signing in and completing acceptance.
- Accepting a Volunteer Checker invitation grants the `volunteer` role without automatically assigning sessions.

## 6. Logout
- Call `POST /api/v1/auth/logout` with `X-CSRF-Token`, clear client memory state, close any active `EventSource` connections, and redirect to public home/login.
