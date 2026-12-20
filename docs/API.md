# PrintGuard API Contract (V1)

Base URL: same origin as the web UI (FastAPI serves both). All `/api/*` routes require an
authenticated session cookie (`pg_session`, HttpOnly) except `/api/auth/login` and `/api/health`.
JSON everywhere. Errors: `{"detail": "message"}` with proper HTTP status.

Auth: single admin account. First run: password is read from `PRINTGUARD_ADMIN_PASSWORD` env
or generated and printed once in the log. `POST /api/auth/login {username, password}`.

## Normalized types

```ts
type PrinterStatus = {
  connected: boolean;            // SDCP WS connected
  lastTelemetryAt: number|null;  // unix seconds
  machineState: string;          // idle|printing|transferring|calibrating|testing|offline|unknown
  print: {
    state: string;               // idle|homing|preheating|printing|pausing|paused|resuming|stopping|stopped|complete|error|checking|unknown
    filename: string|null;
    taskId: string|null;
    currentLayer: number|null;
    totalLayers: number|null;
    progressPct: number|null;    // 0..100
    elapsedS: number|null;
    totalSEstimate: number|null;
    errorNumber: number|null;
    errorReason: string|null;
  };
  temps: { nozzle: number|null; nozzleTarget: number|null; bed: number|null; bedTarget: number|null; chamber: number|null; chamberTarget: number|null };
  fans: { part: number|null; aux: number|null; chamber: number|null };
  speedPct: number|null;
  position: { x: number|null; y: number|null; z: number|null };
  capabilities: string[];        // FILE_TRANSFER, PRINT_CONTROL, VIDEO_STREAM, ...
  firmware: string|null;
  camera: { ok: boolean; url: string|null; lastFrameAt: number|null };
  monitoring: {
    state: string;               // standby|baseline|monitoring|investigating|response|degraded|disabled
    activeFailure: string|null;  // category currently flagged
    confidence: number|null;     // 0..1 current best confidence
    cv: CVAssessment|null;
    ai: AIAssessment|null;
    gcode: GcodeStatus|null;
  };
  degraded: string[];            // e.g. ["camera", "ai", "gcode"]
};

type CVAssessment = {
  at: number;
  signals: Record<string, number>;   // signal name -> value 0..1 (directional severity)
  growthRate: number|null;           // observed foreground growth vs expected (ratio, 1 = on pace)
  motion: number|null;
  frozen: boolean;
  lightingShift: boolean;
  notes: string[];
};

type AIAssessment = {
  at: number;
  model: string;
  verdict: string;              // normal|suspected_failure|confirmed_failure|uncertain
  category: string|null;
  confidence: number|null;      // 0..1
  explanation: string;
  latencyMs: number|null;
};

type GcodeStatus = {
  available: boolean;
  filename: string|null;
  totalLayers: number|null;
  currentLayerExpected: number|null;
  syncQuality: string;          // good|approximate|none
  notes: string[];
};

type PrinterInfo = {
  id: string; name: string; ip: string; port: number;
  createdAt: number;
  settings: PrinterSettings;    // see below (without secrets)
  status?: PrinterStatus;       // included on list endpoints when known
};

type PrinterSettings = {
  controlMode: 'disabled'|'monitor'|'auto_pause';   // global override for this printer
  monitorIntervalS: number;
  cvIntervalS: number;
  aiIntervalS: number;
  categoryModes: Record<string, 'disabled'|'monitor'|'auto_pause'>;
  categorySensitivity: Record<string, number>;      // 0..1
  pause: { minConfidence: number; confirmObservations: number; cooldownS: number; verifyTimeoutS: number };
  camera: { roi: number[][]|null;  // normalized [x,y,w,h] polygons/rects of build plate
            headMask: number[][]|null;
            calibrated: boolean;
            filamentProfile: string|null };
  ai: { enabled: boolean; model: string|null; systemPrompt: string|null } | null; // override
};
```

## Auth
- `POST /api/auth/login` `{username, password}` → `{ok:true}`; sets cookie. 401 on bad creds.
- `POST /api/auth/logout`
- `GET /api/auth/me` → `{username, token?}` (token included when available; optional WS extension)
- `POST /api/auth/password` `{current, next}`

