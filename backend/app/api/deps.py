"""Shared router helpers: service access and status serialization."""
from __future__ import annotations

import time
from typing import Any

from fastapi import HTTPException, Request

from ..printers.base import PrinterState
from ..printers.registry import PrinterRecord, PrinterRegistry


def services(request: Request) -> Any:
    return request.app.state


def failure_to_dict(r) -> dict:
    """Serialize a failures-table row to the API/ws Failure object.

    Single source of truth: the REST routers and the monitoring engine's
    ws broadcast frames both use this so the shapes can never diverge.
    """
    from ..db import json_loads

    evidence = json_loads(r["evidence"], {}) or {}
    action = json_loads(r["action"], None)
    return {
        "id": r["id"],
        "printerId": r["printer_id"],
        "jobId": r["job_id"],
        "category": r["category"],
        "mode": r["mode"],
        "detectedAt": r["detected_at"],
        "resolvedAt": r["resolved_at"],
        "confidence": r["confidence"],
        "explanation": r["explanation"] or "",
        "evidence": {
            "images": evidence.get("images", []),
            "video": evidence.get("video"),
            "cv": evidence.get("cv"),
            "ai": evidence.get("ai"),
            "telemetry": evidence.get("telemetry", {}),
        },
        "action": action,
        "feedback": {
            "accurate": bool(r["feedback_accurate"]) if r["feedback_accurate"] is not None else None,
            "note": r["feedback_note"],
        },
    }


def get_registry(request: Request) -> PrinterRegistry:
    return request.app.state.registry


def require_printer(request: Request, printer_id: str) -> PrinterRecord:
    rec = request.app.state.registry.get(printer_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="printer not found")
    return rec


def require_adapter(request: Request, printer_id: str):
    rec = require_printer(request, printer_id)
    adapter = request.app.state.registry.adapter(printer_id)
    if adapter is None:
        raise HTTPException(status_code=409, detail="printer adapter not running")
    return rec, adapter


# ---------------------------------------------------------------------------
# Status serialization (contract: docs/API.md PrinterStatus)
# ---------------------------------------------------------------------------
_FIRMWARE_KEYS = ("SoftwareVersion", "FirmwareVersion", "Version", "software_version")


def _firmware_of(adapter) -> str | None:
    attrs = getattr(adapter, "_attributes", None) or {}
    for k in _FIRMWARE_KEYS:
        v = attrs.get(k)
        if v:
            return str(v)
    return None


async def build_status(request: Request, printer_id: str) -> dict:
    """Assemble the full PrinterStatus object for a printer."""
    state_app = request.app.state
    registry: PrinterRegistry = state_app.registry
    rec = registry.get(printer_id)
    adapter = registry.adapter(printer_id)
    cameras: dict = state_app.cameras
    engine = state_app.engine

    feed = cameras.get(printer_id)
    state: PrinterState | None = adapter.latest_state() if adapter else None

    caps_raw: list[str] = []
    if adapter is not None:
        try:
            caps = await adapter.capabilities()
            caps_raw = list(caps.raw)
        except Exception:
            caps_raw = []

    worker = engine.worker(printer_id) if engine else None
    monitoring: dict[str, Any] = {
        "state": "disabled", "activeFailure": None, "confidence": None,
        "cv": None, "ai": None, "gcode": None,
    }
    degraded: list[str] = []
    if worker is not None:
        monitoring = {
            "state": worker.state_name,
            "activeFailure": None,
            "confidence": None,
            "cv": worker.latest_cv,
            "ai": worker.latest_ai,
            "gcode": worker.gcode_status() if worker.gcode.available else None,
        }
        active = worker.tracker.active()
        if active:
            monitoring["activeFailure"] = active[0].category
            monitoring["confidence"] = round(active[0].confidence, 3)
        degraded = worker.degraded_reasons()
        if worker.current_job_id and not worker.gcode.available:
            degraded.append("gcode")

    p = state.print if state else None
    t = state.temps if state else None
    f = state.fans if state else None
    pos = state.position if state else None

    return {
        "connected": bool(adapter and adapter.connected),
        "lastTelemetryAt": state.received_at if state and state.received_at else None,
        "machineState": state.machine_state if state else "unknown",
        "print": {
            "state": p.state if p else "unknown",
            "filename": p.filename if p else None,
            "taskId": p.task_id if p else None,
            "currentLayer": p.current_layer if p else None,
            "totalLayers": p.total_layers if p else None,
            "progressPct": p.progress_pct if p else None,
            "elapsedS": p.elapsed_s if p else None,
            "totalSEstimate": p.total_s_estimate if p else None,
            "errorNumber": p.error_number if p else None,
            "errorReason": p.error_reason if p else None,
        },
        "temps": {
            "nozzle": t.nozzle if t else None,
            "nozzleTarget": t.nozzle_target if t else None,
            "bed": t.bed if t else None,
            "bedTarget": t.bed_target if t else None,
            "chamber": t.chamber if t else None,
            "chamberTarget": t.chamber_target if t else None,
        },
        "fans": {
            "part": f.part if f else None,
            "aux": f.aux if f else None,
            "chamber": f.chamber if f else None,
        },
        "speedPct": p.speed_pct if p else None,
        "position": {
            "x": pos.x if pos else None,
            "y": pos.y if pos else None,
            "z": pos.z if pos else None,
        },
        "capabilities": caps_raw,
        "firmware": _firmware_of(adapter) if adapter else None,
        "camera": {
            "ok": bool(feed and feed.connected),
            "url": getattr(feed, "url", None) if feed else None,
            "lastFrameAt": feed.last_frame_at if feed and feed.last_frame_at else None,
        },
        "monitoring": monitoring,
        "degraded": degraded,
    }


def printer_info(request: Request, rec: PrinterRecord, *, with_status: bool = False) -> dict:
    out: dict[str, Any] = {
        "id": rec.id,
        "name": rec.name,
        "ip": rec.ip,
        "port": rec.port,
        "createdAt": rec.created_at,
        "settings": rec.settings,
    }
    return out


async def printer_info_async(request: Request, rec: PrinterRecord, *,
                             with_status: bool = False) -> dict:
    out = printer_info(request, rec)
    if with_status:
        out["status"] = await build_status(request, rec.id)
    return out