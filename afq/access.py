"""Separate local research, validation and risk review capabilities."""

import os
import secrets
import re
from fastapi import Header, HTTPException, Request

TOKENS = {
    "research": "AFQ_TOKEN",
    "viewer": "AFQ_VIEWER_TOKEN",
    "validator": "AFQ_VALIDATOR_TOKEN",
    "risk": "AFQ_RISK_TOKEN",
}


def development():
    return os.getenv("AFQ_DEV_MODE") == "1"


def authenticate(request: Request, authorization: str = Header(default="")):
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
        if request.url.path.rstrip("/").endswith("/review"):
            allowed = {"validator"}
        elif request.url.path.rstrip("/").endswith(("/rollback", "/resume")):
            allowed = {"risk"}
        elif request.url.path.endswith("/freeze"):
            allowed.add("risk")
        if role not in allowed:
            raise HTTPException(403, "当前身份没有该操作权限")
