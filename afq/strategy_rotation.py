"""Compare approved local paper models on paired prospective sessions."""

import json
from math import isfinite
from uuid import uuid4

import numpy as np
from . import profit_watch
from .jobs import sql
from .policy import FORWARD_MIN, FEE, COST_BP
from .research import bootstrap
from .strategy_risk import LIMITS
from .data import utc


def eligible(db, book, ref):
    from .validation_protocol import admission_error
    if admission_error(db, ref["run"], ref["version"], account=book):
        return False
    # No status, performance, account balance or permission is supplied by clients.
    row = sql(
        db,
        """SELECT m.state,m.version,p.body,v.evidence
        FROM model_registry m JOIN paper_accounts p ON p.run_id=m.run_id
        JOIN forward_verdicts v ON v.run_id=m.run_id WHERE m.run_id=?""",
        (ref["run"],),
    ).fetchone()
    if not row or row["state"] != "paper" or row["version"] != ref["version"]:
        return False
    account = json.loads(row["body"])
    return (
        json.loads(row["evidence"]).get("passed") is True
        and account.get("axis") == book["watch"]
        and bool(book["watch"])
        and not account["ledger"].get("frozen_reason")
        and account["max_drawdown"] < LIMITS.freeze
        and profit_watch.current(db, ref["run"]) == "NORMAL"
    )


def overview(db):
    from .sim_store import read

    cards = []
    for row in sql(db, "SELECT * FROM sim_accounts WHERE mode='auto' ORDER BY name,id"):
        try:
            b = read(row)
        except (KeyError, TypeError, ValueError):
            continue
        if b["status"] == "ARCHIVED":
            continue
        candidates = []
        for item in sql(
            db,
            "SELECT run_id,version FROM model_registry WHERE state='paper' ORDER BY run_id",
        ):
            ref = dict(run=item["run_id"], version=item["version"])
            if (
                ref["run"] != b["model"]
                and ref not in (b.get("rotation") or {}).get("rejected", [])
                and eligible(db, b, ref)
            ):
                candidates.append(ref)
        cards.append(
            dict(
                id=b["id"],
                name=b["name"],
                model=b["model"],
                version=b["version"],
                status=b["status"],
                rotation=b.get("rotation"),
                candidates=candidates,
            )
        )
    return cards


def enroll(db, e, stop, incumbent, candidate, version):
    b = e.b
    if (
        b["mode"] != "auto"
        or b["strategy"] != "ensemble"
        or stop["frozen"]
        or b["status"] != "NORMAL"
        or b["issues"]
        or b["scale"] < 1
        or b["model"] != incumbent
        or candidate == incumbent
        or b.get("rotation", {}).get("state") == "observing"
    ):
        raise ValueError("需要正常运行、无未处理异常且未处于竞争期的自动模拟账户")
    if (b["fee"], b["slip"], b["lag"]) != (FEE, COST_BP, 1):
        raise ValueError("账户交易成本或结算周期不一致")
    ref = dict(run=candidate, version=version)
    base = dict(run=b["model"], version=b["version"])
    if not all(eligible(db, b, r) for r in (base, ref)):
        raise ValueError("仅允许股票池相同、已独立终检且持续监测正常的模拟版本")
    old = b.get("rotation") or {}
    if ref in old.get("rejected", []):
        raise ValueError("失效或落选版本不得再次参赛")
    b["rotation"] = dict(
        state="observing",
        candidate=ref,
        stable=old.get("stable"),
        start=b["day"],
        days=0,
        attempts=old.get("attempts", 0) + 1,
        rejected=old.get("rejected", []),
        last="",
        reason="等待新前瞻交易日",
    )
    e.log(
        "ROTATION",
        action="observe",
        source_ref=base,
        target_ref=ref,
        reason="登记独立竞争期",
    )


def compare(left, right, attempts):
    if len(left) != FORWARD_MIN or len(right) != FORWARD_MIN:
        raise ValueError("前瞻交易日不足")
    curves = []
    for days in (left, right):
        returns = np.array([d["daily_return"] for d in days], float)
        if not np.isfinite(returns).all() or np.any(returns <= -1):
            raise ValueError("账户收益异常")
        if sum(bool(f.get("quantity")) for d in days for f in d["events"]) < 10:
            raise ValueError("可比成交样本不足")
        values = np.r_[1.0, np.cumprod(1 + returns)]
        dd = float((1 - values / np.maximum.accumulate(values)).max())
        if not np.isfinite(values).all() or not isfinite(dd) or dd >= LIMITS.freeze:
            raise ValueError("可比账户触发风控")
        curves.append((values, dd))
    base, current = curves
    band = bootstrap(current[0], base[0], alpha=0.05 / max(1, attempts), reps=4000)
    passed = bool(current[0][-1] > 1 and current[1] <= base[1] and band["low"] > 0)
    return dict(
        passed=passed, interval=band, drawdown=current[1], baseline_drawdown=base[1]
    )


def window(db, ref, start):
    return sql(
        db,
        """SELECT day,snapshot,body FROM paper_days WHERE run_id=? AND day>?
        ORDER BY day LIMIT ?""",
        (ref["run"], start, FORWARD_MIN),
    ).fetchall()


def matched(left, right, base, candidate, stop):
    histories = [[], []]
    for a, c in zip(left, right, strict=True):
        if not a["snapshot"] or (a["day"], a["snapshot"]) != (c["day"], c["snapshot"]):
            raise ValueError("前瞻日期或行情快照不一致")
        for dest, ref, row in zip(histories, (base, candidate), (a, c), strict=True):
            d = json.loads(row["body"])
            if (
                d.get("day") != row["day"]
                or d.get("model_state") != "paper"
                or d.get("model_version") != ref["version"]
                or d.get("stop_version") != stop["version"]
                or not d.get("prospective")
                or not d.get("timely")
                or d.get("archive", True)
                or d.get("frozen_reason")
                or not d.get("reconciled")
                or d.get("max_drawdown", 1) >= LIMITS.freeze
            ):
                raise ValueError("交易日缺乏同版本、及时、已对账的前瞻记录")
            dest.append(d)
    return histories


