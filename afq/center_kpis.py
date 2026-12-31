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
from . import rooms

from . import center, center_dashboard as dashboard, jobs, runtime_control
from . import center_monitor as monitor
from .center_metrics import millis, feed_state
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


def cached(name, seconds, compute, version=None):
    # No unbounded per-user caches. A failed computation never refreshes the stamp.
    with lock:
        now = time.monotonic()
        value = cache.get(name)
        if (
            not value
            or value[0] != jobs.data_root()
            or now - value[1] >= seconds
            or value[3] != version
        ):
            value = (jobs.data_root(), now, compute(), version)
            cache[name] = value
        return value[2]


def projection():
    now = millis()
    with jobs.connect() as db:
        cfg = center.config(db)
        feed = dashboard.realtime(db, cfg, now)
        flow = dashboard.throughput(db, now)
        tasks = dashboard.tasks(db, now)
        scheduled = runtime_control.allowed(db, "data")
        enabled = scheduled and cfg["enabled"]
        issues = dashboard.incidents(db, now)
        version = dashboard.one(
            db,
            """SELECT (SELECT MAX(stamp) FROM center_evaluations) AS proof,
            (SELECT MAX(changed) FROM center_demands) AS demand,
            (SELECT MAX(checked) FROM center_reviews) AS review,
            (SELECT id FROM center_parts WHERE stream='archive' ORDER BY revision DESC LIMIT 1) AS archive""",
        )
        quality = cached(
            "quality",
            25,
            lambda: dict(dashboard.quality(db, feed, cfg), assessed=utc()),
            (
                version,
                now // 86400000,
                feed["ratio"] == 1,
                feed["connected"],
                feed["held_missing"],
                feed["order_missing"],
                issues["counts"],
            ),
        )
        providers = [
            dict(p)
            for p in cached(
                "providers", 15, lambda: dashboard.providers(db, now), now // 60000
            )
        ]
        monitor.statistics(db, now, tasks, providers)
        monitor.severity(db, feed, tasks, issues, quality)
        partitions = monitor.assets(db, quality["partitions"], now)
        prev = sql(
            db,
            "SELECT body FROM center_kpi_history WHERE bucket=?",
            (now // 60000 - 1,),
        ).fetchone()
        previous = json.loads(prev["body"]) if prev else {}
    # A stale cached realtime decision can never override a lost connection.
    if (
        feed["ratio"] != 1
        or feed["held_missing"]
        or feed["order_missing"]
        or not feed["connected"]
    ):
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
    result = dict(
        as_of=utc(),
        scheduled=scheduled,
        admitted=sum(u["status"] == "可用" for u in quality["uses"]),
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
    result["partitions"] = partitions
    result["metrics"] = monitor.indicators(
        result, previous if previous.get("version") == "3.2" else {}
    )
    return result


@router.get("/summary")
def compact():
    d = summary()
    return dict(
        as_of=d["as_of"],
        metrics=d["metrics"],
        admitted=d["admitted"],
        businesses=len(d["uses"]),
        last_commit=d["last_commit"],
        level=d["incidents"]["level"],
        feed={
            k: d["feed"][k]
            for k in (
                "status",
                "alert",
                "target",
                "selected",
                "fresh",
                "eligible",
                "ratio",
            )
        },
        tasks={k: d["tasks"][k] for k in ("blocked", "states")},
    )


@router.get("")
def summary():
    return cached_summary()


def cached_summary():
    # Separate lock to coalesce concurrent polling without nesting the tier cache lock.
    with summary_lock:
        now = time.monotonic()
        value = cache.get("summary")
        if not value or value[0] != jobs.data_root() or now - value[1] >= 2:
            value = (jobs.data_root(), now, projection())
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
    return {
        k: data[k]
        for k in ("assessed", "uses", "readiness", "quality", "weights", "supply")
    }


@router.get("/incidents")
def incidents():
    return summary()["incidents"]


def sample():
    d = summary()
    point = {k: v["value"] for k, v in d["metrics"].items()}
    for k in ("fresh", "complete", "readiness"):
        m = d["metrics"][k]
        if m["value"] is not None:
            point[k + "_ok"] = m["numerator"]
            point[k + "_total"] = m["denominator"]
    f = d["feed"]
    point.update(
        version="3.2",
        day=d["as_of"][:10],
        rx=d["flow"]["rx"],
        commit=f["commit"][1] if f["commit"] else None,
        duplicates=d["flow"]["duplicates"],
        rejected=d["flow"]["rejected"],
        backlog=d["tasks"]["blocked"],
        new=d["incidents"]["new"],
        recovered=d["incidents"]["recovered"],
        quota=sum(p["used"] for p in d["providers"] if p["used"] is not None)
        if any(p["limit"] for p in d["providers"])
        else None,
        lag_days=d["windows"][-1]["lag"] if d["windows"] else None,
    )
    now = millis()
    minute = now // 60000
    with jobs.connect() as db:
        state = feed_state(db, "iex")
        for key, field in (("lag", "latencies"), ("commit", "commits")):
            point[key + "_hist"] = monitor.histogram(
                v
                for at, v in state.get(field, [])
                if (minute - 1) * 60000 <= at < minute * 60000 and v >= 0
            )
        r = dashboard.one(
            db,
            """SELECT count(*) AS n, count(CASE WHEN state IN ('done','ok') THEN 1 END) AS ok
            FROM center_ingestion_events WHERE kind='task' AND at_ms>=? AND at_ms<?""",
            ((minute - 1) * 60000, minute * 60000),
        )
        point.update(
            success_ok=r["ok"], success_total=r["n"], success_today=point["success"]
        )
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
            await asyncio.to_thread(rooms.each, sample)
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

    def load():
        with jobs.connect() as db:
            rows = sql(
                db,
                "SELECT bucket,body FROM center_kpi_history WHERE bucket BETWEEN ? AND ? ORDER BY bucket",
                (start, start + minutes - 1),
            )
            return dict(period=period, step=step, points=monitor.aggregate(rows, step))

    return cached("trend:" + period, 30, load, start)


def alert_state():
    data = summary()
    return {
        "as_of": data["as_of"],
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
            if not rooms.stream_valid(request) or await request.is_disconnected():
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
