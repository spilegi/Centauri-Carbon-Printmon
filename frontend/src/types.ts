// Types mirroring docs/API.md (the authoritative contract). Field names and
// nullability follow the contract exactly.

export interface PrintState {
  state: string; // idle|homing|preheating|printing|pausing|paused|resuming|stopping|stopped|complete|error|checking|unknown
  filename: string | null;
  taskId: string | null;
  currentLayer: number | null;
  totalLayers: number | null;
  progressPct: number | null; // 0..100
  elapsedS: number | null;
  totalSEstimate: number | null;
  errorNumber: number | null;
  errorReason: string | null;
}

export interface Temps {
  nozzle: number | null;
  nozzleTarget: number | null;
  bed: number | null;
  bedTarget: number | null;
  chamber: number | null;
  chamberTarget: number | null;
}

export interface Fans {
  part: number | null;
  aux: number | null;
  chamber: number | null;
}

export interface Position {
  x: number | null;
  y: number | null;
  z: number | null;
}

export interface CameraStatus {
  ok: boolean;
  url: string | null;
  lastFrameAt: number | null;
}

export interface CVAssessment {
  at: number;
  signals: Record<string, number>; // signal name -> 0..1 directional severity
  growthRate: number | null; // ratio, 1 = on pace
  motion: number | null;
  frozen: boolean;
  lightingShift: boolean;
  notes: string[];
}

export interface AIAssessment {
  at: number;
  model: string;
  verdict: string; // normal|suspected_failure|confirmed_failure|uncertain
  category: string | null;
  confidence: number | null; // 0..1
  explanation: string;
  latencyMs: number | null;
}

export interface GcodeStatus {
  available: boolean;
  filename: string | null;
  totalLayers: number | null;
  currentLayerExpected: number | null;
  syncQuality: string; // good|approximate|none
  notes: string[];
}

export interface MonitoringState {
  state: string; // standby|baseline|monitoring|investigating|response|degraded|disabled
  activeFailure: string | null; // category currently flagged
  confidence: number | null; // 0..1
  cv: CVAssessment | null;
  ai: AIAssessment | null;
  gcode: GcodeStatus | null;
}

export interface PrinterStatus {
  connected: boolean; // SDCP WS connected
  lastTelemetryAt: number | null; // unix seconds
  machineState: string; // idle|printing|transferring|calibrating|testing|offline|unknown
  print: PrintState;
  temps: Temps;
  fans: Fans;
  speedPct: number | null;
  position: Position;
  capabilities: string[]; // FILE_TRANSFER, PRINT_CONTROL, VIDEO_STREAM, ...
  firmware: string | null;
  camera: CameraStatus;
  monitoring: MonitoringState;
  degraded: string[]; // e.g. ["camera", "ai", "gcode"]
}

export type CategoryMode = 'disabled' | 'monitor' | 'auto_pause';

export interface PausePolicy {
  minConfidence: number;
  confirmObservations: number;
  cooldownS: number;
  verifyTimeoutS: number;
}

export interface CameraSettings {
  roi: number[][] | null; // normalized [x,y,w,h] rects of build plate
  headMask: number[][] | null;
  calibrated: boolean;
  filamentProfile: string | null;
}

export interface AiOverride {
  enabled: boolean;
  model: string | null;
  systemPrompt: string | null;
}

export interface PrinterSettings {
  controlMode: CategoryMode;
  monitorIntervalS: number;
  cvIntervalS: number;
  aiIntervalS: number;
  categoryModes: Record<string, CategoryMode>;
  categorySensitivity: Record<string, number>; // 0..1
  pause: PausePolicy;
  camera: CameraSettings;
  ai: AiOverride | null; // override; null = use global
}

export interface PrinterInfo {
  id: string;
  name: string;
  ip: string;
  port: number;
  createdAt: number;
  settings: PrinterSettings;
  status?: PrinterStatus; // included on list endpoints when known
}

export interface Job {
  id: string;
  printerId: string;
  filename: string | null;
  taskId: string | null;
  status: 'running' | 'completed' | 'failed' | 'cancelled' | 'interrupted';
  startedAt: number;
  endedAt: number | null;
  durationS: number | null;
  layers: number | null;
  filamentEstimateM: number | null; // estimated from gcode when available
  filamentMeasured: boolean;
  meta: Record<string, unknown>;
  timelapseUrl: string | null;
}

export interface FailureEvidence {
  images: string[];
  video: string | null;
  cv: CVAssessment | null;
  ai: AIAssessment | null;
  telemetry: Record<string, unknown>;
}

export interface FailureAction {
  taken: boolean;
  verified: boolean | null;
  reason: string;
}

export interface Failure {
  id: string;
  printerId: string;
  jobId: string | null;
  category: string;
  mode: 'monitor' | 'auto_pause';
  detectedAt: number;
  resolvedAt: number | null;
  confidence: number;
  explanation: string;
  evidence: FailureEvidence;
  action: FailureAction | null;
  feedback: { accurate: boolean | null; note: string | null };
}

export interface PrinterFile {
  name: string;
  size: number;
  type: string;
  layers?: number;
}

