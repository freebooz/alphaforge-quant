"""Transactional checkpoints and append-only evidence shared by SQLite and PostgreSQL."""

from collections import Counter
import json
import os
import time

from . import forward, jobs, profit_watch
from .data import digest, utc
from .jobs import sql
from .sim_engine import Engine, verify, freshness
from .policy import VERSION
from .sim_ledger import Audit
from .sim_monitor import timed
from .strategy_rules import encode

PAPER = "https://paper-api.alpaca.markets"
REQUIRED = {
    "TRADING_MODE": "paper",
    "LIVE_TRADING_ENABLED": "false",
    "PAPER_TRADING_ENABLED": "true",
    "TRADING_ALLOW_MARGIN": "false",
    "TRADING_ALLOW_SHORT": "false",
    "TRADING_ALLOW_LEVERAGE": "false",
    "TRADING_REQUIRE_RISK_CHECK": "true",
    "TRADING_REQUIRE_STRATEGY_APPROVAL": "true",
    "TRADING_REQUIRE_MODEL_VALIDATION": "true",
    "TRADING_AUTO_RECONCILIATION": "true",
    "TRADING_RESUME_AFTER_RECONCILIATION": "true",
    "ALPACA_TRADING_BASE_URL": PAPER,
}


def guard():
    if any(os.getenv(k, v) != v for k, v in REQUIRED.items()):
        raise ValueError("模拟执行配置不安全，拒绝启动")


def first_recorded(db, uid):
    row = sql(
        db, "SELECT recorded FROM sim_events WHERE account=? ORDER BY seq LIMIT 1", (uid,)
    ).fetchone()
    return row["recorded"] if row else None


def read(row):
    if not row or digest(row["body"].encode()) != row["checksum"]:
        raise ValueError("账户快照缺失或校验失败")
    b = json.loads(row["body"])
    if (b["id"], b["mode"], b["name"]) != (row["id"], row["mode"], row["name"]):
        raise ValueError("账户身份不一致")
    verify(b)
    return b


@timed("reconcile")
def reconcile(db, b):
    audit = Audit() if b.get("accounting_version") == 4 else None
    balance = seq = frozen = fees = fills = 0
    positions = Counter()
    remaining = {}
    chain = ""
    for row in sql(
        db, "SELECT * FROM sim_events WHERE account=? ORDER BY seq", (b["id"],)
    ):
        e = json.loads(row["body"])
        seq += 1
        chain = digest((chain + row["body"]).encode())
        if (
            seq != row["seq"]
            or seq != e["seq"]
            or e["kind"] != row["kind"]
            or e["order_id"] != row["order_id"]
            or e["symbol"] != row["symbol"]
        ):
            raise ValueError("交易日志不连续")
        if "before" in e:
            if e["before"] != balance or e["after"] != balance + e["delta"]:
                raise ValueError("资金流水差异")
            balance = e["after"]
        k = e["kind"]
        if audit:
            if (
                e.get("event_id") != f"{b['id']}:{seq}"
                or e.get("account_id") != b["id"]
            ):
                raise ValueError("事件身份不匹配")
            audit.apply(e)
        if k in {"FREEZE", "RELEASE"}:
            frozen += e["change"]
            if frozen != e["frozen"] or frozen < 0:
                raise ValueError("冻结流水差异")
        if k in {"ACCEPTED", "PARTIALLY_FILLED"}:
            remaining[e["order_id"]] = e["left"]
        if k in {"CANCELLED", "EXPIRED", "FILLED"}:
            remaining.pop(e["order_id"], None)
        if k == "FILL":
            positions[e["symbol"]] += e["quantity"]
            fills += 1
            fees += e["fee"]
            if positions[e["symbol"]] != e["held"] or e["market_at"] > e["at"]:
                raise ValueError("成交或持仓不一致")
        if k == "SPLIT":
            positions[e["symbol"]] = e["held"]
        if k == "RENAME":
            positions[e["new_symbol"]] += positions.pop(e["symbol"], 0)
    if (
        (balance, seq, frozen, fills, fees, chain)
        != (b["cash"], b["seq"], b["frozen"], b["fills"], b["fees"], b.get("chain", ""))
        or positions != Counter({s: p["qty"] for s, p in b["positions"].items()})
        or remaining != {k: o["left"] for k, o in b["orders"].items()}
    ):
        raise ValueError("账本、订单、成交或持仓对账失败")
    t = verify(b)
    return dict(
        seq=seq,
        fills=fills,
        verified=True,
        ledger=audit.check(b, t) if audit else None,
        **t,
    )


