"""Printer management endpoints (registry, control, files, history, media)."""
from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from ...printers.base import AdapterError, PrintState
from ..deps import build_status, printer_info, require_adapter, require_printer

router = APIRouter(prefix="/api/printers", tags=["printers"])

VERIFY_TIMEOUT_S = 20.0


class CreateBody(BaseModel):
    name: str
    ip: str
    port: int = 3030


class UpdateBody(BaseModel):
    name: str | None = None
    ip: str | None = None
    port: int | None = None
    settings: dict[str, Any] | None = None


class ControlBody(BaseModel):
    action: str  # start|pause|resume|stop|speed|fans|temps|light
    filename: str | None = None
    startLayer: int = 0
    # parameter controls
    speedPct: int | None = None
    partFan: int | None = None
    auxFan: int | None = None
    chamberFan: int | None = None
    nozzle: float | None = None
    bed: float | None = None
    chamber: float | None = None
    light: bool | None = None


class DeleteFilesBody(BaseModel):
    paths: list[str]


# --------------------------------------------------------------------------- list/create
@router.get("")
async def list_printers(request: Request):
    registry = request.app.state.registry
    out = []
    for rec in registry.list():
        info = printer_info(request, rec)
        adapter = registry.adapter(rec.id)
        if adapter is not None:
            state = adapter.latest_state()
            info["status"] = {
                "connected": adapter.connected,
                "machineState": state.machine_state if state else "unknown",
                "printState": state.print.state if state else "unknown",
            }
        else:
            info["status"] = {"connected": False, "machineState": "unknown",
                              "printState": "unknown"}
        out.append(info)
    return out


@router.post("")
async def create_printer(body: CreateBody, request: Request):
    if not body.name.strip():
        raise HTTPException(status_code=422, detail="name required")
    if not body.ip.strip():
        raise HTTPException(status_code=422, detail="ip required")
    registry = request.app.state.registry
    rec = await registry.create(body.name.strip(), body.ip.strip(), body.port)
    # new printers default to monitor-only (no category overrides -> global defaults)
    await registry.start_adapter(rec.id)
    await request.app.state.engine.start_printer(rec.id)
    await request.app.state.audit.record(rec.id, "printer_added",
                                         f"printer '{rec.name}' added at {rec.ip}:{rec.port}")
    return printer_info(request, rec)


# --------------------------------------------------------------------------- single printer
@router.get("/{printer_id}")
async def get_printer(printer_id: str, request: Request):
    rec = require_printer(request, printer_id)
    return await build_full_info(request, rec)


async def build_full_info(request: Request, rec) -> dict:
    info = printer_info(request, rec)
    info["status"] = await build_status(request, rec.id)
    return info


@router.put("/{printer_id}")
async def update_printer(printer_id: str, body: UpdateBody, request: Request):
    rec = require_printer(request, printer_id)
    conn_changed = (body.ip is not None and body.ip != rec.ip) or (
        body.port is not None and body.port != rec.port)
    updated = await request.app.state.registry.update(
        printer_id, name=body.name, ip=body.ip, port=body.port, settings=body.settings)
    if updated is None:
        raise HTTPException(status_code=404, detail="printer not found")
    if conn_changed:
        # restart adapter against the new address
        await request.app.state.registry.stop_adapter(printer_id)
        await request.app.state.registry.start_adapter(printer_id)
        await request.app.state.engine.apply_settings_change(printer_id)
    elif body.settings is not None:
        await request.app.state.engine.apply_settings_change(printer_id)
    await request.app.state.audit.record(printer_id, "printer_updated", "printer settings updated")
    return await build_full_info(request, updated)


@router.delete("/{printer_id}")
async def delete_printer(printer_id: str, request: Request, purge: int = 0):
    registry = request.app.state.registry
    rec = registry.get(printer_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="printer not found")
    await request.app.state.engine.stop_printer(printer_id)
    await registry.stop_adapter(printer_id)
    cameras: dict = request.app.state.cameras
    feed = cameras.pop(printer_id, None)
    if feed is not None:
        await feed.stop()
    await registry.delete(printer_id)
    await request.app.state.audit.record(None, "printer_removed",
                                         f"printer '{rec.name}' removed")
    if purge:
        import shutil

        media = request.app.state.config.media_dir
        shutil.rmtree(media / printer_id, ignore_errors=True)
        db = request.app.state.db
        for table in ("jobs", "failures", "events", "baselines"):
            await db.execute(f"DELETE FROM {table} WHERE printer_id = ?", (printer_id,))
        await db.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- test / control
