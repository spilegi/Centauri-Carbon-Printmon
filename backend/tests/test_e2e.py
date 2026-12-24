"""Area 12: end-to-end failure scenarios through the real monitoring engine.

These tests drive the production code path end to end:

    MockAdapter telemetry -> PrinterWorker._tick -> FailureTracker.update
    -> policy.evaluate -> failures/jobs/events tables -> adapter.pause()
    -> _verify_paused -> action JSON + audit + WS broadcasts

Everything real is real: DetectionEngine math, policy evaluation, the SQLite
persistence, evidence capture, the gcode expectation gate and (where a camera
scenario demands it) a genuine CameraFeed against the mock MJPEG server and
the mock OpenAI endpoint for AI scenarios.

SYNTHETIC != HARDWARE: as everywhere in this suite the printer is a mock, so
these scenarios prove the *plumbing and decision logic*, not that a real
Centauri Carbon produces the same telemetry cadence or that ffmpeg/cv2 behave
identically on the deploy host.

Worker loops are driven manually (``await worker._tick(...)``) with a frozen
fake clock instead of running ``_run()`` as a background task: every scenario
is then deterministic, instant and free of hot-spin/sleep races.
"""
import asyncio
import json
from contextlib import asynccontextmanager

import pytest

from app.ai.client import AIClient
from app.logging_setup import AuditLog
from app.monitoring import engine as engine_mod
from app.monitoring.evidence import EvidenceStore
from app.monitoring.engine import GcodeContext, PrinterWorker
from app.monitoring.gcode import GcodeSummary, LayerSummary
from app.monitoring.history import HistoryStore
from app.printers.base import MachineState, PrintState
from app.printers.registry import PrinterRegistry

from conftest import (
    MockAdapter,
    MockMJPEGServer,
    MockOpenAIServer,
    patch_cv_clock,
    patch_engine_clock,
    printing_state,
    wait_until,
    FakeFeed,
    make_jpeg,
)
from test_ai_client import BASE_CFG

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def spaghetti_cv(level: float = 1.0) -> dict:
    """A CV assessment dict that fuses to spaghetti +0.2625 per observation
    while printing (weights: dispersed 0.6, telemetry_active 0.15)."""
    return {
        "at": 0.0,
        "signals": {"dispersed": level},
        "growthRate": None,
        "motion": None,
        "frozen": False,
        "lightingShift": False,
        "fgArea": None,
        "fgBbox": None,
        "notes": [],
    }


def no_growth_cv() -> dict:
    """CV dict reinforcing extrusion_failure (+0.245/obs while printing:
    no_growth 0.45 + telemetry_active 0.25)."""
    d = spaghetti_cv(0.0)
    d["signals"] = {"no_growth": 1.0}
    return d


def mon_cfg(**over) -> dict:
    cfg = {
        "controlMode": "monitor",
        "monitorIntervalS": 0.5,
        "cvIntervalS": 2.0,
        "aiIntervalS": 120.0,
        "categoryModes": {},
        "categorySensitivity": {},
        "pause": {
            "minConfidence": 0.75,
            "confirmObservations": 3,
            "cooldownS": 180.0,
            "verifyTimeoutS": 5.0,
        },
    }
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg


def assessment(category: str, confidence: float = 0.9,
               verdict: str = "suspected_failure") -> str:
    return json.dumps({
        "verdict": verdict,
        "category": category,
        "confidence": confidence,
        "explanation": f"mock AI says {category}",
        "evidence": ["synthetic observation"],
    })


class Env:
    pass


