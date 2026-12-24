"""Area 8: API integration — the real FastAPI app (create_app) driven through
httpx with the real lifespan running. Covers printers CRUD/control/files/
history/events/media, jobs, failures, settings, stats, maintenance, assistant,
health/logs, SPA serving, the dashboard WebSocket and the /media mount.
"""
import asyncio
import json
import time
from pathlib import Path

import pytest

from app.printers.base import AdapterError

from conftest import ADMIN_PASSWORD, FakeFeed, WsClosed, ws_open

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

async def login(c) -> str:
    r = await c.post("/api/auth/login",
                     json={"username": "admin", "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return r.cookies.get("pg_session")


async def make_printer(c, name="TestPrinter", ip="10.0.0.5") -> dict:
    r = await c.post("/api/printers", json={"name": name, "ip": ip})
    assert r.status_code == 200, r.text
    return r.json()


async def insert_job(app, jid, pid, status="completed", started=None,
                     duration=3600.0, filament=10.0):
    await app.state.db.execute(
        "INSERT INTO jobs (id, printer_id, filename, task_id, status, started_at,"
        " ended_at, duration_s, layers, filament_estimate_m, meta)"
        " VALUES (?, ?, 'f.gcode', 't', ?, ?, ?, ?, 10, ?, '{}')",
        (jid, pid, status, started or time.time() - 7200,
         (started or time.time() - 7200) + duration, duration, filament))
    await app.state.db.commit()


async def insert_failure(app, fid, pid, category="spaghetti", mode="monitor"):
    await app.state.db.execute(
        "INSERT INTO failures (id, printer_id, job_id, category, mode, detected_at,"
        " confidence, explanation, evidence, action)"
        " VALUES (?, ?, NULL, ?, ?, ?, 0.8, 'expl', '{}', NULL)",
        (fid, pid, category, mode, time.time()))
    await app.state.db.commit()


# ---------------------------------------------------------------------------
# printers: registry CRUD
# ---------------------------------------------------------------------------
class TestPrinterRegistry:
    async def test_create_validation(self, auth_client):
        _, c, _ = auth_client
        r = await c.post("/api/printers", json={"name": "  ", "ip": "1.2.3.4"})
        assert r.status_code == 422
        r = await c.post("/api/printers", json={"name": "ok", "ip": "  "})
        assert r.status_code == 422

    async def test_create_and_get(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        assert info["name"] == "TestPrinter"
        assert info["ip"] == "10.0.0.5"
        assert info["port"] == 3030
        assert info["id"]
        assert "createdAt" in info and "settings" in info
        # adapter was started by the factory
        assert info["id"] in adapters and adapters[info["id"]].connected

        r = await c.get(f"/api/printers/{info['id']}")
        assert r.status_code == 200
        full = r.json()
        assert full["id"] == info["id"]
        st = full["status"]
        for key in ("connected", "lastTelemetryAt", "machineState", "print",
                    "temps", "fans", "speedPct", "position", "capabilities",
                    "firmware", "camera", "monitoring", "degraded"):
            assert key in st, key
        assert st["connected"] is True
        # no camera configured -> degraded reports it
        assert "camera" in st["degraded"]
        # monitoring worker is running for the printer
        assert st["monitoring"]["state"] in ("standby", "baseline", "monitoring",
                                             "investigating", "response", "degraded")

    async def test_get_unknown_404(self, auth_client):
        _, c, _ = auth_client
        r = await c.get("/api/printers/nope")
        assert r.status_code == 404
        assert r.json()["detail"] == "printer not found"

    async def test_list_includes_status(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        r = await c.get("/api/printers")
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 1
        assert rows[0]["id"] == info["id"]
        assert "status" in rows[0]
        assert rows[0]["status"]["connected"] is True
        # Full PrinterStatus shape, same as GET /api/printers/{id}
        assert rows[0]["status"]["print"]["state"] in ("idle", "printing",
                                                        "paused", "unknown")
        assert "monitoring" in rows[0]["status"]
        assert "degraded" in rows[0]["status"]

    async def test_update_fields(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        r = await c.put(f"/api/printers/{pid}",
                        json={"name": "Renamed", "port": 3031})
        assert r.status_code == 200
        upd = r.json()
        assert upd["name"] == "Renamed"
        assert upd["port"] == 3031
        # same ip/port unchanged -> same adapter instance, not restarted
        assert adapters[pid].stopped is False

        # changing the address restarts the adapter
        old_adapter = adapters[pid]
        r = await c.put(f"/api/printers/{pid}", json={"ip": "10.9.9.9"})
        assert r.status_code == 200
        assert r.json()["ip"] == "10.9.9.9"
        assert old_adapter.stopped is True  # old one torn down
        new_adapter = (await c.get(f"/api/printers/{pid}")).json()
        assert new_adapter["status"]["connected"] is True

    async def test_update_settings(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        r = await c.put(f"/api/printers/{info['id']}",
                        json={"settings": {"controlMode": "auto_pause"}})
        assert r.status_code == 200
        assert r.json()["settings"]["controlMode"] == "auto_pause"

    async def test_delete_keeps_history_unless_purge(self, auth_client):
        app, c, _ = auth_client
        info = await make_printer(c)
        pid = info["id"]
        await insert_job(app, "j1", pid)
        await insert_failure(app, "f1", pid)

        r = await c.delete(f"/api/printers/{pid}")
        assert r.status_code == 200 and r.json() == {"ok": True}
        # history kept by default
        rows = await app.state.db.get_rows("SELECT * FROM jobs")
        assert len(rows) == 1
        # gone from registry
        assert (await c.get(f"/api/printers/{pid}")).status_code == 404

        # recreate and purge
        info2 = await make_printer(c)
        await insert_job(app, "j2", info2["id"])
        r = await c.delete(f"/api/printers/{info2['id']}?purge=1")
        assert r.status_code == 200
        db = app.state.db
        rows = await db.get_rows("SELECT id FROM jobs")
        assert [r["id"] for r in rows] == ["j1"]  # only the purged printer's job went

    async def test_delete_unknown_404(self, auth_client):
        _, c, _ = auth_client
        assert (await c.delete("/api/printers/nope")).status_code == 404


# ---------------------------------------------------------------------------
# printers: control
# ---------------------------------------------------------------------------
class TestPrinterControl:
    async def test_start_requires_filename(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        r = await c.post(f"/api/printers/{info['id']}/control",
                         json={"action": "start"})
        assert r.status_code == 422

    async def test_unknown_action_422(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        r = await c.post(f"/api/printers/{info['id']}/control",
                         json={"action": "dance"})
        assert r.status_code == 422

    async def test_pause_resume_stop_verified(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        a = adapters[pid]

        r = await c.post(f"/api/printers/{pid}/control",
                         json={"action": "start", "filename": "box.gcode"})
        assert r.status_code == 200
        out = r.json()
        assert out == {"ok": True, "ack": 0, "message": "ok", "verified": True}
        assert a.calls and a.calls[-1][0] == "start_print"

        r = await c.post(f"/api/printers/{pid}/control", json={"action": "pause"})
        out = r.json()
        assert out["ok"] is True and out["verified"] is True

        r = await c.post(f"/api/printers/{pid}/control", json={"action": "resume"})
        assert r.json()["verified"] is True

        r = await c.post(f"/api/printers/{pid}/control", json={"action": "stop"})
        assert r.json()["verified"] is True

    async def test_pause_unverified_reports_none(self, auth_client, monkeypatch):
        # printer ACKs the pause but telemetry never shows PAUSED ->
        # verified must stay None (never claim success beyond telemetry)
        import app.api.routers.printers as pr
        monkeypatch.setattr(pr, "VERIFY_TIMEOUT_S", 0.05)
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        adapters[pid].pause_effect = False
        r = await c.post(f"/api/printers/{pid}/control", json={"action": "pause"})
        out = r.json()
        assert out["ok"] is True
        assert out["verified"] is None

    async def test_control_error_passthrough(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        adapters[pid].control_results["pause"] = {
            "ok": False, "ack": 5, "message": "busy"}
        r = await c.post(f"/api/printers/{pid}/control", json={"action": "pause"})
        out = r.json()
        assert out["ok"] is False
        assert out["ack"] == 5
        assert out["message"] == "busy"
        assert out["verified"] is None  # not ok -> nothing to verify

    async def test_adapter_error_becomes_200_with_message(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        # set_fans with no params raises AdapterError in the mock
        r = await c.post(f"/api/printers/{pid}/control",
                         json={"action": "fans"})
        assert r.status_code == 200
        assert r.json()["ok"] is False
        assert "fan" in r.json()["message"].lower()

    async def test_param_controls(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        a = adapters[pid]

        r = await c.post(f"/api/printers/{pid}/control",
                         json={"action": "speed", "speedPct": 50})
        assert r.status_code == 200 and r.json()["ok"] is True
        assert r.json()["verified"] is None  # param control: no state to verify
        assert ("speed", (50,)) in a.calls

        r = await c.post(f"/api/printers/{pid}/control",
                         json={"action": "speed"})
        assert r.status_code == 422  # speedPct required

        r = await c.post(f"/api/printers/{pid}/control",
                         json={"action": "temps", "nozzle": 210})
        assert r.json()["ok"] is True
        assert ("temps", (210.0, None, None)) in a.calls

        r = await c.post(f"/api/printers/{pid}/control",
                         json={"action": "light", "light": True})
        assert r.json()["ok"] is True

    async def test_control_unknown_printer(self, auth_client):
        _, c, _ = auth_client
        r = await c.post("/api/printers/nope/control", json={"action": "pause"})
        assert r.status_code == 404

    async def test_events_audit_logged(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        pid = info["id"]
        await c.post(f"/api/printers/{pid}/control",
                     json={"action": "pause"})
        r = await c.get(f"/api/printers/{pid}/events")
        assert r.status_code == 200
        events = r.json()
        assert events, "audit events expected after control"
        ev = events[0]
        for key in ("at", "type", "message"):
            assert key in ev
        assert any(e["type"] == "control" for e in events)
        assert any(e["type"] == "printer_added" for e in events)


# ---------------------------------------------------------------------------
# printers: files / history / upload
# ---------------------------------------------------------------------------
class TestPrinterFiles:
    async def test_list_files_contract(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        r = await c.get(f"/api/printers/{info['id']}/files")
        assert r.status_code == 200
        files = r.json()["files"]
        assert files
        for f in files:
            assert set(f) == {"name", "size", "type", "layers"}

    async def test_list_files_errors(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        adapters[pid].list_error = AdapterError("io failure")
        assert (await c.get(f"/api/printers/{pid}/files")).status_code == 502
        adapters[pid].list_error = NotImplementedError("no files")
        assert (await c.get(f"/api/printers/{pid}/files")).status_code == 501

    async def test_delete_files(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        r = await c.request("DELETE", f"/api/printers/{info['id']}/files",
                            json={"paths": ["box.gcode"]})
        assert r.status_code == 200
        assert r.json() == {"ok": True, "errors": None}

    async def test_upload(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        r = await c.post(f"/api/printers/{pid}/files/upload",
                         files={"file": ("new.gcode", b"G1 X1\n", "text/plain")})
        assert r.status_code == 200
        assert r.json() == {"ok": True, "name": "new.gcode", "size": 6}
        assert ("upload", ("new.gcode", 6)) in adapters[pid].calls

    async def test_upload_empty_422(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        r = await c.post(f"/api/printers/{info['id']}/files/upload",
                         files={"file": ("empty.gcode", b"", "text/plain")})
        assert r.status_code == 422

    async def test_upload_adapter_error_502(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        adapters[pid].upload_error = AdapterError("disk full")
        r = await c.post(f"/api/printers/{pid}/files/upload",
                         files={"file": ("a.gcode", b"x", "text/plain")})
        assert r.status_code == 502

    async def test_history_contract_and_limit_clamp(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        r = await c.get(f"/api/printers/{pid}/history?limit=0")
        assert r.status_code == 200
        rows = r.json()
        assert rows
        e = rows[0]
        for key in ("taskId", "name", "status", "beginTime", "endTime",
                    "layer", "totalLayers", "timelapseUrl"):
            assert key in e
        # limit clamped to >= 1
        assert adapters[pid].calls[-1] == ("print_history", (1,))

    async def test_history_error_502(self, auth_client):
        _, c, adapters = auth_client
        info = await make_printer(c)
        pid = info["id"]
        adapters[pid].history_error = AdapterError("boom")
        assert (await c.get(f"/api/printers/{pid}/history")).status_code == 502


# ---------------------------------------------------------------------------
# printers: camera media
# ---------------------------------------------------------------------------
class TestPrinterMedia:
    async def test_snapshot_without_camera_503(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        r = await c.get(f"/api/printers/{info['id']}/snapshot.jpg")
        assert r.status_code == 503

    async def test_snapshot_with_feed(self, auth_client):
        from conftest import make_jpeg
        app, c, _ = auth_client
        info = await make_printer(c)
        pid = info["id"]
        frame = make_jpeg(value=77)
        app.state.cameras[pid] = FakeFeed(frame=frame)
        r = await c.get(f"/api/printers/{pid}/snapshot.jpg")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
        assert r.headers["cache-control"] == "no-store"
        assert r.content == frame

    async def test_stream_multipart(self, auth_client):
        app, c, _ = auth_client
        info = await make_printer(c)
        pid = info["id"]
        app.state.cameras[pid] = FakeFeed()
        r = await c.get(f"/api/printers/{pid}/stream")
        assert r.status_code == 200
        assert "multipart/x-mixed-replace" in r.headers["content-type"]
        assert r.headers["x-accel-buffering"] == "no"
        assert r.content.count(b"--frame") >= 2
        assert b"Content-Type: image/jpeg" in r.content

    async def test_stream_without_camera_503(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        assert (await c.get(
            f"/api/printers/{info['id']}/stream")).status_code == 503

    async def test_media_mount(self, auth_client, tmp_config):
        _, c, _ = auth_client
        p = tmp_config.media_dir / "sub" / "hello.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("media works")
        r = await c.get("/media/sub/hello.txt")
        assert r.status_code == 200
        assert r.text == "media works"


# ---------------------------------------------------------------------------
# baselines / calibration
# ---------------------------------------------------------------------------
class TestCalibration:
    async def test_baselines_empty_list(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        r = await c.get(f"/api/printers/{info['id']}/baselines")
        assert r.status_code == 200
        assert r.json() == []

    async def test_save_calibration_with_roi(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        pid = info["id"]
        r = await c.post(
            f"/api/printers/{pid}/calibration",
            files={"image": ("cal.jpg", b"\xff\xd8\xff\xd9", "image/jpeg")},
            data={"roiJson": "[[0.1, 0.1, 0.8, 0.8]]"},
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True
        r2 = await c.get(f"/api/printers/{pid}")
        cam = r2.json()["settings"]["camera"]
        assert cam["roi"] == [[0.1, 0.1, 0.8, 0.8]]
        assert cam["calibrated"] is True

    async def test_bad_roi_json_422(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        r = await c.post(
            f"/api/printers/{info['id']}/calibration",
            files={"image": ("cal.jpg", b"\xff\xd8", "image/jpeg")},
            data={"roiJson": "not json"},
        )
        assert r.status_code == 422
        assert "roiJson" in r.json()["detail"]


# ---------------------------------------------------------------------------
# jobs + failures + stats
# ---------------------------------------------------------------------------
class TestJobsFailuresStats:
    async def test_jobs_crud_and_filters(self, auth_client):
        app, c, _ = auth_client
        info = await make_printer(c)
        pid = info["id"]
        await insert_job(app, "j1", pid, status="completed")
        await insert_job(app, "j2", pid, status="running",
                         started=time.time() - 10)

        r = await c.get("/api/jobs")
        rows = r.json()
        assert len(rows) == 2
        j = rows[0]
        for key in ("id", "printerId", "filename", "taskId", "status",
                    "startedAt", "endedAt", "durationS", "layers",
                    "filamentEstimateM", "filamentMeasured", "meta",
                    "timelapseUrl"):
            assert key in j

        r = await c.get(f"/api/jobs?printerId={pid}&status=completed")
        rows = r.json()
        assert len(rows) == 1 and rows[0]["id"] == "j1"

        r = await c.get("/api/jobs/j1")
        assert r.status_code == 200
        assert (await c.get("/api/jobs/nope")).status_code == 404

    async def test_failures_crud_and_feedback(self, auth_client):
        app, c, _ = auth_client
        info = await make_printer(c)
        pid = info["id"]
        await insert_failure(app, "f1", pid, category="spaghetti")
        await insert_failure(app, "f2", pid, category="clog", mode="auto_pause")

        r = await c.get("/api/failures")
        rows = r.json()
        assert len(rows) == 2
        f = rows[0]
        for key in ("id", "printerId", "jobId", "category", "mode", "detectedAt",
                    "resolvedAt", "confidence", "explanation", "evidence",
                    "action", "feedback"):
            assert key in f
        assert f["evidence"]["images"] == []
        assert f["feedback"]["accurate"] is None

        r = await c.get(f"/api/failures?printerId={pid}&limit=1")
        assert len(r.json()) == 1  # limit respected

        r = await c.get("/api/failures/f1")
        assert r.status_code == 200

        r = await c.post("/api/failures/f1/feedback",
                         json={"accurate": True, "note": "nice"})
        assert r.status_code == 200 and r.json() == {"ok": True}
        r = await c.get("/api/failures/f1")
        assert r.json()["feedback"] == {"accurate": True, "note": "nice"}

        assert (await c.get("/api/failures/nope")).status_code == 404
        assert (await c.post("/api/failures/nope/feedback",
                             json={"accurate": True})).status_code == 404

    async def test_stats_overview_empty(self, auth_client):
        _, c, _ = auth_client
        r = await c.get("/api/stats/overview")
        assert r.status_code == 200
        body = r.json()
        assert body["jobs"] == {"total": 0, "completed": 0, "failed": 0,
                                "cancelled": 0}
        assert body["successRate"] is None  # no terminal jobs -> None, not 0
        assert body["failureByCategory"] == []
        assert body["avgDurationS"] is None

    async def test_stats_overview_math(self, auth_client):
        app, c, _ = auth_client
        info = await make_printer(c)
        pid = info["id"]
        await insert_job(app, "j1", pid, "completed", duration=3600, filament=5.0)
        await insert_job(app, "j2", pid, "failed", duration=1800, filament=2.0)
        await insert_job(app, "j3", pid, "cancelled")
        await insert_failure(app, "f1", pid, "spaghetti")
        await insert_failure(app, "f2", pid, "spaghetti")
        await insert_failure(app, "f3", pid, "clog")

        body = (await c.get("/api/stats/overview")).json()
        assert body["jobs"] == {"total": 3, "completed": 1, "failed": 1,
                                "cancelled": 1}
        # successRate is a 0..1 ratio: 1/3
        assert body["successRate"] == pytest.approx(0.333)
        # durations: 3600 + 1800 + 3600 (default) seconds
        assert body["totalPrintHours"] == pytest.approx(2.5, abs=0.01)
        assert body["avgDurationS"] == pytest.approx(3000.0, abs=1)
        fbc = {row["category"]: row["count"] for row in body["failureByCategory"]}
        assert fbc == {"spaghetti": 2, "clog": 1}
        # filament: 5 + 2 + 10 (default)
        assert body["filamentSavedM"] == {"value": 17.0, "estimated": True}
        per = body["perPrinter"]
        assert len(per) == 1
        assert per[0]["printerId"] == pid
        assert per[0]["successRate"] == pytest.approx(0.333)
        assert per[0]["jobs"] == 3


# ---------------------------------------------------------------------------
# settings endpoints
# ---------------------------------------------------------------------------
class TestSettingsEndpoints:
    async def test_ai_get_redacted_with_health(self, auth_client):
        _, c, _ = auth_client
        r = await c.get("/api/settings/ai")
        assert r.status_code == 200
        body = r.json()
        assert "apiKey" not in body  # secret never leaves
        assert "fallbackApiKey" not in body
        assert body["apiKeySet"] is False
        assert "lastHealth" in body
        assert body["enabled"] is False

    async def test_ai_put_and_clear(self, auth_client):
        _, c, _ = auth_client
        r = await c.put("/api/settings/ai",
                        json={"apiKey": "sk-1", "model": "m9", "bogus": 123})
        assert r.status_code == 200
        body = r.json()
        assert body["apiKeySet"] is True
        assert body["model"] == "m9"
        assert "bogus" not in body  # unknown fields ignored
        assert "sk-1" not in json.dumps(body)  # secret redacted in response

        # explicit clear flag
        r = await c.put("/api/settings/ai", json={"apiKeyClear": True})
        assert r.json()["apiKeySet"] is False

        # None means leave unchanged (json null)
        r = await c.put("/api/settings/ai", json={"apiKey": "sk-2"})
        assert r.json()["apiKeySet"] is True
        r = await c.put("/api/settings/ai", json={"apiKey": None})
        assert r.json()["apiKeySet"] is True  # unchanged, not cleared

    async def test_ai_test_requires_endpoint(self, auth_client):
        _, c, _ = auth_client
        r = await c.post("/api/settings/ai/test", json={})
        assert r.status_code == 422

    async def test_ai_test_no_body_is_not_a_validation_error(self, auth_client):
        """Regression: a bodyless POST used to 422 with FastAPI's
        {"type": "missing", "loc": ["body"]} before reaching the route."""
        _, c, _ = auth_client
        r = await c.post("/api/settings/ai/test")
        assert r.status_code == 422  # in-app: no endpoint configured
        assert r.json()["detail"] == "endpoint required"

    async def test_ai_test_against_mock_server(self, auth_client, ai_server):
        _, c, _ = auth_client
        # two chat completions happen: the text probe, then the vision probe
        # which requires the model to name the color of a generated square
        ai_server.responses = [
            {"status": 200, "content": "ok"},
            {"status": 200, "content": "red"},
        ]
        r = await c.post("/api/settings/ai/test",
                         json={"endpoint": ai_server.endpoint, "apiKey": "sk-x",
                               "model": "test-model-1"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["models"] == ["test-model-1", "test-model-2"]
        assert body["visionTest"]["ok"] is True
        assert body["latencyMs"] is not None

    async def test_ai_models_endpoint(self, auth_client, ai_server):
        _, c, _ = auth_client
        r = await c.get("/api/settings/ai/models",
                        params={"endpoint": ai_server.endpoint})
        assert r.status_code == 200
        assert r.json()["models"] == ["test-model-1", "test-model-2"]

    async def test_ai_models_error_shape(self, auth_client):
        _, c, _ = auth_client
        r = await c.get("/api/settings/ai/models",
                        params={"endpoint": "http://127.0.0.1:1/v1"})
        assert r.status_code == 200  # errors reported in-band, not as 500
        body = r.json()
        assert body["models"] == []
        assert body.get("error")

    async def test_ai_stats_list(self, auth_client):
        _, c, _ = auth_client
        r = await c.get("/api/settings/ai/stats")
        assert r.status_code == 200
        assert isinstance(r.json(), list)

    async def test_monitoring_get_put(self, auth_client):
        _, c, _ = auth_client
        r = await c.get("/api/settings/monitoring")
        assert r.status_code == 200
        cfg = r.json()
        assert "categoryModes" in cfg and "pause" in cfg

        r = await c.put("/api/settings/monitoring",
                        json={"categoryModes": {"clog": "auto_pause"},
                              "bogusKey": 1})
        assert r.status_code == 200
        assert r.json()["categoryModes"]["clog"] == "auto_pause"
        assert "bogusKey" not in r.json()
        # persisted
        r = await c.get("/api/settings/monitoring")
        assert r.json()["categoryModes"]["clog"] == "auto_pause"

    async def test_system_get_put(self, auth_client, tmp_config):
        _, c, _ = auth_client
        r = await c.get("/api/settings/system")
        assert r.status_code == 200
        body = r.json()
        assert body["storage"]["dataDir"] == str(tmp_config.data_dir)
        assert body["logging"]["level"] == "INFO"

        r = await c.put("/api/settings/system",
                        json={"storage": {"maxStorageMb": 512, "bogus": 1},
                              "logging": {"level": "debug"}})
        assert r.status_code == 200
        out = r.json()
        assert out["storage"]["maxStorageMb"] == 512
        assert "bogus" not in out["storage"]
        assert out["logging"]["level"] == "DEBUG"  # normalized uppercase

        r = await c.put("/api/settings/system",
                        json={"logging": {"level": "VERBOSE"}})
        assert r.status_code == 422

    async def test_ai_test_unreachable_reports_error(self, auth_client):
        _, c, _ = auth_client
        r = await c.post("/api/settings/ai/test",
                         json={"endpoint": "http://127.0.0.1:1/v1"})
        assert r.status_code == 200
        assert r.json()["ok"] is False


# ---------------------------------------------------------------------------
# maintenance
# ---------------------------------------------------------------------------
class TestMaintenance:
    async def test_full_lifecycle(self, auth_client):
        _, c, _ = auth_client
        r = await c.post("/api/maintenance",
                         json={"name": "Nozzle clean", "intervalHours": 168,
                               "notes": "weekly"})
        assert r.status_code == 200
        item = r.json()
        for key in ("id", "printerId", "name", "intervalHours", "lastDoneAt",
                    "nextDueAt", "overdue", "notes"):
            assert key in item
        assert item["lastDoneAt"] is None
        assert item["nextDueAt"] is None
        assert item["overdue"] is False
        iid = item["id"]

        r = await c.get("/api/maintenance")
        assert len(r.json()) == 1

        r = await c.post(f"/api/maintenance/{iid}/done")
        assert r.status_code == 200 and r.json() == {"ok": True}
        r = await c.get("/api/maintenance")
        item = r.json()[0]
        assert item["lastDoneAt"] is not None
        assert item["nextDueAt"] == pytest.approx(
            item["lastDoneAt"] + 168 * 3600, rel=1e-6)
        assert item["overdue"] is False

        r = await c.delete(f"/api/maintenance/{iid}")
        assert r.status_code == 200
        assert (await c.get("/api/maintenance")).json() == []

    async def test_validation(self, auth_client):
        _, c, _ = auth_client
        assert (await c.post("/api/maintenance",
                             json={"name": "x", "intervalHours": 0})).status_code == 422
        assert (await c.post("/api/maintenance",
                             json={"name": "x", "intervalHours": -5})).status_code == 422
        assert (await c.post("/api/maintenance",
                             json={"name": "x", "intervalHours": 10,
                                   "printerId": "nope"})).status_code == 404

    async def test_done_delete_unknown_404(self, auth_client):
        _, c, _ = auth_client
        assert (await c.post("/api/maintenance/nope/done")).status_code == 404
        assert (await c.delete("/api/maintenance/nope")).status_code == 404

    async def test_filter_by_printer(self, auth_client):
        _, c, _ = auth_client
        info = await make_printer(c)
        pid = info["id"]
        await c.post("/api/maintenance",
                     json={"name": "A", "intervalHours": 24, "printerId": pid})
        await c.post("/api/maintenance",
                     json={"name": "B", "intervalHours": 48})
        r = await c.get(f"/api/maintenance?printerId={pid}")
        rows = r.json()
        assert len(rows) == 1 and rows[0]["name"] == "A"


# ---------------------------------------------------------------------------
# assistant
# ---------------------------------------------------------------------------
class TestAssistant:
    async def _configure_ai(self, c, endpoint, model="test-model-1"):
        r = await c.put("/api/settings/ai",
                        json={"enabled": True, "endpoint": endpoint,
                              "apiKey": "sk-test", "model": model})
        assert r.status_code == 200

    async def test_chat_roundtrip(self, auth_client, ai_server):
        _, c, _ = auth_client
        await self._configure_ai(c, ai_server.endpoint)
        ai_server.responses = [{"status": 200, "content": "Try cleaning the nozzle."}]
        r = await c.post("/api/assistant/chat",
                         json={"message": "Why is my first layer bad?"})
        assert r.status_code == 200
        body = r.json()
        assert body["reply"] == "Try cleaning the nozzle."
        assert body["conversationId"]
        assert isinstance(body["contextUsed"], list)
        # request carried the user question
        sent = ai_server.requests[-1]
        assert sent["model"] == "test-model-1"

    async def test_chat_validation(self, auth_client):
        _, c, _ = auth_client
        assert (await c.post("/api/assistant/chat",
                             json={"message": "  "})).status_code == 422
        assert (await c.post("/api/assistant/chat",
                             json={"message": "x" * 8001})).status_code == 422
        assert (await c.post("/api/assistant/chat",
                             json={"message": "hi", "printerId": "nope"})
                ).status_code == 404

    async def test_chat_degraded_when_ai_unavailable(self, auth_client):
        _, c, _ = auth_client
        await self._configure_ai(c, "http://127.0.0.1:1/v1")  # nothing listening
        r = await c.post("/api/assistant/chat", json={"message": "hello"})
        assert r.status_code == 200  # AI failure must not 500 the UI
        body = r.json()
        assert body["degraded"] is True
        assert body["reply"]
        assert body["conversationId"]

    async def test_chat_context_includes_history(self, auth_client, ai_server,
                                                 tmp_config):
        app, c, _ = auth_client
        await self._configure_ai(c, ai_server.endpoint)
        info = await make_printer(c)
        await insert_failure(app, "f1", info["id"], "clog")
        ai_server.responses = [{"status": 200, "content": "ok"}]
        r = await c.post("/api/assistant/chat",
                         json={"message": "what happened?",
                               "printerId": info["id"]})
        assert r.status_code == 200
        body = r.json()
        assert "failure history" in body["contextUsed"]


# ---------------------------------------------------------------------------
# health / logs
# ---------------------------------------------------------------------------
class TestHealthAndLogs:
    async def test_health_unauthenticated(self, client):
        _, c, _ = client
        r = await c.get("/api/health")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        comp = body["components"]
        for key in ("database", "scheduler", "printers", "ai", "camera"):
            assert key in comp
        assert "cpu" in body and "storage" in body
        assert "uptimeS" in body and "version" in body
        assert comp["printers"].endswith("/") or "/" in comp["printers"]

    async def test_system_health_same_shape(self, auth_client):
        _, c, _ = auth_client
        r = await c.get("/api/system/health")
        assert r.status_code == 200
        assert r.json()["ok"] is True

    async def test_logs_ring(self, auth_client):
        _, c, _ = auth_client
        r = await c.get("/api/system/logs?limit=10")
        assert r.status_code == 200
        entries = r.json()
        assert isinstance(entries, list)
        for e in entries:
            assert set(e) >= {"at", "level", "component", "message"}


# ---------------------------------------------------------------------------
# SPA serving
# ---------------------------------------------------------------------------
class TestSpaServing:
    async def test_root_serves_spa_or_json(self, client):
        _, c, _ = client
        r = await c.get("/")
        assert r.status_code == 200
        ctype = r.headers.get("content-type", "")
        if "text/html" in ctype:
            assert b"<" in r.content  # index.html
        else:
            assert r.json()["name"] == "PrintGuard"  # dev fallback

    async def test_unknown_api_404_json(self, auth_client):
        # NOTE: unauthenticated requests get 401 from AuthMiddleware before
        # routing ever reaches the SPA catch-all; authenticated unknown API
        # paths surface as JSON 404 from the catch-all itself.
        _, c, _ = auth_client
        r = await c.get("/api/definitely-not-a-route")
        assert r.status_code == 404
        assert r.json() == {"detail": "not found"}

    async def test_unknown_api_unauthenticated_401(self, client):
        _, c, _ = client
        r = await c.get("/api/definitely-not-a-route")
        assert r.status_code == 401

    async def test_path_traversal_blocked(self, client):
        _, c, _ = client
        # encoded slashes survive httpx normalization and reach the catch-all
        r = await c.get("/..%2f..%2f..%2fetc%2fpasswd")
        assert r.status_code in (404, 200)
        if r.status_code == 200:
            # if it resolved, it must still be inside the dist dir
            assert "root:" not in r.text or r.headers.get("content-type", ""
                                                          ).startswith("text/html")


# ---------------------------------------------------------------------------
# dashboard WebSocket
# ---------------------------------------------------------------------------
class TestDashboardWs:
    async def test_unauthenticated_rejected_4401(self, client):
        app, _, _ = client
        with pytest.raises(WsClosed) as ei:
            await ws_open(app, "/ws")
        assert ei.value.code == 4401

    async def test_bad_token_rejected(self, client):
        app, _, _ = client
        with pytest.raises(WsClosed):
            await ws_open(app, "/ws", token="bogus")

    async def test_token_query_accepts_and_pings(self, auth_client):
        app, c, _ = auth_client
        token = await login(c)
        ws = await ws_open(app, "/ws", token=token)
        try:
            await ws.send_text(json.dumps({"ping": 1}))
            # NOTE: docs/ws docstring claims {"pong":1}; implementation sends
            # {"type": "pong"} — asserted here as-is (mismatch recorded).
            reply = await ws.recv()
            assert reply == {"type": "pong"}
            # garbage input is ignored, connection stays up
            await ws.send_text("not json")
            await ws.send_text(json.dumps({"ping": 1}))
            assert (await ws.recv()) == {"type": "pong"}
        finally:
            await ws.close()

    async def test_cookie_auth(self, auth_client):
        app, c, _ = auth_client
        token = await login(c)
        ws = await ws_open(app, "/ws", cookie=f"pg_session={token}")
        try:
            await ws.send_text(json.dumps({"ping": 1}))
            assert (await ws.recv()) == {"type": "pong"}
        finally:
            await ws.close()

    async def test_hub_broadcast_frame_shape(self, auth_client):
        app, c, _ = auth_client
        token = await login(c)
        ws = await ws_open(app, "/ws", token=token)
        try:
            # contract: {type:'failure', printerId, failure:{...}} (nested)
            await app.state.hub.broadcast(
                "failure", {"printerId": "p1",
                            "failure": {"id": "f9", "category": "spaghetti",
                                        "confidence": 0.8, "mode": "monitor"}})
            frame = await ws.recv()
            assert frame["type"] == "failure"
            assert frame["printerId"] == "p1"
            assert frame["failure"]["category"] == "spaghetti"

            # a payload key named "type" must never clobber the discriminator
            await app.state.hub.broadcast(
                "event", {"printerId": "p1", "type": "should_not_win",
                          "event": {"at": 1.0, "type": "job_started", "message": "x"}})
            frame = await ws.recv()
            assert frame["type"] == "event"
            assert frame["event"]["type"] == "job_started"
        finally:
            await ws.close()

    async def test_real_status_broadcast_loop(self, auth_client):
        # the lifespan status task pushes {"type":"status"} every 2.0s when a
        # dashboard is connected and at least one printer exists
        app, c, _ = auth_client
        token = await login(c)
        info = await make_printer(c)
        ws = await ws_open(app, "/ws", token=token)
        try:
            frame = await ws.recv(timeout=6.0)
            assert frame["type"] == "status"
            assert frame["printerId"] == info["id"]
            st = frame["status"]
            assert st["connected"] is True
            assert "print" in st and "monitoring" in st
        finally:
            await ws.close()

    async def test_disconnect_removes_client(self, auth_client):
        app, c, _ = auth_client
        token = await login(c)
        ws = await ws_open(app, "/ws", token=token)
        assert app.state.hub.client_count >= 1
        await ws.close()
        # give the disconnect handler a moment
        for _ in range(50):
            if app.state.hub.client_count == 0:
                break
            await asyncio.sleep(0.02)
        assert app.state.hub.client_count == 0