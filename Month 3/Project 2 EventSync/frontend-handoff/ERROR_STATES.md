# EventSync Error States & UI Handling

All API errors follow:
```json
{
  "error": {
    "code": "ERROR_CODE",
    "message": "Human-readable message.",
    "request_id": "uuid",
    "field_errors": { "field": ["reason"] },
    "details": {}
  }
}
```

| Error Code | HTTP | Trigger | Expected UI Handling |
| :--- | :---: | :--- | :--- |
| `UNAUTHORIZED` | 401 | Missing/expired cookie session | Redirect to login screen; preserve intended route. |
| `INVALID_CREDENTIALS` | 401 | Wrong email or password | Show inline login error without clearing email field. |
| `ACCOUNT_INACTIVE` | 401/403 | Account deactivated by organizer | Clear session state, close SSE, display account disabled notice. |
| `CSRF_INVALID` | 403 | Missing/stale `X-CSRF-Token` | Fetch `GET /api/v1/auth/csrf` and retry or prompt user. |
| `FORBIDDEN` | 403 | Missing role or resource ownership | Show permission denied notice; refresh `/auth/me` roles. |
| `VOLUNTEER_NOT_ASSIGNED` | 403 | Volunteer lacks active assignment for session | Block scan/correction; return volunteer to assigned sessions list. |
| `SESSION_FULL` | 409 | Confirmed registrations == `capacity` | Disable register button, show "Session Full", refresh availability. |
| `TIME_CONFLICT` | 409 | Overlaps existing confirmed `[start, end)` | Show conflicting session ID/time from `details` and prevent signup. |
| `DUPLICATE_REGISTRATION` | 409 | Already confirmed for this session | Show "Already Registered" and link to `My Registrations`. |
| `REGISTRATION_CANCELLED` | 409 | Action on cancelled registration | Show cancelled badge; offer re-registration if seats/cutoff allow. |
| `CANCELLATION_CUTOFF_PASSED` | 409 | Past `sessions.cancellation_deadline` | Disable cancel button; display cutoff timestamp. |
| `CANCELLATION_BLOCKED_PENDING_CORRECTION` | 409 | Pending correction exists | Explain organizer must review the correction before cancellation. |
| `CANCELLATION_BLOCKED_ACTIVE_CHECKIN` | 409 | Active check-in already exists | Explain cancellation is blocked post-check-in; direct to correction flow. |
| `INVALID_TOKEN` | 400 | Unknown check-in token | Show red scan error "Invalid Check-In Token". |
| `TOKEN_EXPIRED` | 410 | Token `expires_at <= now` | Ask participant to tap "Refresh Check-In Token". |
| `TOKEN_ALREADY_USED` | 409 | Token already consumed | Show "Token Already Used" (do not retry blindly). |
| `TOKEN_REVOKED` | 409 | Token superseded or registration cancelled | Prompt participant to use latest token or check registration status. |
| `DUPLICATE_CHECKIN` | 409 | Participant already checked in | Show amber/red warning "Already Checked In". |
| `CORRECTION_NO_LONGER_APPLICABLE` | 409 | State changed before organizer approval | Refresh correction queue & roster; allow organizer to reject stale request. |
| `CAPACITY_REDUCTION_REJECTED` | 409 | New capacity < `confirmed_registrations` | Highlight minimum allowed capacity (`details.confirmed_registrations`). |
| `VALIDATION_ERROR` | 422 | Invalid fields / naive timestamp | Display per-field messages from `error.field_errors`. |
