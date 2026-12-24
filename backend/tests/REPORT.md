# PrintGuard Backend Test Suite — Final Report

## 1. Verification

Command (run from `backend/`):

```
.venv/bin/python -m pytest tests -q
```

Final result line:

```
400 passed in 120.74s (0:02:00)
```

Runtime ≈ 2 minutes, well under the ~5 minute budget. `backend/pytest.ini` contains exactly:
`pythonpath = .`, `asyncio_mode = auto`, `testpaths = tests`, `filterwarnings = ignore::DeprecationWarning`.

Environment: Python 3.13.5 venv, pytest 9.2.0, pytest-asyncio 1.5.0, httpx 0.29.0, ffmpeg present.
No test ever sleeps on real time in monitoring logic: `FakeClock` + an asyncio shim replace
`time.time`/`asyncio.sleep` inside the engine (shim sleeps advance the fake clock and yield to the
loop). Real-time waits (`wait_until`) are used only for genuinely concurrent mocks (MJPEG stream,
OpenAI server, ffmpeg thread), each with generous timeouts.

## 2. Coverage matrix

| # | Area | File | Tests | Result |
|---|------|------|-------|--------|
| 1 | Policy engine (evaluate, modes, sensitivity, cooldown, evidence age) | tests/test_policy.py | 33 | PASS |
| 2 | Gcode parser (summary, layers, expectations, layer_at_progress) | tests/test_gcode.py | 35 | PASS |
| 3 | FailureTracker (weights, decay, reinforcement, gates, AI boost) | tests/test_detection.py | 34 | PASS |
| 4 | CV analyzer — **SYNTHETIC frames** | tests/test_cv.py | 27 | PASS |
| 5 | Security (auth middleware, session cookie, exempt paths, password rules) | tests/test_security.py | 32 | PASS |
| 6 | SettingsStore (persistence, validation, effective-override merge) | tests/test_settings_store.py | 19 | PASS |
| 7 | Retention (pruning jobs/failures/events/audit/media) | tests/test_retention.py | 11 | PASS |
| 8 | API integration (all routers, real lifespan, auth, stats math) | tests/test_api.py | 69 | PASS |
| 9 | Mock SDCP WebSocket server (handshake, frames, history, files, upload/download) | tests/test_sdcp.py | 53 | PASS |
| 10 | Mock MJPEG server + CameraFeed (reconnect, snapshot, rolling buffer, timelapse) | tests/test_camera.py | 24 | PASS |
| 11 | Mock OpenAI endpoint + AIClient (retry, fallback, assess pipeline, vision probe) | tests/test_ai_client.py | 45 | PASS |
| 12 | End-to-end failure scenarios (16 scenarios through the real engine) | tests/test_e2e.py | 18 | PASS |
|   | **Total** | | **400** | **ALL PASS** |

Shared infrastructure lives in `tests/conftest.py`: per-test tmp config/db, reusable `MockAdapter`
(PrinterAdapter subclass), lifespan-aware app/httpx client helper, `MockSDCPPrinter` (in-process
SDCP-over-WebSocket server), `MockMJPEGServer`, `MockOpenAIServer`, `FakeFeed`, `FakeClock`/
`patch_engine_clock`/`patch_cv_clock`, `printing_state`, `wait_until`.

Area 12 drives `PrinterWorker` directly (no background `_run` task): each scenario calls
`await worker._tick(adapter.latest_state(), adapter)` under a frozen clock, so every confidence
number is exact (e.g. spaghetti 0.2625/obs → recorded ≥0.45 at obs 2 → auto-pause ≥0.75 at obs 3).

## 3. Backend bugs found and fixed in `backend/app/` (8)

Each fix was forced by a failing test; the tests now guard the fixed behaviour.

1. **`app/api/routers/auth.py` — wrong relative-import depth.** The security module import did not
   resolve from `app.api.routers` (needs `from ...security import ...`); the auth router failed to
   load, breaking every auth test. Fixed.
2. **`app/printers/sdcp.py` — connect() handshake deadlock.** `connect()` awaited subscribe/status
   acks inline, but acks are routed to pending futures by the receive loop, which cannot start
   until those calls return → deadlock until the 8 s send timeout. Fixed with `wait_ack=False`
   (results were never consumed anyway).