## Printers
- `GET /api/printers` → `PrinterInfo[]`
- `POST /api/printers` `{name, ip, port?}` → `PrinterInfo` (default monitor-only mode)
- `GET /api/printers/{id}` → `PrinterInfo` (with `status`)
- `PUT /api/printers/{id}` `{name?, ip?, port?, settings?}` → `PrinterInfo`
- `DELETE /api/printers/{id}` → `{ok:true}` (stops worker, keeps history unless ?purge=1)
- `POST /api/printers/{id}/test` → `{ok, discovery?: {...}, attributes?: {...}, latencyMs, error?}`
- `POST /api/printers/{id}/control` `{action, filename?, startLayer?, speedPct?, partFan?, auxFan?, chamberFan?, nozzle?, bed?, chamber?, light?}` →
  `{ok, ack, message, verified}`. Actions: `start|pause|resume|stop|speed|fans|temps|light`.
  `verified: boolean|null` — `true` once telemetry confirms the expected state within the
  verification window, `null` when inconclusive (timeout, non-state action, or `ok:false`);
  never optimistically `true`. The frontend's optional `pending` flag is client-side only;
  the backend never sends it.
- `GET /api/printers/{id}/files?dir=/local` → `{files: [{name, size, type, layers?}]}`
- `DELETE /api/printers/{id}/files` `{paths: string[]}` → `{ok, errors?}`
- `POST /api/printers/{id}/files/upload` multipart `file` → `{ok, name, size}` (1 MiB chunks to printer)
- `GET /api/printers/{id}/history?limit=` → `[{taskId, name, status, beginTime, endTime, layer, totalLayers, timelapseUrl?}]`
- `GET /api/printers/{id}/events?limit=100` → `[{at, type, message}]` (audit log)
- `GET /api/printers/{id}/snapshot.jpg` → current frame JPEG (auth applies; used by <img>)
- `GET /api/printers/{id}/stream` → MJPEG proxy (`multipart/x-mixed-replace`) for <img src>

## Jobs (print history, local DB)
- `GET /api/jobs?printerId=&status=&limit=` → `Job[]`
- `GET /api/jobs/{id}` → `Job`
```ts
type Job = {
  id: string; printerId: string; filename: string|null; taskId: string|null;
  status: 'running'|'completed'|'failed'|'cancelled'|'interrupted';
  startedAt: number; endedAt: number|null;
  durationS: number|null; layers: number|null;
  filamentEstimateM: number|null;      // estimated from gcode when available
  filamentMeasured: boolean;
  meta: Record<string, unknown>;
  timelapseUrl: string|null;
};
```

## Failures
- `GET /api/failures?printerId=&limit=` → `Failure[]`
- `GET /api/failures/{id}` → `Failure`
- `POST /api/failures/{id}/feedback` `{accurate: boolean, note?}` → `{ok}`
```ts
type Failure = {
  id: string; printerId: string; jobId: string|null;
  category: string;                  // extrusion_failure|partial_extrusion|clog|midair_printing|spaghetti|detachment|warping|layer_shift|first_layer|no_progress|temperature|camera_frozen|camera_unavailable|connectivity|...
  mode: 'monitor'|'auto_pause';
  detectedAt: number; resolvedAt: number|null;
  confidence: number;
  explanation: string;
  evidence: { images: string[]; video: string|null; cv: CVAssessment|null; ai: AIAssessment|null; telemetry: Record<string, unknown> };
  action: { taken: boolean; verified: boolean|null; reason: string } | null;
  feedback: { accurate: boolean|null; note: string|null };
};
```
Media URLs: `/media/{printerId}/{path}` (static, auth via cookie).

## Settings
- `GET/PUT /api/settings/ai` → `AISettings`. PUT accepts optional extra fields
  `apiKeyClear` / `fallbackApiKeyClear` (booleans) to delete stored keys; omitting
  `apiKey` leaves it unchanged, sending `""` clears it.
