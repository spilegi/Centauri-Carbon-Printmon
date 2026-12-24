# PrintGuard V1 — Known Limitations

Honest list of what V1 does **not** do, what is approximate, and what still
requires validation on real hardware. Everything here is a deliberate scope
decision or a documented risk — none of it is a silent gap.

## Design exclusions (by requirement, not by oversight)

1. **No notifications.** No email, push, Telegram, Home Assistant, or webhooks
   in V1. All state is visible in the dashboard and via the API/WS.
2. **No auto-resume and no auto-cancel.** PrintGuard may only *pause*. After a
   verified auto-pause a human decides to resume, adjust, or cancel.
3. **No firmware modifications.** Everything runs against stock SDCP; the
   adapter never sends unconfirmed commands.
4. **No neural-network training.** "Learning" is heuristic: visual baselines,
   G-code-hash object recognition, sensitivity/feedback statistics.
5. **Single admin user.** No accounts, roles, or API tokens beyond sessions.
6. **No GPU requirement** — and no GPU path. CV and (optional) AI are CPU or
   network bound.

## Detection limitations

7. **`layer_shift` and `warping` are UNOBSERVABLE in V1.** Without calibrated
   printer geometry (mm→px mapping of the whole bed) neither can be proven from
   CV alone. They may be raised by AI/telemetry hints but never auto-pause on
   vision evidence alone.
8. **CV thresholds are synthetically tuned.** The frozen-frame, spaghetti,
   growth and background-subtraction parameters were validated against
   synthetic frames and unit scenarios, not against a real Centauri Carbon
   camera. Expect to adjust sensitivity per installation (that is what the
   per-category sensitivity and calibration UI are for).
9. **Filament length is estimated.** `GcodeSummary.filament_length_m` assumes
   constant 1.75 mm diameter; it is flagged `estimated` everywhere it appears
   (`filamentMeasured: false`). Measured values appear only when telemetry
   provides them.
10. **"Time saved" is a rough bound.** Computed as detection→resolution window
    for auto-paused failures (capped at 300 s when unresolved). It is an
    estimate and is flagged as such.
11. **Progress % ≠ line number.** The G-code model compares *expected
    extrusion fraction* against telemetry progress; it never assumes the
    dashboard percentage maps to a G-code line. When the G-code file is
    unavailable, monitoring degrades gracefully (no expected-progress model,
    telemetry + CV only) and reports `gcode` in `degraded[]`.
12. **Baseline phase.** For the first moments of a new job (and without a
    successful-print baseline for that object) detection is more conservative;
    run one good print per object to seed the visual baseline.
13. **AI is advisory and bounded.** Under load, assessments are dropped rather
    than queued indefinitely; AI never blocks telemetry or CV, and never single-
    handedly triggers a pause (corroboration adds at most `0.2 × confidence`).

## Platform limitations

14. **SDCP is reverse-engineered.** Field names (including the firmware's own
    typos), status codes and the 5-WS-client limit come from community
    documentation and field notes. A firmware update can change any of them;
    the parser defaults defensively but new quirks will need adapter work.
15. **One WS connection per printer** (plus the firmware's ~5-client ceiling
    shared with any other SDCP tools you run). The dashboard fans out through
    PrintGuard's own hub, so many browser tabs are fine.
16. **Camera slot leak on some firmware.** Streams may take a minute (or a
    printer power cycle) to become available again after an unclean shutdown.
    PrintGuard uses one shared upstream connection per printer to minimize this.
17. **File upload quirks.** 1 MiB chunked multipart over port 80; some firmware
    rejects uploads while printing.
18. **SQLite, single instance.** WAL mode, one writer. Fine for one PrintGuard
    host; not designed for multi-node or federation.
19. **Time-lapse is frame-captured**, not video-synced; export happens via
    ffmpeg on job end.
20. **Bundle size.** The production JS bundle is ~689 kB (197 kB gz), mostly
    recharts. Acceptable for a LAN tool; code-splitting is a future optimization.

## What synthetic tests do NOT prove

The pytest suite (policy gates, G-code parser, CV on synthetic frames, mock
SDCP/MJPEG/OpenAI servers, full API via `create_app`) proves the *logic* is
correct. It does **not** prove:

- real firmware accepts our command sequence under all states,
- real camera frames match our synthetic assumptions,
- real AI endpoints behave like the mock,
- timing/latency characteristics under a real print.

That is what the checklist below is for.

---

# Hardware Validation Checklist

Run through this on the real printer before trusting auto-pause in production.
Check each box only with the actual hardware; note firmware version and
results. Suggested order: connectivity → controls → detection → reliability.

## A. Connectivity & telemetry

- [ ] **A1 Discovery/registration**: add the printer by IP; status shows
      `connected: true`; `lastTelemetryAt` advances every few seconds.
- [ ] **A2 Idle push-death fallback**: leave the printer idle 10+ minutes;
      confirm telemetry keeps updating (Cmd-0 poll fallback works when Cmd 512
      pushes die).
- [ ] **A3 Status codes**: start → `printing`; pause (printer button) →
      `paused`; complete a short print → `complete`; trigger an error (e.g.
      runout) → `error` with the right error number/reason.
