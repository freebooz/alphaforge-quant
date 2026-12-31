"""Paper-only command surface. Market data, admission and clocks are never client inputs."""

from .rooms import current as room_context
from datetime import date
import json
import sqlite3
import time
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from . import center, forward, jobs, sim_kpi
from .jobs import sql
from .data import utc
from .paper_api import invoke
from .sim_engine import freshness, is_open, new_book, totals, runtime_state
from .sim_insights import summary
from .sim_runtime import coverage, execute
from .sim_store import admission, first_recorded, read, transact

router = APIRouter(prefix="/simulation")
KEY = Header(alias="Idempotency-Key", pattern=r"^[a-zA-Z0-9._-]{1,100}$")


def snapshot_read(db):
    if isinstance(db, sqlite3.Connection):
        db.execute("BEGIN")
    else:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Setup(Strict):
    costing: Literal["average", "fifo"] = "average"
    precision: Literal["L2", "L3"] = "L3"
    name: str = Field(min_length=1, max_length=60, pattern=r"^[^\r\n]+$")
    mode: Literal["manual", "assisted", "auto", "shadow"] = "manual"
    capital: int = Field(default=100000, ge=1000, le=100000000)
    lag: int = Field(default=1, ge=1, le=20)
    model: str = Field(default="", pattern="^([a-f0-9]{32})?$")
    watch: list[str] = Field(default_factory=list, max_length=100)
    stop: int = Field(default=500, ge=50, le=500)
    trail: int = Field(default=800, ge=50, le=3000)
    take: int = Field(default=1000, ge=50, le=10000)
    fee: int = Field(default=100, ge=0, le=10000)
    slip: int = Field(default=5, ge=0, le=100)


class Action(Strict):
    action: Literal[
        "start",
        "pause",
        "stop",
        "reduce",
        "emergency",
        "archive",
        "deposit",
        "withdraw",
        "reconcile",
        "accept",
        "cancel",
        "protect",
    ]
    amount: int = Field(default=0, ge=0, le=100000000)
    target: str = Field(default="", max_length=120)
    floor: int = Field(default=0, ge=0, le=100000000)
    take: int = Field(default=0, ge=0, le=100000000)
    cancel_latency_ms: int = Field(default=0, ge=0, le=60000)


class Order(Strict):
    symbol: str = Field(pattern=r"^([A-Z][A-Z0-9.-]{0,11}|[0-9]{5,6})$")
    buy: bool
    qty: int = Field(ge=1, le=100000000)
    kind: Literal[
        "market", "limit", "stop", "stop_limit", "trailing", "bracket", "oco", "slice"
    ] = "market"
    tif: Literal["DAY", "GTC", "GTD", "IOC", "FOK"] = "DAY"
    expire_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    limit: int = Field(default=0, ge=0, le=100000000)
    stop: int = Field(default=0, ge=0, le=100000000)
    take: int = Field(default=0, ge=0, le=100000000)
    trail: int = Field(default=0, ge=0, le=5000)
    slice_qty: int = Field(default=0, ge=0, le=100000000)


@router.post("/accounts")
def create(body: Setup, key: str = KEY):
    def apply(db, _, stop, now):
        import re

        if not body.name.strip() or any(
            not re.fullmatch(room_context.get().pattern, s) for s in body.watch
        ):
            raise ValueError("请填写名称与当前市场的证券代码")
        if (body.mode == "manual") != (not body.model):
            raise ValueError("自动、辅助及影子账户须绑定模型，手动账户不绑定模型")
        version = 0
        watch = list(dict.fromkeys(body.watch))
        if body.model:
            row = sql(
                db, "SELECT * FROM model_registry WHERE run_id=?", (body.model,)
            ).fetchone()
            if not row:
                raise ValueError("模型未登记")
            version = row["version"]
            report = jobs.sealed_report(body.model)
            watch = list(report["protocol"]["axis"])
        args = body.model_dump(exclude={"name", "mode", "capital", "watch"})
        e = new_book(
            uuid4().hex,
            body.name.strip(),
            body.mode,
            body.capital * 100,
            now,
            version=version,
            strategy="ensemble" if body.model else "manual",
            watch=watch,
            **args,
        )
        why = admission(db, e.b)
        if why:
            raise ValueError(why)
        return e, dict(id=e.b["id"], status=e.b["status"])

    return invoke(transact, "", key, body.model_dump(), apply)


