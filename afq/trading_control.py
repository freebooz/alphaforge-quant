"""Account-scoped, process-bound authorization for paper execution."""

import hmac
import json
import secrets
import sqlite3
import time
from datetime import UTC, datetime

from . import (
    center,
    center_rights,
    forward,
    jobs,
    runtime_control,
    runtime_daily,
    sim_runtime,
    sim_store,
)
from .data import utc
from .jobs import sql
from .sim_engine import Engine, freshness

SESSION = secrets.token_hex(24)
SECRET = secrets.token_bytes(32)
PENDING = "status NOT IN ('filled','canceled','expired','rejected','BLOCKED')"


def grant(db):
    return dict(sql(db, "SELECT * FROM runtime_trade WHERE id=1").fetchone())


def binding(b):
    return json.dumps([b["mode"], b["model"], b["version"], b["strategy"]])


def permits(mode, buy):
    return mode == "PAPER_ENABLED" or mode == "REDUCE_ONLY" and not buy


def effective(db, b, stop):
    if b["mode"] == "replay":
        return "PAPER_ENABLED"
    # Shadow evidence is isolated from paper routing and manual orders.
    if b["mode"] == "shadow":
        return (
            "PAPER_ENABLED"
            if not stop["frozen"]
            and runtime_control.allowed(db, "simulation")
            and not sim_store.admission(db, b)
            else "OFF"
        )
    g = grant(db)
    if (
        g["mode"] == "OFF"
        or stop["frozen"]
        or g["account"] != b["id"]
        or g["session_id"] != SESSION
        or g["binding"] != binding(b)
        or b["status"] not in {"NORMAL", "REDUCE_ONLY", "RESTRICTED"}
        or b["mode"] not in {"manual", "assisted", "auto", "daily"}
        or not runtime_control.allowed(db, "simulation")
        or sql(db, "SELECT 1 FROM sim_faults WHERE account=?", (b["id"],)).fetchone()
    ):
        return "OFF"
    if b["mode"] == "daily":
        from .validation_protocol import admission_error
        from . import profit_watch

        if (
            b["status"] != "NORMAL"
            or admission_error(db, b["model"], b["version"], account_id=b["id"])
            or profit_watch.current(db, b["model"]) in profit_watch.BLOCK
        ):
            return "OFF"
        return g["mode"]
    try:
        center_rights.require(["alpaca"], "paper", "risk")
    except ValueError:
        return "OFF"
    if (
        b["status"] != "NORMAL"
        or g["mode"] == "REDUCE_ONLY"
        or sim_store.admission(db, b)
    ):
        return "REDUCE_ONLY"
    return g["mode"]


def cancel_invalid(engine, mode, reason):
    for order in list(engine.b["orders"].values()):
        if not permits(mode, order["buy"]):
            engine.cancel(order, reason)


def revoke_orders(db, reason, account="", mode="OFF"):
    for row in sim_runtime.accounts(db):
        try:
            b = sim_store.read(row)
            if b["orders"] and b["mode"] != "shadow":
                e = Engine(b)
                cancel_invalid(e, mode if account == b["id"] else "OFF", reason)
                if e.events:
                    sim_store.save(db, e, row["revision"])
        except (KeyError, TypeError, ValueError, OverflowError):
            jobs.audit(
                db, row["id"], "trade-fault", "快照异常，交易已拦截，需单独核对委托"
            )
    for row in sql(db, "SELECT * FROM sim_broker WHERE status='QUEUED'").fetchall():
        if (
            account != row["account"]
            or mode == "OFF"
            or json.loads(row["ticket"])["buy"]
        ):
            sql(
                db,
                "UPDATE sim_broker SET status='BLOCKED',changed=? WHERE client_id=? AND status='QUEUED'",
                (utc(), row["client_id"]),
            )


def disarm(db, actor, reason, *, cancel=True, force=False):
    from .sim_bus import publish
    publish(db, "", "risk")
    g = grant(db)
    if force or g["mode"] != "OFF":
        sql(
            db,
            """UPDATE runtime_trade SET mode='OFF',account='',binding='',session_id='',
               version=version+1,changed=? WHERE id=1""",
            (utc(),),
        )
        jobs.audit(db, g["account"] or "system", "trade-off", actor + " · " + reason)
        runtime_daily.cancel(db, g["account"])
        if cancel:
            revoke_orders(db, reason)


