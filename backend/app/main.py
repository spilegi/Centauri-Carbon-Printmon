"""PrintGuard application factory and entrypoint.

Wires every subsystem together:

  Database -> SettingsStore -> AuthManager -> PrinterRegistry -> adapters
           -> CameraFeed(s) -> MonitoringEngine (per-printer workers)
           -> AIClient / Assistant -> EvidenceStore / HistoryStore
           -> RetentionManager -> Dashboard WebSocket hub -> HTTP routers

``create_app(config=None, adapter_factory=None)`` is the test seam: pass a
mock ``adapter_factory`` to run the whole stack against simulated printers.
"""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .ai.assistant import Assistant
from .ai.client import AIClient
from .api.routers import (assistant as assistant_router, auth as auth_router,
                          failures as failures_router, jobs as jobs_router,
                          maintenance as maintenance_router, printers as printers_router,
                          settings as settings_router, stats as stats_router,
                          system as system_router)
from .config import AppConfig, SettingsStore
from .db import Database
from .logging_setup import AuditLog, get_component_logger, setup_logging
from .monitoring.engine import MonitoringEngine
from .monitoring.evidence import EvidenceStore
from .monitoring.history import HistoryStore
from .printers.base import PrinterAdapter
from .printers.registry import PrinterRecord, PrinterRegistry
from .security import AuthManager, AuthMiddleware, get_token
from .storage import RetentionManager
from .ws import DashboardHub, install_broadcast

log = get_component_logger("main")

VERSION = "1.0.0"
STATUS_BROADCAST_INTERVAL_S = 2.0


def _frontend_dist() -> Path | None:
    env = os.environ.get("PRINTGUARD_STATIC_DIR")
    candidates = []
    if env:
        candidates.append(Path(env))
    # repo layout: backend/app/main.py -> ../../frontend/dist
    candidates.append(Path(__file__).resolve().parents[2] / "frontend" / "dist")
    # installed layout: share/printguard/static
    candidates.append(Path.home() / ".local/share/printguard/static")
    for c in candidates:
        if (c / "index.html").exists():
            return c
    return None