@router.post("/{printer_id}/test")
async def test_printer(printer_id: str, request: Request):
    rec = require_printer(request, printer_id)
    registry = request.app.state.registry
    adapter = registry.adapter(printer_id)
    if adapter is None:
        adapter = await registry.start_adapter(printer_id)
    try:
        result = await adapter.test_connection()
    except Exception as exc:
        result = {"ok": False, "error": str(exc), "latencyMs": None}
    await request.app.state.audit.record(
        printer_id, "connection_test",
        f"test {'ok' if result.get('ok') else 'failed'}: {result.get('error', '')}")
    return result


@router.post("/{printer_id}/control")
async def control_printer(printer_id: str, body: ControlBody, request: Request):
    rec, adapter = require_adapter(request, printer_id)
    action = (body.action or "").lower()
    try:
        if action == "start":
            if not body.filename:
                raise HTTPException(status_code=422, detail="filename required for start")
            result = await adapter.start_print(body.filename, body.startLayer)
            expect = (PrintState.PRINTING, PrintState.PREHEATING, PrintState.HOMING,
                      PrintState.CHECKING)
        elif action == "pause":
            result = await adapter.pause()
            expect = (PrintState.PAUSED, PrintState.PAUSING)
        elif action == "resume":
            result = await adapter.resume()
            expect = (PrintState.PRINTING, PrintState.RESUMING)
        elif action == "stop":
            result = await adapter.stop_print()
            expect = (PrintState.STOPPED, PrintState.IDLE, PrintState.STOPPING)
        elif action == "speed":
            if body.speedPct is None:
                raise HTTPException(status_code=422, detail="speedPct required")
            result = await adapter.set_speed_pct(body.speedPct)
            expect = None
        elif action == "fans":
            result = await adapter.set_fans(body.partFan, body.auxFan, body.chamberFan)
            expect = None
        elif action == "temps":
            result = await adapter.set_temperatures(body.nozzle, body.bed, body.chamber)
            expect = None
        elif action == "light":
            result = await adapter.set_light(bool(body.light))
            expect = None
        else:
            raise HTTPException(status_code=422, detail=f"unknown action '{action}'")
    except AdapterError as exc:
        result = {"ok": False, "ack": None, "message": str(exc)}
        expect = None

    verified: bool | None = None
    if expect and result.get("ok"):
        verified = await _verify_state(adapter, expect)

    out = {
        "ok": bool(result.get("ok")),
        "ack": result.get("ack"),
        "message": result.get("message"),
        "verified": verified,
    }
    await request.app.state.audit.record(
        printer_id, "control", f"{action} -> ok={out['ok']} verified={verified}")
    return out


async def _verify_state(adapter, expect_states: tuple) -> bool | None:
    """Poll telemetry until the printer reaches one of the expected states."""
    deadline = time.time() + VERIFY_TIMEOUT_S
    while time.time() < deadline:
        state = adapter.latest_state()
        if state is not None and state.print.state in expect_states:
            return True
        await asyncio.sleep(0.5)
    return None  # inconclusive: report honestly, never claim success


# --------------------------------------------------------------------------- files
@router.get("/{printer_id}/files")
async def list_files(printer_id: str, request: Request, dir: str = "/local"):
    _, adapter = require_adapter(request, printer_id)
    try:
        entries = await adapter.list_files(dir)
    except NotImplementedError:
        raise HTTPException(status_code=501, detail="file transfer not supported")
    except AdapterError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"files": [
        {"name": e.name, "size": e.size, "type": e.type, "layers": e.layers}
        for e in entries
    ]}


