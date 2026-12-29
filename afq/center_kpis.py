"""Tiered, read-only KPI API. The collector owns sampling and retention."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from . import center, center_dashboard as dashboard, jobs, runtime_control
from .center_metrics import millis
from .data import utc
from .jobs import sql

router = APIRouter(prefix="/kpis")
cache = {}
lock = threading.Lock()
PERIODS = {
    "15m": (15, 1),
    "1h": (60, 1),
    "24h": (1440, 10),
    "7d": (10080, 60),
    "30d": (43200, 240),
}


def cached(name, seconds, compute):
    # No unbounded per-user caches. A failed computation never refreshes the stamp.
    with lock:
        now = time.monotonic()
        value = cache.get(name)
        if not value or value[0] != jobs.ROOT or now - value[1] >= seconds:
            value = (jobs.ROOT, now, compute())
            cache[name] = value
        return value[2]


def projection():
    now = millis()
    with jobs.connect() as db:
        cfg = center.config(db)
        feed = dashboard.realtime(db, cfg, now)
        flow = dashboard.throughput(db, now)
        tasks = dashboard.tasks(db, now)
        enabled = runtime_control.allowed(db, "data") and cfg["enabled"]
        issues = dashboard.incidents(db, now)
        quality = cached(
            "quality",
            25,
            lambda: dict(dashboard.quality(db, feed, cfg), assessed=utc()),
        )
        providers = cached("providers", 15, lambda: dashboard.providers(db, now))
    # A stale cached realtime decision can never override a lost connection.
    if feed["ratio"] != 1 or feed["held_missing"] or not feed["connected"]:
        uses = []
        for u in quality["uses"]:
            if u["key"] in ("paper", "risk") and u["status"] in ("可用", "部分可用"):
                u = dict(
                    u,
                    status="禁止使用",
                    ok=max(0, u["ok"] - 1),
                    reasons=[*u["reasons"], "实时行情未满足要求"],
                )
            uses.append(u)
        quality = dict(
            quality,
            uses=uses,
            readiness=dashboard.fraction(
                sum(u["ok"] for u in uses), sum(u["required"] for u in uses)
            ),
        )
    monitored = bool(
        enabled
        or quality["total"] is not None
        or tasks["states"]
        or issues["counts"]
        or feed["enabled"]
    )
    n = sum(issues["counts"].values()) + tasks["blocked"] + int(feed["alert"])
    if not enabled:
        tasks["backfill"]["eta_s"] = None
    return dict(
        as_of=utc(),
        enabled=enabled,
        configured=cfg["enabled"],
        tasks=tasks,
        flow=flow,
        feed=feed,
        providers=providers,
        incidents=issues,
        open=n if monitored else None,
        live_trading=False,
        **quality,
    )


@router.get("")
def summary():
    return cached_summary()


def cached_summary():
    # Separate lock to coalesce concurrent polling without nesting the tier cache lock.
    with summary_lock:
        now = time.monotonic()
        value = cache.get("summary")
        if not value or value[0] != jobs.ROOT or now - value[1] >= 2:
            value = (jobs.ROOT, now, projection())
            cache["summary"] = value
        return value[2]


summary_lock = threading.Lock()


@router.get("/realtime")
def realtime():
    with jobs.connect() as db:
        return dashboard.realtime(db, center.config(db), millis())


@router.get("/history")
def history():
    data = summary()
    return {k: data[k] for k in ("assessed", "windows", "archive", "stock")}


@router.get("/providers")
def providers():
    return summary()["providers"]


@router.get("/readiness")
def readiness():
    data = summary()
    return {k: data[k] for k in ("assessed", "uses", "readiness", "quality", "weights")}


@router.get("/incidents")
def incidents():
    return summary()["incidents"]


def sample():
    d = summary()
    f, a = d["feed"], d["windows"][-1] if d["windows"] else None
    point = dict(
        covered=d["stock"]["covered"],
        valid=d["valid"],
        rate=d["flow"]["rate"],
        rx=d["flow"]["rx"],
        fresh=f["ratio"],
        lag=f["latency"][1] if f["latency"] else None,
        complete=dashboard.fraction(a["observed"], a["expected"]) if a else None,
        score=(d["quality"] or {}).get("score"),
        readiness=d["readiness"],
        issues=d["open"],
    )
    now = millis()
    minute = now // 60000
    with jobs.connect() as db:
        sql(
            db,
            "INSERT INTO center_kpi_history VALUES(?,?) ON CONFLICT DO NOTHING",
            (minute, json.dumps(point, allow_nan=False)),
        )
        if minute % 60 == 0:
            sql(db, "DELETE FROM center_kpi_history WHERE bucket<?", (minute - 43200,))
            sql(
                db,
                "DELETE FROM center_ingestion_events WHERE at_ms<?",
                (now - 31 * 86400000,),
            )
            sql(
                db,
                "DELETE FROM center_observation_keys WHERE category='tick' AND stamp<?",
                (now - 2 * 86400000,),
            )


async def serve(stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(sample)
        except Exception:
            logging.getLogger(__name__).exception("数据中心指标采样失败")
        try:
            await asyncio.wait_for(stop.wait(), 60 - time.time() % 60)
        except TimeoutError:
            pass


@router.get("/trends")
def trends(period: Literal["15m", "1h", "24h", "7d", "30d"] = "1h"):
    minutes, step = PERIODS[period]
    start = millis() // 60000 - minutes + 1
    with jobs.connect() as db:
        rows = sql(
            db,
            """SELECT h.bucket,h.body FROM center_kpi_history h JOIN
            (SELECT max(bucket) AS b FROM center_kpi_history WHERE bucket>=?
              GROUP BY CAST(bucket / ? AS BIGINT)) s ON h.bucket=s.b ORDER BY h.bucket""",
            (start, step),
        ).fetchall()
    return dict(
        period=period,
        step=step,
        points=[dict(at=r["bucket"] * 60000, **json.loads(r["body"])) for r in rows],
    )


def alert_state():
    data = summary()
    return {
        "open": data["open"],
        "feed": data["feed"]["status"],
        "items": [i["id"] for i in data["incidents"]["items"][:5]],
        "tasks": [
            r["key_id"] for r in data["tasks"]["problems"] if r["state"] != "running"
        ][:5],
    }


@router.get("/events")
async def events(request: Request):
    async def generate():
        last = None
        for i in range(120):
            if await request.is_disconnected():
                break
            state = await asyncio.to_thread(alert_state)
            if last != state:
                yield "event: status\ndata: " + json.dumps(state) + "\n\n"
                last = state
            elif i % 6 == 0:
                yield ": heartbeat\n\n"
            await asyncio.sleep(2.5)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