def feedback(db, b, e):
    mapping = {
        "DAY": ["盈利能力验证中心", "历史回测中心"],
        "REVIEW": ["交易策略中心", "因子库"],
        "OUTCOME": ["AI模型训练中心", "因子库"],
        "HALT": ["数据采集中心"],
        "DATA_GAP": ["数据采集中心"],
        "RISK": ["风险控制中心"],
        "DIAGNOSTIC": [e.get("destination", "盈利能力验证中心")],
        "BACKTEST_COMPARISON": ["历史回测中心", "盈利能力验证中心"],
    }
    for destination in mapping.get(e["kind"], []):
        payload = dict(
            mode=b["mode"],
            strategy=b["strategy"],
            model=b["model"],
            event=e,
            review_only=True,
            forward_credit=False,
        )
        sql(
            db,
            "INSERT INTO sim_feedback VALUES(?,?,?,?)",
            (b["id"], e["seq"], destination, encode(payload)),
        )
        if b["mode"] != "replay" and (
            e["kind"] in {"HALT", "DATA_GAP"}
            or e["kind"] == "REVIEW"
            and e["realized"] < 0
            or e["kind"] == "DIAGNOSTIC"
            or e["kind"] == "RISK"
            and e["reason"]
        ):
            task = f"模拟账户 {b['name']} · {e['kind']} #{e['seq']} · {e.get('suggestion', '复核原因并生成候选，须独立验证')}"
            sql(
                db,
                "INSERT INTO sim_outbox(account,seq,destination,body) VALUES(?,?,?,?)",
                (
                    b["id"],
                    e["seq"],
                    destination,
                    encode(dict(strategy=b["strategy"], task=task)),
                ),
            )


def deliver(db):
    for row in sql(
        db,
        "SELECT * FROM sim_outbox WHERE published IS NULL ORDER BY account,seq,destination LIMIT 100",
    ).fetchall():
        key = row["account"], row["seq"], row["destination"]
        uid = digest(encode(["sim", *key]).encode())[:32]
        event = json.loads(row["body"])
        stamp = utc()
        sql(
            db,
            "INSERT INTO profit_feedback VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
            (uid, key[0], event["strategy"], key[2], event["task"], stamp),
        )
        sql(
            db,
            "UPDATE sim_outbox SET published=?, attempts=attempts+1 WHERE account=? AND seq=? AND destination=?",
            (stamp, *key),
        )


@timed("save")
def save(db, engine, revision=None):
    b = engine.b
    verify(b)
    stamp = utc()
    rows = []
    for e in engine.events:
        body = encode(e)
        b["chain"] = digest((b.get("chain", "") + body).encode())
        key = (
            (e["order_id"] + "/" + e["event"]) if e["kind"] == "FILL" else str(e["seq"])
        )
        rows.append(
            (
                b["id"],
                e["seq"],
                key,
                e["kind"],
                e["symbol"],
                e["order_id"],
                str(e["at"]),
                stamp,
                body,
            )
        )
    body = encode(b)
    sha = digest(body.encode())
    if revision is None:
        sql(
            db,
            "INSERT INTO sim_accounts VALUES(?,?,?,?,?,?)",
            (b["id"], b["name"], b["mode"], 1, body, sha),
        )
    elif not sql(
        db,
        "UPDATE sim_accounts SET revision=revision+1,body=?,checksum=? WHERE id=? AND revision=?",
        (body, sha, b["id"], revision),
    ).rowcount:
        raise ValueError("账户并发变更，请刷新")
    for row, e in zip(rows, engine.events, strict=True):
        sql(db, "INSERT INTO sim_events VALUES(?,?,?,?,?,?,?,?,?)", row)
        feedback(db, b, e)
        if e["kind"] == "ACCEPTED" and e["order_id"] in b["orders"]:
            from .sim_broker import stage

            stage(db, b, b["orders"][e["order_id"]])
    for e in engine.events:
        if (e["kind"] != "DAY" or b["mode"] not in {"auto", "assisted"}
                or getattr(engine, "permission", "OFF") != "PAPER_ENABLED"):
            continue
        from .sim_engine import calendar, date_at
        day = e["day"]
        if (date_at(e["at"]) != day or e["at"] < calendar(day)[0][2]
                or b["day"] != day or admission(db,b)):
            continue
        reconcile(db,b)
        profit_watch.account_day(db,b,e,jobs.sealed_report(b["model"]))
    from .sim_bus import saved
    saved(db, b["id"], engine.events)
    if b["mode"] == "shadow" and any(e["kind"] == "DAY" for e in engine.events):
        from .sim_bus import publish
        publish(db, "", "statistics")
    engine.events.clear()