3. **`app/printers/sdcp.py` — print-history timestamps nulled.** `BeginTime`/`EndTime` ran through
   the `_num()` temperature-sentinel filter, which maps anything ≥ 254.99 to "disconnected
   sensor" → None, wiping every real unix timestamp (~1.7e9). Fixed with a dedicated `_timestamp()`
   that bypasses the sentinel filter.
4. **`app/monitoring/engine.py` + `app/main.py` — `state.cameras` never populated.** Camera feeds
   were created per worker but never registered, so `app.state.cameras` stayed empty and the
   snapshot/multi-camera paths saw nothing. Fixed: `main.py` creates one shared dict, passes it to
   the engine, and the engine registers/refreshes feeds (`engine.py` `_cameras[printer_id] =
   worker.feed`).
5. **`app/camera.py` — `CameraFeed.stop()` could raise `QueueFull`.** The stop sentinel was put()
   into an already-full frame queue. Fixed with a tolerant sentinel path.
6. **`app/camera.py` — `TimelapseRecorder` never created its output directory in `__init__`.**
   First frame capture failed until something else created the dir. Fixed with eager
   `mkdir(parents=True, exist_ok=True)`.
7. **`app/camera.py` — `frames_to_mp4` ValueError on Python 3.13.** `Popen.communicate()` was
   called after stdin had already been written/closed; on 3.13 communicate() re-flushes stdin and
   raises. Fixed by writing/closing stdin explicitly and not re-calling communicate().
8. **`app/camera.py` — `aiter_bytes(chunk_size=65536)` burst-buffered MJPEG frames.** httpx's
   ByteChunker returns `[]` until 64 KiB accumulate, so frames arrived in multi-second bursts
   instead of as produced. Fixed by dropping `chunk_size` (each network read yielded as-is).

## 4. Backend bugs / findings documented by tests (no app change)

These are real defects or sharp edges found while testing. They are asserted/documented in the
suite rather than patched, to keep `app/` changes minimal.

- **`resolved_at` is unreachable (engine/detection).** `RESOLVE_THRESHOLD = 0.12`, but candidates
  are only emitted at score ≥ 0.25, so `_resolve_recovered` never sees a decaying candidate and
  failure rows are never marked resolved. `test_e2e.py`
  `test_recovered_failure_never_resolved_documents_bug` proves it: score decays to ~0 yet
  `resolved_at` stays NULL and no `failure_resolved` event is emitted.
- **`camera_unavailable` is not gated and has no capability check.** Weight 0.8 with no
  printing-state gate and no "printer has no camera" exemption: a camera-less printer scores
  0.28/obs while idle and would record a `camera_unavailable` failure mid-print (0.56 by obs 2).
  Documented in the job-lifecycle e2e test (the only tracker surviving a post-job reset).
- **`adapter.pause()` exceptions are swallowed.** `_auto_pause` catches any exception and records
  `{"ok": False, message: str(exc)}` while `action.taken` stays hardcoded `True` — a raising
  adapter looks like "pause sent, ack failed". (Discovered when a test adapter referenced a
  non-existent `MachineState.HOMING`.)
- **`partial_growth` is nested inside `if fg_area is not None` (cv.py).** When foreground
  segmentation yields no area, the partial-growth signal can never fire, under-reporting
  `partial_extrusion`/`clog`.
- **Recovered jobs stay in `standby` after `_recover_job`** until the next tick moves them on;
  the worker state is not set immediately.
- **`ZCHANGE_RE` in gcode.py is dead code** (no reference).
- **`ai_stats` never records failures** — only successes are persisted, so AI health reporting
  overstates reliability.
- **AIClient backpressure check is unreachable with a stable config** (the semaphore is per-call;
  white-box test pre-creates `sem(8)` to exercise the branch).
- **`no_growth_extrusion_expected` and `early_job` signals are never produced.** Consequence:
  `midair_printing` accumulates only via `telemetry_active` (0.07/obs — very slow to candidate)
  and `first_layer` never gets its early-job boost.
- **`trigger` variable at engine.py:591** is computed but never used.

## 5. Contract mismatches vs `docs/API.md`

