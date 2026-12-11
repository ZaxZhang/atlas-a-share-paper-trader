"""Single local account and restart-scoped dashboard sessions."""

import hashlib
import hmac
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

ACCOUNT = Path(__file__).resolve().parent / "data" / "account.sqlite3"
TEMPLATE = Path(__file__).with_name("login.html")
COOKIE = "atlas_ashare_session"
SESSION_SECONDS = 8 * 60 * 60
sessions = {}
router = APIRouter()


def account():
    if not ACCOUNT.exists():
        return None
    with closing(sqlite3.connect(ACCOUNT)) as db:
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='account'").fetchone()
        return db.execute("SELECT username, salt, digest FROM account WHERE id=1").fetchone() if table else None


def password_digest(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2)


def create_account(username, password):
    salt = secrets.token_bytes(16)
    digest = password_digest(password, salt)
    ACCOUNT.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(ACCOUNT)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS account (
                id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL,
                salt BLOB NOT NULL, digest BLOB NOT NULL
            )
        """)
        return db.execute("INSERT OR IGNORE INTO account VALUES (1, ?, ?, ?)", (username, salt, digest)).rowcount == 1


def page(setup, message="", status=200):
    title = "创建本机账户" if setup else "登录仪表盘"
    hint = "首次使用，请设置用户名和至少 12 个字符的密码。" if setup else "输入你的 ATLAS 账户凭据。"
    html = TEMPLATE.read_text(encoding="utf-8")
    for key, text in {
        "TITLE": title, "HINT": hint, "MESSAGE": message, "MODE": "setup" if setup else "login",
        "PASSWORD_TYPE": "new-password" if setup else "current-password",
    }.items():
        html = html.replace(f"{{{{{key}}}}}", text)
    return HTMLResponse(html, status_code=status)


def same_origin(request):
    origin = request.headers.get("origin")
    return origin == f"{request.url.scheme}://{request.url.netloc}"


async def guard(request, call_next):
    token = request.cookies.get(COOKIE, "")
    request.state.authenticated = sessions.get(token, 0) > time.monotonic()
    if request.url.path == "/login" or request.state.authenticated:
        response = await call_next(request)
    elif request.url.path.startswith("/api/"):
        response = JSONResponse({"detail": "Authentication required"}, status_code=401)
    else:
        response = RedirectResponse("/login", status_code=303)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@router.get("/login", response_class=HTMLResponse)
def get_login(request: Request):
    if request.state.authenticated:
        return RedirectResponse("/", status_code=303)
    return page(account() is None)


@router.post("/login")
async def login(request: Request):
    if not same_origin(request):
        return HTMLResponse(status_code=403)
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        return HTMLResponse(status_code=415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            return HTMLResponse(status_code=413)
        body.extend(chunk)
    try:
        fields = parse_qs(body.decode("utf-8"), max_num_fields=3)
    except ValueError:
        return HTMLResponse(status_code=400)
    username = fields.get("username", [""])[0].strip()
    password = fields.get("password", [""])[0]
    setup = fields.get("mode") == ["setup"]
    current = await run_in_threadpool(account)
    if setup != (current is None):
        return RedirectResponse("/login", status_code=303)
    if not 1 <= len(username) <= 64 or not (12 if setup else 1) <= len(password) <= 128:
        return page(setup, "请检查用户名和密码长度。", 400)
    now = time.monotonic()
    if now < getattr(request.app.state, "next_auth_attempt", 0):
        return page(setup, "请稍等一秒再试。", 429)
    request.app.state.next_auth_attempt = now + 1
    if setup:
        if not await run_in_threadpool(create_account, username, password):
            return RedirectResponse("/login", status_code=303)
    else:
        saved_username, salt, digest = current
        supplied = await run_in_threadpool(password_digest, password, salt)
        if not hmac.compare_digest(supplied, digest) or username != saved_username:
            return page(False, "用户名或密码错误。", 401)
    for expired in [token for token, deadline in sessions.items() if deadline <= now]:
        del sessions[expired]
    token = secrets.token_urlsafe(32)
    sessions[token] = now + SESSION_SECONDS
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https")
    return response


@router.post("/logout")
def logout(request: Request):
    if not same_origin(request):
        return HTMLResponse(status_code=403)
    sessions.pop(request.cookies.get(COOKIE, ""), None)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE)
    return response

