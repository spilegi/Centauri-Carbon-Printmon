# PrintGuard Configuration Guide

All runtime configuration is stored in SQLite and edited through the web UI
(**Settings** pages). Bootstrap options that must exist before the first
request are environment variables. This document lists every key, its default,
and a recommended starting configuration.

---

## 1. Environment variables (bootstrap)

Set these in a systemd drop-in (`/etc/systemd/system/printguard.service.d/*.conf`)
or before running `python -m app.main` manually.

| Variable | Default | Purpose |
|---|---|---|
| `PRINTGUARD_DATA_DIR` | `~/.local/share/printguard` | Database, media, uploads, G-code cache. The systemd unit sets `/var/lib/printguard`. |
| `PRINTGUARD_HOST` | `0.0.0.0` | Bind address. |
| `PRINTGUARD_PORT` | `8099` | HTTP + WebSocket port. |
| `PRINTGUARD_ADMIN_PASSWORD` | *(generated)* | Admin password applied **only at first start** (when no user exists). If unset, a password is generated and logged once. |
| `PRINTGUARD_STATIC_DIR` | auto-detected | Directory containing the built frontend (`index.html`). Auto-detected from `frontend/dist` next to the backend; the systemd unit sets it explicitly. |

**Password reset:** the password is only honored when the user row does not
exist. To reset it, delete the user row and restart (sessions are invalidated
too):

```bash
sqlite3 /var/lib/printguard/printguard.db "DELETE FROM users; DELETE FROM sessions;"
sudo systemctl restart printguard
```

## 2. AI settings (`GET/PUT /api/settings/ai`)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Master switch. When false, AI is fully bypassed (no requests, healthy degradation). |
| `endpoint` | `""` | OpenAI-compatible base URL, e.g. `http://127.0.0.1:11434/v1`. |
| `apiKey` | `""` | Bearer token. Never returned by the API (only `apiKeySet: true/false`). Send `apiKeyClear: true` to delete it. |
| `model` | `""` | Vision-capable model for frame assessments. |
| `troubleshootingModel` | `""` | Optional separate model for the assistant chat (text-only). Falls back to `model`. |
| `fallbackEndpoint` / `fallbackApiKey` / `fallbackModel` | `""` | Secondary endpoint tried when the primary fails transiently. |
| `timeoutS` | `60` | Per-request timeout. |
| `temperature` | `0.2` | Low temperature for deterministic structured output. |
| `maxTokens` | `4000` | Response cap. Reasoning models spend part of it on internal reasoning — keep it ≥ 2000 or JSON assessments may truncate. |
| `analysisIntervalS` | `120` | Minimum spacing between scheduled assessments. Event-driven assessments (new failure candidate) ignore this floor but respect the queue. |
| `pauseConfidence` | `0.75` | AI corroboration only helps an auto-pause when combined confidence clears this bar (see §3 `pause.minConfidence`). |
| `maxConcurrent` | `2` | Bounded in-flight requests. Extra requests queue briefly, then are **dropped** (backpressure — AI never blocks the engine). |
| `systemPrompt` | built-in | Replaced per install; keep the "advisory only, strict JSON" framing. |

AI responses are validated against a JSON schema (category, confidence,
explanation, evidence fields). Malformed output triggers one repair retry;
persistent failures mark AI degraded in system health — nothing else changes.

### Endpoint recipes

- **Ollama (local, recommended for CPU-only boxes):**
  `http://<host>:11434/v1`, any key (e.g. `ollama`), model e.g.
  `llava`, `qwen2.5-vl`, or any vision model you have pulled.
- **llama.cpp server:** `http://<host>:8080/v1`, model = loaded GGUF name.
- **vLLM:** `http://<host>:8000/v1`, `--api-key` optional.
- **OpenAI:** `https://api.openai.com/v1`, real key, e.g. `gpt-4o-mini`.
- **OpenRouter:** `https://openrouter.ai/api/v1`, real key.

Use **Settings → AI → Test** to verify connectivity, model discovery, and a
real image-input round trip before enabling.

## 3. Monitoring settings (`GET/PUT /api/settings/monitoring`)

