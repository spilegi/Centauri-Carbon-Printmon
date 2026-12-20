import { useCallback, useEffect, useState } from 'react';
import { api, ApiError } from '../../api';
import { Button } from '../../components/Button';
import { Card } from '../../components/Card';
import { EmptyState } from '../../components/EmptyState';
import { Spinner } from '../../components/Skeleton';
import { fmtRelative, fmtTime } from '../../format';
import { useLive } from '../../live';
import type { PrinterEvent } from '../../types';

function dedupeMerge(a: PrinterEvent[], b: PrinterEvent[]): PrinterEvent[] {
  const seen = new Set<string>();
  const out: PrinterEvent[] = [];
  for (const e of [...a, ...b]) {
    const key = `${e.at}|${e.type}|${e.message}`;
    if (!seen.has(key)) {
      seen.add(key);
      out.push(e);
    }
  }
  return out.sort((x, y) => y.at - x.at).slice(0, 100);
}

export function EventsPanel({ printerId }: { printerId: string }) {
  const { events: liveEvents } = useLive();
  const [restEvents, setRestEvents] = useState<PrinterEvent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setBusy(true);
    try {
      const list = await api.getEvents(printerId, 100);
      setRestEvents(list);
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Failed to load events');
      setRestEvents([]);
    } finally {
      setBusy(false);
    }
  }, [printerId]);

  useEffect(() => {
    void load();
    const t = window.setInterval(() => void load(), 15_000);
    return () => window.clearInterval(t);
  }, [load]);

  const events = dedupeMerge(restEvents ?? [], liveEvents[printerId] ?? []);

  return (
    <Card
      title="Recent events"
      actions={
        <Button size="sm" loading={busy} onClick={() => void load()} title="Refresh events">
          Refresh
        </Button>
      }
    >
      {error && <div className="form-error">{error}</div>}
      {!restEvents ? (
        <Spinner label="Loading events" />
      ) : events.length === 0 ? (
        <EmptyState title="No events recorded" hint="Printer events (connects, print starts, failures, pauses) will appear here." />
      ) : (
        <ul className="event-list">
          {events.map((e, i) => (
            <li key={`${e.at}-${e.type}-${i}`} className="event-row">
              <span className="event-time small muted" title={fmtTime(e.at)}>
                {fmtRelative(e.at)}
              </span>
              <span className="event-type small">{e.type}</span>
              <span className="event-message">{e.message}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
