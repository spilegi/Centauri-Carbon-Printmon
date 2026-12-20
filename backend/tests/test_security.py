"""Area 5: security — PBKDF2 hashing, session lifecycle, auth middleware
exemptions, token extraction, path safety.
"""
import hashlib
import re
import time

import pytest
from starlette.requests import Request

from app.security import (
    SESSION_COOKIE,
    SESSION_TTL_S,
    AuthManager,
    AuthMiddleware,
    get_token,
    hash_password,
    new_token,
    token_hash,
    verify_password,
)

from conftest import ADMIN_PASSWORD


def make_request(cookie: str | None = None, query: str = "") -> Request:
    headers = []
    if cookie is not None:
        headers.append((b"cookie", cookie.encode()))
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/printers",
        "raw_path": b"/api/printers",
        "query_string": query.encode(),
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 80),
    }
    return Request(scope)


class TestPasswordHashing:
    def test_roundtrip(self):
        stored = hash_password("s3cret!")
        assert verify_password("s3cret!", stored) is True
        assert verify_password("wrong", stored) is False

    def test_stored_format(self):
        stored = hash_password("x")
        algo, rounds, salt_hex, hash_hex = stored.split("$")
        assert algo == "pbkdf2_sha256"
        assert rounds == "240000"
        assert re.fullmatch(r"[0-9a-f]{32}", salt_hex)   # 16 bytes
        assert re.fullmatch(r"[0-9a-f]{64}", hash_hex)   # sha256

    def test_salt_is_random_per_hash(self):
        a, b = hash_password("same"), hash_password("same")
        assert a != b  # different salts
        assert verify_password("same", a) and verify_password("same", b)

    def test_malformed_stored_values_rejected(self):
        for bad in ("", "garbage", "a$b$c", "pbkdf2_sha256$x$zz$yy",
                    "bcrypt$1$aa$bb"):
            assert verify_password("pw", bad) is False

    def test_matches_reference_pbkdf2(self):
        # independent recomputation with the stored salt/rounds
        stored = hash_password("ref-check")
        _, rounds, salt_hex, hash_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", b"ref-check",
                                 bytes.fromhex(salt_hex), int(rounds))
        assert dk.hex() == hash_hex


class TestTokens:
    def test_token_hash_is_sha256(self):
        t = new_token()
        assert token_hash(t) == hashlib.sha256(t.encode()).hexdigest()

    def test_new_tokens_unique(self):
        assert len({new_token() for _ in range(50)}) == 50


class TestGetToken:
    def test_cookie_wins_over_query(self):
        req = make_request(cookie=f"{SESSION_COOKIE}=from-cookie",
                           query="token=from-query")
        assert get_token(req) == "from-cookie"

    def test_query_fallback(self):
        req = make_request(query="token=from-query")
        assert get_token(req) == "from-query"

    def test_none_when_absent(self):
        assert get_token(make_request()) is None

    def test_other_cookies_ignored(self):
        req = make_request(cookie="other=1; pg_session=tok")
        assert get_token(req) == "tok"


class TestAuthManager:
    @pytest.fixture
    async def auth(self, db):
        return AuthManager(db)

    async def test_ensure_user_creates_and_is_idempotent(self, auth, db):
        generated = await auth.ensure_user("admin", "pw123456")
        assert generated is None  # explicit password -> nothing generated
        again = await auth.ensure_user("admin", "other")
        assert again is None  # existing user untouched
        ok, _ = await auth.login("admin", "pw123456")
        assert ok is True

    async def test_ensure_user_generates_password_when_missing(self, auth):
        generated = await auth.ensure_user("admin", None)
        assert generated  # non-empty generated password
        ok, _ = await auth.login("admin", generated)
        assert ok is True

    async def test_login_wrong_password(self, auth):
        await auth.ensure_user("admin", "right-pw")
        ok, token = await auth.login("admin", "wrong-pw")
        assert ok is False and token is None

    async def test_login_unknown_user(self, auth):
        ok, token = await auth.login("nobody", "whatever")
        assert ok is False and token is None

    async def test_session_lifecycle(self, auth, db):
        await auth.ensure_user("admin", "pw123456")
        ok, token = await auth.login("admin", "pw123456")
        assert ok
        # session row exists with future expiry
        row = await db.get_row("SELECT * FROM sessions WHERE token_hash = ?",
                               (token_hash(token),))
        assert row is not None
        assert row["expires_at"] > time.time()
        assert row["expires_at"] - row["created_at"] == pytest.approx(
            SESSION_TTL_S, rel=1e-6)
        assert await auth.user_for_token(token) == "admin"
        # logout kills it
        await auth.logout(token)
        assert await auth.user_for_token(token) is None

    async def test_expired_session_rejected(self, auth, db):
        await auth.ensure_user("admin", "pw123456")
        ok, token = await auth.login("admin", "pw123456")
        await db.execute("UPDATE sessions SET expires_at = ? WHERE token_hash = ?",
                         (time.time() - 1, token_hash(token)))
        await db.commit()
        assert await auth.user_for_token(token) is None

    async def test_cleanup_expired(self, auth, db):
        await auth.ensure_user("admin", "pw123456")
        _, token = await auth.login("admin", "pw123456")
        await db.execute("UPDATE sessions SET expires_at = ?", (time.time() - 1,))
        await db.commit()
        await auth.cleanup_expired()
        rows = await db.get_rows("SELECT * FROM sessions")
        assert rows == []

    async def test_set_password_rotates_credentials(self, auth):
        await auth.ensure_user("admin", "old-pw")
        await auth.set_password("admin", "new-pw")
        assert await auth.login("admin", "old-pw") == (False, None)
        ok, _ = await auth.login("admin", "new-pw")
        assert ok is True


