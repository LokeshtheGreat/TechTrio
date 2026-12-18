# EventSync SSE Events & Reconnection Contract

## 1. Authorized SSE Endpoints
| Stream | Endpoint | Authorization Rule |
| :--- | :--- | :--- |
| Participant | `GET /api/v1/sse/participant` | Active `participant` role; receives only own registration/check-in/correction events. |
| Volunteer | `GET /api/v1/sse/volunteer/sessions/{session_id}` | Active `volunteer` role + active `volunteer_assignments` for `{session_id}`. Stream closes with `disconnected` if revoked. |
| Organizer | `GET /api/v1/sse/organizer/events/{event_id}` | Active `organizer` role + `events.organizer_id == current_user.id`. |

## 2. Delivery Semantics & Deduplication
- **Guarantee:** **At-least-once** via the backend `outbox_events` transactional outbox.
- **Stable Event ID:** Every domain SSE frame carries `id: <outbox_id>` (matching `data.outbox_id`).
- **Frontend Deduplication:** Maintain a bounded set of processed `outbox_id` values per stream; ignore duplicate frames sharing an already-applied `outbox_id`.

## 3. Event Types & Payloads

### `connection_status` (Health & Lifecycle)
```json
{
  "status": "connected",
  "reason": "initial_sync",
  "timestamp": "2026-12-16T10:00:00+00:00"
}
```
Possible `status` values:
- `connected`: Stream active (`initial_sync` or `heartbeat`).
- `stale`: Buffer overflow or missed updates; UI should display "Reconnecting / Syncing..." and re-open the stream.
- `disconnected`: Server closed stream (e.g., `authorization_revoked`); UI should stop retrying and refresh `/auth/me`.

### `snapshot` (Authoritative DB State Repair)
Emitted immediately on every initial connect and reconnect. **Not** a full history replay—it replaces local summary state with authoritative PostgreSQL state.
```json
{
  "scope": "organizer",
  "event_id": 1,
  "event_status": "published",
  "active_volunteer_assignments_count": 3,
  "latest_outbox_id": 42,
  "snapshot_at": "2026-12-16T10:05:00+00:00",
  "sessions": [
    {
      "session_id": 5,
      "title": "PostgreSQL Locking Lab",
      "venue": "Hall B",
      "starts_at": "2026-12-20T10:00:00+00:00",
      "ends_at": "2026-12-20T11:30:00+00:00",
      "status": "scheduled",
      "capacity": 40,
      "confirmed_registrations": 18,
      "remaining_capacity": 22,
      "active_checkins": 12,
      "pending_corrections": 1
    }
  ]
}
```

### Domain Outbox Events (Carry `id: <outbox_id>`)
- `registration.confirmed`: `{ "outbox_id": 10, "payload": { "registration_id": 4, "session_id": 5, "confirmed_registrations": 19, "remaining_capacity": 21 } }`
- `registration.cancelled`: `{ "outbox_id": 11, "payload": { "registration_id": 4, "session_id": 5, "confirmed_registrations": 18, "remaining_capacity": 22 } }`
- `session.capacity_updated`: `{ "outbox_id": 12, "payload": { "session_id": 5, "capacity": 50, "confirmed_registrations": 18, "remaining_capacity": 32 } }`
- `session.created` / `session.updated` / `event.updated`
- `checkin.recorded`: `{ "outbox_id": 13, "payload": { "checkin_id": 9, "registration_id": 4, "registration_code": "REG-...", "session_id": 5, "source": "volunteer_scan", "checked_in_at": "..." } }`
- `correction.requested` / `correction.approved` / `correction.rejected` / `correction.direct_applied`
- `volunteer.assigned` / `volunteer.assignment_revoked`

## 4. Reconnection Behavior
1. On `EventSource.onerror`, mark UI badge as **Reconnecting / Stale** (`stale`).
2. `EventSource` automatically reconnects using the server-sent `retry: 3000` interval.
3. Upon reconnect, the server emits a fresh `snapshot` directly from PostgreSQL—always overwrite local counters/tables with the `snapshot` payload before applying subsequent outbox events (`outbox_id > snapshot.latest_outbox_id` or deduplicated).
