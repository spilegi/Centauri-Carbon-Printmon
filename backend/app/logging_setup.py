"""Structured application logging with an in-memory ring buffer for the UI."""
from __future__ import annotations

import collections
import json
import logging
import logging.handlers
import sys
import time
from typing import Any

_RING: collections.deque = collections.deque(maxlen=2000)


class RingBufferHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            entry = {
                "at": record.created,
                "level": record.levelname,
                "component": getattr(record, "component", record.name),
                "message": record.getMessage(),
            }
            if record.exc_info:
                entry["message"] += "\n" + logging.Formatter().formatException(record.exc_info)
            _RING.append(entry)
        except Exception:  # pragma: no cover - logging must never raise
            pass


def setup_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    # avoid duplicate handlers on re-init
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter(
        fmt='{"at": %(asctime)s, "level": "%(levelname)s", "logger": "%(name)s", "message": "%(message)s"}',
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    root.addHandler(stream)
    ring = RingBufferHandler()
    root.addHandler(ring)


def get_component_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"printguard.{name}")


class AuditLog:
    """Printer action audit trail persisted to the events table."""

    def __init__(self, db: Any) -> None:
        self._db = db
        self.log = get_component_logger("audit")

    async def record(self, printer_id: str | None, type_: str, message: str) -> None:
        await self._db.execute(
            "INSERT INTO events (printer_id, at, type, message) VALUES (?, ?, ?, ?)",
            (printer_id, time.time(), type_, message),
        )
        await self._db.commit()

    async def recent(self, printer_id: str | None = None, limit: int = 100) -> list[dict]:
        if printer_id:
            rows = await self._db.get_rows(
                "SELECT at, type, message FROM events WHERE printer_id = ? ORDER BY at DESC LIMIT ?",
                (printer_id, limit),
            )
        else:
            rows = await self._db.get_rows(
                "SELECT printer_id, at, type, message FROM events ORDER BY at DESC LIMIT ?",
                (limit,),
            )
        out = []
        for r in rows:
            item = {"at": r["at"], "type": r["type"], "message": r["message"]}
            if "printer_id" in r.keys():
                item["printerId"] = r["printer_id"]
            out.append(item)
        return out


def ring_entries(limit: int = 200) -> list[dict]:
    return list(_RING)[-limit:]