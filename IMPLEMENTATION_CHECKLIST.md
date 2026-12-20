# PrintGuard V1 — Implementation Checklist

Project: self-hosted AI-powered 3D printer monitoring platform (Elegoo Centauri Carbon, stock SDCP firmware).

## Phase 1: Architecture and foundation
- [x] Protocol research (OpenCentauri docs, pycentauri field notes, elegoo-link SDK references)
- [x] Repository scaffold (backend/frontend/docs/deploy)
- [x] API contract document (docs/API.md)
- [x] Backend app skeleton: FastAPI, config persistence, SQLite WAL + migrations
- [x] Security: PBKDF2 password hashing, session cookies, auth middleware, audit log

## Phase 2: Printer adapters / SDCP
- [x] Adapter ABC (modular, capability-aware)
- [x] Centauri SDCP client: discovery, WS connection + auto-reconnect, Cmd 512 subscribe with Cmd 0 poll fallback, status normalization (typo fields handled)
- [x] Controls: start/pause/resume/stop, params (speed/fans/temp/light), file list/delete/upload/download, print history, video stream enable
- [x] Guard: never send unknown Cmds mid-print
- [x] Mock SDCP printer for tests (conftest MockAdapter + protocol-level SDCP mocks; 53 tests)

## Phase 3: Webcam streaming and recording
- [x] Shared upstream MJPEG connection with fan-out broadcaster (camera slot conservation)
- [x] Snapshot API, browser stream proxy
- [x] Rolling buffer (configurable, default 5 min), failure video capture, time-lapse, ffmpeg muxing, retention/cleanup

## Phase 4: Autonomous monitoring engine
- [x] Per-printer independent worker, lifecycle states (standby→baseline→monitoring→investigating→response)
- [x] Print start/finish detection, restart/disconnect/pause handling, persistence across restarts

## Phase 5: Computer vision (CPU OpenCV)
- [x] Background subtraction, ROI management, print-head masking, motion detection, growth estimation, freeze/stale detection, lighting normalization, calibration (mm→px), occlusion tolerance
- [x] Never conclusive alone; emits structured CVAssessment

## Phase 6: AI integration
- [x] OpenAI-compatible client (httpx), bounded queue/semaphore, fallback endpoint, timeouts, retries
- [x] Structured validated responses (pydantic), scheduled + event-driven assessments only
- [x] Model discovery, endpoint test incl. real image-input test, latency/token stats, credential protection

## Phase 7: Failure verification + auto-pause policy
- [x] Deterministic policy engine: printing-state check, evidence currency, multi-observation consistency, confidence threshold, cooldown, job-change check, pending-action guard
- [x] Modes: disabled / monitor-only / auto-pause (global, per-printer, per-category)
- [x] Pause verification via telemetry, evidence save, duplicate suppression

## Phase 8: G-code-aware monitoring
- [x] Streaming parser: G0/G1, G92, M82/M83, retractions, layer comments/Z-change, extrusion accumulation
- [x] Expected progression model, layer references, sync with telemetry percent (no line-number assumption), fallback when unavailable

## Phase 9: Historical learning / calibration
- [x] Visual baselines from successful prints, historical comparison, false-positive/negative feedback, filament/color/print profiles, camera calibration profiles, object recognition hook (hash-based)

## Phase 10: Web interface
- [x] Dashboard, printer details, print history, failure history, printer/AI/monitoring/system settings, system health, charts, light/dark themes, responsive
- [x] Frontend tests: vitest + @testing-library (65 tests, 6 files, green; `npm run build` green)

## Phase 11: AI assistant
- [x] Read-only troubleshooting chat with telemetry/frame/history context

## Phase 12: Statistics and maintenance
- [x] Success rate, failure categories, hours, durations, filament/time saved estimates (measured vs estimated flagged), per-printer stats
- [x] Maintenance history + operating-hour reminders + intervals

## Phase 13: Security and reliability
- [x] Least-privilege service account (systemd unit: unprivileged `printguard` user, hardening options), input validation, path traversal protection (SPA + media), request limits, structured logging, graceful shutdown, restart recovery, bounded queues

## Phase 14: Automated testing
- [x] pytest suite: unit/integration/API/adapter/CV/gcode/policy/auth/retention/recovery/failure scenarios
- [x] Mocks: SDCP printer, webcam stream, OpenAI endpoint (in-process, offline, FakeClock)
- [x] Vitest frontend tests
- [x] Full suite green: backend 400/400 (~2 min), frontend 65/65 + production build

## Phase 15: Deployment + documentation
- [x] install.sh / upgrade.sh (idempotent), systemd unit, service user
- [x] Docs: README, CONFIGURATION, TROUBLESHOOTING, PROTOCOL_NOTES, LIMITATIONS (+ hardware validation checklist), FRONTEND_NOTES

## Final deliverables
- [x] Architecture summary, feature summary, test results, install instructions, recommended initial config, known limitations, outstanding hardware validation checklist (delivered in the completion report; details in README.md + docs/)

---

## Progress log

- 2026-07: Backend complete and smoke-tested end-to-end (mock adapter via ASGI):
  auth, printer CRUD, control+verification, settings redaction, maintenance,
  stats, health, WS hub, graceful shutdown. Fixed in smoke testing:
  SettingsStore threading→asyncio lock deadlock, missing adapter start on
  printer create, DetectionTracker setdefault bug, baseline-without-camera
  state transition.
- Frontend complete: Vite+React18+TS strict, all pages, 65 vitest tests green,
  production build green. Contract decisions recorded in docs/FRONTEND_NOTES.md
  and back-ported into docs/API.md (WS token extension, apiKeyClear flags,
  successRate 0..1).
- Deployment assets written: deploy/install.sh, deploy/upgrade.sh,
  deploy/printguard.service (Debian 13, native, idempotent, DB backup on
  upgrade).
- Documentation written: README, CONFIGURATION, PROTOCOL_NOTES, TROUBLESHOOTING,
  LIMITATIONS (+ hardware validation checklist A1–F6).
- Test worker (pytest) launched: backend/tests/, 12 test areas incl. mock
  SDCP/MJPEG/OpenAI servers and ~15 failure scenarios.
- Test worker complete: 400 backend tests green (~2 min, offline/headless,
  FakeClock). Full findings report: backend/tests/REPORT.md. 8 app bugs fixed
  during test development (REPORT §3).
- Integration fix pass (post-review): WS frames standardised on the nested
  contract ({failure}/{event} objects, shared failure_to_dict serializer,
  discriminator-proof hub merge); health frames now actually broadcast;
  failure resolution fixed (raw-score check, recurrence-safe); sensitivity
  wired to record threshold; camera_unavailable capability-gated;
  early_job/no_growth_extrusion_expected signals emitted (midair_printing
  observable, first_layer boost); ai_stats records failures; AI backpressure
  made reachable (waiter counter); auto-pause action.taken honest on adapter
  exceptions; recovered jobs resume monitoring immediately; dead ZCHANGE_RE
  removed. docs/API.md corrected (WS frames, control contract + all 8
  actions, midair_printing). Findings status: backend/tests/REPORT.md §8.
- Second-pass fixes (surfaced by re-running the suite): context-only signals
  (telemetry_active/temp_ok/early_job/motion) can no longer build a failure
  case on their own — they amplify real anomalies but decay otherwise, so
  healthy prints no longer accumulate clog/first_layer rows; confidence
  refreshes now merge into the evidence column instead of clobbering
  async-captured images/video. REPORT.md §8.1.