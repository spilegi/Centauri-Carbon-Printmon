"""Settings endpoints: AI, monitoring, system. Secrets never leave the server."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..deps import require_printer  # noqa: F401

router = APIRouter(prefix="/api/settings", tags=["settings"])

AI_SECRET_KEYS = ("apiKey", "fallbackApiKey")


def _ai_public(cfg: dict, health: dict) -> dict:
    out: dict[str, Any] = {
        "enabled": bool(cfg.get("enabled")),
        "endpoint": cfg.get("endpoint", ""),
        "apiKeySet": bool(cfg.get("apiKey")),
        "model": cfg.get("model", ""),
        "troubleshootingModel": cfg.get("troubleshootingModel") or None,
        "fallbackEndpoint": cfg.get("fallbackEndpoint") or None,
        "fallbackApiKeySet": bool(cfg.get("fallbackApiKey")),
        "fallbackModel": cfg.get("fallbackModel") or None,
        "timeoutS": cfg.get("timeoutS", 60.0),
        "temperature": cfg.get("temperature", 0.2),
        "maxTokens": cfg.get("maxTokens", 4000),
        "analysisIntervalS": cfg.get("analysisIntervalS", 120.0),
        "pauseConfidence": cfg.get("pauseConfidence", 0.75),
        "maxConcurrent": cfg.get("maxConcurrent", 2),
        "systemPrompt": cfg.get("systemPrompt") or None,
        "lastHealth": health,
    }
    return out


@router.get("/ai")
async def get_ai(request: Request):
    store = request.app.state.settings
    cfg = await store.get("ai")
    ai_client = request.app.state.ai_client
    health = await ai_client.health() if ai_client else {"ok": False, "at": None, "error": None}
    return _ai_public(cfg, health)


@router.put("/ai")
async def put_ai(body: dict, request: Request):
    store = request.app.state.settings
    patch = {k: v for k, v in body.items() if k in {
        "enabled", "endpoint", "apiKey", "model", "troubleshootingModel",
        "fallbackEndpoint", "fallbackApiKey", "fallbackModel", "timeoutS",
        "temperature", "maxTokens", "analysisIntervalS", "pauseConfidence",
        "maxConcurrent", "systemPrompt",
    }}
    # explicit clear flags (frontend contract, docs/FRONTEND_NOTES.md #2)
    if body.get("apiKeyClear"):
        patch["apiKey"] = ""
    if body.get("fallbackApiKeyClear"):
        patch["fallbackApiKey"] = ""
    # None means "leave unchanged"; "" explicitly clears
    if patch.get("apiKey") is None:
        patch.pop("apiKey", None)
    if patch.get("fallbackApiKey") is None:
        patch.pop("fallbackApiKey", None)
    cfg = await store.update("ai", patch)
    ai_client = request.app.state.ai_client
    if ai_client is not None:
        ai_client.reprobe_vision()  # endpoint/key/model may have changed
    health = await ai_client.health() if ai_client else {"ok": False, "at": None, "error": None}
    return _ai_public(cfg, health)


@router.post("/ai/test")
async def test_ai(request: Request, body: dict | None = None):
    ai_client = request.app.state.ai_client
    if ai_client is None:
        raise HTTPException(status_code=503, detail="AI client unavailable")
    body = body or {}  # bodyless POSTs must not 422 on FastAPI validation
    endpoint = (body.get("endpoint") or "").strip()
    if not endpoint:
        raise HTTPException(status_code=422, detail="endpoint required")
    # use the provided key if present, otherwise the stored one
    store = request.app.state.settings
    cfg = await store.get("ai")
    api_key = body.get("apiKey")
    if api_key is None:
        api_key = cfg.get("apiKey", "")
    model = body.get("model") or cfg.get("model", "")
    vision = bool(body.get("vision", True))
    try:
        return await ai_client.test_endpoint(endpoint, api_key or "", model, vision=vision)
    except Exception as exc:
        return {"ok": False, "endpoint": endpoint, "error": str(exc)}


@router.get("/ai/models")
async def ai_models(request: Request):
    ai_client = request.app.state.ai_client
    store = request.app.state.settings
    cfg = await store.get("ai")
    endpoint = request.query_params.get("endpoint") or cfg.get("endpoint") or ""
    api_key = request.query_params.get("apiKey")
    if api_key is None:
        api_key = cfg.get("apiKey", "")
    try:
        models = await ai_client.discover_models(endpoint or None, api_key or None)
        return {"models": models}
    except Exception as exc:
        return {"models": [], "error": str(exc)}


@router.get("/ai/stats")
async def ai_stats(request: Request, limit: int = 100):
    ai_client = request.app.state.ai_client
    return await ai_client.stats(limit=min(max(limit, 1), 500))


@router.get("/monitoring")
async def get_monitoring(request: Request):
    store = request.app.state.settings
    return await store.get("monitoring")


@router.put("/monitoring")
async def put_monitoring(body: dict, request: Request):
    store = request.app.state.settings
    allowed = {"controlMode", "monitorIntervalS", "cvIntervalS", "aiIntervalS",
               "categoryModes", "categorySensitivity", "pause"}
    patch = {k: v for k, v in body.items() if k in allowed}
    cfg = await store.update("monitoring", patch)
    return cfg


@router.get("/system")
async def get_system(request: Request):
    store = request.app.state.settings
    cfg = await store.get("system")
    out = {
        "storage": {
            "dataDir": str(request.app.state.config.data_dir),
            "maxStorageMb": cfg.get("storage", {}).get("maxStorageMb", 20480),
            "videoRetentionS": cfg.get("storage", {}).get("videoRetentionS", 7 * 24 * 3600),
            "bufferS": cfg.get("storage", {}).get("bufferS", 300.0),
            "timelapseEnabled": cfg.get("storage", {}).get("timelapseEnabled", True),
        },
        "logging": {"level": cfg.get("logging", {}).get("level", "INFO")},
    }
    return out


@router.put("/system")
async def put_system(body: dict, request: Request):
    store = request.app.state.settings
    patch: dict[str, Any] = {}
    storage = body.get("storage")
    if isinstance(storage, dict):
        allowed_storage = {"maxStorageMb", "videoRetentionS", "bufferS", "timelapseEnabled"}
        patch["storage"] = {k: v for k, v in storage.items() if k in allowed_storage}
    logging_cfg = body.get("logging")
    if isinstance(logging_cfg, dict) and "level" in logging_cfg:
        level = str(logging_cfg["level"]).upper()
        if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
            raise HTTPException(status_code=422, detail="invalid log level")
        patch["logging"] = {"level": level}
    cfg = await store.update("system", patch)
    if "logging" in patch:
        from ...logging_setup import setup_logging

        setup_logging(patch["logging"]["level"])
    return {
        "storage": {
            "dataDir": str(request.app.state.config.data_dir),
            **cfg.get("storage", {}),
        },
        "logging": cfg.get("logging", {}),
    }