@asynccontextmanager
async def env_ctx(monkeypatch, tmp_path, db, *, monitoring=None,
                  printer_settings=None, state=None, video_stream=False,
                  camera_url=None, ai_responses=None):
    """Build a registry + worker + mocks around the shared test database."""
    env = Env()
    env.clock = patch_engine_clock(monkeypatch)

    env.broadcasts = []

    async def collector(type_: str, payload: dict):
        env.broadcasts.append((type_, payload))

    monkeypatch.setattr(engine_mod, "BROADCAST", collector)

    env.media = tmp_path / "media"
    env.monitoring = monitoring if monitoring is not None else mon_cfg()

    holder: dict = {}
    registry = PrinterRegistry(db, adapter_factory=lambda r: holder["adapter"])
    rec = await registry.create("E2E-Printer", "127.0.0.1", 3030)
    if printer_settings is not None:
        rec = await registry.update(rec.id, settings=printer_settings)
    env.registry = registry
    env.rec = rec

    adapter = MockAdapter(rec.id, rec.name, rec.ip, state=state,
                          video_stream=video_stream, camera_url=camera_url)
    holder["adapter"] = adapter
    adapter = await registry.start_adapter(rec.id)
    env.adapter = adapter

    env.ai_server = None
    env.ai = None
    if ai_responses is not None:
        env.ai_server = MockOpenAIServer(responses=ai_responses)
        env.ai_server.start()
        ai_cfg = {**BASE_CFG, "enabled": True,
                  "endpoint": env.ai_server.endpoint, "model": "e2e-model"}

        async def ai_getter():
            return dict(ai_cfg)

        env.ai = AIClient(db, ai_getter)

    storage_cfg = {"bufferS": 300, "timelapseEnabled": True}

    async def settings_getter():
        return {
            "ai": {
                "enabled": env.ai is not None,
                "endpoint": env.ai_server.endpoint if env.ai_server else "",
                "systemPrompt": "",
            },
            "storage": storage_cfg,
        }

    async def monitoring_getter():
        return env.monitoring

    env.worker = PrinterWorker(
        rec, registry, db, settings_getter, monitoring_getter, env.ai,
        EvidenceStore(env.media), HistoryStore(db, env.media), AuditLog(db),
        env.media,
    )

    try:
        yield env
    finally:
        await env.worker.stop()
        if env.ai is not None:
            await env.ai.close()
        if env.ai_server is not None:
            env.ai_server.stop()
        await adapter.stop()
        await asyncio.sleep(0.02)  # drain fire-and-forget tasks


async def tick(env) -> None:
    """One telemetry tick against the adapter's current state."""
    a = env.adapter
    await env.worker._tick(a.latest_state(), a)


async def failures(db, printer_id) -> list[dict]:
    return await db.get_rows(
        "SELECT * FROM failures WHERE printer_id = ? ORDER BY detected_at",
        (printer_id,))


async def events(db, printer_id) -> list[dict]:
    return await db.get_rows(
        "SELECT * FROM events WHERE printer_id = ? ORDER BY at, rowid",
        (printer_id,))


async def jobs(db, printer_id) -> list[dict]:
    return await db.get_rows(
        "SELECT * FROM jobs WHERE printer_id = ? ORDER BY started_at",
        (printer_id,))


def broadcast_types(env) -> list[str]:
    return [t for t, _ in env.broadcasts]


def broadcast_payloads(env, type_: str) -> list[dict]:
    return [p for t, p in env.broadcasts if t == type_]


def pause_calls(env) -> int:
    return sum(1 for name, _ in env.adapter.calls if name == "pause")


async def wait_pause_calls(env, n: int):
    await wait_until(lambda: pause_calls(env) >= n, timeout=5.0)


# ---------------------------------------------------------------------------
# 1. job lifecycle: start -> monitoring -> completed
# ---------------------------------------------------------------------------
async def test_job_lifecycle_start_to_complete(monkeypatch, tmp_path, db):
    async with env_ctx(monkeypatch, tmp_path, db,
                       state=printing_state(task_id="tk-1", filename="box.gcode")) as env:
        pid = env.rec.id
        await tick(env)

        # job row created, worker tracking it
        assert env.worker.current_job_id is not None
        assert env.worker.current_task_id == "tk-1"
        jrows = await jobs(db, pid)
        assert len(jrows) == 1
        assert jrows[0]["status"] == "running"
        assert jrows[0]["filename"] == "box.gcode"
        assert jrows[0]["task_id"] == "tk-1"

        # no camera -> baseline collapses straight into telemetry-only monitoring
        assert env.worker.state_name == "monitoring"

        etypes = [e["type"] for e in await events(db, pid)]
        assert "job_started" in etypes
        assert any(t == "event" and p.get("event", {}).get("type") == "job_started"
                   for t, p in env.broadcasts)

        # print finishes
        env.adapter._state.print.state = PrintState.COMPLETE
        env.adapter._state.machine_state = MachineState.IDLE
        await tick(env)

        assert env.worker.current_job_id is None
        assert env.worker.state_name == "standby"
        jrows = await jobs(db, pid)
        assert jrows[0]["status"] == "completed"
        assert jrows[0]["ended_at"] is not None
        assert jrows[0]["duration_s"] is not None and jrows[0]["duration_s"] >= 0

        etypes = [e["type"] for e in await events(db, pid)]
        assert "job_finished" in etypes
        # tracker was reset at job end; the final tick re-scores once against
        # the post-job state. No camera configured (feed is None): the
        # camera_down signal is capability-gated, so camera_unavailable stays
        # at 0 and nothing else scores (job is over, so no telemetry_active
        # contributions either).
        trackers = env.worker.tracker._trackers
        assert all(tr.score < 0.25 for tr in trackers.values())
        assert env.worker.tracker.score("camera_unavailable") == 0.0


