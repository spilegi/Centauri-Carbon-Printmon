// WebSocket client with auto-reconnect + exponential backoff.
// Server pushes JSON frames (see WsFrame in types.ts); we send {"ping":1}
// periodically to keep the connection alive.
import type { WsFrame } from './types';

export type WsState = 'connecting' | 'open' | 'closed';

const BASE_DELAY_MS = 1000;
const MAX_DELAY_MS = 30_000;
const PING_INTERVAL_MS = 25_000;

export function wsUrl(token?: string | null): string {
  const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
  const base = `${proto}://${window.location.host}/ws`;
  if (!token) return base;
  return `${base}?token=${encodeURIComponent(token)}`;
}

export function nextBackoffMs(attempt: number): number {
  const raw = BASE_DELAY_MS * 2 ** attempt;
  const jitter = Math.random() * 250;
  return Math.min(MAX_DELAY_MS, raw) + jitter;
}

export class WsClient {
  private ws: WebSocket | null = null;
  private attempts = 0;
  private closedByUs = false;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private frameHandlers = new Set<(frame: WsFrame) => void>();
  private stateHandlers = new Set<(state: WsState) => void>();
  private _state: WsState = 'connecting';

  constructor(private url: string) {}

  get state(): WsState {
    return this._state;
  }

  onFrame(cb: (frame: WsFrame) => void): () => void {
    this.frameHandlers.add(cb);
    return () => this.frameHandlers.delete(cb);
  }

  onState(cb: (state: WsState) => void): () => void {
    this.stateHandlers.add(cb);
    cb(this._state);
    return () => this.stateHandlers.delete(cb);
  }

  private setState(s: WsState) {
    this._state = s;
    for (const cb of this.stateHandlers) cb(s);
  }

  connect(): void {
    this.closedByUs = false;
    this.openSocket();
  }

  private openSocket(): void {
    this.setState('connecting');
    let ws: WebSocket;
    try {
      ws = new WebSocket(this.url);
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.ws = ws;
    ws.onopen = () => {
      if (this.ws !== ws) return;
      this.attempts = 0;
      this.setState('open');
      this.startPing();
    };
    ws.onmessage = (ev: MessageEvent) => {
      if (typeof ev.data !== 'string') return;
      let frame: WsFrame;
      try {
        frame = JSON.parse(ev.data) as WsFrame;
      } catch {
        return;
      }
      if (frame && typeof frame === 'object' && 'type' in frame) {
        for (const cb of this.frameHandlers) cb(frame);
      }
    };
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.stopPing();
      this.setState('closed');
      if (!this.closedByUs) this.scheduleReconnect();
    };
    ws.onerror = () => {
      // onclose follows; nothing to do here
    };
  }

  private startPing() {
    this.stopPing();
    this.pingTimer = setInterval(() => {
      if (this.ws?.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ ping: 1 }));
      }
    }, PING_INTERVAL_MS);
  }

  private stopPing() {
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer !== null) return;
    const delay = nextBackoffMs(this.attempts);
    this.attempts += 1;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.openSocket();
    }, delay);
  }

  close(): void {
    this.closedByUs = true;
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.stopPing();
    this.ws?.close();
    this.ws = null;
    this.setState('closed');
  }
}
