"""Read-only workspace activity. One bounded stream snapshot per API process."""

import asyncio
import hashlib
from datetime import UTC, datetime
import json
import logging
import time

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from . import rooms, jobs, local_login, runtime_control
from .jobs import sql
from .sim_api import snapshot_read


def activity(db):
    """Only project operational metadata. Never stream payloads, auth or order bodies."""
    rows = []

    def add(key, at, name, state, note=""):
        if at:
            rows.append(
                dict(key=key, at=at, name=name, state=state, note=(note or "")[:160])
            )

    for key, table in runtime_control.QUEUES.items():
        stamp = "updated_at" if key == "training" else "changed"
        for item in sql(
            db,
            f"""SELECT id, {stamp} AS stamp, state, note FROM {table}
                                 ORDER BY {stamp} DESC, id DESC LIMIT 5""",
        ):
            add(
                key,
                item["stamp"],
                runtime_control.NAMES[key].removesuffix("中心")
                + " · "
                + item["id"][:8],
                item["state"],
                item["note"],
            )

    for item in sql(
        db,
        """SELECT key_id, checked, state, message FROM center_tasks
                        WHERE checked IS NOT NULL AND checked<>'' ORDER BY checked DESC,key_id LIMIT 6""",
    ):
        add(
            "data",
            item["checked"],
            item["key_id"],
            item["state"],
            runtime_control.collection_note(item["key_id"], item["message"]),
        )
    for item in sql(
        db,
        """SELECT at_ms,stream,added,kind,state FROM center_ingestion_events
                           WHERE kind<>'task' ORDER BY at_ms DESC LIMIT 4""",
    ):
        at = datetime.fromtimestamp(item["at_ms"] / 1000, UTC).isoformat()
        count = item["added"]
        add(
            "data",
            at,
            item["stream"],
            item["state"],
            f"新增 {count} 条" if count is not None else item["kind"],
        )
    for item in sql(
        db,
        "SELECT recorded, kind, symbol FROM sim_events ORDER BY recorded DESC LIMIT 5",
    ):
        add("simulation", item["recorded"], "模拟账户", item["kind"], item["symbol"])
    for item in sql(
        db,
        """SELECT updated_at,kind,status,reason FROM automation_tasks
                            ORDER BY updated_at DESC LIMIT 5""",
    ):
        add(
            "evolution",
            item["updated_at"],
            item["kind"],
            item["status"],
            item["reason"],
        )
    for item in sql(
        db, """SELECT at_utc,action,note FROM audit ORDER BY at_utc DESC LIMIT 8"""
    ):
        action = item["action"]
        # Only show notes for system control operations, not arbitrary audit content.
        key = "simulation" if action.startswith(("trade-", "global-")) else "evolution"
        add(
            key,
            item["at_utc"],
            "系统审计",
            action,
            item["note"]
            if action.startswith(("trade-", "runtime-", "global-"))
            else "",
        )
    return sorted(rows, key=lambda x: x["at"], reverse=True)


