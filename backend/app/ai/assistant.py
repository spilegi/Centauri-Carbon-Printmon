"""Read-only AI troubleshooting assistant.

Builds context from the local database (telemetry, failure/print history,
G-code metadata, maintenance records) plus the current webcam frame, then
asks the configured AI model. The assistant cannot execute printer commands:
its tool surface is data retrieval only.
"""
from __future__ import annotations

import base64
import uuid
from typing import Any

from ..db import Database, json_loads
from ..logging_setup import get_component_logger
from .client import AIUnavailable, AIClient
from .prompts import TROUBLESHOOTER_PROMPT

log = get_component_logger("assistant")

MAX_CONTEXT_FAILURES = 5
MAX_CONTEXT_JOBS = 5


class Assistant:
    def __init__(self, db: Database, ai_client: AIClient, registry: Any,
                 cameras: dict) -> None:
        self._db = db
        self._ai = ai_client
        self._registry = registry
        self._cameras = cameras

    async def chat(self, message: str, conversation_id: str | None,
                   printer_id: str | None) -> dict:
        context_used: list[str] = []
        context_parts: list[dict] = []

        # -- current telemetry + frame -----------------------------------------
        if printer_id:
            state = self._latest_state(printer_id)
            if state:
                context_parts.append({"type": "text", "text": "CURRENT TELEMETRY:\n" + state})
                context_used.append("telemetry")
            frame = self._current_frame(printer_id)
            if frame:
                context_parts.append({"type": "text", "text": "CURRENT WEBCAM FRAME:"})
                context_parts.append({
                    "type": "image_url",
                    "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(frame).decode()},
                })
                context_used.append("webcam frame")

        # -- failure history ------------------------------------------------------
        frows = await self._db.get_rows(
            "SELECT category, confidence, explanation, detected_at, mode FROM failures "
            "ORDER BY detected_at DESC LIMIT ?", (MAX_CONTEXT_FAILURES,))
        if frows:
            context_parts.append({"type": "text", "text": "RECENT FAILURES:\n" + str([
                {k: r[k] for k in r.keys()} for r in frows])})
            context_used.append("failure history")

        # -- job history ------------------------------------------------------------
        jrows = await self._db.get_rows(
            "SELECT filename, status, started_at, duration_s, layers, meta FROM jobs "
            "ORDER BY started_at DESC LIMIT ?", (MAX_CONTEXT_JOBS,))
        if jrows:
            jobs = []
            for r in jrows:
                meta = json_loads(r["meta"], {}) or {}
                jobs.append({
                    "filename": r["filename"], "status": r["status"],
                    "startedAt": r["started_at"], "durationS": r["duration_s"],
                    "layers": r["layers"],
                    "gcode": {k: meta.get(k) for k in
                              ("totalLayers", "totalExtrusionMm", "syncQuality") if k in meta},
                })
            context_parts.append({"type": "text", "text": "RECENT JOBS:\n" + str(jobs)})
            context_used.append("job/gcode history")

        # -- maintenance -----------------------------------------------------------------
        mrows = await self._db.get_rows(
            "SELECT name, interval_hours, last_done_at FROM maintenance "
            "ORDER BY last_done_at DESC LIMIT 10")
        if mrows:
            context_parts.append({"type": "text", "text": "MAINTENANCE RECORDS:\n" + str([
                {k: r[k] for k in r.keys()} for r in mrows])})
            context_used.append("maintenance history")

        if not context_parts:
            context_parts.append({"type": "text", "text": "(no printer context available)"})

        messages = [
            {"role": "system", "content": TROUBLESHOOTER_PROMPT},
            {"role": "user", "content": context_parts + [
                {"type": "text", "text": "USER QUESTION:\n" + message[:4000]}
            ]},
        ]

        try:
            result = await self._ai.chat(messages, use_fallback=True)
        except AIUnavailable as exc:
            return {
                "reply": f"The AI service is unavailable right now ({exc}). Printer monitoring "
                         "and computer vision continue normally.",
                "conversationId": conversation_id or uuid.uuid4().hex,
                "contextUsed": context_used,
                "degraded": True,
            }
        return {
            "reply": result["content"],
            "conversationId": conversation_id or uuid.uuid4().hex,
            "contextUsed": context_used,
            "latencyMs": result.get("latencyMs"),
        }

    # -- context helpers (read-only) ------------------------------------------------
    def _latest_state(self, printer_id: str) -> str | None:
        adapter = self._registry.adapter(printer_id)
        if adapter is None:
            return None
        state = adapter.latest_state()
        if state is None:
            return None
        return (
            f"machine={state.machine_state} print={state.print.state} "
            f"file={state.print.filename} layer={state.print.current_layer}/"
            f"{state.print.total_layers} progress={state.print.progress_pct}% "
            f"nozzle={state.temps.nozzle}/{state.temps.nozzle_target} "
            f"bed={state.temps.bed}/{state.temps.bed_target} "
            f"pos={state.position.x},{state.position.y},{state.position.z}"
        )

    def _current_frame(self, printer_id: str) -> bytes | None:
        feed = self._cameras.get(printer_id)
        return feed.snapshot() if feed else None