# ---------------------------------------------------------------------------
# 2. job vanishes from telemetry (IDLE) -> interrupted
# ---------------------------------------------------------------------------
async def test_job_vanishes_marks_interrupted(monkeypatch, tmp_path, db):
    async with env_ctx(monkeypatch, tmp_path, db,
                       state=printing_state()) as env:
        pid = env.rec.id
        await tick(env)
        job_id = env.worker.current_job_id
        assert job_id

        env.adapter._state.print.state = PrintState.IDLE
        env.adapter._state.machine_state = MachineState.IDLE
        await tick(env)

        assert env.worker.current_job_id is None
        row = (await jobs(db, pid))[0]
        assert row["status"] == "interrupted"
        etypes = [e["type"] for e in await events(db, pid)]
        assert "job_finished" in etypes


# ---------------------------------------------------------------------------
# 3. ERROR state -> failed
# ---------------------------------------------------------------------------
async def test_error_state_marks_failed(monkeypatch, tmp_path, db):
    async with env_ctx(monkeypatch, tmp_path, db,
                       state=printing_state()) as env:
        pid = env.rec.id
        await tick(env)

        env.adapter._state.print.state = PrintState.ERROR
        await tick(env)

        row = (await jobs(db, pid))[0]
        assert row["status"] == "failed"
        assert env.worker.current_job_id is None
        assert env.worker.state_name == "standby"


# ---------------------------------------------------------------------------
# 4. a new task replaces a running job -> old one interrupted
# ---------------------------------------------------------------------------
async def test_new_task_interrupts_previous_job(monkeypatch, tmp_path, db):
    async with env_ctx(monkeypatch, tmp_path, db,
                       state=printing_state(task_id="tk-1")) as env:
        pid = env.rec.id
        await tick(env)
        first_id = env.worker.current_job_id

        env.adapter._state.print.task_id = "tk-2"
        env.adapter._state.print.filename = "benchy.gcode"
        await tick(env)

        assert env.worker.current_task_id == "tk-2"
        assert env.worker.current_job_id != first_id
        jrows = await jobs(db, pid)
        assert len(jrows) == 2
        by_id = {j["id"]: j for j in jrows}
        assert by_id[first_id]["status"] == "interrupted"
        running = [j for j in jrows if j["status"] == "running"]
        assert len(running) == 1
        assert running[0]["filename"] == "benchy.gcode"


# ---------------------------------------------------------------------------
# 5. restart recovery: running job row + printing printer -> resumed
# ---------------------------------------------------------------------------
async def test_recovery_resumes_running_job(monkeypatch, tmp_path, db):
    async with env_ctx(monkeypatch, tmp_path, db,
                       state=printing_state(task_id="tk-9")) as env:
        pid = env.rec.id
        await db.execute(
            "INSERT INTO jobs (id, printer_id, filename, task_id, status, "
            "started_at, meta) VALUES ('job-recover', ?, 'old.gcode', 'tk-9', "
            "'running', ?, '{}')",
            (pid, env.clock.t - 500.0))
        await db.commit()

        await env.worker._recover_job()

        assert env.worker.current_job_id == "job-recover"
        assert env.worker.current_task_id == "tk-9"
        etypes = [e["type"] for e in await events(db, pid)]
        assert "recovery" in etypes

        # a tick with the same task id must NOT create a duplicate job
        await tick(env)
        jrows = await jobs(db, pid)
        assert len(jrows) == 1
        assert jrows[0]["status"] == "running"


async def test_recovery_marks_stale_job_interrupted(monkeypatch, tmp_path, db):
    # default MockAdapter state is IDLE -> job was not printing at startup
    async with env_ctx(monkeypatch, tmp_path, db) as env:
        pid = env.rec.id
        await db.execute(
            "INSERT INTO jobs (id, printer_id, filename, task_id, status, "
            "started_at, meta) VALUES ('job-stale', ?, 'old.gcode', 'tk-x', "
            "'running', ?, '{}')",
            (pid, env.clock.t - 900.0))
        await db.commit()

        await env.worker._recover_job()

        assert env.worker.current_job_id is None
        row = (await jobs(db, pid))[0]
        assert row["status"] == "interrupted"
        assert row["ended_at"] is not None
        etypes = [e["type"] for e in await events(db, pid)]
        assert "recovery" in etypes


