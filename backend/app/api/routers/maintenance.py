"""Maintenance reminders (manual tracking, no notifications in V1)."""
from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/maintenance", tags=["maintenance"])


class CreateBody(BaseModel):
    printerId: str | None = None
    name: str
    intervalHours: float
    notes: str | None = None


def _entry(r) -> dict:
    last = r["last_done_at"]
    interval_s = float(r["interval_hours"]) * 3600
    next_due = (last + interval_s) if last else None
    overdue = bool(next_due is not None and next_due < time.time())
    return {
        "id": r["id"],
        "printerId": r["printer_id"],
        "name": r["name"],
        "intervalHours": r["interval_hours"],
        "lastDoneAt": last,
        "nextDueAt": next_due,
        "overdue": overdue,
        "notes": r["notes"],
    }


@router.get("")
async def list_items(request: Request, printerId: str | None = None):
    db = request.app.state.db
    if printerId:
        rows = await db.get_rows(
            "SELECT * FROM maintenance WHERE printer_id = ? ORDER BY name", (printerId,))
    else:
        rows = await db.get_rows("SELECT * FROM maintenance ORDER BY name")
    return [_entry(r) for r in rows]


@router.post("")
async def create_item(body: CreateBody, request: Request):
    if body.intervalHours <= 0:
        raise HTTPException(status_code=422, detail="intervalHours must be > 0")
    if body.printerId:
        rec = request.app.state.registry.get(body.printerId)
        if rec is None:
            raise HTTPException(status_code=404, detail="printer not found")
    db = request.app.state.db
    item_id = uuid.uuid4().hex[:12]
    await db.execute(
        "INSERT INTO maintenance (id, printer_id, name, interval_hours, last_done_at, "
        "notes, created_at) VALUES (?, ?, ?, ?, NULL, ?, ?)",
        (item_id, body.printerId, body.name.strip(), body.intervalHours,
         body.notes, time.time()),
    )
    await db.commit()
    row = await db.get_row("SELECT * FROM maintenance WHERE id = ?", (item_id,))
    return _entry(row)


@router.post("/{item_id}/done")
async def mark_done(item_id: str, request: Request):
    db = request.app.state.db
    row = await db.get_row("SELECT id FROM maintenance WHERE id = ?", (item_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="maintenance item not found")
    await db.execute("UPDATE maintenance SET last_done_at = ? WHERE id = ?",
                     (time.time(), item_id))
    await db.commit()
    return {"ok": True}


@router.delete("/{item_id}")
async def delete_item(item_id: str, request: Request):
    db = request.app.state.db
    row = await db.get_row("SELECT id FROM maintenance WHERE id = ?", (item_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="maintenance item not found")
    await db.execute("DELETE FROM maintenance WHERE id = ?", (item_id,))
    await db.commit()
    return {"ok": True}