- [ ] **A4 WS client ceiling**: with the Elegoo phone app *and* PrintGuard
      connected simultaneously, verify both stay connected for 30 minutes.
- [ ] **A5 Network loss**: unplug LAN mid-print → `connectivity` category
      raises, monitoring degrades; replug → adapter reconnects, state resyncs,
      no duplicate job rows.

## B. Controls

- [ ] **B1 Pause/resume/stop via UI**: each returns `{ok, ack: 0,
      verified: true}` within ~20 s and telemetry agrees.
- [ ] **B2 Start from file list**: upload a small G-code, start it from the
      printer page, job row appears with correct filename/task id.
- [ ] **B3 Parameter control**: speed %, part/aux/chamber fan, nozzle/bed
      temps, light — each visibly reflected in telemetry within a minute.
- [ ] **B4 File delete/upload**: delete a test file; upload a second copy;
      both reflected in the file list.

## C. Camera & recording

- [ ] **C1 Live stream**: dashboard MJPEG renders for 30+ minutes without
      freezing; snapshot endpoint returns a current JPEG.
- [ ] **C2 Slot recovery**: kill PrintGuard mid-stream, restart; camera
      recovers (note how long it takes on your firmware).
- [ ] **C3 Rolling buffer**: induce a failure; the evidence clip contains
      frames from *before* detection.
- [ ] **C4 Time-lapse**: complete a print; time-lapse frames exist and export
      plays back.
- [ ] **C5 Retention**: set `videoRetentionS` to 60 and `maxStorageMb` low;
      verify old clips are deleted and job dirs are evicted with `pruned`
      marked; restore values afterwards.

## D. Detection (the point of the project)

- [ ] **D1 Silent extrusion — clog**: start a print with a partially clogged
      nozzle (or load filament then extrude at low temp). Expect
      `extrusion_failure`/`clog` detection with evidence video, and — with the
      category set to `auto_pause` — a verified pause.
- [ ] **D2 Spaghetti**: induce a first-layer failure or head crash; expect
      `spaghetti` detection (and auto-pause if enabled).
- [ ] **D3 First layer**: deliberately bad first layer (low adhesion); expect
      `first_layer`.
- [ ] **D4 Detachment**: corner lift on a tall thin print; expect `detachment`.
- [ ] **D5 No progress**: printer moving but bed state unchanged (e.g. pause
      via G-code/M601-style stall if your slicer supports it, or a very slow
      section); expect `no_progress` after the confirm window.
- [ ] **D6 Camera frozen**: block the lens or pull the USB/Wi-Fi camera;
      expect `camera_frozen`; restore → resolves.
- [ ] **D7 Camera unavailable**: power the camera off; expect
      `camera_unavailable` + `degraded` includes camera; power on → recovers.
- [ ] **D8 Temperature**: disable the hotend fan or set an unreachable target;
      expect `temperature` category behavior.
- [ ] **D9 Hysteresis**: watch a borderline failure cross the record threshold
      and later the resolve threshold — no flapping rows.
- [ ] **D10 Cooldown**: two failures within the cooldown window produce one
      auto-pause, not two.
- [ ] **D11 Job change**: start a new print right after an auto-pause; verify
      the policy resets (no stale cooldown/job-change blocks).
- [ ] **D12 Feedback loop**: mark several detections 👍/👎; verify feedback
      stats update and precision becomes visible per category.

## E. AI

- [ ] **E1 Endpoint test**: Settings → AI → Test passes connectivity, model
      discovery, and the vision round-trip on your chosen model.
- [ ] **E2 Structured assessments**: with AI enabled, assessments arrive on
      schedule and on events; stats page shows latency/tokens; malformed
      responses are repaired or marked degraded — never crash the engine.
- [ ] **E3 AI down**: stop the AI endpoint mid-print; engine keeps running
      (telemetry + CV), health shows AI degraded, restart endpoint → recovers.
- [ ] **E4 Corroboration**: with a borderline CV/telemetry failure, verify AI
      confidence raises combined confidence across the pause threshold.
- [ ] **E5 Assistant**: chat asks about the current print; answers reference
      real telemetry; read-only (no controls from chat).

## F. Reliability & operations

- [ ] **F1 Restart recovery**: restart PrintGuard mid-print; job row resumes,
      camera reconnects, monitoring state returns to `monitoring` (or
      `baseline`), no duplicate failures.
- [ ] **F2 Printer reboot mid-print**: reboot the printer; adapter reconnects,
      state resyncs, job continuity preserved.
- [ ] **F3 Graceful shutdown**: `systemctl stop` completes < 30 s, logs
      "stopped cleanly", no WAL corruption (`PRAGMA integrity_check` ok).
- [ ] **F4 24-hour soak**: run a long print; watch memory (no growth), disk
      (retention works), WS client count stable, log volume sane.
- [ ] **F5 Two printers** (if applicable): independent workers, cameras,
      failures and auto-pause; one offline does not affect the other.
- [ ] **F6 Backup/restore**: `deploy/upgrade.sh` backup restores cleanly into
      a fresh install.

## Suggested sign-off

Auto-pause is production-ready for a category when: D-scenario for it passes,
feedback precision is ≥ 80% over ≥ 5 real detections, and F1–F4 are green.