# ---------------------------------------------------------------------------
# 6. connectivity loss during a print: injected candidate -> record + pause
# ---------------------------------------------------------------------------
async def test_connectivity_loss_records_and_pauses(monkeypatch, tmp_path, db):
    async with env_ctx(
            monkeypatch, tmp_path, db,
            state=printing_state(),
            monitoring=mon_cfg(categoryModes={"connectivity": "auto_pause"},
                               pause={"minConfidence": 0.5,
                                      "confirmObservations": 1})) as env:
        pid = env.rec.id
        # camera present so only connectivity is abnormal
        env.worker.feed = FakeFeed()

        await tick(env)  # job starts
        assert env.worker.current_job_id

        # connection drops and the last telemetry frame is stale
        env.adapter._connected = False
        env.adapter._state.received_at = env.clock.t - 120.0
        await tick(env)

        rows = await failures(db, pid)
        conn = [r for r in rows if r["category"] == "connectivity"]
        assert len(conn) == 1
        # inject(0.9) then one decaying update (state present -> no signal):
        # 0.9 * 0.7 = 0.63
        assert conn[0]["confidence"] == pytest.approx(0.63, abs=0.01)
        assert conn[0]["mode"] == "auto_pause"

        # policy authorised: pause sent and verified via telemetry
        await wait_pause_calls(env, 1)
        await wait_until(lambda: conn[0]["action"] is not None)
        action = json.loads(conn[0]["action"])
        assert action["taken"] is True
        assert action["verified"] is True
        assert env.adapter._state.print.state == PrintState.PAUSED

        etypes = [e["type"] for e in await events(db, pid)]
        assert "failure_detected" in etypes
        assert "auto_pause" in etypes
        assert "auto_pause_result" in etypes
        assert any(t == "failure" and p.get("failure", {}).get("category") == "connectivity"
                   for t, p in env.broadcasts)
        assert any(t == "event" and p.get("event", {}).get("type") == "auto_pause"
                   for t, p in env.broadcasts)


# ---------------------------------------------------------------------------
# 7. spaghetti: 3 observations -> recorded -> auto-paused + full audit trail
# ---------------------------------------------------------------------------
async def test_spaghetti_detected_recorded_and_auto_paused(monkeypatch, tmp_path, db):
    async with env_ctx(
            monkeypatch, tmp_path, db,
            state=printing_state(),
            monitoring=mon_cfg(categoryModes={"spaghetti": "auto_pause"})) as env:
        pid = env.rec.id
        env.worker.feed = FakeFeed()
        env.worker.latest_cv = spaghetti_cv()

        await tick(env)  # job start + observation 1 (0.2625: below record)
        rows = await failures(db, pid)
        assert not [r for r in rows if r["category"] == "spaghetti"]
        assert pause_calls(env) == 0

        await tick(env)  # observation 2 (0.525 >= 0.45 -> recorded)
        rows = await failures(db, pid)
        sp = [r for r in rows if r["category"] == "spaghetti"]
        assert len(sp) == 1
        assert sp[0]["confidence"] == pytest.approx(0.525, abs=0.01)
        assert sp[0]["job_id"] == env.worker.current_job_id
        assert pause_calls(env) == 0  # 0.525 < 0.75 minConfidence

        await tick(env)  # observation 3 (0.7875 >= 0.75, 3 obs -> pause)
        await wait_pause_calls(env, 1)
        await wait_until(lambda: _spaghetti_action(db, pid))

        rows = await failures(db, pid)
        sp = [r for r in rows if r["category"] == "spaghetti"][0]
        assert sp["confidence"] == pytest.approx(0.7875, abs=0.01)
        action = json.loads(sp["action"])
        assert action["taken"] is True
        assert action["verified"] is True
        assert action["ack"] == 0
        assert env.adapter._state.print.state == PrintState.PAUSED

        # state machine went through "response" and, because the spaghetti
        # candidate is still >= AI_TRIGGER (0.35), settles on "investigating"
        states = [p["state"] for p in broadcast_payloads(env, "monitor_state")]
        assert "response" in states
        assert env.worker.state_name == "investigating"
        assert env.worker.last_auto_pause_at is not None

        etypes = [e["type"] for e in await events(db, pid)]
        assert "failure_detected" in etypes
        assert "auto_pause" in etypes
        assert "auto_pause_result" in etypes