@router.post("/accounts/{uid}/action")
def command(uid: str, body: Action, key: str = KEY):
    def apply(db, e, stop, now):
        b = e.b
        a = body.action
        result = {}
        if a == "start":
            reason = admission(db, b)
            if stop["frozen"] or reason or b["issues"] or b["scale"] <= 0.5:
                raise ValueError(reason or "请先完成风控恢复与对账")
            e.restrict("NORMAL", "")
        elif a in {"pause", "stop", "reduce", "emergency", "archive"}:
            if a == "archive" and (
                b["orders"] or b["positions"] or b["due"] or b["credit"]
            ):
                raise ValueError("请先完成撤单、退出与结算")
            state, label = {
                "pause": ("PAUSED", "暂停自主交易"),
                "stop": ("RESTRICTED", "停止新增交易"),
                "reduce": ("REDUCE_ONLY", "仅允许减仓"),
                "emergency": ("EMERGENCY_STOP", "紧急停止"),
                "archive": ("ARCHIVED", "归档"),
            }[a]
            from . import trading_control
            if trading_control.grant(db)["account"] == uid:
                if a == "reduce" and e.permission in {"PAPER_ENABLED", "REDUCE_ONLY"}:
                    sql(db, """UPDATE runtime_trade SET mode='REDUCE_ONLY',version=version+1,
                        changed=? WHERE id=1""", (utc(),))
                    trading_control.cancel_invalid(e, "REDUCE_ONLY", label)
                    jobs.audit(db,uid,"trade-reduce-only","模拟账户切换为仅减仓")
                else:
                    trading_control.disarm(db, "account", label, cancel=False)
                    trading_control.cancel_invalid(e, "OFF", label)
            e.restrict(state, label)
        elif a in {"deposit", "withdraw"}:
            if a == "deposit" and b["mode"] in {"assisted","auto"}:
                from .policy import CAPITAL
                if b["capital"] + body.amount * 100 > CAPITAL:
                    raise ValueError("入金将超过独立验证资金范围")
            e.transfer(body.amount * 100 * (1 if a == "deposit" else -1))
        elif a == "cancel":
            o = b["orders"].get(body.target)
            if not o or o["protective"]:
                raise ValueError("无可撤订单或属于保护退出")
            e.cancel(o, "手动撤销", latency_ms=body.cancel_latency_ms)
            result = dict(
                order_id=o["id"], state=o["state"], cancel_at=o.get("cancel_at")
            )
        elif a == "accept":
            if b["mode"] != "assisted" or admission(db, b):
                raise ValueError("仅限已准入的辅助账户")
            signal = b["signals"].get(body.target)
            if not signal or (
                signal["delta"] > 0
                and body.target not in coverage(db, center.config(db))["selected"]
            ):
                raise ValueError("建议已失效或缺少实时监控")
            if not e.permitted(signal["delta"] > 0):
                raise ValueError("未授权该方向，请检查独立交易开关")
            result = execute(e, signal)
        elif a == "protect":
            p = b["positions"][body.target]
            if not p["floor"] <= body.floor < p["mark"] < body.take:
                raise ValueError("保护价不得放宽，止盈价须高于估值")
            p.update(floor=body.floor, take=body.take)
            e.log("PROTECTION", body.target, floor=body.floor, take=body.take)
        else:
            b["checked"] = now
            e.log("RECONCILED", reason="流水、冻结、成交和持仓一致")
        return e, dict(status=b["status"], **result)

    return invoke(transact, uid, key, body.model_dump(), apply)


@router.post("/accounts/{uid}/orders")
def order(uid: str, body: Order, key: str = KEY):
    def apply(db, e, stop, now):
        import re
        if not re.fullmatch(room_context.get().pattern,body.symbol):
            raise ValueError("证券与当前市场不匹配")
        if e.b["mode"] != "manual":
            raise ValueError("仅手动模拟账户允许人工委托")
        if not e.permitted(body.buy):
            e.log("RISK_REJECTED", body.symbol, reason="未授权该方向", intent=key)
            return e, dict(state="RISK_REJECTED", reason="交易锁定或仅允许减仓")
        if body.buy and body.symbol not in coverage(db, center.config(db))["selected"]:
            e.log("RISK_REJECTED", body.symbol, reason="实时监控额度不足", intent=key)
            return e, dict(state="RISK_REJECTED", reason="实时监控额度不足")
        return e, e.place(
            body.symbol, signal=key, **body.model_dump(exclude={"symbol"})
        )

    return invoke(transact, uid, key, body.model_dump(), apply)