def create_app(
    config: AppConfig | None = None,
    adapter_factory: Callable[[PrinterRecord], PrinterAdapter] | None = None,
) -> FastAPI:
    config = config or AppConfig()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state = app.state
        # -- startup ---------------------------------------------------------
        config.ensure_dirs()
        setup_logging("INFO")

        await state.db.open()
        generated = await state.auth.ensure_user("admin", config.admin_password or None)
        if generated:
            log.warning("=" * 60)
            log.warning("PrintGuard: no admin password configured.")
            log.warning("Generated admin password (shown once): %s", generated)
            log.warning("Set PRINTGUARD_ADMIN_PASSWORD to choose your own.")
            log.warning("=" * 60)
        else:
            log.info("admin user ready")

        await state.registry.load_all()
        # start adapters + monitoring workers for every known printer
        for rec in state.registry.list():
            try:
                await state.registry.start_adapter(rec.id)
                await state.engine.start_printer(rec.id)
            except Exception:
                log.exception("failed to start printer %s", rec.name)

        await state.retention.start()
        status_task = asyncio.create_task(_status_broadcast_loop(app),
                                         name="status-broadcast")
        log.info("PrintGuard %s started on %s:%d (data: %s)",
                 VERSION, config.host, config.port, config.data_dir)
        try:
            yield
        finally:
            # -- graceful shutdown ---------------------------------------------
            status_task.cancel()
            try:
                await status_task
            except (asyncio.CancelledError, Exception):
                pass
            await state.retention.stop()
            await state.engine.stop_all()
            await state.registry.stop_all()
            for feed in list(state.cameras.values()):
                await feed.stop()
            state.cameras.clear()
            await state.ai_client.close()
            await state.db.close()
            log.info("PrintGuard stopped cleanly")

    app = FastAPI(title="PrintGuard", version=VERSION, lifespan=lifespan)

    # -- services (assigned before middleware so auth can find them) ----------
    db = Database(config.db_path)
    settings_store = SettingsStore(db)

    async def _full_settings() -> dict:
        return {
            "ai": await settings_store.get("ai"),
            "monitoring": await settings_store.get("monitoring"),
            "system": await settings_store.get("system"),
        }

    async def _monitoring_settings() -> dict:
        return await settings_store.get("monitoring")

    ai_client = AIClient(db, _ai_section_getter(settings_store))
    evidence = EvidenceStore(config.media_dir)
    history = HistoryStore(db, config.media_dir)
    audit = AuditLog(db)
    auth = AuthManager(db)
    registry = PrinterRegistry(db, adapter_factory=adapter_factory)
    hub = DashboardHub()
    cameras: dict[str, Any] = {}
    engine = MonitoringEngine(
        registry, db, _full_settings, _monitoring_settings, ai_client,
        evidence, history, audit, config.media_dir, cameras=cameras,
    )
    assistant = Assistant(db, ai_client, registry, cameras)
    retention = RetentionManager(db, config.media_dir, _full_settings)

    app.state.config = config
    app.state.db = db
    app.state.settings = settings_store
    app.state.auth = auth
    app.state.registry = registry
    app.state.engine = engine
    app.state.ai_client = ai_client
    app.state.assistant = assistant
    app.state.evidence = evidence
    app.state.history = history
    app.state.audit = audit
    app.state.hub = hub
    app.state.cameras = cameras
    app.state.retention = retention

    # engine broadcasts through the hub
    install_broadcast(hub)

    # -- middleware ------------------------------------------------------------
    app.add_middleware(AuthMiddleware)

    # -- routes ------------------------------------------------------------------
    app.include_router(auth_router.router)
    app.include_router(printers_router.router)
    app.include_router(jobs_router.router)
    app.include_router(failures_router.router)
    app.include_router(settings_router.router)
    app.include_router(system_router.router)
    app.include_router(stats_router.router)
    app.include_router(maintenance_router.router)
    app.include_router(assistant_router.router)

    # media files (evidence images/videos, timelapses, baselines)
    config.media_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/media", StaticFiles(directory=str(config.media_dir)), name="media")

    # dashboard websocket
    @app.websocket("/ws")
    async def dashboard_ws(ws: WebSocket):
        token = get_token(ws)
        user = await auth.user_for_token(token) if token else None
        if user is None:
            await ws.close(code=4401)
            return
        await hub.connect(ws)
        try:
            while True:
                raw = await ws.receive_text()
                await hub.handle_receive(ws, raw)
        except WebSocketDisconnect:
            pass
        except Exception:
            log.debug("ws error", exc_info=True)
        finally:
            await hub.disconnect(ws)

    # frontend static serving (built SPA) — optional in dev mode
    dist = _frontend_dist()
    if dist is not None:
        if (dist / "assets").exists():
            app.mount("/assets", StaticFiles(directory=str(dist / "assets")),
                      name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa(full_path: str):
            if full_path.startswith("api/"):
                return JSONResponse({"detail": "not found"}, status_code=404)
            candidate = (dist / full_path).resolve()
            try:
                candidate.relative_to(dist.resolve())
            except ValueError:
                return JSONResponse({"detail": "not found"}, status_code=404)
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")
    else:
        @app.get("/", include_in_schema=False)
        async def no_frontend():
            return JSONResponse({
                "name": "PrintGuard", "version": VERSION,
                "hint": "frontend not built; API is available under /api and /docs",
            })

    return app


def _ai_section_getter(settings_store: SettingsStore):
    async def _get() -> dict:
        return await settings_store.get("ai")

    return _get


async def _status_broadcast_loop(app: FastAPI) -> None:
    """Periodically push PrinterStatus frames to connected dashboards."""
    from .api.deps import build_status
    from .api.routers.system import build_health

    shim = _RequestShim(app)
    tick = 0
    while True:
        await asyncio.sleep(STATUS_BROADCAST_INTERVAL_S)
        try:
            hub: DashboardHub = app.state.hub
            if hub.client_count == 0:
                continue
            registry = app.state.registry
            for rec in registry.list():
                status = await build_status(shim, rec.id)
                await hub.broadcast("status", {"printerId": rec.id, "status": status})
            tick += 1
            # full health is heavier (AI stats, disk usage): push every ~30s
            if tick % max(1, round(30 / STATUS_BROADCAST_INTERVAL_S)) == 0:
                health = await build_health(shim)
                await hub.broadcast("health", {"health": health})
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("status broadcast failed", exc_info=True)


class _RequestShim:
    """Minimal Request-like object for build_status (needs app + url only)."""

    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.state = app.state


def main() -> None:
    import uvicorn

    config = AppConfig()
    app = create_app(config)
    uvicorn.run(app, host=config.host, port=config.port, log_level="warning")


if __name__ == "__main__":
    main()