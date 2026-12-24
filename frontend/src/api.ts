// Typed API client covering every endpoint in docs/API.md.
import type {
  AISettings,
  AISettingsInput,
  AISettingsTestInput,
  AISettingsTestResult,
  AIStatRow,
  Baseline,
  ChatRequest,
  ChatResponse,
  ControlRequest,
  ControlResult,
  Failure,
  HealthInfo,
  Job,
  LogRow,
  MaintenanceItem,
  MeResponse,
  ModelsResult,
  MonitoringSettings,
  PrinterEvent,
  PrinterFile,
  PrinterInfo,
  PrinterSettings,
  PrintHistoryItem,
  StatsOverview,
  SystemSettings,
  SystemSettingsInput,
  TestResult,
} from './types';

export const UNAUTHORIZED_EVENT = 'pg:unauthorized';

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

async function parseError(res: Response): Promise<string> {
  try {
    const text = await res.text();
    if (text) {
      try {
        const body = JSON.parse(text) as { detail?: unknown };
        if (typeof body.detail === 'string' && body.detail) return body.detail;
        if (body.detail != null) return JSON.stringify(body.detail);
      } catch {
        if (text.length < 300) return `${res.status}: ${text}`;
      }
    }
  } catch {
    // ignore
  }
  return `Request failed (${res.status})`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      credentials: 'same-origin',
      ...init,
      headers: {
        ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
        ...init?.headers,
      },
    });
  } catch {
    throw new ApiError(0, 'Network error — is the PrintGuard server running?');
  }
  if (res.status === 401) {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
  if (!res.ok) {
    throw new ApiError(res.status, await parseError(res));
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  if (!text) return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiError(res.status, 'Invalid JSON in response');
  }
}

function get(path: string): Promise<unknown> {
  return request(path);
}

