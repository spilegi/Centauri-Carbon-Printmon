"""Per-printer autonomous monitoring worker.

Lifecycle (persists across application restarts via the jobs table):

    standby -> baseline -> monitoring <-> investigating -> response
                                  |                          |
                                  +------ job finished ------+

The worker never requires a browser. All loops are asyncio tasks owned by
the engine; disconnections, pauses and job changes are handled from
telemetry, not from UI events.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..ai.client import AIUnavailable, AIClient
from ..camera import CameraFeed, RollingBuffer, TimelapseRecorder
from ..db import Database, json_dumps
from ..logging_setup import get_component_logger, AuditLog
from ..monitoring.cv import CVAnalyzer, Calibration
from ..monitoring.detection import FailureTracker
from ..monitoring.evidence import EvidenceStore
from ..monitoring.gcode import GcodeSummary, parse_gcode_file
from ..monitoring.history import HistoryStore, gcode_md5
from ..monitoring.policy import (
    PauseContext,
    effective_mode,
    effective_pause_policy,
    effective_sensitivity,
    evaluate,
)
from ..printers.base import MachineState, PrintState, PrinterAdapter
from ..printers.registry import PrinterRecord, PrinterRegistry

log = get_component_logger("monitor")

MONITORING_STATES = ("standby", "baseline", "monitoring", "investigating", "response",
                     "degraded", "disabled")

# Confidence at which a candidate is recorded as a failure / triggers AI
RECORD_THRESHOLD = 0.45
RESOLVE_THRESHOLD = 0.12
AI_TRIGGER_CONFIDENCE = 0.35

BROADCAST: Callable[[str, dict], Awaitable[None]] | None = None


async def _broadcast(type_: str, payload: dict) -> None:
    if BROADCAST is not None:
        try:
            await BROADCAST(type_, payload)
        except Exception:  # pragma: no cover
            log.debug("broadcast failed", exc_info=True)


@dataclass
class GcodeContext:
    available: bool = False
    summary: GcodeSummary | None = None
    path: Any = None
    sync_quality: str = "none"   # good | approximate | none
    notes: list[str] = field(default_factory=list)
    md5: str | None = None


class PrinterWorker:
    """Independent monitoring worker for one printer."""

    def __init__(
        self,
        record: PrinterRecord,
        registry: PrinterRegistry,
        db: Database,
        settings_getter: Callable[[], Awaitable[dict]],
        monitoring_getter: Callable[[], Awaitable[dict]],
        ai_client: AIClient | None,
        evidence: EvidenceStore,
        history: HistoryStore,
        audit: AuditLog,
        media_dir: Any,
    ) -> None:
        self.record = record
        self.registry = registry
        self.db = db
        self._settings = settings_getter
        self._monitoring_cfg = monitoring_getter
        self._ai = ai_client
        self.evidence = evidence
        self.history = history
        self.audit = audit
        self._media_dir = media_dir

        self.state_name = "standby"
        self._task: asyncio.Task | None = None
        self._stopping = False

        self.feed: CameraFeed | None = None
        self.analyzer = CVAnalyzer(self._load_calibration())
        self.tracker = FailureTracker()
        self.rolling: RollingBuffer | None = None
        self.timelapse: TimelapseRecorder | None = None

        self.gcode = GcodeContext()
        self.current_job_id: str | None = None
        self.current_task_id: str | None = None
        self.current_filename: str | None = None
        self.job_started_at: float | None = None
        self.last_auto_pause_at: float | None = None
        self.pending_action: str | None = None
        self.active_failure_ids: dict[str, str] = {}   # category -> failure id
        self.latest_cv: dict | None = None
        self.latest_ai: dict | None = None
        self.ai_error: str | None = None
        # rate limiting for unscheduled AI ticks (see _ai_cooldown_ok)
        self._last_ai_tick_at: float = 0.0
        self._area0: float | None = None
        self._progress0: float | None = None
        self._area_per_pct: float | None = None
        self._last_progress: float | None = None
        self._last_progress_at: float = 0.0
        self._progress_rate_pct_s: float = 0.0
        self._post_clip_task: asyncio.Task | None = None
        self._baseline_frames_needed = 5

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        await self._setup_camera()
        await self._recover_job()
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name=f"monitor-{self.record.id}")

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        if self._post_clip_task and not self._post_clip_task.done():
            self._post_clip_task.cancel()
        if self.feed:
            await self.feed.stop()

    def _load_calibration(self) -> Calibration:
        cam = (self.record.settings.get("camera") or {})
        if cam.get("calibration"):
            try:
                return Calibration.from_dict(cam["calibration"])
            except Exception:
                pass
        return Calibration()

    async def _setup_camera(self) -> None:
        adapter = self.registry.adapter(self.record.id)
        url = None
        if adapter is not None:
            try:
                caps = await adapter.capabilities()
                if caps.video_stream:
                    url = await adapter.enable_video_stream(True)
            except Exception as exc:
                log.info("camera enable deferred for %s: %s", self.record.name, exc)
        if url is None and adapter is not None:
            url = getattr(adapter, "camera_url", None)
        if url:
            self.feed = CameraFeed(self.record.id, url)
            await self.feed.start()
            sys = await self._settings()
            storage = sys.get("storage", {})
            self.rolling = RollingBuffer(duration_s=float(storage.get("bufferS", 300)))
            if storage.get("timelapseEnabled", True):
                self.timelapse = TimelapseRecorder(
                    self._media_dir / self.record.id / "timelapse",
                )
            asyncio.create_task(self._consume_frames())

    async def _consume_frames(self) -> None:
        """Pump camera frames into the rolling buffer and timelapse recorder."""
        if self.feed is None:
            return
        q = self.feed.subscribe()
        try:
            while not self._stopping:
                frame = await q.get()
                if frame is None:
                    break
                ts = time.time()
                if self.rolling:
                    self.rolling.add(ts, frame)
                if self.timelapse and self.state_name in ("monitoring", "investigating", "response"):
                    self.timelapse.maybe_capture(ts, frame)
        except asyncio.CancelledError:
            pass
        finally:
            self.feed.unsubscribe(q)

    # ------------------------------------------------------------------ recovery
    async def _recover_job(self) -> None:
        """Resume monitoring for a job that was running when the app stopped."""
        row = await self.db.get_row(
            "SELECT id, filename, task_id, started_at FROM jobs "
            "WHERE printer_id = ? AND status = 'running' ORDER BY started_at DESC LIMIT 1",
            (self.record.id,),
        )
        if row is None:
            return
        adapter = self.registry.adapter(self.record.id)
        state = adapter.latest_state() if adapter else None
        printing = state is not None and state.print.state in (
            PrintState.PRINTING, PrintState.PAUSED, PrintState.PAUSING, PrintState.RESUMING)
        if printing:
            self.current_job_id = row["id"]
            self.current_task_id = row["task_id"]
            self.current_filename = row["filename"]
            self.job_started_at = row["started_at"]
            # resume the monitoring lifecycle: without a camera there is no
            # visual baseline to rebuild, so go straight to monitoring
            self._set_state("monitoring" if self.feed is None else "baseline")
            log.info("recovered running job %s on %s", row["id"], self.record.name)
            await self.audit.record(self.record.id, "recovery",
                                    f"resumed monitoring of job {row['id']} after restart")
        else:
            await self.db.execute(
                "UPDATE jobs SET status = 'interrupted', ended_at = ? WHERE id = ?",
                (time.time(), row["id"]))
            await self.db.commit()
            await self.audit.record(self.record.id, "recovery",
                                    f"job {row['id']} was not printing at startup; marked interrupted")

    # ------------------------------------------------------------------ main loop
    async def _run(self) -> None:
        cfg = await self._monitoring_cfg()
        monitor_interval = float(cfg.get("monitorIntervalS", 2.0))
        cv_interval = float(cfg.get("cvIntervalS", 5.0))
        ai_interval = float(cfg.get("aiIntervalS", 120.0))
        last_cv = 0.0
        last_ai = 0.0
        while not self._stopping:
            try:
                adapter = self.registry.adapter(self.record.id)
                state = adapter.latest_state() if adapter else None
                if adapter is not None and not adapter.connected and state is None:
                    self._set_state("standby")
                else:
                    await self._tick(state, adapter)
                    now = time.time()
                    if now - last_cv >= cv_interval:
                        last_cv = now
                        await self._cv_tick(state)
                    if self._ai and (await self._settings()).get("ai", {}).get("enabled", True):
                        if now - last_ai >= ai_interval:
                            last_ai = now
                            self._last_ai_tick_at = now
                            asyncio.create_task(self._ai_tick(state, scheduled=True))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("monitor tick failed for %s", self.record.name)
                self.ai_error = str(exc)
            await asyncio.sleep(monitor_interval)

    async def _tick(self, state, adapter) -> None:
        """Per telemetry tick: lifecycle transitions + detection + policy."""
        now = time.time()

        # -- job start detection -------------------------------------------------
        if state is not None and state.print.task_id and state.print.state in (
            PrintState.PRINTING, PrintState.PAUSED, PrintState.PAUSING,
            PrintState.RESUMING, PrintState.HOMING, PrintState.PREHEATING,
        ):
            if state.print.task_id != self.current_task_id:
                await self._on_job_start(state)
        elif state is not None and state.print.state == PrintState.IDLE and self.current_job_id:
            # job vanished from telemetry without a terminal state
            await self._on_job_end(state, "interrupted")

        # -- job completion -------------------------------------------------------
        if state is not None and self.current_job_id:
            if state.print.state == PrintState.COMPLETE:
                await self._on_job_end(state, "completed")
            elif state.print.state == PrintState.STOPPED:
                await self._on_job_end(state, "cancelled")
            elif state.print.state == PrintState.ERROR:
                await self._on_job_end(state, "failed")

        # -- camera/connectivity failures ------------------------------------------
        if self.current_job_id and adapter is not None:
            if not adapter.connected and now - (state.received_at if state else 0) > 60:
                await self._raise_candidate("connectivity", 0.9,
                                            "printer connection lost during print")

        # -- detection update ---------------------------------------------------------
        candidates = []
        if state is not None or self.current_job_id:
            expected_extruding = self._expected_extruding(state)
            candidates = self.tracker.update(
                state=state,
                cv=_cv_from_dict(self.latest_cv),
                ai=self.latest_ai if (self.latest_ai and now - self.latest_ai.get("at", 0) < 300) else None,
                camera_ok=bool(self.feed and self.feed.connected and self.feed.last_frame_at > now - 30),
                camera_configured=self.feed is not None,
                early_job=bool(self.job_started_at is not None and now - self.job_started_at < 300),
                expected_extruding=expected_extruding,
                job_id=self.current_job_id,
                gcode_available=self.gcode.available,
                now=now,
            )

        if self.current_job_id:
            await self._process_candidates(candidates, state, adapter, now)

        # -- state name maintenance ----------------------------------------------------
        if self.state_name == "baseline" and self.feed is None:
            # no camera: visual baseline is meaningless, monitor on telemetry only
            self._set_state("monitoring")
        if self.state_name == "monitoring" and any(
            c.confidence >= AI_TRIGGER_CONFIDENCE for c in candidates
        ):
            self._set_state("investigating")
        elif self.state_name == "investigating" and not any(
            c.confidence >= AI_TRIGGER_CONFIDENCE for c in candidates
        ):
            self._set_state("monitoring")
        if self.state_name == "monitoring" and self._ai and self.ai_error:
            self.ai_error = None

    # ------------------------------------------------------------------ job lifecycle
    async def _on_job_start(self, state) -> None:
        # close any lingering job
        if self.current_job_id:
            await self._on_job_end(state, "interrupted")
        self.current_job_id = uuid.uuid4().hex[:12]
        self.current_task_id = state.print.task_id
        self.current_filename = state.print.filename
        self.job_started_at = time.time()
        self.tracker.reset()
        self.active_failure_ids.clear()
        self.last_auto_pause_at = None
        self.gcode = GcodeContext()
        self._area0 = None
        self._progress0 = None
        self._area_per_pct = None
        self._last_progress = None
        self._last_progress_at = 0.0
        self._progress_rate_pct_s = 0.0
        self._set_state("baseline")
        self.analyzer.reset_baseline()
        if self.rolling:
            self.rolling.clear()
        if self.timelapse:
            self.timelapse.reset()
        await self.audit.record(self.record.id, "job_started",
                                f"print started: {state.print.filename} ({self.current_task_id})")
        await _broadcast("event", {"printerId": self.record.id,
                                   "event": {"at": self.job_started_at, "type": "job_started",
                                             "message": state.print.filename or ""}})
        # acquire gcode asynchronously
        asyncio.create_task(self._acquire_gcode())
        # record the job row
        await self.db.execute(
            "INSERT INTO jobs (id, printer_id, filename, task_id, status, started_at, meta) "
            "VALUES (?, ?, ?, ?, 'running', ?, ?)",
            (self.current_job_id, self.record.id, state.print.filename,
             state.print.task_id, self.job_started_at,
             json_dumps({"gcodeMd5": None})),
        )
        await self.db.commit()

    async def _on_job_end(self, state, status: str) -> None:
        job_id = self.current_job_id
        if job_id is None:
            return
        end = time.time()
        duration = end - (self.job_started_at or end)
        meta: dict[str, Any] = {"gcodeMd5": self.gcode.md5}
        layers = state.print.current_layer if state else None
        if self.gcode.summary:
            meta.update({
                "totalLayers": self.gcode.summary.total_layers,
                "totalExtrusionMm": round(self.gcode.summary.total_extrusion_mm, 1),
                "syncQuality": self.gcode.sync_quality,
            })
        filament_m = None
        if self.gcode.summary and self.gcode.summary.total_extrusion_mm:
            filament_m = round(self.gcode.summary.filament_length_m, 2)
        await self.db.execute(
            "UPDATE jobs SET status = ?, ended_at = ?, duration_s = ?, layers = ?, "
            "filament_estimate_m = ?, filament_measured = ?, meta = ? WHERE id = ?",
            (status, end, duration, layers, filament_m, 1 if filament_m else 0,
             json_dumps(meta), job_id),
        )
        # timelapse assembly
        if self.timelapse and self.timelapse.frame_count() > 0:
            out = self._media_dir / self.record.id / "jobs" / job_id / "timelapse.mp4"
            ok = await asyncio.to_thread(self.timelapse.assemble, out)
            if ok:
                await self.db.execute(
                    "UPDATE jobs SET timelapse_path = ? WHERE id = ?",
                    (f"/media/{self.record.id}/jobs/{job_id}/timelapse.mp4", job_id))
        await self.db.commit()

        # baseline from successful prints
        if status == "completed" and self.feed:
            frame = self.feed.snapshot()
            if frame:
                try:
                    await self.history.save_baseline(self.record.id, frame, job_id)
                except Exception:
                    log.debug("baseline save failed", exc_info=True)

        # object recognition note
        if self.gcode.md5:
            prev = await self.history.find_previous_jobs_by_md5(None, self.gcode.md5,
                                                                exclude_job_id=job_id)
            if prev:
                await self.audit.record(
                    self.record.id, "object_recognized",
                    f"{self.current_filename} matches previously printed object(s): "
                    + ", ".join(p["filename"] or "?" for p in prev[:3]))

        await self.audit.record(self.record.id, "job_finished",
                                f"job {job_id} {status} after {duration / 60:.1f} min")
        await _broadcast("event", {"printerId": self.record.id,
                                   "event": {"at": end, "type": "job_finished",
                                             "message": f"{status}"}})
        # close out any failures still marked active: the job is over
        closed = False
        for category, fid in list(self.active_failure_ids.items()):
            row = await self.db.get_row(
                "SELECT resolved_at FROM failures WHERE id = ?", (fid,))
            if row and row["resolved_at"] is None:
                await self.db.execute(
                    "UPDATE failures SET resolved_at = ? WHERE id = ?", (end, fid))
                closed = True
        if closed:
            await self.db.commit()
        self.current_job_id = None
        self.current_task_id = None
        self.current_filename = None
        self.job_started_at = None
        self._set_state("standby")
        self.tracker.reset()
        self.active_failure_ids.clear()

    # ------------------------------------------------------------------ gcode
    async def _acquire_gcode(self) -> None:
        adapter = self.registry.adapter(self.record.id)
        filename = self.current_filename
        if adapter is None or not filename:
            self.gcode.notes.append("no filename reported by printer")
            return
        try:
            caps = await adapter.capabilities()
            if not caps.file_transfer:
                self.gcode.notes.append("printer does not advertise file transfer")
                return
            path_variants = [f"/local/{filename}", filename, f"/local/{filename.lstrip('/')}"]
            data = None
            for v in path_variants:
                try:
                    data = await adapter.download_file(v)
                    break
                except Exception:
                    continue
            if data is None:
                self.gcode.notes.append("gcode file not downloadable from printer")
                return
            job_dir = self._media_dir / self.record.id / "gcode"
            job_dir.mkdir(parents=True, exist_ok=True)
            local = job_dir / f"{self.current_job_id}.gcode"
            local.write_bytes(data)
            self.gcode.md5 = gcode_md5(data)
            summary = await asyncio.to_thread(parse_gcode_file, local)
            self.gcode.summary = summary
            self.gcode.path = local
            self.gcode.available = summary.total_layers > 0
            self.gcode.sync_quality = "approximate" if self.gcode.available else "none"
            if not self.gcode.available:
                self.gcode.notes.append("parsed file contains no layer information")
            await self.db.execute(
                "UPDATE jobs SET meta = ? WHERE id = ?",
                (json_dumps({"gcodeMd5": self.gcode.md5,
                             "totalLayers": summary.total_layers,
                             "totalExtrusionMm": round(summary.total_extrusion_mm, 1),
                             "syncQuality": self.gcode.sync_quality}),
                 self.current_job_id),
            )
            await self.db.commit()
            log.info("gcode parsed for %s: %d layers", self.record.name, summary.total_layers)
        except Exception as exc:
            self.gcode.notes.append(f"gcode acquisition failed: {exc}")
            log.info("gcode acquisition failed for %s: %s", self.record.name, exc)

    def _expected_extruding(self, state) -> bool | None:
        """From gcode expectations: is the current segment extrusion-heavy?"""
        if not self.gcode.available or state is None:
            return None
        layer = state.print.current_layer
        if layer is None or not self.gcode.summary:
            return None
        for ls in self.gcode.summary.layers:
            if ls.index == layer:
                total = ls.extrusion_mm + ls.travel_mm
                return total > 0 and ls.extrusion_mm / total > 0.3
        return None

    def gcode_status(self) -> dict:
        s = self.gcode
        expected_layer = None
        if s.available and s.summary:
            pct = None
            adapter = self.registry.adapter(self.record.id)
            state = adapter.latest_state() if adapter else None
            if state and state.print.progress_pct is not None:
                pct = state.print.progress_pct
            elif state and state.print.current_layer and state.print.total_layers:
                pct = 100.0 * state.print.current_layer / state.print.total_layers
            if pct is not None:
                expected_layer = s.summary.layer_at_progress(pct)
        return {
            "available": s.available,
            "filename": self.current_filename,
            "totalLayers": s.summary.total_layers if s.summary else None,
            "currentLayerExpected": expected_layer,
            "syncQuality": s.sync_quality,
            "notes": s.notes,
        }

    # ------------------------------------------------------------------ CV
    async def _cv_tick(self, state) -> None:
        if self.feed is None:
            return
        frame = self.feed.snapshot()
        if frame is None:
            return
        try:
            import cv2
            import numpy as np

            img = cv2.imdecode(np.frombuffer(frame, np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                return
        except Exception:
            return

        if self.state_name == "baseline":
            ready = self.analyzer.add_baseline_frame(img)
            if ready:
                self._set_state("monitoring")
                await self.audit.record(self.record.id, "baseline_ready",
                                        "visual baseline established")
            return

        expected_rate = self._expected_area_rate(state)
        assessment = self.analyzer.analyze(img, state, expected_growth_per_s=expected_rate)
        self.latest_cv = assessment.to_dict()

        # progress-correlated growth calibration
        if state and state.print.progress_pct is not None and assessment.fg_area is not None:
            now_ts = time.time()
            if self._area0 is None:
                self._area0 = assessment.fg_area
                self._progress0 = state.print.progress_pct
            elif self._area_per_pct is None:
                dp = state.print.progress_pct - (self._progress0 or 0)
                if dp > 1.0:
                    self._area_per_pct = max(0.0, (assessment.fg_area - self._area0)) / dp
            # track recent progress rate for expected-growth conversion
            if self._last_progress is not None and now_ts > self._last_progress_at:
                dt = now_ts - self._last_progress_at
                dp = state.print.progress_pct - self._last_progress
                if dt > 0 and dp > 0:
                    self._progress_rate_pct_s = dp / dt
            self._last_progress = state.print.progress_pct
            self._last_progress_at = now_ts

        # event-driven AI on hard anomalies. Only meaningful while a job is
        # running (an idle camera is legitimately static), and rate-limited:
        # a persistently frozen scene must not queue a request every CV tick.
        job_active = bool(state and state.print.state in (
            PrintState.PRINTING, PrintState.PAUSED, PrintState.PAUSING,
            PrintState.RESUMING))
        if (job_active and self._ai
                and (assessment.frozen
                     or assessment.signals.get("dispersed", 0) > 0.5)
                and self._ai_cooldown_ok(60.0)):
            asyncio.create_task(self._ai_tick(state, scheduled=False))

    def _expected_area_rate(self, state) -> float | None:
        """Expected foreground-area growth in px^2/s for the current print pace.

        Converts the calibrated per-progress-percent area coefficient into a
        per-second rate using the recently observed progress rate. Returns None
        until calibration exists; callers must treat None as "no expectation".
        """
        if not state or state.print.progress_pct is None:
            return None
        if self._area_per_pct is None or self._progress_rate_pct_s <= 0:
            return None
        return self._area_per_pct * self._progress_rate_pct_s

    # ------------------------------------------------------------------ detection & candidates
    async def _raise_candidate(self, category: str, confidence: float, explanation: str) -> None:
        """Inject a telemetry-driven candidate (connectivity etc.) into the tracker."""
        self.tracker.inject(category, confidence, explanation)

    async def _process_candidates(self, candidates, state, adapter, now: float) -> None:
        gcfg = await self._monitoring_cfg()
        printer_settings = self.record.settings or {}
        for cand in candidates:
            mode = effective_mode(cand.category, printer_settings, gcfg)
            sensitivity = effective_sensitivity(cand.category, printer_settings, gcfg)
            # more sensitive categories record failures earlier (lower bar)
            record_at = min(0.6, max(0.15, RECORD_THRESHOLD * (1.0 - 0.5 * sensitivity)))

            # record/update failure row
            if cand.confidence >= record_at and mode != "disabled":
                await self._record_failure(cand, mode, state, adapter, now)

            # event-driven AI investigation
            if (
                self._ai
                and cand.confidence >= AI_TRIGGER_CONFIDENCE
                and (self.latest_ai is None
                     or now - self.latest_ai.get("at", 0) > 30
                     or self.latest_ai.get("category") != cand.category)
                and self._ai_cooldown_ok(30.0)
            ):
                asyncio.create_task(self._ai_tick(state, scheduled=False, hint=cand.category))

            # automated pause
            pause_cfg = effective_pause_policy(printer_settings, gcfg)
            if mode == "auto_pause" and cand.confidence >= pause_cfg.get(
                "minConfidence", 0.75) and self.pending_action is None:
                ctx = PauseContext(
                    category=cand.category,
                    mode=mode,
                    printing=bool(state and state.print.state == PrintState.PRINTING),
                    print_state=state.print.state if state else "unknown",
                    evidence_age_s=now - cand.last_seen,
                    observations=cand.observations,
                    confidence=cand.confidence,
                    last_auto_pause_at=self.last_auto_pause_at,
                    job_id_at_detection=cand.job_id,
                    current_job_id=self.current_job_id,
                    pending_action=self.pending_action is not None,
                    min_confidence=float(pause_cfg.get("minConfidence", 0.75)),
                    confirm_observations=int(pause_cfg.get("confirmObservations", 3)),
                    cooldown_s=float(pause_cfg.get("cooldownS", 180)),
                    now=now,
                )
                decision = evaluate(ctx)
                if decision.allow:
                    await self._auto_pause(cand, decision, state, adapter, now)
                else:
                    log.debug("auto-pause blocked for %s: %s", cand.category, decision.reasons)

        # resolve failures whose score decayed below the threshold
        await self._resolve_recovered(now)

    async def _record_failure(self, cand, mode: str, state, adapter, now: float) -> None:
        from ..api.deps import failure_to_dict

        existing = self.active_failure_ids.get(cand.category)
        if existing:
            # merge, never replace: the evidence column also carries artifacts
            # captured asynchronously (images, video clip) which a blind
            # overwrite would destroy on every confidence refresh
            row = await self.db.get_row(
                "SELECT evidence FROM failures WHERE id = ?", (existing,))
            base = json_loads_dict(row["evidence"] if row else None)
            base.update(cand.to_dict())
            await self.db.execute(
                "UPDATE failures SET confidence = ?, explanation = ?, evidence = ? WHERE id = ?",
                (cand.confidence, cand.explanation, json_dumps(base), existing),
            )
            await self.db.commit()
            row = await self.db.get_row("SELECT * FROM failures WHERE id = ?", (existing,))
            if row is not None:
                await _broadcast("failure", {"printerId": self.record.id,
                                             "failure": failure_to_dict(row)})
            return
        fid = uuid.uuid4().hex[:12]
        self.active_failure_ids[cand.category] = fid
        ev: dict[str, Any] = {"images": [], "video": None}
        await self.db.execute(
            "INSERT INTO failures (id, printer_id, job_id, category, mode, detected_at, "
            "confidence, explanation, evidence, action) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (fid, self.record.id, self.current_job_id, cand.category, mode, now,
             cand.confidence, cand.explanation, json_dumps(ev), None),
        )
        await self.db.commit()
        # capture evidence asynchronously (images + pre-clip)
        asyncio.create_task(self._capture_evidence(fid, cand, state))
        await self.audit.record(self.record.id, "failure_detected",
                                f"{cand.category} confidence={cand.confidence:.2f} mode={mode}")
        row = await self.db.get_row("SELECT * FROM failures WHERE id = ?", (fid,))
        if row is not None:
            await _broadcast("failure", {"printerId": self.record.id,
                                         "failure": failure_to_dict(row)})

    async def _capture_evidence(self, fid: str, cand, state) -> None:
        try:
            ev = await self.evidence.capture_failure(
                self.record.id, fid, cand.category, self.feed, self.analyzer, state,
                self.rolling, cand.last_seen,
            )
            # merge with existing evidence
            row = await self.db.get_row("SELECT evidence FROM failures WHERE id = ?", (fid,))
            base = json_loads_dict(row["evidence"] if row else None)
            base.update({k: v for k, v in ev.items() if v})
            await self.db.execute(
                "UPDATE failures SET evidence = ? WHERE id = ?", (json_dumps(base), fid))
            await self.db.commit()
            # post-clip capture
            if self.feed:
                self._post_clip_task = asyncio.create_task(self._post_clip(fid))
        except Exception:
            log.debug("evidence capture failed", exc_info=True)

    async def _post_clip(self, fid: str) -> None:
        try:
            if self.feed is None:
                return
            url = await self.evidence.capture_post_clip(self.record.id, fid, self.feed)
            if url:
                row = await self.db.get_row("SELECT evidence FROM failures WHERE id = ?", (fid,))
                ev = json_loads_dict(row["evidence"] if row else None)
                ev["video"] = url
                await self.db.execute(
                    "UPDATE failures SET evidence = ? WHERE id = ?", (json_dumps(ev), fid))
                await self.db.commit()
        except Exception:
            log.debug("post clip failed", exc_info=True)

    async def _resolve_recovered(self, now: float) -> None:
        """Mark active failures resolved once their tracker score decays.

        Checks every active category against the raw tracker score — the
        candidate list only contains scores >= 0.25, so comparing candidate
        confidence against RESOLVE_THRESHOLD (0.12) would never fire.
        """
        for category, fid in list(self.active_failure_ids.items()):
            if self.tracker.score(category) >= RESOLVE_THRESHOLD:
                continue
            row = await self.db.get_row(
                "SELECT resolved_at FROM failures WHERE id = ?", (fid,))
            if row and row["resolved_at"] is None:
                await self.db.execute(
                    "UPDATE failures SET resolved_at = ? WHERE id = ?", (now, fid))
                await self.db.commit()
                self.active_failure_ids.pop(category, None)
                await self.audit.record(self.record.id, "failure_resolved",
                                        f"{category} recovered")

    # ------------------------------------------------------------------ auto pause
    async def _auto_pause(self, cand, decision, state, adapter, now: float) -> None:
        if adapter is None:
            return
        self.pending_action = "pause"
        self._set_state("response")
        await self.audit.record(self.record.id, "auto_pause",
                                f"pausing for {cand.category} (confidence {cand.confidence:.2f})")
        result = {"ok": False, "message": "not sent"}
        sent = False
        try:
            result = await adapter.pause()
            sent = True
        except Exception as exc:
            result = {"ok": False, "message": str(exc)}
        # verify via telemetry
        verified = await self._verify_paused(result.get("ok", False))
        self.pending_action = None
        self.last_auto_pause_at = now
        action = {
            "taken": sent,
            "verified": verified,
            "reason": "; ".join(decision.reasons) or "policy authorized",
            "ack": result.get("ack"),
            "message": result.get("message"),
        }
        # attach to the active failure row(s) for this category
        fid = self.active_failure_ids.get(cand.category)
        if fid:
            await self.db.execute(
                "UPDATE failures SET action = ?, mode = 'auto_pause' WHERE id = ?",
                (json_dumps(action), fid))
            await self.db.commit()
        status = "verified paused" if verified else f"pause sent but not verified ({result.get('message')})"
        await self.audit.record(self.record.id, "auto_pause_result",
                                f"{cand.category}: {status}")
        await _broadcast("event", {"printerId": self.record.id,
                                   "event": {"at": now, "type": "auto_pause",
                                             "message": f"{cand.category}: {status}"}})
        self._set_state("monitoring")

    async def _verify_paused(self, ack_ok: bool) -> bool | None:
        """Wait for telemetry to confirm the paused state. None = inconclusive."""
        if not ack_ok:
            return False
        cfg = await self._monitoring_cfg()
        timeout = float(effective_pause_policy(self.record.settings or {}, cfg)
                        .get("verifyTimeoutS", 30))
        deadline = time.time() + timeout
        while time.time() < deadline:
            adapter = self.registry.adapter(self.record.id)
            state = adapter.latest_state() if adapter else None
            if state is not None:
                if state.print.state in (PrintState.PAUSED, PrintState.PAUSING):
                    return True
                if state.print.state in (PrintState.PRINTING, PrintState.RESUMING):
                    return False  # still printing: pause did not take effect
            await asyncio.sleep(1.0)
        return None  # timed out: report actual status rather than guessing

    # ------------------------------------------------------------------ AI
    def _ai_cooldown_ok(self, min_gap_s: float) -> bool:
        """Rate-limit unscheduled AI ticks; a True result consumes the window.

        Without this, a persistently frozen camera (or a run of failing
        assessments, which never populate latest_ai) would spawn a request on
        every CV/candidate tick and permanently saturate the AI queue.
        """
        now = time.time()
        if now - self._last_ai_tick_at < min_gap_s:
            return False
        self._last_ai_tick_at = now
        return True

    async def _ai_tick(self, state, scheduled: bool, hint: str | None = None) -> None:
        if self._ai is None:
            return
        cfg = await self._settings()
        ai_cfg = cfg.get("ai", {})
        if not ai_cfg.get("enabled") or not ai_cfg.get("endpoint"):
            return
        try:
            from ..ai.prompts import build_assessment_messages

            frame = self.feed.snapshot() if self.feed else None
            frame_b64 = None
            history_b64: list[str] = []
            if frame:
                import base64

                frame_b64 = base64.b64encode(frame).decode()
                # one historical frame for comparison when available
                if self.rolling:
                    clip = self.rolling.clip(max_duration_s=1.0)
                    older = [f for f in self.rolling.clip()
                             if frame_b64 and len(clip) and f[0] < (clip[-1][0] - 60)]
                    if older:
                        history_b64 = [base64.b64encode(older[-1][1]).decode()]
            telemetry = {
                "print": state.print.state if state else None,
                "layer": state.print.current_layer if state else None,
                "totalLayers": state.print.total_layers if state else None,
                "progressPct": state.print.progress_pct if state else None,
                "nozzle": state.temps.nozzle if state else None,
                "bed": state.temps.bed if state else None,
                "elapsedS": state.print.elapsed_s if state else None,
            }
            messages = build_assessment_messages(
                frame_b64=frame_b64,
                history_frames_b64=history_b64,
                telemetry=telemetry,
                cv=self.latest_cv,
                gcode=self.gcode_status() if self.gcode.available else None,
                category_hint=hint,
                system_prompt=ai_cfg.get("systemPrompt") or "",
            )
            model = (self.record.settings.get("ai") or {}).get("model") or None
            result = await self._ai.assess(messages, model=model)
            self.latest_ai = result
            self.ai_error = None
            await _broadcast("ai", {"printerId": self.record.id, "ai": result})
        except AIUnavailable as exc:
            self.ai_error = str(exc)
            log.info("AI assessment unavailable for %s: %s", self.record.name, exc)
        except Exception as exc:
            self.ai_error = str(exc)
            log.debug("AI tick failed", exc_info=True)

    # ------------------------------------------------------------------ helpers
    def _set_state(self, state: str) -> None:
        if self.state_name != state:
            log.info("%s monitoring state: %s -> %s", self.record.name, self.state_name, state)
            self.state_name = state
            asyncio.create_task(_broadcast("monitor_state",
                                           {"printerId": self.record.id, "state": state}))

    def degraded_reasons(self) -> list[str]:
        out = []
        adapter = self.registry.adapter(self.record.id)
        if adapter is None or not adapter.connected:
            out.append("printer")
        if self.feed is None or not self.feed.connected:
            out.append("camera")
        if self.ai_error:
            out.append("ai")
        return out

    def status_summary(self) -> dict:
        return {
            "state": self.state_name,
            "activeFailure": None,
            "confidence": None,
            "gcode": self.gcode_status(),
            "aiError": self.ai_error,
        }


def json_loads_dict(raw) -> dict:
    from ..db import json_loads

    return json_loads(raw, {}) or {}


def _cv_from_dict(d: dict | None):
    from ..monitoring.cv import CVAssessment

    if not d:
        return None
    a = CVAssessment(at=d.get("at", 0.0))
    a.signals = d.get("signals", {})
    a.growth_rate = d.get("growthRate")
    a.motion = d.get("motion")
    a.frozen = d.get("frozen", False)
    a.lighting_shift = d.get("lightingShift", False)
    a.fg_area = d.get("fgArea")
    a.fg_bbox = d.get("fgBbox")
    a.notes = d.get("notes", [])
    return a


class MonitoringEngine:
    """Owns all per-printer workers."""

    def __init__(
        self,
        registry: PrinterRegistry,
        db: Database,
        settings_getter,
        monitoring_getter,
        ai_client: AIClient | None,
        evidence: EvidenceStore,
        history: HistoryStore,
        audit: AuditLog,
        media_dir,
        cameras: dict | None = None,
    ) -> None:
        self.registry = registry
        self._workers: dict[str, PrinterWorker] = {}
        self._db = db
        self._settings = settings_getter
        self._monitoring = monitoring_getter
        self._ai = ai_client
        self.evidence = evidence
        self.history = history
        self.audit = audit
        self._media_dir = media_dir
        # shared printer_id -> CameraFeed registry (app.state.cameras); the
        # HTTP snapshot/stream endpoints, health counters and assistant read
        # from it.
        self._cameras = cameras

    def worker(self, printer_id: str) -> PrinterWorker | None:
        return self._workers.get(printer_id)

    async def start_printer(self, printer_id: str) -> None:
        rec = self.registry.get(printer_id)
        if rec is None:
            return
        if printer_id in self._workers:
            return
        worker = PrinterWorker(
            rec, self.registry, self._db, self._settings, self._monitoring,
            self._ai, self.evidence, self.history, self.audit, self._media_dir,
        )
        self._workers[printer_id] = worker
        await worker.start()
        if self._cameras is not None and worker.feed is not None:
            self._cameras[printer_id] = worker.feed

    async def stop_printer(self, printer_id: str) -> None:
        worker = self._workers.pop(printer_id, None)
        if worker:
            await worker.stop()
        if self._cameras is not None:
            self._cameras.pop(printer_id, None)

    async def start_all(self) -> None:
        for rec in self.registry.list():
            await self.start_printer(rec.id)

    async def stop_all(self) -> None:
        for printer_id, worker in list(self._workers.items()):
            await worker.stop()
            if self._cameras is not None:
                self._cameras.pop(printer_id, None)
        self._workers.clear()

    async def apply_settings_change(self, printer_id: str) -> None:
        """Restart a worker after its settings changed (e.g. camera calibration)."""
        worker = self._workers.get(printer_id)
        if worker is None:
            return
        rec = worker.record
        await worker.stop()
        new_worker = PrinterWorker(
            rec, self.registry, self._db, self._settings, self._monitoring,
            self._ai, self.evidence, self.history, self.audit, self._media_dir,
        )
        self._workers[printer_id] = new_worker
        await new_worker.start()
        if self._cameras is not None:
            self._cameras.pop(printer_id, None)
            if new_worker.feed is not None:
                self._cameras[printer_id] = new_worker.feed