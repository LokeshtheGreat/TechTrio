# VolunteerConnect — Email Verification & Optional Google OAuth Setup Guide

VolunteerConnect supports optional **Google OpenID Connect (OIDC)** sign-in and explicit account linking alongside standard **username/email + password** authentication, mandatory email verification (Stage A1), and password reset.

---

## 1. Authentication Options

1. **Email & Password Registration (Method A):**
   - Registers a `VOLUNTEER` account and sends a single-use, time-limited, SHA-256 hashed email verification link.
   - Unverified Volunteer accounts cannot access shifts, signups, schedules, tasks, or announcements until verified.
2. **Optional Google OAuth 2.0 / OIDC Registration (Method B):**
   - Validates Google's OIDC ID token (`iss`, `aud`, `exp`, `nonce`, `state`, PKCE `S256`, `sub`, and strict `email_verified=true`).
   - Requires the user to choose a unique VolunteerConnect `username` before creating the account.
   - Provisions a `VOLUNTEER` account (no forced local password) with `is_email_verified=True` directly from Google's validated `email_verified=true` claim.

---

## 2. Google Cloud Console Configuration

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or select your project.
2. Navigate to **APIs & Services → OAuth consent screen**:
   - Choose **External** (or Internal for Google Workspace-only testing).
   - Fill in Application Name (`VolunteerConnect`) and authorized domain(s).
   - Add scopes: `openid`, `email`, and `profile`.
3. Navigate to **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   - Application type: **Web application**.
   - **Authorized JavaScript origins**:
     - Local development: `http://127.0.0.1:8000` (or `http://localhost:8000`)
     - Production: `https://<your-domain>`
   - **Authorized redirect URIs** (exact callback route):
     - Local development: `http://127.0.0.1:8000/oauth/google/callback/`
     - Production: `https://<your-domain>/oauth/google/callback/`
4. Copy the generated Client ID and Client Secret into your environment variables (`.env` / hosting secret manager). **Never commit actual credentials to Git.**

---

## 3. Environment Variables

### Local Development / Production (`.env`)

| Variable | Description | Example / Default |
| :--- | :--- | :--- |
| `GOOGLE_OAUTH_ENABLED` | Enable/disable Google OAuth UI and routes | `True` (when configured) / `False` |
| `GOOGLE_OAUTH_CLIENT_ID` | Google Cloud OAuth 2.0 Client ID | `<client-id>.apps.googleusercontent.com` |
| `GOOGLE_OAUTH_CLIENT_SECRET` | Google Cloud OAuth 2.0 Client Secret | `<secret>` (keep out of Git) |
| `GOOGLE_OAUTH_REDIRECT_URI` | Optional explicit callback URI | `http://127.0.0.1:8000/oauth/google/callback/` |
| `GOOGLE_OAUTH_SERVER_METADATA_URL` | Google OIDC discovery URL | `https://accounts.google.com/.well-known/openid-configuration` |

### Isolated QA Environment (`.env.qa` / `config.settings_qa`)

QA configuration is strictly isolated from `.env` and defaults to disabled unless explicitly configured:

| Variable | Description | Default |
| :--- | :--- | :--- |
| `QA_GOOGLE_OAUTH_ENABLED` | Enable/disable Google OAuth in QA | `False` |
| `QA_GOOGLE_OAUTH_CLIENT_ID` | Dedicated QA Google Client ID | `""` |
| `QA_GOOGLE_OAUTH_CLIENT_SECRET` | Dedicated QA Google Client Secret | `""` |
| `QA_GOOGLE_OAUTH_REDIRECT_URI` | Explicit QA callback URI | `http://127.0.0.1:8000/oauth/google/callback/` |

> **Important:** Automated Django and Playwright test suites mock OIDC responses and never call live Google endpoints or consume real Google accounts.

---

## 4. Account Linking & Password Behavior

- **No Automatic Email-Based Linking:** Signing in with Google using an email already registered on VolunteerConnect will **never** auto-link or merge accounts. The user is guided to sign in using their existing credentials and explicitly link Google in **My Profile → Sign-In Methods & Google Connection**.
- **Explicit Linking Reauthentication:** Connecting Google to an existing account requires an authenticated session, explicit confirmation, and current password reauthentication (when a usable password exists).
- **Email Mismatch Handling:** Linking a Google account whose email differs from the VolunteerConnect primary email preserves the primary email and does **not** mark the primary email as verified or remove legacy exemption. Only a verified matching Google email verifies the primary VolunteerConnect email.
- **Role Preservation:** Linking or logging in with Google never changes `user.role`, `is_staff`, or `is_superuser`.
- **Google-Only Account Passwords:** Users who registered with Google may optionally add a local password via **My Profile → Set Account Password** (`/profile/set-password/`). Django's `AUTH_PASSWORD_VALIDATORS` and PBKDF2 hashing apply cleanly, and the current session stays signed in (`update_session_auth_hash`).
- **Safe Disconnect Guard:** Users cannot disconnect their Google identity unless they already have a usable VolunteerConnect password configured.

---

## 5. Security Considerations

- **OIDC / OAuth Protections (via Authlib):** State validation (`state`), single-use `nonce`, PKCE (`S256`), JWKS RS256 ID-token signature verification, issuer (`accounts.google.com` / `https://accounts.google.com`), audience (`GOOGLE_OAUTH_CLIENT_ID`), expiration (`exp`), and strict `email_verified === True`.
- **Token Minimization:** VolunteerConnect stores only `provider`, immutable `provider_user_id` (`sub`), validated `email`, and timestamps in `accounts.SocialAccount`. OAuth access tokens, refresh tokens, and raw ID tokens are discarded after callback validation.
- **Uniqueness Constraints:** Database `UniqueConstraint`s enforce at most one VolunteerConnect user per `(provider, provider_user_id)` and at most one `GOOGLE` `SocialAccount` per user.
