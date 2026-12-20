"""SQLite database access with WAL mode and forward-only migrations."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

import aiosqlite

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


class Database:
    """Thin async wrapper over aiosqlite with row factories and migrations."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._conn: aiosqlite.Connection | None = None

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self.migrate()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database not open")
        return self._conn

    # -- sync-ish helpers used by startup code (run on the event loop) ------
    async def execute(self, sql: str, params: tuple = ()) -> aiosqlite.Cursor:
        cur = await self.conn.execute(sql, params)
        return cur

    async def executemany(self, sql: str, seq: list[tuple]) -> None:
        await self.conn.executemany(sql, seq)

    async def commit(self) -> None:
        await self.conn.commit()

    async def get_row(self, sql: str, params: tuple = ()) -> Any:
        async with self.conn.execute(sql, params) as cur:
            return await cur.fetchone()

    async def get_rows(self, sql: str, params: tuple = ()) -> list[Any]:
        async with self.conn.execute(sql, params) as cur:
            return list(await cur.fetchall())

    async def get_value(self, sql: str, params: tuple = (), default: Any = None) -> Any:
        row = await self.get_row(sql, params)
        if row is None:
            return default
        try:
            keys = row.keys()
        except AttributeError:
            return default
        return row[keys[0]] if keys else default

    # -- migrations ----------------------------------------------------------
    async def migrate(self) -> None:
        await self.conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version INTEGER PRIMARY KEY, applied_at REAL NOT NULL)"
        )
        applied = {
            r["version"]
            for r in await self.get_rows("SELECT version FROM schema_migrations")
        }
        files = sorted(MIGRATIONS_DIR.glob("[0-9]*_*.sql"))
        import time

        for f in files:
            version = int(f.name.split("_", 1)[0])
            if version in applied:
                continue
            sql = f.read_text()
            try:
                await self.conn.executescript(sql)
                await self.conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, time.time()),
                )
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise

    # -- convenience for settings store (sync interface used by SettingsStore)
    # SettingsStore calls get_row/execute/commit which are async; we adapt by
    # running them on the loop. SettingsStore is only used from async context.


def json_dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), default=str)


def json_loads(raw: Any, default: Any = None) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default