"""Application bootstrap configuration and persisted settings store.

Bootstrap config (data dir, host/port, admin password) comes from env vars
PRINTGUARD_DATA_DIR / PRINTGUARD_HOST / PRINTGUARD_PORT / PRINTGUARD_ADMIN_PASSWORD
with sane defaults. All user-facing settings (AI, monitoring, system) are persisted
in the SQLite ``settings`` table as JSON sections and managed through the API.
"""
from __future__ import annotations

import asyncio
import copy
import os
import secrets
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Canonical failure categories (contract: docs/API.md)
# ---------------------------------------------------------------------------
FAILURE_CATEGORIES = [
    "extrusion_failure",
    "partial_extrusion",
    "clog",
    "midair_printing",
    "spaghetti",
    "detachment",
    "warping",
    "layer_shift",
    "first_layer",
    "no_progress",
    "temperature",
    "camera_frozen",
    "camera_unavailable",
    "connectivity",
    "unknown",
]

CONTROL_MODES = ("disabled", "monitor", "auto_pause")

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
DEFAULT_MONITORING: dict[str, Any] = {
    "controlMode": "monitor",  # new printers default to monitor-only
    "monitorIntervalS": 2.0,
    "cvIntervalS": 5.0,
    "aiIntervalS": 120.0,
    "categoryModes": {c: "monitor" for c in FAILURE_CATEGORIES},
    "categorySensitivity": {c: 0.5 for c in FAILURE_CATEGORIES},
    "pause": {
        "minConfidence": 0.75,
        "confirmObservations": 3,
        "cooldownS": 180.0,
        "verifyTimeoutS": 30.0,
    },
}

DEFAULT_AI: dict[str, Any] = {
    "enabled": False,
    "endpoint": "",
    "apiKey": "",
    "model": "",
    "troubleshootingModel": "",
    "fallbackEndpoint": "",
    "fallbackApiKey": "",
    "fallbackModel": "",
    "timeoutS": 60.0,
    "temperature": 0.2,
    "maxTokens": 2000,
    "analysisIntervalS": 120.0,
    "pauseConfidence": 0.75,
    "maxConcurrent": 2,
    "systemPrompt": "",
}

DEFAULT_SYSTEM_PROMPT = (
    "You are PrintGuard, an autonomous monitor for FDM 3D printers (Elegoo Centauri "
    "Carbon over SDCP). You analyze webcam frames, printer telemetry, computer-vision "
    "signals and G-code expectations to detect printing problems, prioritizing silent "
    "extrusion failures (printer moving normally but depositing little or no filament). "
    "You are advisory only: you cannot command the printer. Respond with strict JSON."
)

DEFAULT_SYSTEM: dict[str, Any] = {
    "storage": {
        "maxStorageMb": 20480,
        "videoRetentionS": 7 * 24 * 3600,
        "bufferS": 300.0,
        "timelapseEnabled": True,
    },
    "logging": {"level": "INFO"},
}


def _default_section(name: str) -> dict[str, Any]:
    if name == "ai":
        d = copy.deepcopy(DEFAULT_AI)
        d["systemPrompt"] = DEFAULT_SYSTEM_PROMPT
        return d
    if name == "monitoring":
        return copy.deepcopy(DEFAULT_MONITORING)
    if name == "system":
        return copy.deepcopy(DEFAULT_SYSTEM)
    raise KeyError(name)


# Sensitivity hints for categories that should not default to 0.5
_SENSITIVITY_DEFAULTS = {
    "camera_frozen": 0.7,
    "camera_unavailable": 0.7,
    "connectivity": 0.7,
    "no_progress": 0.6,
    "extrusion_failure": 0.6,
}
for _c, _s in _SENSITIVITY_DEFAULTS.items():
    DEFAULT_MONITORING["categorySensitivity"][_c] = _s


# ---------------------------------------------------------------------------
# Bootstrap config
# ---------------------------------------------------------------------------
class AppConfig:
    def __init__(
        self,
        data_dir: str | None = None,
        host: str | None = None,
        port: int | None = None,
        admin_password: str | None = None,
    ) -> None:
        self.data_dir = Path(
            data_dir
            or os.environ.get("PRINTGUARD_DATA_DIR")
            or str(Path.home() / ".local/share/printguard")
        )
        self.host = host or os.environ.get("PRINTGUARD_HOST", "0.0.0.0")
        self.port = int(port or os.environ.get("PRINTGUARD_PORT", "8099"))
        self.admin_password = admin_password or os.environ.get("PRINTGUARD_ADMIN_PASSWORD") or ""
        self.generated_password: str | None = None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "printguard.db"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def gcode_dir(self) -> Path:
        return self.data_dir / "gcode"

    def ensure_dirs(self) -> None:
        for p in (self.data_dir, self.media_dir, self.uploads_dir, self.gcode_dir):
            p.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Persisted settings store (SQLite backed, thread safe, cached)
# ---------------------------------------------------------------------------
class SettingsStore:
    """Persisted JSON settings sections with in-process cache.

    Async API (DB-backed). Cache hits perform no I/O.
    """

    def __init__(self, db: "DatabaseLike") -> None:  # noqa: F821
        self._db = db
        self._cache: dict[str, dict[str, Any]] = {}
        # asyncio (not threading) lock: callers are coroutines on one event
        # loop and the lock is held across awaits (DB reads).
        self._lock = asyncio.Lock()

    async def _load(self, section: str) -> dict[str, Any]:
        import json

        row = await self._db.get_row("SELECT value FROM settings WHERE key = ?", (section,))
        if row is None:
            return _default_section(section)
        try:
            stored = json.loads(row["value"])
        except (json.JSONDecodeError, TypeError):
            return _default_section(section)
        base = _default_section(section)
        _deep_merge(base, stored)
        return base

    async def get(self, section: str) -> dict[str, Any]:
        async with self._lock:
            if section not in self._cache:
                self._cache[section] = await self._load(section)
            return copy.deepcopy(self._cache[section])

    async def update(self, section: str, patch: dict[str, Any]) -> dict[str, Any]:
        import json

        async with self._lock:
            current = await self._load(section)
            _deep_merge(current, patch)
            self._cache[section] = current
            await self._db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (section, json.dumps(current)),
            )
            await self._db.commit()
            return copy.deepcopy(current)

    async def public(self, section: str, secret_keys: tuple[str, ...] = ()) -> dict[str, Any]:
        """Return section without secret fields (replaced by *Set booleans)."""
        data = await self.get(section)
        out = {}
        for k, v in data.items():
            if k in secret_keys:
                out[k + "Set"] = bool(v)
                continue
            out[k] = v
        return out

    async def redact(self, section: str) -> dict[str, Any]:
        """Public view where secrets are booleans (for API responses)."""
        secrets_map = {
            "ai": ("apiKey", "fallbackApiKey"),
        }
        return await self.public(section, secrets_map.get(section, ()))


def _deep_merge(base: dict, patch: dict) -> None:
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v


def generate_password() -> str:
    return secrets.token_urlsafe(12)