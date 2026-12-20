"""Auth endpoints: login/logout/me/password."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from ...security import SESSION_COOKIE, SESSION_TTL_S, AuthManager

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginBody(BaseModel):
    username: str
    password: str


class PasswordBody(BaseModel):
    current: str
    next: str


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response):
    auth: AuthManager = request.app.state.auth
    ok, token = await auth.login(body.username, body.password)
    if not ok or token is None:
        raise HTTPException(status_code=401, detail="invalid username or password")
    response.set_cookie(
        SESSION_COOKIE, token,
        httponly=True, samesite="lax", max_age=SESSION_TTL_S, path="/",
    )
    return {"ok": True}


@router.post("/logout")
async def logout(request: Request, response: Response):
    auth: AuthManager = request.app.state.auth
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await auth.logout(token)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
async def me(request: Request):
    # token is an optional extension for WS clients that cannot rely on
    # cookies (docs/FRONTEND_NOTES.md #1); cookie auth remains primary.
    out: dict = {"username": getattr(request.state, "user", None) or "admin"}
    token = request.cookies.get(SESSION_COOKIE) or request.query_params.get("token")
    if token:
        out["token"] = token
    return out


@router.post("/password")
async def change_password(body: PasswordBody, request: Request):
    auth: AuthManager = request.app.state.auth
    username = getattr(request.state, "user", None)
    if not username:
        raise HTTPException(status_code=401, detail="not authenticated")
    # verify current password
    row = await request.app.state.db.get_row(
        "SELECT password_hash FROM users WHERE username = ?", (username,))
    from ...security import verify_password

    if row is None or not verify_password(body.current, row["password_hash"]):
        raise HTTPException(status_code=403, detail="current password incorrect")
    if len(body.next) < 6:
        raise HTTPException(status_code=422, detail="password too short (min 6 chars)")
    await auth.set_password(username, body.next)
    return {"ok": True}