| Key | Default | Meaning |
|---|---|---|
| `controlMode` | `monitor` | Global default: `disabled` \| `monitor` \| `auto_pause`. |
| `monitorIntervalS` | `2.0` | Telemetry evaluation cadence. |
| `cvIntervalS` | `5.0` | OpenCV analysis cadence. |
| `aiIntervalS` | `120.0` | Scheduled AI assessment cadence. |
| `categoryModes` | all `monitor` | Per-category override of `controlMode` (15 categories, see below). |
| `categorySensitivity` | `0.5` (see table) | 0..1; higher = triggers sooner. Maps to a detection trigger of `max(0.2, 1 − sensitivity·0.6)`. |
| `pause.minConfidence` | `0.75` | Combined confidence needed for auto-pause. |
| `pause.confirmObservations` | `3` | Consecutive confirming observations required. |
| `pause.cooldownS` | `180` | Minimum spacing between auto-pauses per printer. |
| `pause.verifyTimeoutS` | `30` | How long to wait for telemetry to confirm the pause landed. |

### Failure categories

`extrusion_failure`, `partial_extrusion`, `clog`, `midair_printing`,
`spaghetti`, `detachment`, `warping`, `layer_shift`, `first_layer`,
`no_progress`, `temperature`, `camera_frozen`, `camera_unavailable`,
`connectivity`, `unknown`.

Defaults that differ from 0.5: `camera_frozen` 0.7, `camera_unavailable` 0.7,
`connectivity` 0.7, `no_progress` 0.6, `extrusion_failure` 0.6.

**Note:** `layer_shift` and `warping` are reported `UNOBSERVABLE` in V1 (no
calibrated geometry yet) — they can be detected by AI/telemetry hints but never
drive an auto-pause on their own. See `docs/LIMITATIONS.md`.

## 4. System settings (`GET/PUT /api/settings/system`)

| Key | Default | Meaning |
|---|---|---|
| `storage.maxStorageMb` | `20480` (20 GB) | Hard cap; oldest job media is evicted first and marked `pruned`. |
| `storage.videoRetentionS` | `604800` (7 days) | Failure clips/images older than this are deleted. |
| `storage.bufferS` | `300` (5 min) | Rolling camera buffer depth for pre-failure clips. |
| `storage.timelapseEnabled` | `true` | Record time-lapse frames during prints. |
| `logging.level` | `INFO` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` (applies immediately). |

## 5. Per-printer overrides

`PUT /api/printers/{id}` accepts a `settings` object. Keys recognized there:

- `controlMode`, `categoryModes`, `categorySensitivity`, `pause` — same shape
  as the global monitoring section; **printer values win** over global ones.
- `camera.roi` — list of `[x, y, w, h]` normalized (0..1) regions to analyze;
  set via the calibration UI or directly.
- `camera.calibrated` — set by the calibration flow (head mask projection).
- `ai.model` — per-printer model override for assessments.

New printers are created **monitor-only** (global defaults) and never auto-pause
until you explicitly raise a category to `auto_pause`.

## 6. Printer registration

Printers are added in the UI (name + IP + port; SDCP default port 3030) or via
`POST /api/printers`. The adapter auto-discovers (UDP `M99999` broadcast is
attempted once; a direct IP connection is all that is required).

## 7. Recommended initial configuration

A conservative, proven-safe starting point:

```jsonc
// Monitoring (global)
{
  "controlMode": "monitor",            // keep global default conservative
  "categoryModes": {
    "extrusion_failure": "auto_pause", // the headline feature — enable first
    "spaghetti": "auto_pause",         // visually obvious, cheap to detect
    "camera_frozen": "monitor",
    "no_progress": "monitor"
    // ...everything else stays "monitor" until you trust it
  },
  "pause": { "minConfidence": 0.75, "confirmObservations": 3,
             "cooldownS": 180, "verifyTimeoutS": 30 }
}
```

```jsonc
// AI (only if you run a local vision model; otherwise leave disabled)
{
  "enabled": true,
  "endpoint": "http://127.0.0.1:11434/v1",
  "model": "llava",                    // or any vision model you have
  "timeoutS": 60, "temperature": 0.2, "maxTokens": 4000,
  "maxConcurrent": 2
}
```

```jsonc
// System
{
  "storage": { "maxStorageMb": 20480, "videoRetentionS": 604800,
               "bufferS": 300, "timelapseEnabled": true },
  "logging": { "level": "INFO" }
}
```

Rollout advice: run a full week in monitor-only, review the Failures page and
mark feedback (`accurate` / not), then flip the categories with high precision
to `auto_pause`. The Feedback stats on the Failures page tell you which
categories are trustworthy on *your* hardware.