@router.delete("/{printer_id}/files")
async def delete_files(printer_id: str, body: DeleteFilesBody, request: Request):
    _, adapter = require_adapter(request, printer_id)
    try:
        errors = await adapter.delete_files(body.paths)
    except NotImplementedError:
        raise HTTPException(status_code=501, detail="file transfer not supported")
    except AdapterError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"ok": not errors, "errors": errors or None}


@router.post("/{printer_id}/files/upload")
async def upload_file(printer_id: str, request: Request, file: UploadFile = File(...)):
    _, adapter = require_adapter(request, printer_id)
    name = file.filename or "upload.gcode"
    data = await file.read()
    if not data:
        raise HTTPException(status_code=422, detail="empty file")
    try:
        await adapter.upload_file(name, data)
    except NotImplementedError:
        raise HTTPException(status_code=501, detail="file transfer not supported")
    except AdapterError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    await request.app.state.audit.record(printer_id, "file_uploaded",
                                         f"{name} ({len(data)} bytes)")
    return {"ok": True, "name": name, "size": len(data)}


# --------------------------------------------------------------------------- history / events
@router.get("/{printer_id}/history")
async def printer_history(printer_id: str, request: Request, limit: int = 20):
    _, adapter = require_adapter(request, printer_id)
    try:
        entries = await adapter.print_history(limit=min(max(limit, 1), 100))
    except NotImplementedError:
        raise HTTPException(status_code=501, detail="print history not supported")
    except AdapterError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return [{
        "taskId": e.task_id, "name": e.name, "status": e.status,
        "beginTime": e.begin_time, "endTime": e.end_time,
        "layer": e.layer, "totalLayers": e.total_layers,
        "timelapseUrl": e.timelapse_url, "errorReason": e.error_reason,
    } for e in entries]


@router.get("/{printer_id}/events")
async def printer_events(printer_id: str, request: Request, limit: int = 100):
    require_printer(request, printer_id)
    audit = request.app.state.audit
    return await audit.recent(printer_id, limit=min(max(limit, 1), 500))


# --------------------------------------------------------------------------- media
@router.get("/{printer_id}/snapshot.jpg")
async def snapshot(printer_id: str, request: Request):
    require_printer(request, printer_id)
    feed = request.app.state.cameras.get(printer_id)
    frame = feed.snapshot() if feed else None
    if frame is None:
        raise HTTPException(status_code=503, detail="no frame available")
    return Response(content=frame, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


@router.get("/{printer_id}/stream")
async def stream(printer_id: str, request: Request):
    require_printer(request, printer_id)
    feed = request.app.state.cameras.get(printer_id)
    if feed is None:
        raise HTTPException(status_code=503, detail="no camera configured")

    async def mjpeg():
        boundary = b"--frame\r\n"
        async for frame in feed.stream():
            yield boundary + b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"

    return StreamingResponse(
        mjpeg(), media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# --------------------------------------------------------------------------- baselines / calibration
@router.get("/{printer_id}/baselines")
async def list_baselines(printer_id: str, request: Request, kind: str = "successful_print"):
    require_printer(request, printer_id)
    history = request.app.state.history
    return await history.latest_baselines(printer_id, kind=kind)


@router.post("/{printer_id}/calibration")
async def save_calibration(printer_id: str, request: Request,
                           image: UploadFile = File(...), roiJson: str | None = Form(None)):
    import json

    rec = require_printer(request, printer_id)
    data = await image.read()
    if not data:
        raise HTTPException(status_code=422, detail="empty image")
    history = request.app.state.history
    url = await history.save_baseline(printer_id, data, None, kind="calibration")

    settings = dict(rec.settings)
    cam = dict(settings.get("camera") or {})
    if roiJson:
        try:
            roi = json.loads(roiJson)
            if not isinstance(roi, list):
                raise ValueError("roi must be a list")
            cam["roi"] = roi
            cam["calibrated"] = True
        except (json.JSONDecodeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"invalid roiJson: {exc}")
    settings["camera"] = cam
    await request.app.state.registry.update(printer_id, settings=settings)
    await request.app.state.engine.apply_settings_change(printer_id)
    await request.app.state.audit.record(printer_id, "calibration",
                                         f"calibration image stored: {url}")
    return {"ok": True, "url": url}