def admission(db, b):
    if b["mode"] in {"manual", "replay"}:
        return ""
    row = sql(
        db, "SELECT * FROM model_registry WHERE run_id=?", (b["model"],)
    ).fetchone()
    if not row or row["version"] != b["version"] or row["state"] == "quarantined":
        return "模型已隔离或版本变更"
    if b["mode"] == "shadow":
        from .validation_protocol import shadow_error
        if row["state"] != "shadow":
            return "模型尚未通过独立影子准入"
        return shadow_error(db, b["model"], b["version"])
    if row["state"] != "paper" or b["strategy"] != "ensemble":
        return "模型及绑定策略未通过独立模拟准入"
    from .validation_protocol import admission_error
    reason = admission_error(db, b["model"], b["version"], account=b)
    if reason:
        return reason
    if profit_watch.current(db, b["model"]) in profit_watch.BLOCK:
        return "盈利验证已暂停新增风险"
    account = sql(
        db, "SELECT body FROM paper_accounts WHERE run_id=?", (b["model"],)
    ).fetchone()
    if not account or json.loads(account["body"])["ledger"].get("frozen_reason"):
        return "模型来源账户缺失或已冻结"
    return ""


def emergency(db, reason):
    for row in sql(
        db, "SELECT * FROM sim_accounts WHERE mode<>'replay' ORDER BY id"
    ).fetchall():
        try:
            b = read(row)
        except (ValueError, KeyError, TypeError):
            jobs.audit(db, row["id"], "simulation-blocked", "全局停止，快照异常")
            continue
        if b["status"] != "ARCHIVED":
            eng = Engine(b)
            eng.restrict("EMERGENCY_STOP", reason)
            save(db, eng, row["revision"])


def lock(db):
    guard()
    stop = forward.stop_status(db)
    forward.lock_stop(db, stop)
    return stop


def cycle(db, row, stop, now, *, audit=False):
    b = read(row)
    from . import trading_control
    e = Engine(b)
    if audit:
        check = reconcile(db, b)
        b["checked"] = now
        b["audit_seq"] = check["seq"]
    e.permission = trading_control.effective(db, b, stop)
    trading_control.cancel_invalid(e, e.permission, "交易授权已收回")
    e.advance(now)
    from .sim_actions import apply as apply_actions

    apply_actions(db, e)
    if stop["frozen"]:
        e.restrict("EMERGENCY_STOP", stop["reason"])
    if b["model"]:
        # A concurrent quarantine must serialize before or after this transaction.
        sql(
            db,
            "UPDATE model_registry SET version=version WHERE run_id=?",
            (b["model"],),
        )
    block = admission(db, b)
    if b.get("rotation"):
        from .strategy_rotation import check

        e.risk()
        check(db, e, stop, block)
        block = admission(db, b)
    if e.permission != "OFF":
        g = trading_control.grant(db)
        if g["account"] == b["id"] and (
            g["binding"] != trading_control.binding(b)
            or g["mode"] == "PAPER_ENABLED" and (block or b["status"] != "NORMAL")
        ):
            # A rotation may only reduce an existing grant. Preserve protective sells.
            sql(db, """UPDATE runtime_trade SET mode='REDUCE_ONLY',binding=?,version=version+1,
                changed=? WHERE id=1""", (trading_control.binding(b),utc()))
            jobs.audit(db,b["id"],"trade-reduce-only","模型或风险状态变更，重新预检后方可增仓")
        e.permission = trading_control.effective(db,b,stop)
        trading_control.cancel_invalid(e, e.permission, "策略或授权已变化")
    if block and b["status"] == "NORMAL":
        e.restrict("RESTRICTED", block)
    for o in list(b["orders"].values()):
        if (
            o["buy"]
            and b["model"]
            and o.get("signal")
            and o.get("factor_version") != VERSION
        ):
            e.cancel(o, "因子版本缺失或已失效")
            continue
        if (
            o["buy"]
            and now > o["planned_open"] + freshness(b)
            and now - b["quotes"].get(o["symbol"], {}).get("at", 0) > freshness(b)
        ):
            e.cancel(o, "行情失联，释放新增风险")
    e.risk()
    return e


@timed("transaction")
def transact(uid, key, request, apply):
    with jobs.connect() as db:
        stop = lock(db)
        signature = digest(encode(request).encode())
        existing = sql(
            db, "SELECT * FROM sim_requests WHERE account=? AND intent=?", (uid, key)
        ).fetchone()
        if existing:
            if existing["fingerprint"] != signature:
                raise ValueError("同一幂等键不可变更请求")
            return json.loads(existing["response"])
        row = sql(db, "SELECT * FROM sim_accounts WHERE id=?", (uid,)).fetchone()
        now = int(time.time() * 1000)
        if uid:
            if not row or row["mode"] == "replay":
                raise ValueError("只可操作非回放模拟账户")
            if sql(db, "SELECT 1 FROM sim_faults WHERE account=?", (uid,)).fetchone():
                raise ValueError("账户隔离中，等待完整对账")
            e = cycle(db, row, stop, now, audit=True)
            if e.b["status"] == "ARCHIVED":
                raise ValueError("归档账户只读")
        else:
            e = None
        engine, result = apply(db, e, stop, now)
        save(db, engine, row["revision"] if row else None)
        sql(
            db,
            "INSERT INTO sim_requests VALUES(?,?,?,?)",
            (uid, key, signature, encode(result)),
        )
        return result
