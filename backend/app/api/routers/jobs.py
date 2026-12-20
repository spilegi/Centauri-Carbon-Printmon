"""Jobs endpoints: local print history from the database."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from ...db import json_loads
from ..deps import require_printer  # noqa: F401  (kept for symmetry)

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def _job_dict(r) -> dict:
    return {
        "id": r["id"],
        "printerId": r["printer_id"],
        "filename": r["filename"],
        "taskId": r["task_id"],
        "status": r["status"],
        "startedAt": r["started_at"],
        "endedAt": r["ended_at"],
        "durationS": r["duration_s"],
        "layers": r["layers"],
        "filamentEstimateM": r["filament_estimate_m"],
        "filamentMeasured": bool(r["filament_measured"]),
        "meta": json_loads(r["meta"], {}) or {},
        "timelapseUrl": r["timelapse_path"],
    }


@router.get("")
async def list_jobs(request: Request, printerId: str | None = None,
                    status: str | None = None, limit: int = 50):
    db = request.app.state.db
    sql = "SELECT * FROM jobs WHERE 1=1"
    params: list = []
    if printerId:
        sql += " AND printer_id = ?"
        params.append(printerId)
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY started_at DESC LIMIT ?"
    params.append(min(max(limit, 1), 200))
    rows = await db.get_rows(sql, tuple(params))
    return [_job_dict(r) for r in rows]


@router.get("/{job_id}")
async def get_job(job_id: str, request: Request):
    db = request.app.state.db
    row = await db.get_row("SELECT * FROM jobs WHERE id = ?", (job_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="job not found")
    return _job_dict(row)