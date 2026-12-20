"""Printer registry: persists printers, owns adapter lifecycle."""
from __future__ import annotations

import time
import uuid
from typing import Any, Callable

from ..db import Database, json_dumps, json_loads
from ..logging_setup import get_component_logger
from .base import PrinterAdapter
from .sdcp import CentauriSDCPAdapter

log = get_component_logger("registry")


class PrinterRecord:
    def __init__(self, row: Any):
        self.id: str = row["id"]
        self.name: str = row["name"]
        self.ip: str = row["ip"]
        self.port: int = row["port"]
        self.settings: dict[str, Any] = json_loads(row["settings"], {}) or {}
        self.attributes: dict[str, Any] = json_loads(row["attributes"], {}) or {}
        self.created_at: float = row["created_at"]


class PrinterRegistry:
    def __init__(self, db: Database, adapter_factory: Callable[[PrinterRecord], PrinterAdapter] | None = None):
        self._db = db
        self._records: dict[str, PrinterRecord] = {}
        self._adapters: dict[str, PrinterAdapter] = {}
        self._adapter_factory = adapter_factory or (
            lambda r: CentauriSDCPAdapter(r.id, r.name, r.ip, r.port)
        )

    # -- persistence ----------------------------------------------------------
    async def load_all(self) -> None:
        rows = await self._db.get_rows("SELECT * FROM printers ORDER BY created_at")
        self._records = {r["id"]: PrinterRecord(r) for r in rows}
        log.info("loaded %d printers", len(self._records))

    async def create(self, name: str, ip: str, port: int = 3030) -> PrinterRecord:
        rec = PrinterRecord.__new__(PrinterRecord)
        rec.id = uuid.uuid4().hex[:12]
        rec.name = name
        rec.ip = ip
        rec.port = port
        rec.settings = {}
        rec.attributes = {}
        rec.created_at = time.time()
        await self._db.execute(
            "INSERT INTO printers (id, name, ip, port, settings, attributes, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (rec.id, rec.name, rec.ip, rec.port, "{}", "{}", rec.created_at),
        )
        await self._db.commit()
        self._records[rec.id] = rec
        return rec

    async def update(self, printer_id: str, *, name: str | None = None, ip: str | None = None,
                     port: int | None = None, settings: dict | None = None) -> PrinterRecord | None:
        rec = self._records.get(printer_id)
        if rec is None:
            return None
        if name is not None:
            rec.name = name
        if ip is not None:
            rec.ip = ip
        if port is not None:
            rec.port = port
        if settings is not None:
            rec.settings = settings
        await self._db.execute(
            "UPDATE printers SET name = ?, ip = ?, port = ?, settings = ? WHERE id = ?",
            (rec.name, rec.ip, rec.port, json_dumps(rec.settings), printer_id),
        )
        await self._db.commit()
        return rec

    async def delete(self, printer_id: str) -> bool:
        if printer_id not in self._records:
            return False
        adapter = self._adapters.pop(printer_id, None)
        if adapter:
            await adapter.stop()
        await self._db.execute("DELETE FROM printers WHERE id = ?", (printer_id,))
        await self._db.commit()
        del self._records[printer_id]
        return True

    # -- access -----------------------------------------------------------------
    def get(self, printer_id: str) -> PrinterRecord | None:
        return self._records.get(printer_id)

    def list(self) -> list[PrinterRecord]:
        return list(self._records.values())

    def adapter(self, printer_id: str) -> PrinterAdapter | None:
        return self._adapters.get(printer_id)

    # -- lifecycle ----------------------------------------------------------------
    async def start_adapter(self, printer_id: str) -> PrinterAdapter | None:
        rec = self._records.get(printer_id)
        if rec is None:
            return None
        if printer_id in self._adapters:
            return self._adapters[printer_id]
        adapter = self._adapter_factory(rec)
        self._adapters[printer_id] = adapter
        await adapter.start()
        return adapter

    async def stop_adapter(self, printer_id: str) -> None:
        adapter = self._adapters.pop(printer_id, None)
        if adapter:
            await adapter.stop()

    async def stop_all(self) -> None:
        for adapter in list(self._adapters.values()):
            await adapter.stop()
        self._adapters.clear()

    async def save_attributes(self, printer_id: str, attrs: dict) -> None:
        rec = self._records.get(printer_id)
        if rec is None:
            return
        rec.attributes = attrs
        await self._db.execute(
            "UPDATE printers SET attributes = ? WHERE id = ?", (json_dumps(attrs), printer_id)
        )
        await self._db.commit()