async def _spaghetti_action(db, pid):
    rows = await failures(db, pid)
    sp = [r for r in rows if r["category"] == "spaghetti"]
    return sp[0]["action"] if sp else None


# ---------------------------------------------------------------------------
# 8. auto-pause cooldown blocks an immediate second pause, then allows one
# ---------------------------------------------------------------------------
async def test_auto_pause_cooldown_blocks_then_allows(monkeypatch, tmp_path, db):
    async with env_ctx(
            monkeypatch, tmp_path, db,
            state=printing_state(),
            monitoring=mon_cfg(categoryModes={"spaghetti": "auto_pause"},
                               pause={"cooldownS": 60.0})) as env:
        pid = env.rec.id
        env.worker.feed = FakeFeed()
        env.worker.latest_cv = spaghetti_cv()

        for _ in range(3):
            await tick(env)
        await wait_pause_calls(env, 1)

        # printer resumed; score keeps growing but cooldown (60s) is active
        await env.adapter.resume()
        env.clock.advance(30.0)
        await tick(env)
        assert pause_calls(env) == 1  # blocked by cooldown

        # cooldown elapsed -> second pause goes through
        env.clock.advance(40.0)
        await tick(env)
        await wait_pause_calls(env, 2)

        rows = await failures(db, pid)
        sp = [r for r in rows if r["category"] == "spaghetti"][0]
        action = json.loads(sp["action"])
        assert action["verified"] is True
        # last_auto_pause_at reflects the second pause
        assert env.worker.last_auto_pause_at == pytest.approx(env.clock.t, abs=1.0)


# ---------------------------------------------------------------------------
# 9. pause ack OK but telemetry never leaves PRINTING -> verified False
# ---------------------------------------------------------------------------
async def test_auto_pause_unverified_when_state_stays_printing(monkeypatch, tmp_path, db):
    async with env_ctx(
            monkeypatch, tmp_path, db,
            state=printing_state(),
            monitoring=mon_cfg(categoryModes={"spaghetti": "auto_pause"},
                               pause={"minConfidence": 0.5,
                                      "confirmObservations": 2})) as env:
        pid = env.rec.id
        env.worker.feed = FakeFeed()
        env.adapter.pause_effect = False  # ack ok, telemetry unchanged
        env.worker.latest_cv = spaghetti_cv()

        await tick(env)
        await tick(env)  # obs2: 0.525 >= 0.5, confirm 2 -> pause
        await wait_pause_calls(env, 1)

        await wait_until(lambda: _spaghetti_action(db, pid))
        action = json.loads(await _spaghetti_action(db, pid))
        assert action["taken"] is True
        assert action["verified"] is False
        assert env.adapter._state.print.state == PrintState.PRINTING

        msgs = [e["message"] for e in await events(db, pid)
                if e["type"] == "auto_pause_result"]
        assert msgs and "not verified" in msgs[0]


# ---------------------------------------------------------------------------
# 10. pause ack OK, telemetry goes neutral (HOMING) -> verified None
# ---------------------------------------------------------------------------
class NeutralPauseAdapter(MockAdapter):
    """pause() succeeds but leaves the printer in a non-committal state.

    NOTE: MachineState has no HOMING member (only PrintState does), so the
    machine state stays whatever super().pause() set (IDLE) while the print
    state goes to HOMING — a state _verify_paused recognises as neither
    paused nor printing, forcing the inconclusive-timeout path.
    """

    async def pause(self) -> dict:
        result = await super().pause()
        if self._state is not None:
            self._state.print.state = PrintState.HOMING
        return result


async def test_auto_pause_inconclusive_on_timeout(monkeypatch, tmp_path, db):
    env_kwargs = dict(
        state=printing_state(),
        monitoring=mon_cfg(categoryModes={"spaghetti": "auto_pause"},
                           pause={"minConfidence": 0.5,
                                  "confirmObservations": 2,
                                  "verifyTimeoutS": 2.0}))
    # build a custom env with the neutral adapter
    async with env_ctx(monkeypatch, tmp_path, db, **env_kwargs) as env:
        pid = env.rec.id
        # swap in the neutral adapter (same identity/record)
        neutral = NeutralPauseAdapter(env.rec.id, env.rec.name, env.rec.ip,
                                      state=env.adapter._state)
        neutral.started = True
        neutral._connected = True
        env.registry._adapters[pid] = neutral
        env.adapter = neutral
        env.worker.feed = FakeFeed()
        env.worker.latest_cv = spaghetti_cv()

        await tick(env)
        await tick(env)  # pause fires; verify polls HOMING twice -> None
        await wait_pause_calls(env, 1)

        await wait_until(lambda: _spaghetti_action(db, pid))
        action = json.loads(await _spaghetti_action(db, pid))
        assert action["taken"] is True
        assert action["verified"] is None  # inconclusive, not guessed
        assert neutral._state.print.state == PrintState.HOMING
        await neutral.stop()  # close the swapped-in adapter's http client


