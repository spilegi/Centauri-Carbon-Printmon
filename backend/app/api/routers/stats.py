"""Aggregate statistics across jobs and failures."""
from __future__ import annotations

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/stats", tags=["stats"])


@router.get("/overview")
async def overview(request: Request):
    db = request.app.state.db
    registry = request.app.state.registry

    rows = await db.get_rows("SELECT status, duration_s, filament_estimate_m, "
                             "filament_measured, started_at, ended_at FROM jobs")
    jobs = {"total": 0, "completed": 0, "failed": 0, "cancelled": 0}
    total_hours = 0.0
    durations: list[float] = []
    filament_m = 0.0
    for r in rows:
        jobs["total"] += 1
        st = r["status"]
        if st == "completed":
            jobs["completed"] += 1
        elif st == "failed":
            jobs["failed"] += 1
        elif st == "cancelled":
            jobs["cancelled"] += 1
        if r["duration_s"]:
            durations.append(float(r["duration_s"]))
            total_hours += float(r["duration_s"]) / 3600.0
        if r["filament_estimate_m"]:
            filament_m += float(r["filament_estimate_m"])

    terminal = jobs["completed"] + jobs["failed"] + jobs["cancelled"]
    # successRate is a 0..1 ratio (frontend contract decision, docs/FRONTEND_NOTES.md)
    success_rate = round(jobs["completed"] / terminal, 3) if terminal else None

    frows = await db.get_rows(
        "SELECT category, COUNT(*) as n FROM failures "
        "GROUP BY category ORDER BY n DESC")
    failure_by_category = [{"category": r["category"], "count": r["n"]} for r in frows]

    # time saved: auto-paused failures prevented continued bad extrusion.
    # Estimate = time between detection and resolution/pause for auto_pause actions.
    arows = await db.get_rows(
        "SELECT detected_at, resolved_at, action FROM failures WHERE mode = 'auto_pause'")
    time_saved = 0.0
    for r in arows:
        end = r["resolved_at"] or (r["detected_at"] + 300)  # capped estimate
        time_saved += max(0.0, float(end) - float(r["detected_at"]))

    per_printer = []
    for rec in registry.list():
        prows = await db.get_rows(
            "SELECT status FROM jobs WHERE printer_id = ?", (rec.id,))
        p_terminal = sum(1 for r in prows if r["status"] in
                         ("completed", "failed", "cancelled"))
        p_completed = sum(1 for r in prows if r["status"] == "completed")
        per_printer.append({
            "printerId": rec.id,
            "name": rec.name,
            "jobs": len(prows),
            "successRate": round(p_completed / p_terminal, 3) if p_terminal else None,
        })

    return {
        "jobs": jobs,
        "successRate": success_rate,
        "failureByCategory": failure_by_category,
        "totalPrintHours": round(total_hours, 2),
        "avgDurationS": round(sum(durations) / len(durations), 1) if durations else None,
        "filamentSavedM": {"value": round(filament_m, 2), "estimated": True},
        "timeSavedS": {"value": round(time_saved, 1), "estimated": True},
        "perPrinter": per_printer,
    }