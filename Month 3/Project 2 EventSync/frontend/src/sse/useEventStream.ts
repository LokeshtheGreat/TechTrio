import { useEffect, useRef, useState } from 'react';
import { API_BASE_URL } from '../api/client';
import type { EventStatsSnapshot } from '../api/types';

export type SseConnectionState = 'connected' | 'reconnecting' | 'disconnected' | 'revoked';

interface UseEventStreamOptions {
  streamPath: string | null;
  enabled?: boolean;
  onSnapshot: (snapshot: EventStatsSnapshot) => void;
  onDomainEvent?: (eventName: string, payload: Record<string, unknown>, outboxId?: number) => void;
}

const DOMAIN_EVENT_NAMES = [
  'event.updated',
  'session.created',
  'session.updated',
  'session.capacity_updated',
  'registration.confirmed',
  'registration.cancelled',
  'checkin.recorded',
  'correction.requested',
  'correction.approved',
  'correction.rejected',
  'correction.direct_applied',
  'volunteer.assigned',
  'volunteer.assignment_revoked',
];

export function useEventStream({
  streamPath,
  enabled = true,
  onSnapshot,
  onDomainEvent,
}: UseEventStreamOptions) {
  const [status, setStatus] = useState<SseConnectionState>('disconnected');
  const [lastOutboxId, setLastOutboxId] = useState<number | null>(null);
  const seenOutboxIdsRef = useRef<Set<number>>(new Set());
  const onSnapshotRef = useRef(onSnapshot);
  const onDomainEventRef = useRef(onDomainEvent);

  onSnapshotRef.current = onSnapshot;
  onDomainEventRef.current = onDomainEvent;

  useEffect(() => {
    if (!enabled || !streamPath) {
      setStatus('disconnected');
      return;
    }

    const cleanPath = streamPath.startsWith('/') ? streamPath : `/${streamPath}`;
    const source = new EventSource(`${API_BASE_URL}${cleanPath}`, {
      withCredentials: true,
    });
    setStatus('reconnecting');

    source.addEventListener('connection_status', (ev) => {
      try {
        const parsed = JSON.parse((ev as MessageEvent).data) as { status?: string; reason?: string };
        if (parsed.reason === 'authorization_revoked' || parsed.status === 'disconnected') {
          setStatus('revoked');
          source.close();
          return;
        }
        if (parsed.status === 'stale') {
          setStatus('reconnecting');
          return;
        }
        setStatus('connected');
      } catch {
        setStatus('connected');
      }
    });

    source.addEventListener('snapshot', (ev) => {
      try {
        const snapshot = JSON.parse((ev as MessageEvent).data) as EventStatsSnapshot;
        setStatus('connected');
        if (typeof snapshot.latest_outbox_id === 'number') {
          setLastOutboxId(snapshot.latest_outbox_id);
        }
        onSnapshotRef.current(snapshot);
      } catch {
        // ignore malformed snapshot
      }
    });

    for (const eventName of DOMAIN_EVENT_NAMES) {
      source.addEventListener(eventName, (ev) => {
        const me = ev as MessageEvent;
        try {
          const payload = JSON.parse(me.data) as Record<string, unknown>;
          const rawId = Number(me.lastEventId || payload.outbox_id);
          const outboxId = Number.isFinite(rawId) && rawId > 0 ? rawId : undefined;
          if (outboxId !== undefined) {
            if (seenOutboxIdsRef.current.has(outboxId)) {
              return;
            }
            seenOutboxIdsRef.current.add(outboxId);
            setLastOutboxId(outboxId);
          }
          setStatus('connected');
          onDomainEventRef.current?.(eventName, payload, outboxId);
        } catch {
          // ignore malformed payload
        }
      });
    }

    source.onerror = () => {
      setStatus((prev) => (prev === 'revoked' ? 'revoked' : 'reconnecting'));
    };

    return () => {
      source.close();
      setStatus('disconnected');
    };
  }, [streamPath, enabled]);

  return { status, lastOutboxId };
}