- **WS failure frame shape.** API.md documents `{type:'failure', failure:{...}}` (nested); the
  server actually broadcasts flat fields (`category`, `confidence`, … at top level).
- **WS event frame shape.** API.md documents `{type:'event', printerId, event}`; actual payload is
  `{type:'event', printerId, type, message}` — the event kind travels as `type`, not a nested
  `event` object.
- **Control responses.** API.md documents `{ok, ack, message, pending?}`; `pending?` is never sent
  by any adapter or router.
- **History entries return an extra `errorReason`** field that API.md's history entry does not
  document (it is documented only on printer *status*).
- **Category naming inconsistency inside API.md itself.** The `Failure` type comment lists
  `midair`, while the WS section and the code use the canonical `midair_printing`.
- **Internal docstring drift (ws.py).** The module docstring claims pongs are `{"pong":1}`; the
  implementation sends `{"type":"pong"}`.

## 6. Synthetic ≠ hardware (honest disclaimer)

Every printer, camera and AI endpoint in this suite is a mock:

- **SDCP** frames are synthesised per the Elegoo Centauri Carbon protocol. The tests prove our
  framing, handshake, ack-routing and history-parsing logic against that protocol model — not
  against real firmware timing, packet loss, partial/merged frames, or firmware quirks beyond the
  ones encoded in `app/printers/sdcp.py`.
- **CV analyzer tests are explicitly SYNTHETIC** (marked in `test_cv.py`): numpy frames exercise
  the detector maths (frozen hashing, growth rate, dispersion, lighting normalisation), not real
  print visuals. A real camera's noise, compression and lighting will produce different scores.
- **Area 12 confidence numbers are exact** (0.2625/obs etc.) only because CV signals and the clock
  are injected; a real deployment's `FailureTracker` trajectory will differ.
- **AI responses are canned JSON** from `MockOpenAIServer`; real model latency, non-determinism,
  refusals and malformed-JSON rates are not covered (the malformed-response handling is unit-tested,
  the *frequency* is not).
- **MJPEG/ffmpeg** run against a locally generated stream and the local ffmpeg binary; deploy-host
  ffmpeg builds/codecs may differ.
- **No real network, no real printer, no real time.** The suite validates decision logic,
  persistence, API contracts and failure-plumbing end to end; it cannot validate that a physical
  Centauri Carbon emits the telemetry cadence, pause latencies or frame content these mocks assume.

## 7. Files delivered

- `backend/pytest.ini` (exact required content)
- `backend/tests/conftest.py` (shared infrastructure)
- `backend/tests/test_policy.py`, `test_gcode.py`, `test_detection.py`, `test_cv.py`,
  `test_security.py`, `test_settings_store.py`, `test_retention.py`, `test_api.py`,
  `test_sdcp.py`, `test_camera.py`, `test_ai_client.py`, `test_e2e.py`
- `backend/tests/REPORT.md` (this report)
- Surgical fixes in `backend/app/`: `api/routers/auth.py`, `printers/sdcp.py` (×2),
  `monitoring/engine.py`, `main.py`, `camera.py` (×4) — all listed in §3.

## 8. Integration pass — findings resolution status

The §4/§5 findings were subsequently **fixed in `app/`** (the suite was updated to pin the
corrected behaviour). Status per finding:

**§4 backend bugs — all fixed:**

- `resolved_at` unreachable → `_resolve_recovered` now runs every tick from
  `_process_candidates` and checks the **raw** `FailureTracker.score(category)` (new accessor)
  against `RESOLVE_THRESHOLD`, independent of the 0.25 candidate cutoff. Resolved categories are
  popped from `active_failure_ids` so a recurrence creates a fresh row. Job end also closes out
  still-active failures. Pinned by `test_recovered_failure_resolved`.
- `camera_unavailable` not capability-gated → `FailureTracker.update` takes `camera_configured`;
  the engine passes `feed is not None`, so camera-less printers never score `camera_down`.
  Pinned by the job-lifecycle e2e test.
- `adapter.pause()` exception → `action.taken` hardcoded `True` → `_auto_pause` now tracks whether
  `adapter.pause()` actually returned (`sent` flag); exceptions record `taken: false`.