# ---------------------------------------------------------------------------
# 11. AI investigation: event-driven tick boosts spaghetti confidence
# ---------------------------------------------------------------------------
async def test_ai_investigation_boosts_confidence(monkeypatch, tmp_path, db):
    async with env_ctx(
            monkeypatch, tmp_path, db,
            state=printing_state(),
            ai_responses=[{"content": assessment("spaghetti", 0.9)}]) as env:
        pid = env.rec.id
        env.worker.feed = FakeFeed()
        env.worker.latest_cv = spaghetti_cv()

        await tick(env)  # obs1: 0.2625 < 0.35 AI trigger
        await wait_until(lambda: not env.ai_server.requests)  # nothing yet
        assert env.worker.latest_ai is None

        await tick(env)  # obs2: 0.525 >= 0.35 -> recorded + AI task spawned
        await wait_until(lambda: env.worker.latest_ai is not None)
        assert env.worker.latest_ai["category"] == "spaghetti"
        assert len(env.ai_server.requests) == 1

        # the prompt carried the telemetry excerpt
        body = json.dumps(env.ai_server.requests[0])
        assert "telemetry" in body.lower()

        rows = await failures(db, pid)
        conf_before = [r for r in rows if r["category"] == "spaghetti"][0]["confidence"]

        await tick(env)  # obs3 with AI corroboration: +0.35*(0.75+0.18)
        rows = await failures(db, pid)
        conf_after = [r for r in rows if r["category"] == "spaghetti"][0]["confidence"]
        # 0.525 + 0.35 * (0.75 reinforce + 0.2*0.9 ai boost) = 0.8505
        assert conf_after == pytest.approx(0.8505, abs=0.01)
        assert conf_after > conf_before

        # AI result was broadcast
        assert any(t == "ai" for t in broadcast_types(env))
        # only one AI call: verdict still fresh and same category
        assert len(env.ai_server.requests) == 1


# ---------------------------------------------------------------------------
# 12. extrusion failure gated by gcode expectations
# ---------------------------------------------------------------------------
def _gcode_ctx(extrusion_mm: float, travel_mm: float) -> GcodeContext:
    summary = GcodeSummary(
        total_layers=100,
        layers=[LayerSummary(index=3, extrusion_mm=extrusion_mm,
                             travel_mm=travel_mm)],
        total_extrusion_mm=extrusion_mm,
        total_travel_mm=travel_mm,
    )
    return GcodeContext(available=True, summary=summary)


async def test_extrusion_failure_fires_when_gcode_expects_extrusion(
        monkeypatch, tmp_path, db):
    async with env_ctx(monkeypatch, tmp_path, db,
                       state=printing_state(layer=3)) as env:
        pid = env.rec.id
        env.worker.feed = FakeFeed()
        # keep the background _acquire_gcode task from clobbering our context
        env.adapter.download_error = RuntimeError("gate test: no gcode download")
        # CV is set BEFORE the job-start tick: that tick already scores obs1
        # (telemetry_active 0.25 + no_growth 0.45 -> 0.35 * 0.7 = 0.245)
        env.worker.latest_cv = no_growth_cv()
        await tick(env)  # job start + obs1 (0.245, below the 0.25 cutoff)
        # layer 3 is 90% extrusion -> expected_extruding True -> gate open
        env.worker.gcode = _gcode_ctx(extrusion_mm=90.0, travel_mm=10.0)
        await tick(env)  # obs2: +0.245 = 0.49 >= 0.45 -> recorded

        rows = await failures(db, pid)
        ext = [r for r in rows if r["category"] == "extrusion_failure"]
        assert len(ext) == 1
        assert ext[0]["confidence"] == pytest.approx(0.49, abs=0.01)