@router.get("")
def overview():
    now = int(time.time() * 1000)
    with jobs.connect() as db:
        items = []
        for row in sql(db, "SELECT * FROM sim_accounts ORDER BY name,id"):
            try:
                b = read(row)
                items.append(
                    {
                        k: b[k]
                        for k in (
                            "id",
                            "name",
                            "mode",
                            "strategy",
                            "model",
                            "version",
                            "status",
                            "initial",
                            "lag",
                            "clock",
                        )
                    }
                    | totals(b)
                    | {"created": first_recorded(db, b["id"])}
                )
            except (ValueError, KeyError, TypeError):
                items.append(
                    dict(
                        id=row["id"],
                        name=row["name"],
                        mode=row["mode"],
                        status="RECONCILING",
                    )
                )
        faults = {
            r["account"]: r["reason"] for r in sql(db, "SELECT * FROM sim_faults")
        }
        for item in items:
            if item["id"] in faults:
                item["status"] = "RECONCILING"
        return dict(
            accounts=items,
            global_stop=forward.stop_status(db),
            regular=is_open(now),
            now=now,
            coverage=coverage(db, center.config(db)),
            live_trading=False,
            models=[
                dict(r) for r in sql(db, "SELECT * FROM model_registry ORDER BY run_id")
            ],
        )


@router.get("/accounts/{uid}/kpi")
def kpis(uid: str):
    return invoke(sim_kpi.live, uid)


@router.get("/accounts/{uid}/kpi/history")
def kpi_history(
    uid: str,
    window: Literal["today", "5", "20", "60", "120", "year", "all", "custom"] = "20",
    start: date | None = None,
    end: date | None = None,
    quality_window: Literal["20", "60", "120", "all", "version"] = "20",
    period: Literal["20", "60", "120", "all"] = "all",
    compare: bool = False,
):
    return invoke(
        sim_kpi.history,
        uid,
        window,
        start and start.isoformat(),
        end and end.isoformat(),
        quality_window,
        period,
        compare,
    )


@router.get("/accounts/{uid}/kpi/event/{seq}")
def kpi_event(uid: str, seq: int):
    from fastapi import HTTPException

    with jobs.connect() as db:
        snapshot_read(db)
        r = sql(
            db, "SELECT body FROM sim_events WHERE account=? AND seq=?", (uid, seq)
        ).fetchone()
        if not r:
            raise HTTPException(404, "事件不存在")
        return json.loads(r["body"])


@router.get("/accounts/{uid}/kpi/health")
def kpi_health(uid: str):
    return invoke(sim_kpi.health, uid)


async def kpi_events(uid, request, initial):
    from . import sim_bus, local_login, rooms
    from fastapi import HTTPException

    auth = getattr(request, "headers", {}).get("authorization", "")
    previous = {}
    health_at = statistics_at = 0.0
    with sim_bus.Receiver(uid) as inbox:
        for frame in range(300):
            topics = await inbox.next() if frame else {"snapshot"}
            if not rooms.stream_valid(request) or (frame and await request.is_disconnected()):
                return
            try:
                if auth.startswith(local_login.PREFIX):
                    await run_in_threadpool(local_login.session_role, request, auth)
                item = await run_in_threadpool(sim_kpi.live, uid) if frame else initial
                delta = {
                    k: v
                    for k, v in item.items()
                    if k not in previous or previous[k] != v
                }
                topics.update(sim_bus.changed(delta))
                now = time.monotonic()
                if now >= health_at:
                    topics.add("health")
                    health_at = now + 7
                # A comparison account or external model evidence can change
                # even when this account has no new trades or market events.
                if now >= statistics_at:
                    topics.add("statistics")
                    statistics_at = now + 45
                delta.update(
                    account=uid,
                    revision=item["revision"],
                    seq=item["seq"],
                    asof=item["asof"],
                    frame=frame,
                    base_revision=previous.get("revision"),
                    base_seq=previous.get("seq"),
                    full=not frame,
                    topics=sorted(topics),
                )
                payload = json.dumps(
                    delta, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                )
            except HTTPException:
                yield "event: expired\ndata: {}\n\n"
                return
            except (ValueError, KeyError, jobs.DatabaseUnavailable):
                yield "event: unavailable\ndata: {}\n\n"
                return
            previous = item
            yield f"data: {payload}\n\n"