def startup():
    with jobs.connect() as db:
        # A fresh local database may be waiting for its first migration. There
        # are no accounts or grants yet. Partial schemas must still fail closed.
        if (
            isinstance(db, sqlite3.Connection)
            and not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
            ).fetchone()
        ):
            return
        sim_store.lock(db)
        disarm(db, "system", "服务启动，重新授权后方可交易", cancel=False, force=True)
        revoke_orders(db, "启动时清理未授权委托")


def status(db):
    g = grant(db)
    stop = forward.stop_status(db)
    accounts = []
    mode = "OFF"
    checked = 0
    for row in sim_runtime.accounts(db):
        try:
            b = sim_store.read(row)
            if b["status"] == "ARCHIVED":
                continue
            checked = max(checked, b.get("checked") or 0)
            fault = sql(
                db, "SELECT 1 FROM sim_faults WHERE account=?", (b["id"],)
            ).fetchone()
            accounts.append(
                dict(
                    id=b["id"],
                    created=sim_store.first_recorded(db, b["id"]),
                    name=b["name"],
                    mode=b["mode"],
                    model=b["model"],
                    strategy=b["strategy"],
                    status="FAULT" if fault else b["status"],
                    orders=len(b["orders"]),
                    positions=len(b["positions"]),
                )
            )
            if g["account"] == b["id"]:
                mode = effective(db, b, stop)
        except (KeyError, ValueError, TypeError, OverflowError):
            accounts.append(
                dict(
                    id=row["id"],
                    name=row["name"],
                    mode=row["mode"],
                    model="",
                    strategy="",
                    status="FAULT",
                    orders=None,
                    positions=None,
                )
            )
    for row in sql(
        db,
        """SELECT a.run_id FROM paper_accounts a JOIN model_registry m
                      ON a.run_id=m.run_id WHERE m.state='paper' ORDER BY a.run_id""",
    ).fetchall():
        uid = runtime_daily.PREFIX + row["run_id"]
        try:
            b = runtime_daily.book(db, uid)
            accounts.append(
                dict(
                    id=uid,
                    name=b["name"],
                    mode="daily",
                    model=b["model"],
                    strategy="ensemble",
                    status=b["status"],
                    positions=len(b["positions"]),
                    orders=int(bool(b["state"]["pending"])),
                )
            )
            if g["account"] == uid:
                mode = effective(db, b, stop)
        except (KeyError, ValueError, TypeError, OverflowError):
            accounts.append(
                dict(
                    id=uid,
                    name="日线账本待核对",
                    mode="daily",
                    model=row["run_id"],
                    strategy="ensemble",
                    status="FAULT",
                    orders=None,
                    positions=None,
                )
            )
    external = sql(
        db, "SELECT COUNT(*) AS n FROM sim_broker WHERE " + PENDING
    ).fetchone()["n"]
    return dict(
        mode="FROZEN" if stop["frozen"] else mode,
        version=g["version"],
        stop=stop,
        account=g["account"],
        accounts=accounts,
        external=external,
        changed=g["changed"],
        checked=datetime.fromtimestamp(checked / 1000, UTC).isoformat()
        if checked
        else "",
    )


def account_book(db, uid):
    if uid.startswith(runtime_daily.PREFIX):
        return runtime_daily.book(db, uid)
    b = sim_store.read(
        sql(db, "SELECT * FROM sim_accounts WHERE id=?", (uid,)).fetchone()
    )
    if b["mode"] not in {"manual", "assisted", "auto"}:
        raise ValueError("只能授权手动、辅助或自动模拟账户")
    return b


def proof(b, g, system, stop, actor, expires):
    payload = json.dumps(
        [
            b["id"],
            binding(b),
            g["version"],
            system["version"],
            stop["version"],
            actor,
            expires,
        ]
    )
    return hmac.digest(SECRET, payload.encode(), "sha256").hex()


def check(db, uid, actor, token=""):
    b = account_book(db, uid)
    g = grant(db)
    stop = forward.stop_status(db)
    system = runtime_control.read(db)
    now = time.time()
    checks = []

    def add(name, error):
        checks.append(dict(name=name, ok=not error, reason=error or "通过"))

    add(
        "总控及模拟监控",
        ""
        if runtime_control.permits(system, "simulation")
        else "请先恢复系统与模拟监控",
    )
    add("全局风控", "全局已冻结" if stop["frozen"] else "")
    add(
        "账户状态",
        ""
        if b["status"] == "NORMAL" and not b["issues"] and b["scale"] > 0.5
        else "请先在模拟账户页启动监控并处理风险",
    )
    add(
        "唯一交易账户",
        "请先关闭现有授权" if g["account"] and g["account"] != uid else "",
    )
    if b["mode"] == "daily":
        runtime_daily.check(db, b, add)
    else:
        realtime_checks(db, b, now, add)
    return result(token, b, g, system, stop, actor, checks, now)