```ts
type AISettings = {
  enabled: boolean;
  endpoint: string;              // base URL, e.g. http://192.168.1.50:8080/v1
  apiKeySet: boolean;            // never returns the key itself
  model: string;
  troubleshootingModel: string|null;
  fallbackEndpoint: string|null; fallbackApiKeySet: boolean; fallbackModel: string|null;
  timeoutS: number; temperature: number; maxTokens: number;
  analysisIntervalS: number;
  pauseConfidence: number;
  maxConcurrent: number;
  systemPrompt: string|null;
  lastHealth: { ok: boolean; at: number|null; error: string|null };
};
```
- `POST /api/settings/ai/test` → `{ok, models?: string[], visionTest?: {ok, detail}, latencyMs?, error?}`
- `GET /api/settings/ai/models` → `{models: string[], error?}`
- `GET /api/settings/ai/stats?limit=` → `[{at, endpoint, model, ok, latencyMs, promptTokens, completionTokens}]`
- `GET/PUT /api/settings/monitoring` → global `MonitoringSettings` (same shape as PrinterSettings minus camera)
- `GET/PUT /api/settings/system` → `{storage: {dataDir, maxStorageMb, videoRetentionS, bufferS, timelapseEnabled}, logging: {level}}`
- `GET /api/system/health` → `{ok, components: {database, scheduler, printers: n/m, ai, camera}, cpu: {percent, memPercent}, storage: {usedMb, maxMb}, uptimeS, version}`
- `GET /api/system/logs?limit=` → `[{at, level, component, message}]` (ring buffer of structured logs)

## Stats & maintenance
- `GET /api/stats/overview` → `{jobs: {total, completed, failed, cancelled}, successRate, failureByCategory: [{category, count}], totalPrintHours, avgDurationS, filamentSavedM: {value, estimated}, timeSavedS: {value, estimated}, perPrinter: [{printerId, name, successRate, jobs}]}` — all `successRate` values are 0..1 ratios.
- `GET /api/maintenance?printerId=` → `[{id, printerId, name, intervalHours, lastDoneAt, nextDueAt, overdue, notes}]`
- `POST /api/maintenance` `{printerId?, name, intervalHours, notes?}`; `POST /api/maintenance/{id}/done`; `DELETE /api/maintenance/{id}`

## Baselines & calibration
- `GET /api/printers/{id}/baselines` → `[{id, kind, filename, createdAt}]`
- `POST /api/printers/{id}/calibration` multipart `image` + optional `{roiJson}` → `{ok}` (stores mm→px calibration)

## Assistant
- `POST /api/assistant/chat` `{message, conversationId?}` → `{reply, conversationId, contextUsed: string[]}`

## WebSocket
- `WS /ws?token=<session token>` — auth via `pg_session` cookie **or** `?token=` (from
  `GET /api/auth/me`). Invalid/missing token → HTTP 403 before the socket is accepted.
- Server pushes JSON frames (status frames while clients are connected, ~2 s cadence;
  health frames ~30 s):
  ```ts
  {type: 'status',  printerId, status: PrinterStatus}   // live printer status
  {type: 'failure', printerId, failure: Failure}        // full Failure object (new or updated)
  {type: 'event',   printerId, event: {at, type, message}}  // job_started|job_finished|auto_pause|...
  {type: 'health',  health: SystemHealth}               // same object as GET /api/system/health
  ```
  The frame `type` discriminator always wins: a payload key named `type` (e.g.
  `event.type`) can never clobber it.
- Client→server: `{"ping":1}` → the hub answers `{"type":"pong"}`. Other input is ignored.
- Frames not in the frontend's `WsFrame` union (`ai`, `monitor_state`) are tolerated and
  skipped by the dashboard client.

## Failure categories (canonical ids)
`extrusion_failure`, `partial_extrusion`, `clog`, `midair_printing`, `spaghetti`, `detachment`,
`warping`, `layer_shift`, `first_layer`, `no_progress`, `temperature`, `camera_frozen`,
`camera_unavailable`, `connectivity`, `unknown`.

Each has: `mode` (disabled|monitor|auto_pause) and `sensitivity` (0..1) in settings.