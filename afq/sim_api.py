"""Paper-only command surface. Market data, admission and clocks are never client inputs."""

import json
import time
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Header, Query
from pydantic import BaseModel, ConfigDict, Field

from . import center, forward, jobs
from .jobs import sql
from .paper_api import invoke
from .sim_engine import freshness, is_open, new_book, totals, runtime_state
from .sim_insights import summary
from .sim_runtime import coverage, execute
from .sim_store import admission, read, transact

router = APIRouter(prefix="/simulation")
KEY = Header(alias="Idempotency-Key", pattern=r"^[a-zA-Z0-9._-]{1,100}$")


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


class Order(Strict):
    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,11}$")
    buy: bool
    qty: int = Field(ge=1, le=100000000)
    kind: Literal[
        "market", "limit", "stop", "stop_limit", "trailing", "bracket", "oco", "slice"
    ] = "market"
    tif: Literal["DAY", "GTC", "IOC", "FOK"] = "DAY"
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
            not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", s) for s in body.watch
        ):
            raise ValueError("请填写名称与有效的美股代码")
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
            e.restrict(state, label)
        elif a in {"deposit", "withdraw"}:
            e.transfer(body.amount * 100 * (1 if a == "deposit" else -1))
        elif a == "cancel":
            o = b["orders"].get(body.target)
            if not o or o["protective"]:
                raise ValueError("无可撤订单或属于保护退出")
            e.cancel(o, "手动撤销")
        elif a == "accept":
            if b["mode"] != "assisted" or admission(db, b):
                raise ValueError("仅限已准入的辅助账户")
            signal = b["signals"].get(body.target)
            if not signal or (
                signal["delta"] > 0
                and body.target not in coverage(db, center.config(db))["selected"]
            ):
                raise ValueError("建议已失效或缺少实时监控")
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
        if e.b["mode"] != "manual":
            raise ValueError("仅手动模拟账户允许人工委托")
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


@router.get("/accounts/{uid}")
def detail(
    uid: str,
    before: int = Query(default=2**62, ge=1),
    kind: str = "",
    order_id: str = "",
):
    with jobs.connect() as db:
        row = sql(db, "SELECT * FROM sim_accounts WHERE id=?", (uid,)).fetchone()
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
            insights=insights,
            metrics=totals(b),
            days=days[::-1],
            events=events,
            feedback=feedback,
            broker=broker,
            blocked=admission(db, b),
        )
