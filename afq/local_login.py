"""Optional password login for the loopback paper workspace, using short-lived bearer sessions."""

from collections import deque
from hashlib import pbkdf2_hmac
import json
import os
import re
import secrets
from threading import Lock
import time

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

router = APIRouter(prefix="/api/v1/auth")
_lock = Lock()
_attempts = deque(maxlen=6)
_sessions: dict[str, float] = {}
PREFIX = "Bearer local."
ITERATIONS = 600_000


def enabled():
    return bool(os.getenv("AFQ_LOCAL_USERNAME") and os.getenv("AFQ_LOCAL_PASSWORD_HASH"))


def check_origin(request):
    host = request.headers.get("host", "").lower()
    if (
        not enabled()
        or os.getenv("AFQ_MODE", "paper") != "paper"
        or not re.fullmatch(r"(127\.0\.0\.1|localhost|\[::1\])(:[0-9]{1,5})?", host)
        or request.headers.get("origin", f"{request.url.scheme}://{host}") != f"{request.url.scheme}://{host}"
        or request.headers.get("sec-fetch-site") not in (None, "same-origin", "none")
    ):
        raise HTTPException(403, "仅允许本机模拟工作区同源登录")


def verify(username, password):
    try:
        salt, expected = map(bytes.fromhex, os.environ["AFQ_LOCAL_PASSWORD_HASH"].split(":"))
        if len(salt) != 16 or len(expected) != 32:
            return False
        actual = pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
        return secrets.compare_digest(actual, expected) & secrets.compare_digest(
            username.encode(), os.environ["AFQ_LOCAL_USERNAME"].encode()
        )
    except (ValueError, KeyError):
        return False


@router.post("/login")
async def login(request: Request, response: Response):
    check_origin(request)
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "仅接受 JSON")
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > 4096:
            raise HTTPException(413, "登录请求过大")
        body.extend(part)
    try:
        data = json.loads(body)
        name, password = data["username"], data["password"]
        if not isinstance(name, str) or not isinstance(password, str) or not password:
            raise ValueError()
    except (TypeError, KeyError, ValueError, RecursionError):
        raise HTTPException(400, "请输入用户名和密码") from None
    now = time.monotonic()
    with _lock:
        while _attempts and _attempts[0] <= now - 60:
            _attempts.popleft()
        if len(_attempts) == _attempts.maxlen:
            raise HTTPException(429, "尝试次数过多，请稍后重试")
        _attempts.append(now)
    if not await run_in_threadpool(verify, name, password):
        raise HTTPException(401, "用户名或密码错误")
    token = "local." + secrets.token_urlsafe(32)
    with _lock:
        for old, expiry in list(_sessions.items()):
            if expiry <= now:
                del _sessions[old]
        if len(_sessions) >= 32:
            del _sessions[next(iter(_sessions))]
        _sessions["Bearer " + token] = now + 8 * 3600
    response.headers["Cache-Control"] = "no-store"
    return {"token": token, "role": "research"}


def session_role(request, authorization):
    check_origin(request)
    with _lock:
        if _sessions.get(authorization, 0) > time.monotonic():
            return "research"
        _sessions.pop(authorization, None)
    raise HTTPException(401, "会话已过期")


@router.post("/logout", status_code=204)
def logout(request: Request):
    check_origin(request)
    with _lock:
        _sessions.pop(request.headers.get("authorization"), None)
    return Response(status_code=204)
