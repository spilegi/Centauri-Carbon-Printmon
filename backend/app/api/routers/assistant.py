"""AI assistant chat endpoint (read-only troubleshooting)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/assistant", tags=["assistant"])


class ChatBody(BaseModel):
    message: str
    conversationId: str | None = None
    printerId: str | None = None


@router.post("/chat")
async def chat(body: ChatBody, request: Request):
    message = (body.message or "").strip()
    if not message:
        raise HTTPException(status_code=422, detail="message required")
    if len(message) > 8000:
        raise HTTPException(status_code=422, detail="message too long (max 8000 chars)")
    assistant = request.app.state.assistant
    printer_id = body.printerId
    if printer_id and request.app.state.registry.get(printer_id) is None:
        raise HTTPException(status_code=404, detail="printer not found")
    try:
        return await assistant.chat(message, body.conversationId, printer_id)
    except Exception as exc:
        # AI failures must not 500 the UI; report degraded instead
        return {
            "reply": f"The assistant could not answer right now: {exc}",
            "conversationId": body.conversationId,
            "contextUsed": [],
            "degraded": True,
        }