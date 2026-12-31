"""Immutable workbench identity shared across requests, streams and background loops."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache, wraps
import logging
import os
import re
import secrets
import threading
import time

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from fastapi import HTTPException


@dataclass(frozen=True)
class Room:
    uid: str
    market: str

    def __post_init__(self):
        if not re.fullmatch(r"owner|[0-9a-f]{32}", self.uid) or self.market not in {
            "CN",
            "US",
            "HK",
        }:
            raise ValueError("无效工作空间")

    @property
    def schema(self):
        if self.uid == "owner" and self.market == "US":
            return "public"
        return "room_" + self.uid + "_" + self.market.lower()

    @property
    def currency(self):
        return {"CN": "CNY", "US": "USD", "HK": "HKD"}[self.market]

    @property
    def zone(self):
        return {
            "CN": "Asia/Shanghai",
            "US": "America/New_York",
            "HK": "Asia/Hong_Kong",
        }[self.market]

    @property
    def benchmark(self):
        return {"CN": "510300", "US": "SPY", "HK": "02800"}[self.market]

    @property
    def pattern(self):
        return {"CN": r"[0-9]{6}", "US": r"[A-Z][A-Z0-9.-]{0,11}", "HK": r"[0-9]{5}"}[
            self.market
        ]

    @property
    def exchange(self):
        return {"CN": "XSHG", "US": "XNYS", "HK": "XHKG"}[self.market]


DEFAULT = Room("owner", "US")
current = ContextVar("workbench_room", default=DEFAULT)
bound = ContextVar("workbench_authenticated", default=False)


@contextmanager
def activate(room):
    token = current.set(room)
    try:
        yield
    finally:
        current.reset(token)


def cached(maxsize=128):
    """Partition process-wide caches even if two accounts use the same object ID."""

    def decorate(fn):
        @lru_cache(maxsize=maxsize)
        def lookup(room, *args, **kwargs):
            return fn(*args, **kwargs)

        @wraps(fn)
        def call(*args, **kwargs):
            return lookup(current.get(), *args, **kwargs)

        call.cache_clear = lookup.cache_clear
        call.cache_info = lookup.cache_info
        return call

    return decorate


def provision(db, room):
    from . import jobs

    if room == DEFAULT:
        return
    if os.getenv("AFQ_DB_HOST"):
        jobs.sql(db, "SELECT public.afq_provision(?,?,false)", (room.uid, room.market))
    else:
        with activate(room):
            fresh=not (jobs.data_root()/"jobs.db").exists()
            jobs.migrate()
            if fresh:
                with jobs.connect() as private:
                    jobs.sql(private,"UPDATE automation_state SET paused=1 WHERE id=1")
        jobs.sql(
            db,
            "INSERT INTO ws_rooms VALUES(?,?,?) ON CONFLICT DO NOTHING",
            (room.uid, room.market, room.schema),
        )
    with activate(room):
        jobs.data_root().mkdir(parents=True, exist_ok=True)


def active():
    from . import jobs

    if os.getenv("AFQ_WORKSPACES") != "1":
        return []
    with activate(DEFAULT), jobs.connect() as db:
        stmt = (
            "SELECT uid,market FROM afq_active_rooms ORDER BY name"
            if os.getenv("AFQ_DB_HOST")
            else """
            SELECT r.uid,r.market FROM ws_rooms r JOIN ws_users u ON u.id=r.uid
            JOIN ws_markets m ON m.market=r.market WHERE u.enabled=1 AND m.enabled=1
            AND ','||u.markets||',' LIKE '%,'||r.market||',%' ORDER BY r.name"""
        )
        return [Room(r["uid"], r["market"]) for r in jobs.sql(db, stmt)]


def each(operation, *args, **kwargs):
    for room in active():
        try:
            with activate(room):
                operation(*args, **kwargs)
        except Exception:
            logging.exception("Workspace task failed %s", operation.__name__)


_lock = threading.Lock()
_tickets = {}


def issue(request, room):
    now = time.monotonic()
    ticket = "room." + secrets.token_urlsafe(32)
    with _lock:
        for key, (_, _, expiry) in list(_tickets.items()):
            if expiry <= now:
                del _tickets[key]
        if len(_tickets) >= 1024:
            del _tickets[next(iter(_tickets))]
        _tickets["Bearer " + ticket] = (
            room,
            request.headers.get("authorization", ""),
            now + 28800,
        )
    return ticket


def resolve(scope, room, auth):
    from . import jobs, access

    # Reauthenticate on every request, so logout and disabled sessions take effect.
    request = Request(scope)
    access.authenticate_space(request, auth)
    if getattr(request.state, "uid", "owner") != room.uid:
        raise HTTPException(403, "会话账号不匹配")
    with jobs.connect() as db:
        user = jobs.sql(
            db, "SELECT enabled,markets FROM ws_users WHERE id=?", (room.uid,)
        ).fetchone()
        if (
            not user
            or not user["enabled"]
            or room.market not in user["markets"].split(",")
        ):
            raise HTTPException(401, "工作空间权限已撤销")
        if not jobs.sql(
            db, "SELECT 1 FROM ws_markets WHERE market=? AND enabled=1", (room.market,)
        ).fetchone():
            raise HTTPException(403, "市场已停用")


def stream_valid(request):
    ticket = getattr(request, "scope", {}).get("afq_ticket")
    if not ticket:
        return True
    with _lock:
        entry = _tickets.get(ticket)
    return bool(entry and entry[2] > time.monotonic() and entry[0] == current.get())


class Middleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        ticket = Request(scope).headers.get("authorization", "")
        if not ticket.startswith("Bearer room."):
            return await self.app(scope, receive, send)
        with _lock:
            entry = _tickets.get(ticket)
        if (
            not entry
            or entry[2] <= time.monotonic()
            or not scope["path"].startswith("/api/v1/")
            or scope["path"].startswith(("/api/v1/auth", "/api/v1/spaces"))
        ):
            return await JSONResponse({"detail": "市场会话已失效"}, 401)(
                scope, receive, send
            )
        if scope["path"] == "/api/v1/workbench/leave" and scope["method"] == "POST":
            with _lock:
                _tickets.pop(ticket, None)
            return await Response(status_code=204)(scope, receive, send)
        room, auth, _ = entry
        headers = [(k, v) for k, v in scope["headers"] if k.lower() != b"authorization"]
        inner = dict(
            scope, afq_ticket=ticket, headers=headers + [(b"authorization", auth.encode("latin1"))]
        )
        from .jobs import DatabaseUnavailable
        try:
            await run_in_threadpool(resolve, inner, room, auth)
        except DatabaseUnavailable:
            return await JSONResponse(
                {"detail": "数据库暂不可用，请稍后重试"}, 503,
                headers={"Retry-After": "10"}
            )(scope, receive, send)
        except HTTPException as exc:
            return await JSONResponse({"detail": exc.detail}, exc.status_code)(
                scope, receive, send
            )
        token = bound.set(True)
        try:
            with activate(room):
                await self.app(inner, receive, send)
        finally:
            bound.reset(token)
