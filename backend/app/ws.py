"""Dashboard WebSocket hub.

Single WS endpoint ``/ws?token=<session>``. Server pushes JSON frames
(contract: docs/API.md):
  {type:'status', printerId, status}
  {type:'failure', printerId, failure}            # full Failure object
  {type:'event', printerId, event}                # event = {at, type, message}
  {type:'ai', printerId, ai}
  {type:'monitor_state', printerId, state}
  {type:'health', health}                         # full system health object
Client may send {"ping":1}; the hub answers {"type":"pong"}.

The engine calls :data:`broadcast` through the ``engine.BROADCAST`` hook so
core modules never import FastAPI/WS specifics.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import WebSocket

from .db import json_dumps
from .logging_setup import get_component_logger

log = get_component_logger("ws")


class DashboardHub:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)
        log.debug("dashboard client connected (%d total)", len(self._clients))

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def send_json(self, ws: WebSocket, payload: dict) -> None:
        await ws.send_text(json_dumps(payload))

    async def broadcast(self, type_: str, payload: dict) -> None:
        """Push to every connected client; drop dead connections."""
        # payload first, discriminator last: a payload key named "type"
        # (e.g. event.type) must never clobber the frame discriminator
        frame = {**payload, "type": type_}
        async with self._lock:
            clients = list(self._clients)
        dead: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_text(json_dumps(frame))
            except Exception:
                dead.append(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    self._clients.discard(ws)

    async def handle_receive(self, ws: WebSocket, raw: Any) -> None:
        try:
            msg = json.loads(raw) if isinstance(raw, (str, bytes)) else {}
        except (json.JSONDecodeError, TypeError):
            return
        if msg.get("ping"):
            await self.send_json(ws, {"type": "pong"})

    @property
    def client_count(self) -> int:
        return len(self._clients)


def install_broadcast(hub: DashboardHub) -> None:
    """Wire the hub into the monitoring engine's broadcast hook."""
    from .monitoring import engine as engine_mod

    async def _broadcast(type_: str, payload: dict) -> None:
        await hub.broadcast(type_, payload)

    engine_mod.BROADCAST = _broadcast