function post(path: string, body?: unknown): Promise<unknown> {
  return request(path, {
    method: 'POST',
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

function put(path: string, body: unknown): Promise<unknown> {
  return request(path, { method: 'PUT', body: JSON.stringify(body) });
}

function del(path: string, body?: unknown): Promise<unknown> {
  return request(path, {
    method: 'DELETE',
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

function qs(params: Record<string, string | number | undefined | null>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : '';
}

export const api = {
  // ---- Auth ----
  login: (username: string, password: string) =>
    post('/api/auth/login', { username, password }) as Promise<{ ok: boolean }>,
  logout: () => post('/api/auth/logout') as Promise<unknown>,
  me: () => get('/api/auth/me') as Promise<MeResponse>,
  changePassword: (current: string, next: string) =>
    post('/api/auth/password', { current, next }) as Promise<unknown>,

  // ---- Printers ----
  listPrinters: () => get('/api/printers') as Promise<PrinterInfo[]>,
  createPrinter: (body: { name: string; ip: string; port?: number }) =>
    post('/api/printers', body) as Promise<PrinterInfo>,
  getPrinter: (id: string) => get(`/api/printers/${encodeURIComponent(id)}`) as Promise<PrinterInfo>,
  updatePrinter: (id: string, body: { name?: string; ip?: string; port?: number; settings?: PrinterSettings }) =>
    put(`/api/printers/${encodeURIComponent(id)}`, body) as Promise<PrinterInfo>,
  deletePrinter: (id: string, purge = false) =>
    del(`/api/printers/${encodeURIComponent(id)}${qs({ purge: purge ? 1 : undefined })}`) as Promise<{ ok: boolean }>,
  testPrinter: (id: string) =>
    post(`/api/printers/${encodeURIComponent(id)}/test`) as Promise<TestResult>,
  controlPrinter: (id: string, req: ControlRequest) =>
    post(`/api/printers/${encodeURIComponent(id)}/control`, req) as Promise<ControlResult>,
  listFiles: (id: string, dir?: string) =>
    get(`/api/printers/${encodeURIComponent(id)}/files${qs({ dir })}`) as Promise<{ files: PrinterFile[] }>,
  deleteFiles: (id: string, paths: string[]) =>
    del(`/api/printers/${encodeURIComponent(id)}/files`, { paths }) as Promise<{ ok: boolean; errors?: string[] }>,
  uploadFile: (id: string, file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return request<{ ok: boolean; name: string; size: number }>(
      `/api/printers/${encodeURIComponent(id)}/files/upload`,
      { method: 'POST', body: fd },
    );
  },
  getPrintHistory: (id: string, limit?: number) =>
    get(`/api/printers/${encodeURIComponent(id)}/history${qs({ limit })}`) as Promise<PrintHistoryItem[]>,
  getEvents: (id: string, limit = 100) =>
    get(`/api/printers/${encodeURIComponent(id)}/events${qs({ limit })}`) as Promise<PrinterEvent[]>,
  listBaselines: (id: string) =>
    get(`/api/printers/${encodeURIComponent(id)}/baselines`) as Promise<Baseline[]>,
  calibrate: (id: string, image: File, roiJson?: number[][]) => {
    const fd = new FormData();
    fd.append('image', image);
    if (roiJson) fd.append('roiJson', JSON.stringify(roiJson));
    return request<{ ok: boolean }>(`/api/printers/${encodeURIComponent(id)}/calibration`, {
      method: 'POST',
      body: fd,
    });
  },

  // Media URLs (used directly in <img>/<video src>)
  snapshotUrl: (id: string) => `/api/printers/${encodeURIComponent(id)}/snapshot.jpg`,
  streamUrl: (id: string) => `/api/printers/${encodeURIComponent(id)}/stream`,
  mediaUrl: (printerId: string, path: string) =>
    `/media/${encodeURIComponent(printerId)}/${path.replace(/^\/+/, '')}`,

  // ---- Jobs ----
  listJobs: (filters?: { printerId?: string; status?: string; limit?: number }) =>
    get(`/api/jobs${qs({ printerId: filters?.printerId, status: filters?.status, limit: filters?.limit })}`) as Promise<
      Job[]
    >,
  getJob: (id: string) => get(`/api/jobs/${encodeURIComponent(id)}`) as Promise<Job>,

  // ---- Failures ----
  listFailures: (filters?: { printerId?: string; limit?: number }) =>
    get(`/api/failures${qs({ printerId: filters?.printerId, limit: filters?.limit })}`) as Promise<Failure[]>,
  getFailure: (id: string) => get(`/api/failures/${encodeURIComponent(id)}`) as Promise<Failure>,
  failureFeedback: (id: string, body: { accurate: boolean; note?: string }) =>
    post(`/api/failures/${encodeURIComponent(id)}/feedback`, body) as Promise<{ ok: boolean }>,

  // ---- AI settings ----
  getAISettings: () => get('/api/settings/ai') as Promise<AISettings>,
  putAISettings: (body: AISettingsInput) => put('/api/settings/ai', body) as Promise<AISettings>,
  // Always sends a JSON body ({} when called bare) — the backend route
  // accepts unsaved form values so users can test before saving.
  testAISettings: (input?: AISettingsTestInput) =>
    post('/api/settings/ai/test', input ?? {}) as Promise<AISettingsTestResult>,
  listModels: () => get('/api/settings/ai/models') as Promise<ModelsResult>,
  aiStats: (limit?: number) =>
    get(`/api/settings/ai/stats${qs({ limit })}`) as Promise<AIStatRow[]>,

  // ---- Monitoring / system settings ----
  getMonitoringSettings: () => get('/api/settings/monitoring') as Promise<MonitoringSettings>,
  putMonitoringSettings: (body: MonitoringSettings) =>
    put('/api/settings/monitoring', body) as Promise<MonitoringSettings>,
  getSystemSettings: () => get('/api/settings/system') as Promise<SystemSettings>,
  putSystemSettings: (body: SystemSettingsInput) =>
    put('/api/settings/system', body) as Promise<SystemSettings>,

  // ---- Health / logs ----
  getHealth: () => get('/api/system/health') as Promise<HealthInfo>,
  getLogs: (limit?: number) => get(`/api/system/logs${qs({ limit })}`) as Promise<LogRow[]>,

  // ---- Stats & maintenance ----
  statsOverview: () => get('/api/stats/overview') as Promise<StatsOverview>,
  listMaintenance: (printerId?: string) =>
    get(`/api/maintenance${qs({ printerId })}`) as Promise<MaintenanceItem[]>,
  addMaintenance: (body: { printerId?: string; name: string; intervalHours: number; notes?: string }) =>
    post('/api/maintenance', body) as Promise<MaintenanceItem>,
  markMaintenanceDone: (id: string) =>
    post(`/api/maintenance/${encodeURIComponent(id)}/done`) as Promise<MaintenanceItem>,
  deleteMaintenance: (id: string) =>
    del(`/api/maintenance/${encodeURIComponent(id)}`) as Promise<{ ok: boolean }>,

  // ---- Assistant ----
  chat: (req: ChatRequest) => post('/api/assistant/chat', req) as Promise<ChatResponse>,
};
