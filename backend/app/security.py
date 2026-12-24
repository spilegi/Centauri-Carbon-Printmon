"""Authentication: PBKDF2 password hashing, session cookies, auth dependency."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

SESSION_COOKIE = "pg_session"
SESSION_TTL_S = 7 * 24 * 3600
_PBKDF2_ROUNDS = 240_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${_PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, rounds, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(rounds))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except (ValueError, AttributeError):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


class AuthManager:
    def __init__(self, db: Any) -> None:
        self._db = db

    async def ensure_user(self, username: str, password: str | None) -> str | None:
        """Create admin user if missing. Returns generated password if one was made."""
        row = await self._db.get_row("SELECT username FROM users WHERE username = ?", (username,))
        if row is not None:
            return None
        generated = password is None or password == ""
        if generated:
            from .config import generate_password

            password = generate_password()
        await self._db.execute(
            "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
            (username, hash_password(password), time.time()),
        )
        await self._db.commit()
        return password if generated else None

    async def login(self, username: str, password: str) -> tuple[bool, str | None]:
        row = await self._db.get_row(
            "SELECT password_hash FROM users WHERE username = ?", (username,)
        )
        if row is None:
            # constant-ish time for unknown user
            verify_password(password, hash_password("dummy-compare"))
            return False, None
        ok = verify_password(password, row["password_hash"])
        if ok:
            token = new_token()
            await self._db.execute(
                "INSERT INTO sessions (token_hash, username, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (token_hash(token), username, time.time(), time.time() + SESSION_TTL_S),
            )
            await self._db.commit()
            return True, token
        return False, None

    async def logout(self, token: str) -> None:
        await self._db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(token),))
        await self._db.commit()

    async def user_for_token(self, token: str) -> str | None:
        row = await self._db.get_row(
            "SELECT username FROM sessions WHERE token_hash = ? AND expires_at > ?",
            (token_hash(token), time.time()),
        )
        return row["username"] if row else None

    async def set_password(self, username: str, password: str) -> None:
        await self._db.execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (hash_password(password), username),
        )
        await self._db.commit()

    async def cleanup_expired(self) -> None:
        await self._db.execute("DELETE FROM sessions WHERE expires_at <= ?", (time.time(),))
        await self._db.commit()


def get_token(request: Request) -> str | None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        return token
    # WebSocket / image clients can pass ?token=
    return request.query_params.get("token")


class AuthMiddleware(BaseHTTPMiddleware):
    """Enforces authentication on /api/* except login/health. Sets request.state.user."""

    EXEMPT_PREFIXES = ("/api/auth/login", "/api/health")

    async def dispatch(self, request: Request, call_next):
        request.state.user = None
        path = request.url.path
        if path.startswith("/api") and not any(
            path == p or path.startswith(p + "/") for p in self.EXEMPT_PREFIXES
        ):
            token = get_token(request)
            if not token:
                from fastapi.responses import JSONResponse

                return JSONResponse({"detail": "authentication required"}, status_code=401)
            auth: AuthManager | None = getattr(request.app.state, "auth", None)
            user = await auth.user_for_token(token) if auth else None
            if user is None:
                from fastapi.responses import JSONResponse

                return JSONResponse({"detail": "session expired"}, status_code=401)
            request.state.user = user
        return await call_next(request)