export interface PrintHistoryItem {
  taskId: string;
  name: string;
  status: string;
  beginTime: number;
  endTime: number;
  layer: number;
  totalLayers: number;
  timelapseUrl?: string;
}

export interface PrinterEvent {
  at: number;
  type: string;
  message: string;
}

export interface TestResult {
  ok: boolean;
  discovery?: Record<string, unknown>;
  attributes?: Record<string, unknown>;
  latencyMs: number;
  error?: string;
}

export interface ControlRequest {
  action: 'start' | 'pause' | 'resume' | 'stop';
  filename?: string;
  startLayer?: number;
}

export interface ControlResult {
  ok: boolean;
  ack: boolean;
  message: string;
  pending?: boolean;
  verified?: boolean | null;
}

export interface AISettings {
  enabled: boolean;
  endpoint: string; // base URL, e.g. http://192.168.1.50:8080/v1
  apiKeySet: boolean; // never returns the key itself
  model: string;
  troubleshootingModel: string | null;
  fallbackEndpoint: string | null;
  fallbackApiKeySet: boolean;
  fallbackModel: string | null;
  timeoutS: number;
  temperature: number;
  maxTokens: number;
  analysisIntervalS: number;
  pauseConfidence: number;
  maxConcurrent: number;
  systemPrompt: string | null;
  lastHealth: { ok: boolean; at: number | null; error: string | null; vision?: boolean };
}

// PUT body: AISettings without lastHealth. The contract does not describe how
// the API key itself is submitted, so we accept optional extra fields
// (apiKey / *Clear) — see docs/FRONTEND_NOTES.md.
export interface AISettingsInput {
  enabled: boolean;
  endpoint: string;
  model: string;
  troubleshootingModel: string | null;
  fallbackEndpoint: string | null;
  fallbackModel: string | null;
  timeoutS: number;
  temperature: number;
  maxTokens: number;
  analysisIntervalS: number;
  pauseConfidence: number;
  maxConcurrent: number;
  systemPrompt: string | null;
  apiKey?: string;
  apiKeyClear?: boolean;
  fallbackApiKey?: string;
  fallbackApiKeyClear?: boolean;
}

export interface ModelsResult {
  models: string[];
  error?: string;
}

export interface AISettingsTestInput {
  endpoint?: string;
  apiKey?: string;
  model?: string;
  vision?: boolean;
}

export interface AISettingsTestResult {
  ok: boolean;
  models?: string[];
  visionTest?: { ok: boolean; detail: string; kind?: string; hint?: string };
  latencyMs?: number;
  error?: string;
}

export interface AIStatRow {
  at: number;
  endpoint: string;
  model: string;
  ok: boolean;
  latencyMs: number;
  promptTokens: number;
  completionTokens: number;
}

// Global monitoring settings: same shape as PrinterSettings minus camera.
export type MonitoringSettings = Omit<PrinterSettings, 'camera'>;

export interface SystemSettings {
  storage: {
    dataDir: string;
    maxStorageMb: number;
    videoRetentionS: number;
    bufferS: number;
    timelapseEnabled: boolean;
  };
  logging: { level: string };
}

export type SystemSettingsInput = Omit<SystemSettings, 'storage'> & {
  storage: Omit<SystemSettings['storage'], 'dataDir'>;
};

export interface HealthInfo {
  ok: boolean;
  components: {
    database: string | boolean;
    scheduler: string | boolean;
    printers: string; // "n/m"
    ai: string | boolean;
    camera: string | boolean;
  };
  cpu: { percent: number; memPercent: number };
  storage: { usedMb: number; maxMb: number };
  uptimeS: number;
  version: string;
}

export interface LogRow {
  at: number;
  level: string;
  component: string;
  message: string;
}

export interface StatsOverview {
  jobs: { total: number; completed: number; failed: number; cancelled: number };
  successRate: number; // 0..1
  failureByCategory: { category: string; count: number }[];
  totalPrintHours: number;
  avgDurationS: number;
  filamentSavedM: { value: number; estimated: boolean };
  timeSavedS: { value: number; estimated: boolean };
  perPrinter: { printerId: string; name: string; successRate: number; jobs: number }[];
}

export interface MaintenanceItem {
  id: string;
  printerId: string | null;
  name: string;
  intervalHours: number;
  lastDoneAt: number | null;
  nextDueAt: number | null;
  overdue: boolean;
  notes: string | null;
}

export interface Baseline {
  id: string;
  kind: string;
  filename: string;
  createdAt: number;
}

export interface ChatRequest {
  message: string;
  conversationId?: string;
}

export interface ChatResponse {
  reply: string;
  conversationId: string;
  contextUsed: string[];
}

export interface MeResponse {
  username: string;
  // Optional extension: if the backend includes a session token here we pass
  // it to the WebSocket. Cookie auth works without it. See FRONTEND_NOTES.md.
  token?: string;
}

// WebSocket frames (server -> client)
export type WsFrame =
  | { type: 'status'; printerId: string; status: PrinterStatus }
  | { type: 'failure'; failure: Failure }
  | { type: 'event'; printerId: string; event: PrinterEvent }
  | { type: 'health'; health: HealthInfo };
