"""Retention manager: enforces storage limits and video retention windows.

Runs as a background task owned by the application lifespan. Deletion is
always bounded and logged; it never blocks request handling.
"""
from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path
from typing import Any

from .db import Database
from .logging_setup import get_component_logger

log = get_component_logger("storage")

CHECK_INTERVAL_S = 300.0


class RetentionManager:
    def __init__(self, db: Database, media_dir: Path, settings_getter) -> None:
        self._db = db
        self._media = media_dir
        self._settings = settings_getter  # async () -> full settings dict
        self._task: asyncio.Task | None = None
        self._stopping = False

    async def start(self) -> None:
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name="retention")

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _run(self) -> None:
        while not self._stopping:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("retention pass failed")
            await asyncio.sleep(CHECK_INTERVAL_S)

    async def run_once(self) -> dict:
        """One cleanup pass. Returns a summary of what was removed."""
        cfg = await self._settings()
        storage = cfg.get("storage", {})
        summary: dict[str, Any] = {"deletedFiles": 0, "deletedBytes": 0, "prunedJobs": 0}

        # 1. video retention window: delete evidence media older than N days
        retention_s = float(storage.get("videoRetentionS", 7 * 24 * 3600))
        cutoff = time.time() - retention_s
        rows = await self._db.get_rows(
            "SELECT id, printer_id, evidence FROM failures WHERE detected_at < ?", (cutoff,))
        for r in rows:
            try:
                import json

                ev = json.loads(r["evidence"] or "{}")
            except (json.JSONDecodeError, TypeError):
                ev = {}
            for rel in self._evidence_paths(ev):
                p = self._media / r["printer_id"] / "failures" / r["id"] / rel
                if p.exists():
                    summary["deletedBytes"] += p.stat().st_size
                    p.unlink(missing_ok=True)
                    summary["deletedFiles"] += 1

        # 2. hard storage cap: evict oldest job media until under the limit
        max_mb = float(storage.get("maxStorageMb", 20480))
        used = self._dir_size_mb(self._media)
        if used > max_mb:
            rows = await self._db.get_rows(
                "SELECT id, printer_id FROM jobs ORDER BY started_at ASC")
            for r in rows:
                if used <= max_mb:
                    break
                job_dir = self._media / r["printer_id"] / "jobs" / r["id"]
                size = self._dir_size_mb(job_dir)
                if job_dir.exists():
                    shutil.rmtree(job_dir, ignore_errors=True)
                    used -= size
                    summary["deletedFiles"] += 1
                    summary["deletedBytes"] += int(size * 1024 * 1024)
                    summary["prunedJobs"] += 1
                    await self._db.execute(
                        "UPDATE jobs SET meta = json_set(meta, '$.pruned', 1) WHERE id = ?",
                        (r["id"],))
            await self._db.commit()

        if summary["deletedFiles"]:
            log.info("retention removed %d files (%.1f MB), pruned %d jobs",
                     summary["deletedFiles"], summary["deletedBytes"] / 1048576,
                     summary["prunedJobs"])
        return summary

    # -- helpers -----------------------------------------------------------------
    @staticmethod
    def _evidence_paths(evidence: dict) -> list[str]:
        out: list[str] = []
        for img in evidence.get("images") or []:
            # images are stored as /media/{printerId}/failures/{id}/{name}
            name = img.rsplit("/", 1)[-1]
            out.append(name)
        video = evidence.get("video")
        if video:
            out.append(video.rsplit("/", 1)[-1])
        return out

    def _dir_size_mb(self, path: Path) -> float:
        if not path.exists():
            return 0.0
        total = 0
        for p in path.rglob("*"):
            if p.is_file():
                total += p.stat().st_size
        return total / 1048576

    def used_mb(self) -> float:
        return self._dir_size_mb(self._media)