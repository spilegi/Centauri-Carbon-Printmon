"""Failure endpoints: detection history + user feedback."""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..deps import failure_to_dict, require_printer  # noqa: F401

router = APIRouter(prefix="/api/failures", tags=["failures"])


class FeedbackBody(BaseModel):
    accurate: bool
    note: str | None = None


@router.get("")
async def list_failures(request: Request, printerId: str | None = None, limit: int = 50):
    db = request.app.state.db
    sql = "SELECT * FROM failures WHERE 1=1"
    params: list = []
    if printerId:
        sql += " AND printer_id = ?"
        params.append(printerId)
    sql += " ORDER BY detected_at DESC LIMIT ?"
    params.append(min(max(limit, 1), 200))
    rows = await db.get_rows(sql, tuple(params))
    return [failure_to_dict(r) for r in rows]


@router.get("/{failure_id}")
async def get_failure(failure_id: str, request: Request):
    db = request.app.state.db
    row = await db.get_row("SELECT * FROM failures WHERE id = ?", (failure_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="failure not found")
    return failure_to_dict(row)


@router.post("/{failure_id}/feedback")
async def feedback(failure_id: str, body: FeedbackBody, request: Request):
    db = request.app.state.db
    row = await db.get_row("SELECT id FROM failures WHERE id = ?", (failure_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="failure not found")
    await db.execute(
        "UPDATE failures SET feedback_accurate = ?, feedback_note = ?, feedback_at = ? "
        "WHERE id = ?",
        (1 if body.accurate else 0, (body.note or "")[:2000] or None, time.time(), failure_id),
    )
    await db.commit()
    return {"ok": True}