def _reconcile_realtime(db, b):
    from .autonomous_evaluation import verify_saved

    sim_store.reconcile(db, b)
    verify_saved(db, b)


def realtime_checks(db, b, now, add):
    uid = b["id"]
    try:
        sim_store.guard()
        _reconcile_realtime(db, b)
        if sql(db, "SELECT 1 FROM sim_faults WHERE account=?", (uid,)).fetchone():
            raise ValueError("账户隔离中")
        add("账本及成交对账", "")
    except ValueError as exc:
        add("账本及成交对账", str(exc))
    add(
        "手动模拟 · 禁止自动委托" if b["mode"] == "manual" else "模型、策略和盈利准入",
        sim_store.admission(db, b),
    )
    try:
        center_rights.require(["alpaca"], "paper", "risk")
        add("行情用途授权", "")
    except ValueError as exc:
        add("行情用途授权", str(exc))
    selected = set(sim_runtime.coverage(db, center.config(db))["selected"])
    needed = set(b["positions"]) | {o["symbol"] for o in b["orders"].values()}
    monitored = selected.intersection(set(b["watch"]) | needed)
    add(
        "实时订阅覆盖",
        "" if monitored and needed <= monitored else "缺少实时订阅或持仓覆盖不全",
    )
    fresh = {
        s
        for s, q in b["quotes"].items()
        if s in monitored
        and q.get("feed") not in (None, "daily", "delayed_sip")
        and not q.get("halted")
        and 0 <= now * 1000 - q.get("at", 0) <= freshness(b)
    }
    add("最新有效报价", "" if fresh and needed <= fresh else "无有效报价或持仓行情过期")
    add(
        "券商回执",
        "有订单状态待核对"
        if sql(db, "SELECT 1 FROM sim_broker WHERE status='UNKNOWN' LIMIT 1").fetchone()
        else "",
    )


def result(token, b, g, system, stop, actor, checks, now):
    uid = b["id"]
    passed = all(v["ok"] for v in checks)
    expires = int(now) + 45
    if token:
        value, _, signature = token.partition(".")
        if (
            not token.isascii()
            or not value.isdecimal()
            or int(value) < now
            or not hmac.compare_digest(
                proof(b, g, system, stop, actor, int(value)), signature
            )
        ):
            raise ValueError("预检已过期或运行配置已变化，请重新预检")
    return dict(
        account=uid,
        checks=checks,
        passed=passed,
        token=f"{expires}." + proof(b, g, system, stop, actor, expires)
        if passed
        else "",
    )


def change(db, actor, action, body):
    stop = sim_store.lock(db)
    g = grant(db)
    if action == "disable":
        disarm(db, actor, "主动关闭，不自动平仓", force=True)
        return
    if stop["frozen"] or g["version"] != body.version:
        raise ValueError("已冻结或交易版本变化，请刷新")
    b = account_book(db, body.account)
    if action == "reduce-only":
        if effective(db, b, stop) != "PAPER_ENABLED":
            raise ValueError("仅允许对当前已授权模拟账户降级")
        mode = "REDUCE_ONLY"
        runtime_daily.cancel(db, body.account)
        revoke_orders(db, "仅允许减仓", body.account, mode)
    elif action == "enable":
        if body.confirm != "开启模拟交易" or not body.token:
            raise ValueError("请先预检并明确确认开启模拟交易")
        if not check(db, body.account, actor, body.token)["passed"]:
            raise ValueError("实时预检未通过，请重新检查")
        mode = "PAPER_ENABLED"
    else:
        raise ValueError("未知交易操作")
    sql(
        db,
        """UPDATE runtime_trade SET mode=?,account=?,session_id=?,binding=?,version=version+1,
           changed=? WHERE id=1""",
        (mode, b["id"], SESSION, binding(b), utc()),
    )
    from .sim_bus import publish
    publish(db, "", "risk")
    jobs.audit(
        db, b["id"], "trade-" + action, actor + " · " + mode + " · " + binding(b)
    )


def flatten_plan(db, uid):
    b = account_book(db, uid)
    if b["mode"] == "daily":
        forward.reconcile(b["model"], b["state"], jobs.sealed_report(b["model"]))
    else:
        _reconcile_realtime(db, b)
    return [
        dict(
            symbol=s,
            held=p["qty"],
            locked=p["locked"],
            available=p["qty"] - p["locked"],
        )
        for s, p in sorted(b["positions"].items())
    ]
