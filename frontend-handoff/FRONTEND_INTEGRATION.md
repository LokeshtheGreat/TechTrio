# Frontend Integration Guide (Google Stitch)

## 1. Environment Variables
```env
# Use relative /api/v1 when running the local Vite proxy (recommended so SameSite=Lax cookies stay same-origin)
VITE_API_BASE_URL=/api/v1
```
*(Or `http://127.0.0.1:5000/api/v1` when deployed on the same origin or with matching CORS configuration.)*

## 2. HTTP Client Requirements
- Configure your HTTP client (`fetch` / `axios`) with **`credentials: 'include'`** (or `withCredentials: true`) so `eventsync_session` cookies are sent on every request.
- Read `X-CSRF-Token` from `GET /api/v1/auth/csrf` (or login/signup/me responses) and attach `X-CSRF-Token: <token>` on every `POST`, `PUT`, `PATCH`, and `DELETE` call.
- Send all timestamps in ISO-8601 format with explicit timezone offset or `Z` (e.g., `2026-12-20T10:00:00Z`). Naive timestamps are rejected with `422 VALIDATION_ERROR`.

## 3. SSE Integration
- Use `new EventSource(`${API_BASE}/sse/organizer/events/${eventId}`, { withCredentials: true })` (or participant / volunteer endpoints).
- Listen explicitly for named events:
  - `connection_status` (update live/stale/disconnected indicator)
  - `snapshot` (replace local dashboard state with authoritative DB counts)
  - Domain events (`registration.confirmed`, `registration.cancelled`, `session.capacity_updated`, `checkin.recorded`, `correction.requested`, `correction.approved`, `correction.rejected`, `correction.direct_applied`, `volunteer.assignment_revoked`)
- Deduplicate incoming domain events by `lastEventId` / `data.outbox_id`.

## 4. CORS & Local Proxy Setup
- Default backend `CORS_ALLOWED_ORIGINS` allows `http://localhost:3000,http://127.0.0.1:3000` (and add `http://localhost:5173,http://127.0.0.1:5173` if connecting cross-origin without proxy).
- Vite `frontend/vite.config.ts` proxies `/api` to `http://127.0.0.1:5000` (`changeOrigin: true`), so `eventsync_session` `SameSite=Lax` cookies work seamlessly in local development without cross-origin cookie issues.
