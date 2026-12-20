"""Historical learning and calibration storage.

V1 implements evidence-based calibration (no neural retraining):
- Visual baselines captured from successful prints for comparison.
- Filament / color / print-specific profiles stored per printer.
- Camera calibration profiles.
- Previously printed objects recognized by G-code MD5 (practical, honest
  recognition — not perceptual image matching).
- False-positive / false-negative feedback accounting.

Detection logic itself is never self-modified by feedback; feedback only
informs thresholds and reporting.
"""
from __future__ import annotations

import hashlib
import time
import uuid
from pathlib import Path
from typing import Any

from ..db import Database, json_dumps, json_loads
from ..logging_setup import get_component_logger

log = get_component_logger("history")


def gcode_md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()  # noqa: S324 - identity hash, not security


class HistoryStore:
    def __init__(self, db: Database, media_dir: Path) -> None:
        self._db = db
        self._media = media_dir

    # -- visual baselines -------------------------------------------------------
    async def save_baseline(self, printer_id: str, image_bytes: bytes, job_id: str | None,
                            kind: str = "successful_print") -> str:
        bid = uuid.uuid4().hex[:12]
        d = self._media / printer_id / "baselines"
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{bid}.jpg"
        path.write_bytes(image_bytes)
        await self._db.execute(
            "INSERT INTO baselines (id, printer_id, kind, filename, data, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (bid, printer_id, kind, str(path), json_dumps({"jobId": job_id}), time.time()),
        )
        await self._db.commit()
        return f"/media/{printer_id}/baselines/{bid}.jpg"

    async def latest_baselines(self, printer_id: str, kind: str = "successful_print",
                               limit: int = 3) -> list[dict]:
        rows = await self._db.get_rows(
            "SELECT id, filename, data, created_at FROM baselines "
            "WHERE printer_id = ? AND kind = ? ORDER BY created_at DESC LIMIT ?",
            (printer_id, kind, limit),
        )
        out = []
        for r in rows:
            try:
                rel = Path(r["filename"]).name
                url = f"/media/{printer_id}/baselines/{rel}"
            except Exception:
                url = None
            out.append({
                "id": r["id"], "url": url, "createdAt": r["created_at"],
                "meta": json_loads(r["data"], {}),
            })
        return out

    # -- object recognition by gcode identity ------------------------------------
    async def find_previous_jobs_by_md5(self, printer_id: str | None, md5: str,
                                         exclude_job_id: str | None = None) -> list[dict]:
        rows = await self._db.get_rows(
            "SELECT id, printer_id, filename, status, started_at, duration_s FROM jobs "
            "WHERE meta LIKE ? ORDER BY started_at DESC LIMIT 5",
            (f'%"{md5}"%',),
        )
        out = []
        for r in rows:
            if exclude_job_id and r["id"] == exclude_job_id:
                continue
            if printer_id and r["printer_id"] != printer_id:
                continue
            out.append({"id": r["id"], "printerId": r["printer_id"], "filename": r["filename"],
                        "status": r["status"], "startedAt": r["started_at"],
                        "durationS": r["duration_s"]})
        return out

    # -- profiles (stored in printer settings JSON) --------------------------------
    @staticmethod
    def get_filament_profile(printer_settings: dict) -> dict | None:
        cam = printer_settings.get("camera") or {}
        name = cam.get("filamentProfile")
        if not name:
            return None
        profiles = printer_settings.get("filamentProfiles") or {}
        return profiles.get(name)

    @staticmethod
    def upsert_filament_profile(printer_settings: dict, name: str,
                                profile: dict) -> dict:
        profiles = dict(printer_settings.get("filamentProfiles") or {})
        profiles[name] = {
            "colorHex": profile.get("colorHex"),
            "diameterMm": profile.get("diameterMm", 1.75),
            "material": profile.get("material", "PLA"),
            "updatedAt": time.time(),
        }
        settings = dict(printer_settings)
        settings["filamentProfiles"] = profiles
        cam = dict(settings.get("camera") or {})
        cam["filamentProfile"] = name
        settings["camera"] = cam
        return settings

    # -- feedback accounting --------------------------------------------------------
    async def feedback_stats(self, printer_id: str | None = None) -> dict:
        """False-positive / false-negative counts from user feedback."""
        if printer_id:
            rows = await self._db.get_rows(
                "SELECT feedback_accurate, COUNT(*) as n FROM failures "
                "WHERE printer_id = ? AND feedback_accurate IS NOT NULL "
                "GROUP BY feedback_accurate", (printer_id,))
        else:
            rows = await self._db.get_rows(
                "SELECT feedback_accurate, COUNT(*) as n FROM failures "
                "WHERE feedback_accurate IS NOT NULL GROUP BY feedback_accurate")
        stats = {"markedAccurate": 0, "markedInaccurate": 0}
        for r in rows:
            if r["feedback_accurate"]:
                stats["markedAccurate"] += r["n"]
            else:
                stats["markedInaccurate"] += r["n"]
        return stats