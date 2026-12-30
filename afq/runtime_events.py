"""Read-only workspace activity. One bounded stream snapshot per API process."""

import asyncio
from datetime import UTC, datetime
import json
import logging
import time

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from . import jobs, local_login, runtime_control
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
    if not hasattr(request.app.state, "workspace_feed"):
        request.app.state.workspace_feed = SharedFeed()
    feed = request.app.state.workspace_feed
    auth = request.headers.get("authorization", "")

    async def stream():
        while not await request.is_disconnected():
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
