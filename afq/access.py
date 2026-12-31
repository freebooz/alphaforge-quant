"""Separate local research, validation and risk review capabilities."""

import os
import secrets
import re
from fastapi import Header, HTTPException, Request
from . import local_login, rooms

TOKENS = {
    "research": "AFQ_TOKEN",
    "viewer": "AFQ_VIEWER_TOKEN",
    "validator": "AFQ_VALIDATOR_TOKEN",
    "risk": "AFQ_RISK_TOKEN",
    "trader": "AFQ_TRADER_TOKEN",
}


def development():
    return os.getenv("AFQ_DEV_MODE") == "1" and not local_login.enabled()


def authenticate(request: Request, authorization: str = Header(default="")):
    authenticate_space(request, authorization)
    if not rooms.bound.get() and (
        getattr(request.state, "uid", "owner") != "owner"
        or (hasattr(request.state, "uid") and request.state.role != "research")
    ):
        raise HTTPException(403, "原工作台仅供原有身份访问")


def authenticate_space(request: Request, authorization: str = Header(default="")):
    host = request.headers.get("host", "").lower()
    if development():
        origin = request.headers.get("origin")
        if (
            not re.fullmatch(r"(127\.0\.0\.1|localhost|\[::1\])(:[0-9]{1,5})?", host)
            or (origin and origin != f"{request.url.scheme}://{host}")
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            raise HTTPException(403, "开发服务仅接受本机同源请求")
        role = "dev"
    elif local_login.enabled() and authorization.startswith(local_login.PREFIX):
        role = local_login.session_role(request, authorization)
    else:
        roles = [
            r
            for r, k in TOKENS.items()
            if len(os.getenv(k, "")) >= 24
            and secrets.compare_digest(
                authorization.encode(), ("Bearer " + os.getenv(k, "")).encode()
            )
        ]
        if len(roles) != 1:
            raise HTTPException(401, "未通过本机身份验证")
        role = roles[0]
    request.state.role = role
    if request.method != "GET":
        allowed = {"research", "dev"}
        path = request.url.path.rstrip("/")
        if re.fullmatch(r"/api/v1/spaces/(CN|HK|US)/enter", path) and hasattr(request.state, "uid"):
            allowed.update({"viewer", "risk", "trader", "validator"})
        elif path == "/api/v1/ai/pause":
            allowed.add("risk")
        elif path == "/api/v1/ai/review":
            allowed.add("validator")
        elif path.startswith("/api/v1/runtime/"):
            allowed = {"research", "dev"}
        elif path.startswith("/api/v1/trading/"):
            allowed = {"trader", "dev"}
            if path.endswith(("/disable", "/emergency")):
                allowed.update({"risk","research"})
        elif path == "/api/v1/simulation/accounts":
            allowed.add("trader")
        elif path.startswith("/api/v1/simulation/accounts/") and path.endswith(("/orders","/action")):
            allowed = {"trader","dev"}
        elif path.endswith("/review"):
            allowed = {"validator"}
        elif request.url.path.rstrip("/").endswith(("/rollback", "/resume")):
            allowed = {"risk"}
        elif request.url.path.endswith("/freeze"):
            allowed.add("risk")
        elif request.url.path.rstrip("/").endswith("/autonomous/control"):
            allowed.add("risk")
        if role not in allowed:
            raise HTTPException(403, "当前身份没有该操作权限")