async def test_extrusion_failure_gated_off_by_travel_heavy_gcode(
        monkeypatch, tmp_path, db):
    async with env_ctx(monkeypatch, tmp_path, db,
                       state=printing_state(layer=3)) as env:
        pid = env.rec.id
        env.worker.feed = FakeFeed()
        env.adapter.download_error = RuntimeError("gate test: no gcode download")
        await tick(env)  # job start (resets worker.gcode)
        # layer 3 is 90% travel -> expected_extruding False -> gate closed
        env.worker.gcode = _gcode_ctx(extrusion_mm=10.0, travel_mm=90.0)
        env.worker.latest_cv = no_growth_cv()

        for _ in range(4):
            await tick(env)

        rows = await failures(db, pid)
        assert not [r for r in rows if r["category"] == "extrusion_failure"]


# ---------------------------------------------------------------------------
# 13. recovered failures: once the raw tracker score decays below
#     RESOLVE_THRESHOLD (0.12) the failure row is resolved and the category
#     is released — _resolve_recovered checks the raw score, not the
#     candidate list (which only carries scores >= 0.25)
# ---------------------------------------------------------------------------
async def test_recovered_failure_resolved(monkeypatch, tmp_path, db):
    async with env_ctx(monkeypatch, tmp_path, db,
                       state=printing_state()) as env:
        pid = env.rec.id
        env.worker.feed = FakeFeed()
        env.worker.latest_cv = spaghetti_cv()

        for _ in range(3):
            await tick(env)
        rows = await failures(db, pid)
        sp = [r for r in rows if r["category"] == "spaghetti"]
        assert len(sp) == 1
        fid = sp[0]["id"]
        assert sp[0]["resolved_at"] is None

        # print paused, CV gone -> spaghetti decays 0.7x per tick with no
        # supporting signal. 0.7875 -> ... -> below RESOLVE_THRESHOLD.
        env.adapter._state.print.state = PrintState.PAUSED
        env.adapter._state.machine_state = MachineState.IDLE
        env.worker.latest_cv = None
        for _ in range(8):
            await tick(env)

        tracker = env.worker.tracker._trackers.get("spaghetti")
        assert tracker is None or tracker.score < 0.12

        # ... and this time the row IS resolved (the fix: the raw score is
        # checked every tick, independent of the 0.25 candidate cutoff)
        row = await db.get_row("SELECT resolved_at FROM failures WHERE id = ?", (fid,))
        assert row["resolved_at"] is not None
        etypes = [e["type"] for e in await events(db, pid)]
        assert "failure_resolved" in etypes
        # the category is released: a recurrence would create a new row
        assert "spaghetti" not in env.worker.active_failure_ids


# ---------------------------------------------------------------------------
# 14. camera frozen end-to-end: real CameraFeed + MJPEG mock + CV + pause
# ---------------------------------------------------------------------------
async def test_camera_frozen_end_to_end(monkeypatch, tmp_path, db):
    mock = MockMJPEGServer(frame_interval_s=0.02,
                           frames=[make_jpeg(value=7)])  # identical forever
    mock.start()
    try:
        async with env_ctx(
                monkeypatch, tmp_path, db,
                state=printing_state(),
                video_stream=True, camera_url=mock.url,
                monitoring=mon_cfg(categoryModes={"camera_frozen": "auto_pause"})) as env:
            pid = env.rec.id
            await env.worker._setup_camera()
            assert env.worker.feed is not None
            await wait_until(lambda: env.worker.feed.frame_count >= 2, timeout=10)

            await tick(env)  # job start -> baseline (camera present)
            assert env.worker.state_name == "baseline"

            # drive the CV clock so identical frames age into "frozen"
            cv_clock = patch_cv_clock(monkeypatch)
            st = env.adapter.latest_state()

            # 5 baseline frames establish the visual baseline
            for _ in range(8):
                await env.worker._cv_tick(st)
                if env.worker.state_name != "baseline":
                    break
            assert env.worker.state_name == "monitoring"
            etypes = [e["type"] for e in await events(db, pid)]
            assert "baseline_ready" in etypes

            # three identical analyzes set _identical_since, then age it 31s
            await env.worker._cv_tick(st)
            await env.worker._cv_tick(st)
            await env.worker._cv_tick(st)
            cv_clock.advance(31.0)
            await env.worker._cv_tick(st)
            assert env.worker.latest_cv is not None
            assert env.worker.latest_cv["signals"].get("frozen", 0) >= 0.99

            # detection ticks: frozen=1.0 -> +0.28/obs; obs3 reaches 0.84
            for _ in range(3):
                env.clock.advance(1.0)
                await tick(env)

            rows = await failures(db, pid)
            cf = [r for r in rows if r["category"] == "camera_frozen"]
            assert len(cf) == 1
            assert cf[0]["confidence"] == pytest.approx(0.84, abs=0.02)

            # action/evidence columns are written by background tasks *after*
            # the snapshot above, so re-query instead of polling the stale row
            async def cf_row() -> dict | None:
                latest = await failures(db, pid)
                return next((r for r in latest
                             if r["category"] == "camera_frozen"), None)

            await wait_pause_calls(env, 1)

            async def action_set() -> bool:
                row = await cf_row()
                return row is not None and row["action"] is not None

            await wait_until(action_set)
            cf0 = await cf_row()
            action = json.loads(cf0["action"])
            assert action["verified"] is True

            # real evidence capture: before.jpg (+ annotated) on disk
            async def images_captured() -> bool:
                row = await cf_row()
                return bool(row and json.loads(row["evidence"] or "{}").get("images"))

            await wait_until(images_captured)
            cf0 = await cf_row()
            ev = json.loads(cf0["evidence"])
            assert ev["images"], "expected at least one evidence image"
            before = env.media / pid / "failures" / cf0["id"] / "before.jpg"
            assert before.exists() and before.stat().st_size > 0
    finally:
        mock.stop()