def rebind(db, e, target, reason, rollback, stop):
    from .sim_store import reconcile, read

    b = e.b
    sql(
        db, "UPDATE model_registry SET version=version WHERE run_id=?", (target["run"],)
    )
    if not eligible(db, b, target):
        return False
    # Verify the persisted checkpoint separately from this tick's pending events.
    previous = read(
        sql(db, "SELECT * FROM sim_accounts WHERE id=?", (b["id"],)).fetchone()
    )
    reconcile(db, previous)
    row = sql(
        db,
        "SELECT snapshot,body FROM paper_days WHERE run_id=? ORDER BY day DESC LIMIT 1",
        (target["run"],),
    ).fetchone()
    if not row:
        return False
    day = json.loads(row["body"])
    if (
        not day.get("prospective")
        or day.get("archive", True)
        or not day.get("timely")
        or not day.get("reconciled")
        or day.get("model_version") != target["version"]
        or day.get("frozen_reason")
        or day.get("model_state") != "paper"
        or day.get("stop_version") != stop["version"]
        or not day.get("day")
        or day["day"] > b["day"]
    ):
        return False
    old = dict(run=b["model"], version=b["version"])
    for order in list(b["orders"].values()):
        if not order["protective"]:
            e.cancel(order, reason)
    for pid in b.get("awaiting", {}):
        b.setdefault("old_predictions", {}).setdefault(pid, old["run"])
    # Retain positions, cash, pending settlement, protection and deduplication IDs.
    b.update(
        model=target["run"],
        version=target["version"],
        signals={},
        last_decision=row["snapshot"],
        switched_at=b["clock"],
    )
    state = "rolled_back" if rollback else "promoted"
    b["rotation"].update(
        state=state, stable=None if rollback else old, candidate=None, reason=reason
    )
    e.log("ROTATION", action=state, source_ref=old, target_ref=target, reason=reason)
    return True


def check(db, e, stop, blocked):
    b = e.b
    cfg = b.get("rotation")
    if (
        not cfg
        or b["status"] != "NORMAL"
        or b["mode"] != "auto"
        or b["strategy"] != "ensemble"
        or b["issues"]
        or stop["frozen"]
    ):
        return
    base = dict(run=b["model"], version=b["version"])
    candidate = cfg.get("candidate")
    stable = cfg.get("stable")
    if blocked:
        reason = "原模拟版本失效，停止新增风险"
        if base not in cfg["rejected"]:
            cfg["rejected"].append(base)
        if stable and eligible(db, b, stable):
            if rebind(db, e, stable, "当前版本失效，恢复已核验稳定版本", True, stop):
                reason = cfg["reason"]
        if b["model"] == base["run"]:
            cfg.update(state="suspended", candidate=None, reason=reason)
            e.restrict("RESTRICTED", reason)
        sql(
            db,
            "INSERT INTO profit_feedback VALUES(?,?,?,?,?,?)",
            (
                uuid4().hex,
                b["id"],
                "ensemble",
                "交易策略中心",
                reason + "，须独立复验",
                utc(),
            ),
        )
        return
    weight = 0.5 if profit_watch.current(db, b["model"]) == "WATCHLIST" else 1.0
    if cfg.get("weight", 1.0) != weight:
        cfg["weight"] = weight
        if weight < 1:
            for order in list(b["orders"].values()):
                if order["buy"]:
                    e.cancel(order, "策略进入观察，取消旧买单")
        e.log("ROTATION", action="weight", weight=weight, source_ref=base)
    if not candidate or cfg["state"] != "observing":
        return

    def reject(why):
        cfg["rejected"].append(candidate)
        cfg.update(state="rejected", candidate=None, reason=why)
        e.log(
            "ROTATION",
            action="rejected",
            source_ref=base,
            target_ref=candidate,
            reason=why,
        )

    if not eligible(db, b, candidate) or not eligible(db, b, base):
        reject("版本状态或审批发生变化")
        return
    last = sql(
        db, "SELECT max(day) AS day FROM paper_days WHERE run_id=?", (base["run"],)
    ).fetchone()["day"]
    if not last or last <= cfg["start"] or last == cfg["last"]:
        return
    left = window(db, base, cfg["start"])
    right = window(db, candidate, cfg["start"])
    if len(left) != len(right):
        return
    cfg.update(last=last, days=len(left))
    e.log(
        "ROTATION",
        action="progress",
        days=len(left),
        source_ref=base,
        target_ref=candidate,
    )
    if len(left) < FORWARD_MIN:
        return
    try:
        pair = matched(left, right, base, candidate, stop)
        from .data import sessions

        dates = [
            str(x.date())
            for x in sessions(cfg["start"], left[-1]["day"]).index
            if str(x.date()) > cfg["start"]
        ]
        if dates != [x["day"] for x in left]:
            raise ValueError("比较期存在交易日缺口")
        cfg["comparison"] = compare(*pair, cfg["attempts"])
    except (KeyError, TypeError, ValueError) as exc:
        reject(str(exc))
        return
    if not cfg["comparison"]["passed"] or b["scale"] < 1 or b["orders"]:
        reject("扣费增益下界、回撤或当前持仓委托状态未满足升级要求")
    elif not rebind(db, e, candidate, "独立模拟增益下界为正，回撤未扩大", False, stop):
        reject("缺少最新可复核信号")