class TestMiddlewareIntegration:
    async def test_health_exempt(self, client):
        _, c, _ = client
        r = await c.get("/api/health")
        assert r.status_code == 200

    async def test_login_exempt_and_sets_cookie(self, client):
        _, c, _ = client
        r = await c.post("/api/auth/login",
                         json={"username": "admin", "password": ADMIN_PASSWORD})
        assert r.status_code == 200
        assert r.json() == {"ok": True}
        cookie = r.headers.get("set-cookie", "").lower()
        assert SESSION_COOKIE in cookie
        assert "httponly" in cookie
        assert f"max-age={SESSION_TTL_S}" in cookie

    async def test_login_bad_password_401(self, client):
        _, c, _ = client
        r = await c.post("/api/auth/login",
                         json={"username": "admin", "password": "nope"})
        assert r.status_code == 401
        assert r.json()["detail"] == "invalid username or password"

    async def test_api_requires_auth(self, client):
        _, c, _ = client
        r = await c.get("/api/printers")
        assert r.status_code == 401
        assert r.json() == {"detail": "authentication required"}

    async def test_bogus_token_session_expired(self, client):
        _, c, _ = client
        r = await c.get("/api/printers", headers={"Cookie": f"{SESSION_COOKIE}=bogus"})
        assert r.status_code == 401
        assert r.json() == {"detail": "session expired"}

    async def test_query_token_accepted(self, client):
        _, c, _ = client
        r = await c.post("/api/auth/login",
                         json={"username": "admin", "password": ADMIN_PASSWORD})
        token = r.cookies.get(SESSION_COOKIE)
        assert token
        c.cookies.clear()
        r2 = await c.get("/api/printers", params={"token": token})
        assert r2.status_code == 200

    async def test_spa_root_not_gated(self, client):
        _, c, _ = client
        r = await c.get("/")  # SPA catch-all, no auth
        assert r.status_code == 200
        assert "text/html" in r.headers.get("content-type", "")

    async def test_non_api_paths_not_gated(self, client):
        _, c, _ = client
        r = await c.get("/some/frontend/path")
        # SPA fallback serves index.html rather than 401
        assert r.status_code == 200

    async def test_exempt_prefixes_are_exact(self):
        # middleware contract: only /api/auth/login and /api/health (and their
        # subpaths) bypass auth — not anything else starting with those names
        assert AuthMiddleware.EXEMPT_PREFIXES == ("/api/auth/login", "/api/health")

    async def test_lookalike_api_path_still_gated(self, client):
        _, c, _ = client
        # /api/healthcheck is NOT exempt (prefix must be exact or followed by /)
        r = await c.get("/api/healthcheck")
        assert r.status_code == 401

    async def test_logout_then_401(self, auth_client):
        _, c, _ = auth_client
        r = await c.post("/api/auth/logout")
        assert r.status_code == 200
        r2 = await c.get("/api/printers")
        assert r2.status_code == 401

    async def test_me_returns_username_and_token(self, auth_client):
        _, c, _ = auth_client
        r = await c.get("/api/auth/me")
        assert r.status_code == 200
        body = r.json()
        assert body["username"] == "admin"
        assert body.get("token")  # cookie present -> token echoed for WS use

    async def test_password_change_flow(self, auth_client):
        _, c, _ = auth_client
        r = await c.post("/api/auth/password",
                         json={"current": "wrong", "next": "newpass1"})
        assert r.status_code == 403
        r = await c.post("/api/auth/password",
                         json={"current": ADMIN_PASSWORD, "next": "short"})
        assert r.status_code == 422
        r = await c.post("/api/auth/password",
                         json={"current": ADMIN_PASSWORD, "next": "newpass1"})
        assert r.status_code == 200
        # new password works, old one does not
        r = await c.post("/api/auth/login",
                         json={"username": "admin", "password": "newpass1"})
        assert r.status_code == 200
        r = await c.post("/api/auth/login",
                         json={"username": "admin", "password": ADMIN_PASSWORD})
        assert r.status_code == 401