@router.get("/accounts/{uid}/kpi/stream")
async def kpi_stream(uid: str, request: Request):
    initial = await run_in_threadpool(invoke, sim_kpi.live, uid)
    return StreamingResponse(
        kpi_events(uid, request, initial),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/accounts/{uid}")
def detail(
    uid: str,
    before: int = Query(default=2**62, ge=1),
    kind: str = "",
    order_id: str = "",
):
    with jobs.connect() as db:
        snapshot_read(db)
        row = sql(db, "SELECT * FROM sim_accounts WHERE id=?", (uid,)).fetchone()
        if row is None:
            from fastapi import HTTPException
            raise HTTPException(404, "模拟账户不存在")
        b = invoke(read, row)
        if sql(db, "SELECT 1 FROM sim_faults WHERE account=?", (uid,)).fetchone():
            b.update(status="RECONCILING", reason="账务或市场事件异常，等待核对")
        now = b["clock"] if b["mode"] == "replay" else int(time.time() * 1000)
        for q in b["quotes"].values():
            q["stale"] = bool(
                q.get("halted") or q["feed"] == "daily" or now - q["at"] > freshness(b)
            )
        if b["mode"] == "replay":
            for r in sql(
                db,
                "SELECT body FROM sim_events WHERE account=? AND kind='DECISION' ORDER BY seq DESC LIMIT 100",
                (uid,),
            ):
                d = json.loads(r["body"])
                factors = d.get("factors") or {}
                b["signals"].setdefault(
                    d["symbol"],
                    dict(
                        **d,
                        probability=factors.get("prob"),
                        expected_return=factors.get("mu"),
                    ),
                )
        condition = "account=? AND seq<?"
        args = [uid, before]
        if kind:
            condition += " AND kind=?"
            args.append(kind)
        if order_id:
            condition += " AND order_id=?"
            args.append(order_id)
        events = [
            dict(json.loads(r["body"]), recorded=r["recorded"])
            for r in sql(
                db,
                "SELECT body,recorded FROM sim_events WHERE "
                + condition
                + " ORDER BY seq DESC LIMIT 100",
                args,
            )
        ]
        days = [
            json.loads(r["body"])
            for r in sql(
                db,
                "SELECT body FROM sim_events WHERE account=? AND kind='DAY' ORDER BY seq DESC LIMIT 500",
                (uid,),
            )
        ]
        feedback = [
            dict(r)
            for r in sql(
                db,
                "SELECT seq,destination FROM sim_feedback WHERE account=? ORDER BY seq DESC LIMIT 50",
                (uid,),
            )
        ]
        broker = [
            dict(
                client_id=r["client_id"],
                status=r["status"],
                receipt=json.loads(r["receipt"]),
            )
            for r in sql(
                db,
                "SELECT * FROM sim_broker WHERE account=? ORDER BY changed DESC LIMIT 100",
                (uid,),
            )
        ]
        for comparison in broker:
            fills = [
                json.loads(r["body"])
                for r in sql(
                    db,
                    "SELECT body FROM sim_events WHERE account=? AND order_id=? AND kind='FILL'",
                    (uid, comparison["client_id"]),
                )
            ]
            qty = sum(abs(f["quantity"]) for f in fills)
            value = sum(abs(f["quantity"]) * f["price"] for f in fills)
            comparison.update(local_qty=qty, local_avg=value / qty if qty else None)
        b["runtime_state"] = runtime_state(b, now)
        insights = summary(db, b, totals(b), days[::-1])
        b.pop("monitor", None)
        return dict(
            book=b,
            revision=row["revision"],
            insights=insights,
            metrics=totals(b),
            days=days[::-1],
            events=events,
            feedback=feedback,
            broker=broker,
            blocked=admission(db, b),
        )


@router.get("/accounts/{uid}/trace")
def trace(
    uid: str,
    symbol: str = Query("", pattern=r"^[A-Z0-9.-]{0,16}$"),
    before: int = Query(2**62, ge=1),
):
    """Journal, fills and decision lineage from the same committed account revision."""
    from .sim_store import reconcile
    from .sim_engine import date_at

    with jobs.connect() as db:
        snapshot_read(db)
        row = sql(db, "SELECT * FROM sim_accounts WHERE id=?", (uid,)).fetchone()
        b = invoke(read, row)
        audit = invoke(reconcile, db, b)
        args = [uid, min(before, b["seq"] + 1)]
        condition = "account=? AND seq<?"
        if symbol:
            condition += " AND symbol=?"
            args.append(symbol)
        events = [
            dict(json.loads(r["body"]), recorded=r["recorded"])
            for r in sql(
                db,
                "SELECT body,recorded FROM sim_events WHERE "
                + condition
                + " ORDER BY seq DESC LIMIT 300",
                args,
            )
        ]
        journals = [v for v in events if v.get("entries")]
        fills = [
            dict(v, day=date_at(v["market_at"])) for v in events if v["kind"] == "FILL"
        ]
        # A fill can be pages after its originating decision. Resolve via the immutable signal id.
        decisions = {}
        orders = {}
        ids = {v["order_id"] for v in fills}
        for v in fills:
            v["entry_orders"] = sorted(
                {x["id"].split("/", 1)[0] for x in v.get("lots", [])}
            )
            ids.update(v["entry_orders"])
        # An exit can consume many acquisition batches. Bound the number of bind variables per query.
        keys = sorted(ids)
        for i in range(0, len(keys), 400):
            chunk = keys[i : i + 400]
            marks = ",".join("?" for _ in chunk)
            for r in sql(
                db,
                "SELECT body FROM sim_events WHERE account=? AND order_id IN ("
                + marks
                + ") ORDER BY seq",
                [uid, *chunk],
            ):
                x = json.loads(r["body"])
                orders.setdefault(x["order_id"], []).append(x)
                if x["kind"] == "FILL":
                    for key in ("signal", "origin_signal"):
                        if x.get(key):
                            decisions[x[key]] = None
        if decisions:
            for r in sql(
                db,
                "SELECT body FROM sim_events WHERE account=? AND kind='DECISION' AND seq<=? ORDER BY seq DESC",
                (uid, b["seq"]),
            ):
                d = json.loads(r["body"])
                ref = d.get("signal")
                key = ref.get("id") if isinstance(ref, dict) else ref
                if key in decisions and not decisions[key]:
                    decisions[key] = d
                if all(decisions.values()):
                    break
        related = {}
        if fills:
            moments = {(x["symbol"], x["at"]) for x in decisions.values() if x}
            exits = {(v["symbol"], v["submitted"]) for v in fills if v["quantity"] < 0}
            outcomes = {
                date_at(x["at"]) + "/" + x["symbol"] for x in decisions.values() if x
            }
            for r in sql(
                db,
                "SELECT body FROM sim_events WHERE account=? AND kind IN ('PREDICTION','EXIT_SIGNAL','OUTCOME') ORDER BY seq",
                (uid,),
            ):
                x = json.loads(r["body"])
                stamp = (x["symbol"], x["at"])
                if (x["kind"] == "PREDICTION" and stamp in moments) or (
                    x["kind"] == "EXIT_SIGNAL" and stamp in exits
                ):
                    related.setdefault(str(x["at"]) + "/" + x["symbol"], []).append(x)
                if x["kind"] == "OUTCOME":
                    decision = (
                        x.get("prediction_id")
                        or str(x.get("decision")) + "/" + x["symbol"]
                    )
                    if decision in decisions or decision in outcomes:
                        related[decision] = [x]
            for d in decisions.values():
                if d:
                    d["decision_day"] = date_at(d["at"])
        return dict(
            seq=b["seq"],
            audit=audit,
            events=events,
            journals=journals,
            fills=fills,
            decisions=decisions,
            orders=orders,
            related=related,
            before=events[-1]["seq"] if len(events) == 300 else None,
        )