# ---------------------------------------------------------------------------
# 15. timelapse: frames captured during monitoring, assembled at completion
# ---------------------------------------------------------------------------
async def test_timelapse_assembled_on_job_completion(monkeypatch, tmp_path, db):
    mock = MockMJPEGServer(frame_interval_s=0.02,
                           frames=[make_jpeg(value=200)])
    mock.start()
    try:
        async with env_ctx(monkeypatch, tmp_path, db,
                           state=printing_state(),
                           video_stream=True, camera_url=mock.url) as env:
            pid = env.rec.id
            await env.worker._setup_camera()
            assert env.worker.timelapse is not None
            await wait_until(lambda: env.worker.feed.frame_count >= 1, timeout=10)

            await tick(env)  # job start -> baseline, timelapse reset
            st = env.adapter.latest_state()
            for _ in range(8):
                await env.worker._cv_tick(st)
                if env.worker.state_name != "baseline":
                    break
            assert env.worker.state_name == "monitoring"

            # first pumped frame is captured immediately (recorder._last == 0);
            # each further capture needs >= interval_s (10s) of fake time
            await wait_until(lambda: env.worker.timelapse.frame_count() >= 1,
                             timeout=10)
            env.clock.advance(11.0)
            await wait_until(lambda: env.worker.timelapse.frame_count() >= 2,
                             timeout=10)
            env.clock.advance(11.0)
            await wait_until(lambda: env.worker.timelapse.frame_count() >= 3,
                             timeout=10)

            job_id = env.worker.current_job_id
            # print completes -> assembler runs (ffmpeg via thread)
            env.adapter._state.print.state = PrintState.COMPLETE
            await tick(env)

            await wait_until(lambda: _timelapse_path(db, pid, job_id))
            row = (await jobs(db, pid))[0]
            assert row["status"] == "completed"
            assert row["timelapse_path"] == f"/media/{pid}/jobs/{job_id}/timelapse.mp4"
            mp4 = env.media / pid / "jobs" / job_id / "timelapse.mp4"
            assert mp4.exists() and mp4.stat().st_size > 0
    finally:
        mock.stop()


async def _timelapse_path(db, pid, job_id):
    row = await db.get_row("SELECT timelapse_path FROM jobs WHERE id = ?", (job_id,))
    return row is not None and row["timelapse_path"] is not None


# ---------------------------------------------------------------------------
# 16. degraded reporting + status summary reflect camera/printer/AI state
# ---------------------------------------------------------------------------
async def test_degraded_reasons_and_status_summary(monkeypatch, tmp_path, db):
    async with env_ctx(monkeypatch, tmp_path, db,
                       state=printing_state()) as env:
        await tick(env)

        # no feed, printer connected -> only "camera" is degraded
        assert env.worker.degraded_reasons() == ["camera"]

        env.adapter._connected = False
        reasons = env.worker.degraded_reasons()
        assert "printer" in reasons and "camera" in reasons

        summary = env.worker.status_summary()
        assert summary["state"] == env.worker.state_name
        assert summary["activeFailure"] is None
        assert summary["gcode"]["available"] is False
        assert summary["aiError"] is None