def _model_topics(db, view, now, plan):
    """Separate expensive checks from epoch, queue and hardware messages."""
    marks = sql(db, """SELECT
        (SELECT count(*) FROM path_actuals) AS labels,
        (SELECT count(*) FROM paper_actuals) AS actuals,
        (SELECT count(*) FROM paper_days) AS ledger,
        (SELECT max(registered_at) FROM forward_plans) AS plans,
        (SELECT max(stamp) FROM ai_audit) AS ai_change,
        (SELECT max(started) FROM ai_requests) AS ai_start,
        (SELECT max(finished) FROM ai_requests) AS ai_end,
        (SELECT max(started) FROM model_event_calls) AS calls,
        (SELECT max(finished) FROM model_event_results) AS results,
        (SELECT max(frozen) FROM model_event_trials) AS trials,
        (SELECT max(at_utc) FROM audit WHERE action IN ('holdout','incremental-screen')) AS reviews,
        (SELECT sum(attempts) FROM trial_counters) AS attempts,
        (SELECT count(*) FROM factor_versions) AS factors,
        (SELECT max(updated_at) FROM jobs WHERE state IN ('done','failed','cancelled')) AS finished
        """).fetchone()
    evidence = view.get("validation_revision", {})
    worker = view.get("resources") or {}
    queue = next((c for c in view["centers"] if c["key"] == "training"), {})
    try:
        manifests = (jobs.data_root() / "snapshots").stat().st_mtime_ns
    except OSError:
        manifests = None
    # Time windows, grant expiration and day cutoffs can change without a write.
    quality = [marks["labels"], marks["actuals"], marks["ledger"], marks["plans"], marks["finished"],
               *(evidence.get(k) for k in ("registry", "verdicts", "paper", "shadow"))]
    control = [plan, marks["attempts"], queue.get("permitted"), queue.get("running"),
               queue.get("waiting"), queue.get("task")]
    return {
        "ai": [marks["ai_change"], marks["ai_start"], marks["ai_end"], marks["calls"],
               marks["results"], int(now // 60)],
        "model_quality": [quality, int(now // 300)],
        "model_summary": [quality, control, marks["calls"], marks["results"],
                          marks["trials"], marks["reviews"], int(now // 60)],
        "model_readiness": [control, manifests, marks["factors"], worker.get("train_device"),
                            worker.get("gpu_available"), not 0 <= now - (worker.get("time") or 0) <= 90,
                            worker.get("free_bytes") is not None and worker["free_bytes"] < (worker.get("min_free_mb") or 0) * 1048576,
                            int(now // 300)],
    }


def kpi_messages(db, view, now):
    """Latest revision per domain. Identical snapshots coalesce across subscribers."""
    stamps = sql(db, """SELECT
        (SELECT max(at_ms) FROM center_ingestion_events) AS ingestion,
        (SELECT max(stamp) FROM center_feed_state) AS feed,
        (SELECT max(received) FROM feed_candidates) AS receipt,
        (SELECT max(checked_at) FROM free_daily_checks) AS prices,
        (SELECT max(chosen_at) FROM feed_choices) AS choice,
        (SELECT max(updated_at) FROM automation) AS plan""").fetchone()
    plan_version = [stamps["plan"], stamps["receipt"], stamps["choice"], stamps["prices"]]
    versions = view.get("validation_revision", {}).get("registry")
    sources = {
        "data": [stamps["ingestion"], stamps["feed"], view["trend_bucket"], view["collection"]],
        "training": [plan_version, versions],
        "simulation": [view.get("trading"), stamps["feed"], view.get("validation_revision", {}).get("paper")],
        "profit": [versions, view.get("validation_revision", {}).get("watch")],
        "strategy": [view.get("validation_revision")],
        "evolution": [view["scheduler"]],
    }
    revisions = {}
    for key in ("data", "training", "factor", "strategy", "profit", "backtest", "simulation", "evolution"):
        # Elapsed windows and stale observations change even if there is no new write.
        seconds = 3 if key == "data" else 15 if key in ("simulation", "training") else 30
        payload = [int(now // seconds), view.get("version"), sources.get(key),
                   [r for r in view["centers"] if r["key"] == key],
                   [r for r in view["activity"] if r["key"] == key]]
        revisions[key] = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:20]
    for topic, payload in _model_topics(db, view, now, plan_version).items():
        revisions[topic] = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:20]
    return revisions


def snapshot():
    with jobs.connect() as db:
        snapshot_read(db)
        view = runtime_control.overview(db)
        view["activity"] = activity(db)
        view["trend_bucket"] = sql(
            db, "SELECT max(bucket) AS bucket FROM center_kpi_history"
        ).fetchone()["bucket"]
        view["collection"] = {
            r["state"]: r["n"]
            for r in sql(
                db, "SELECT state, count(*) AS n FROM center_tasks GROUP BY state"
            )
        }
        view["scheduler"] = sql(
            db, "SELECT heartbeat FROM automation_state WHERE id=1"
        ).fetchone()["heartbeat"]
        # Domain revision for message-driven KPI invalidation. Resource sampling
        # and the stream's observed timestamp must not trigger evidence reloads.
        sources = {
            "tasks": ("strategy_runs", "changed"),
            "research": ("strategy_evidence", "stamped"),
            "catalog": ("strategy_versions", "stamp"),
            "reviews": ("validation_reviews", "created"),
            "shadow": ("validation_shadow", "day"),
            "watch": ("profit_watch", "created"),
            "books": ("strategy_books", "changed"),
            "mandates": ("strategy_mandates", "created"),
            "verdicts": ("forward_verdicts", "reviewed_at"),
            "paper": ("paper_days", "day"),
        }
        view["validation_revision"] = {
            key: sql(db, f"SELECT max({column}) AS stamp FROM {table}").fetchone()["stamp"]
            for key, (table, column) in sources.items()
        }
        # Broadcast a change token only. Detailed decisions stay behind scoped APIs.
        registry = hashlib.sha256()
        for row in sql(db, "SELECT run_id,state,version,reason FROM model_registry ORDER BY run_id"):
            registry.update(json.dumps(dict(row), sort_keys=True).encode())
        view["validation_revision"]["registry"] = registry.hexdigest()[:20]
        view["kpi_revisions"] = kpi_messages(db, view, time.time())
        return view


class SharedFeed:
    """Sample only while subscribed. A slow client skips superseded snapshots."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.latest = None
        self.due = 0

    async def read(self):
        async with self.lock:
            if time.monotonic() >= self.due:
                try:
                    data = await asyncio.to_thread(snapshot)
                    self.latest = json.dumps(
                        data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                    )
                except Exception as exc:
                    logging.warning("运行动态读取失败 %s", type(exc).__name__)
                    self.latest = None
                self.due = time.monotonic() + 3
            return self.latest


async def events(request: Request):
    if not hasattr(request.app.state, "room_feeds"):
        request.app.state.room_feeds={}
    feed=request.app.state.room_feeds.setdefault(rooms.current.get(),SharedFeed())
    auth = request.headers.get("authorization", "")

    async def stream():
        while rooms.stream_valid(request) and not await request.is_disconnected():
            payload = await feed.read()
            if auth.startswith(local_login.PREFIX):
                try:
                    local_login.session_role(request, auth)
                except HTTPException:
                    yield "event: expired\ndata: {}\n\n"
                    return
            if payload is None:
                yield "event: unavailable\ndata: {}\n\n"
                return
            yield f"event: runtime\ndata: {payload}\n\n"
            await asyncio.sleep(max(0.05, feed.due - time.monotonic()))

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