- `partial_growth` nesting → moved out of the `fg_area is not None` guard in `detection.py`
  (it only needs `growth_rate`).
- Recovered jobs stuck in `standby` → `_recover_job` sets `monitoring` (no camera) or `baseline`
  (camera) immediately.
- `ZCHANGE_RE` dead code → removed; the "a `; Z CHANGE` comment alone does nothing" behaviour is
  pinned by `test_z_change_comment_alone_does_not_increment` with an explanatory comment.
- `ai_stats` success-only → every failed attempt (including each retry) now records an `ok=0` row
  with the error text.
- Backpressure unreachable → replaced the semaphore-value check with a pre-semaphore `_waiting`
  waiter counter shed at `maxConcurrent * factor`. Pinned by the rewritten
  `test_backpressure_raises_when_queue_saturated` (queues 3 waiters on a saturated
  capacity-1 semaphore, sheds the 4th, then drains).
- `no_growth_extrusion_expected` / `early_job` never produced → both are now emitted: the derived
  signal from `no_growth` + gcode `expected_extruding` + printing state (makes `midair_printing`
  observable), and `early_job` for the first 300 s of a job (gives `first_layer` its designed
  0.2 boost).
- Unused `trigger` variable at engine.py:591 → removed; sensitivity now genuinely affects
  detection via `record_at = RECORD_THRESHOLD * (1 - 0.5*sensitivity)` (clamped 0.15..0.6).

**§5 contract mismatches — all resolved in favour of the documented (nested) shapes:**

- WS failure frame → engine broadcasts the **full `Failure` object** via the shared
  `failure_to_dict` serializer (`app/api/deps.py`, single source of truth with the REST routers):
  `{type:'failure', printerId, failure:{...}}`, on both insert and confidence-update paths.
- WS event frame → nested: `{type:'event', printerId, event:{at, type, message}}`; hub merge order
  fixed (`{**payload, "type": type_}`) so a payload `type` key can never clobber the discriminator.
- Control `pending?` → API.md corrected: backend returns `{ok, ack, message, verified}`; `pending`
  is a frontend-only optional field. All eight actions (incl. `speed|fans|temps|light`) documented.
- History `errorReason` → kept (additive); API.md history shape unchanged, noted here.
- `midair` vs `midair_printing` → API.md Failure type comment corrected.
- ws.py docstring drift → corrected (`{"type":"pong"}`); health frame now actually broadcast
  (~30 s cadence, only when clients are connected) from `main.py`'s status loop using the shared
  `build_health` (formerly `_full_health`).

### 8.1 Second-pass fixes (found by the integration test runs above)

- **Context-only signal accumulation (detection.py).** `telemetry_active`, `temp_ok`,
  `early_job` and `motion` describe *conditions*, not anomalies. Because any
  `reinforce > 0` skipped decay, every category carrying those weights accumulated
  without bound during a healthy print (e.g. clog reached the record threshold after 3
  observations of "printing + temp ok" and climbed toward 1.0 — it never decayed and
  never resolved). Fixed with `_CONTEXT_SIGNALS`: context signals may amplify a real
  anomaly but can never build a case on their own; a context-only observation now falls
  through to the decay branch, restoring the "decays when the print recovers" contract.
  `early_job` still does its intended job — boosting `first_layer` when genuine
  no-growth evidence exists early in a print.
- **Evidence column clobbered on confidence refresh (engine.py `_record_failure`).**
  The update path wrote `evidence = cand.to_dict()`, destroying the artifacts the
  async `_capture_evidence` task had just merged in (`images`, `video`). On real
  hardware every re-observation tick would silently drop the failure snapshot. Fixed:
  the update now reads the current evidence, merges the candidate dict over it, and
  writes back — artifacts survive refreshes.
- **Test hardening.** `test_camera_frozen_end_to_end` polled a stale row snapshot for
  the asynchronously-written `action`/`evidence` columns (it only passed when capture
  won the race against the next tick); it now re-queries the row inside the wait
  predicates. `test_stats_not_recorded_for_failures` was rewritten as
  `test_stats_recorded_for_failures` to pin the corrected failure-row behaviour
  (HTTP 500 is transient → two attempts → two `ok=0` rows).