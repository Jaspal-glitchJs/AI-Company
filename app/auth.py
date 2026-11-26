"""Owner login: one username + password from environment variables, signed session cookie.

Set OWNER_PASSWORD (and optionally OWNER_USERNAME, default "owner") on the server. If OWNER_PASSWORD is not
set, login is off, which is only meant for running on your own PC.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

COOKIE = "company_session"
SESSION_DAYS = 14
PUBLIC_PATHS = {"/login", "/logout", "/healthz"}
MAX_FAILS, LOCK_SECONDS = 5, 300

_fails: dict[str, list[float]] = {}   # ip -> recent failure times


def owner_username() -> str:
    return os.environ.get("OWNER_USERNAME", "owner")


def owner_password() -> str:
    return os.environ.get("OWNER_PASSWORD", "")


def login_enabled() -> bool:
    return bool(owner_password())


def _secret() -> bytes:
    # A dedicated SECRET_KEY is best; otherwise derive one from the password (changing it logs everyone out).
    base = os.environ.get("SECRET_KEY") or ("pw:" + owner_password())
    return hashlib.sha256(base.encode()).digest()


def make_token(username: str, now: float | None = None) -> str:
    exp = int((time.time() if now is None else now) + SESSION_DAYS * 86400)
    payload = f"{username}|{exp}"
    sig = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()


def valid_token(token: str | None) -> bool:
    if not token:
        return False
    try:
        username, exp, sig = base64.urlsafe_b64decode(token.encode()).decode().split("|")
    except Exception:
        return False
    good = hmac.new(_secret(), f"{username}|{exp}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, good) and username == owner_username() and int(exp) > time.time()


def check_credentials(username: str, password: str) -> bool:
    return (hmac.compare_digest(username.encode(), owner_username().encode())
            & hmac.compare_digest(password.encode(), owner_password().encode()))


def locked_out(ip: str) -> bool:
    recent = [t for t in _fails.get(ip, []) if time.time() - t < LOCK_SECONDS]
    _fails[ip] = recent
    return len(recent) >= MAX_FAILS


def record_failure(ip: str) -> None:
    _fails.setdefault(ip, []).append(time.time())


LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Sign in · AI Company</title>
<link rel="stylesheet" href="/static/styles.css"></head><body>
<main style="max-width:380px;margin:12vh auto;padding:16px">
<div class="panel"><h2><span class="logo">◆</span> AI Company</h2>
<p class="muted">Owner sign-in</p>{error}
<form method="post" action="/login">
<label class="block">Username<input name="username" autocomplete="username" required style="width:100%;margin-top:4px"></label>
<label class="block">Password<input name="password" type="password" autocomplete="current-password" required style="width:100%;margin-top:4px"></label>
<button class="btn primary" style="width:100%">Sign in</button></form></div></main></body></html>"""


def login_page(error: str = "") -> HTMLResponse:
    msg = f'<p style="color:var(--failed)">{error}</p>' if error else ""
    return HTMLResponse(LOGIN_PAGE.replace("{error}", msg), status_code=401 if error else 200)


async def require_login(request: Request, call_next):
    """Middleware: everything except the login page and health check needs a valid session."""
    path = request.url.path
    if not login_enabled() or path in PUBLIC_PATHS or path.startswith("/static/"):
        return await call_next(request)
    if valid_token(request.cookies.get(COOKIE)):
        return await call_next(request)
    if path.startswith("/api/"):
        return JSONResponse({"detail": "Not signed in"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


def set_session(response, request: Request) -> None:
    response.set_cookie(COOKIE, make_token(owner_username()), max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https"
                        or request.headers.get("x-forwarded-proto") == "https")
