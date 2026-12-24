"""System endpoints: health, logs."""
from __future__ import annotations

import os
import time

from fastapi import APIRouter, Request

from ...logging_setup import ring_entries

router = APIRouter(tags=["system"])

_STARTED_AT = time.time()
_VERSION = "1.0.0"


def _cpu_mem() -> dict:
    try:
        import psutil  # optional dependency

        return {
            "percent": round(psutil.cpu_percent(interval=None), 1),
            "memPercent": round(psutil.virtual_memory().percent, 1),
        }
    except ImportError:
        # no psutil: read /proc directly (Linux)
        try:
            with open("/proc/loadavg") as fh:
                load1 = float(fh.read().split()[0])
            cores = os.cpu_count() or 1
            with open("/proc/meminfo") as fh:
                meminfo = dict(
                    line.split(":", 1)
                    for line in (l.strip() for l in fh) if ":" in line
                )
            total_kb = int(meminfo["MemTotal"].split()[0])
            avail_kb = int(meminfo.get("MemAvailable", "0").split()[0])
            return {
                "percent": round(min(100.0, load1 / cores * 100.0), 1),
                "memPercent": round((total_kb - avail_kb) / total_kb * 100, 1) if total_kb else 0.0,
            }
        except Exception:
            return {"percent": None, "memPercent": None}


@router.get("/api/health")
async def health(request: Request):
    """Unauthenticated liveness probe."""
    return await build_health(request)


@router.get("/api/system/health")
async def system_health(request: Request):
    return await build_health(request)


async def build_health(request: Request) -> dict:
    app = request.app.state
    db_ok = True
    try:
        await app.db.get_value("SELECT 1")
    except Exception:
        db_ok = False

    registry = app.registry
    total = len(registry.list())
    connected = sum(
        1 for r in registry.list()
        if (a := registry.adapter(r.id)) is not None and a.connected
    )

    ai_health = {"ok": False, "error": "not configured"}
    if app.ai_client is not None:
        ai_health = await app.ai_client.health()

    cameras = app.cameras
    cam_ok = sum(1 for f in cameras.values() if f.connected)
    cam_total = len(cameras)

    retention = getattr(app, "retention", None)
    used_mb = round(retention.used_mb(), 1) if retention else None
    max_mb = 20480
    try:
        sys_cfg = await app.settings.get("system")
        max_mb = float(sys_cfg.get("storage", {}).get("maxStorageMb", 20480))
    except Exception:
        pass

    return {
        "ok": db_ok,
        "components": {
            "database": db_ok,
            "scheduler": app.engine is not None,
            "printers": f"{connected}/{total}",
            "ai": ai_health,
            "camera": f"{cam_ok}/{cam_total}",
        },
        "cpu": _cpu_mem(),
        "storage": {"usedMb": used_mb, "maxMb": max_mb},
        "uptimeS": round(time.time() - _STARTED_AT, 1),
        "version": _VERSION,
    }


@router.get("/api/system/logs")
async def system_logs(request: Request, limit: int = 200):
    return ring_entries(limit=min(max(limit, 1), 2000))