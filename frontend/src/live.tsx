import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { api, ApiError } from './api';
import { useAuth } from './auth';
import { WsClient } from './ws';
import type { Failure, HealthInfo, PrinterEvent, PrinterInfo, PrinterStatus } from './types';

export type LiveMode = 'connecting' | 'live' | 'polling' | 'offline';

interface LiveContextValue {
  printers: PrinterInfo[];
  statuses: Record<string, PrinterStatus>;
  mode: LiveMode;
  recentFailures: Failure[];
  events: Record<string, PrinterEvent[]>;
  lastHealth: HealthInfo | null;
  lastError: string | null;
  loaded: boolean;
  refresh: () => Promise<void>;
}

const LiveContext = createContext<LiveContextValue | null>(null);

const POLL_INTERVAL_MS = 5000;
const MAX_EVENTS_PER_PRINTER = 100;
const MAX_RECENT_FAILURES = 20;

/**
 * Provides live printer data. Uses the WebSocket when connected and falls
 * back to polling GET /api/printers every 5s while the socket is down.
 */
export function LiveProvider({ children }: { children: ReactNode }) {
  const { token } = useAuth();
  const [printers, setPrinters] = useState<PrinterInfo[]>([]);
  const [statuses, setStatuses] = useState<Record<string, PrinterStatus>>({});
  const [wsOpen, setWsOpen] = useState(false);
  const [recentFailures, setRecentFailures] = useState<Failure[]>([]);
  const [events, setEvents] = useState<Record<string, PrinterEvent[]>>({});
  const [lastHealth, setLastHealth] = useState<HealthInfo | null>(null);
  const [lastError, setLastError] = useState<string | null>(null);
  const [pollFailCount, setPollFailCount] = useState(0);
  const [loaded, setLoaded] = useState(false);

  const fetchPrinters = useCallback(async () => {
    try {
      const list = await api.listPrinters();
      setPrinters(list);
      setStatuses((prev) => {
        const next = { ...prev };
        for (const p of list) {
          if (p.status) next[p.id] = p.status;
        }
        return next;
      });
      setLastError(null);
      setPollFailCount(0);
    } catch (e) {
      setPollFailCount((n) => n + 1);
      setLastError(e instanceof ApiError ? e.message : 'Failed to load printers');
    } finally {
      setLoaded(true);
    }
  }, []);

  // WebSocket connection (recreated when the session token changes).
  useEffect(() => {
    const client = new WsClient(token ? `/ws?token=${encodeURIComponent(token)}` : '/ws');
    const offState = client.onState((s) => setWsOpen(s === 'open'));
    const offFrame = client.onFrame((frame) => {
      switch (frame.type) {
        case 'status':
          setStatuses((prev) => ({ ...prev, [frame.printerId]: frame.status }));
          break;
        case 'failure':
          setRecentFailures((prev) => [frame.failure, ...prev.filter((f) => f.id !== frame.failure.id)].slice(0, MAX_RECENT_FAILURES));
          break;
        case 'event':
          setEvents((prev) => {
            const list = [frame.event, ...(prev[frame.printerId] ?? [])].slice(0, MAX_EVENTS_PER_PRINTER);
            return { ...prev, [frame.printerId]: list };
          });
          break;
        case 'health':
          setLastHealth(frame.health);
          break;
      }
    });
    client.connect();
    return () => {
      offState();
      offFrame();
      client.close();
    };
  }, [token]);

  // Initial load always happens (WS only pushes statuses, not the printer list).
  useEffect(() => {
    void fetchPrinters();
  }, [fetchPrinters]);

  // Polling fallback while the WebSocket is not open.
  useEffect(() => {
    if (wsOpen) return;
    const t = window.setInterval(() => void fetchPrinters(), POLL_INTERVAL_MS);
    return () => window.clearInterval(t);
  }, [wsOpen, fetchPrinters]);

  const refresh = useCallback(async () => {
    await fetchPrinters();
  }, [fetchPrinters]);

  const mode: LiveMode = wsOpen ? 'live' : pollFailCount >= 2 ? 'offline' : 'polling';

  const value = useMemo(
    () => ({ printers, statuses, mode, recentFailures, events, lastHealth, lastError, loaded, refresh }),
    [printers, statuses, mode, recentFailures, events, lastHealth, lastError, loaded, refresh],
  );

  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>;
}

export function useLive(): LiveContextValue {
  const ctx = useContext(LiveContext);
  if (!ctx) throw new Error('useLive must be used within LiveProvider');
  return ctx;
}
