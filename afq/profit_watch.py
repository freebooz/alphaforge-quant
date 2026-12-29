"""A negative gate on current paper orders. Only the independent registry can promote."""

from __future__ import annotations

import json
from uuid import uuid4
import numpy as np
from . import profit_policy as policy
from .data import utc
from .jobs import sql
from .strategy_rules import encode

BLOCK = {"DEGRADED", "SUSPENDED", "RETIRED"}
LIMITED_WEIGHT = 0.5


def full_weight(db, run, version, account=None):
    """A fresh approval starts with half targets until a normal account review."""
    row = sql(
        db,
        """SELECT state,body FROM validation_reviews
        WHERE run_id=? AND phase='REALTIME_PAPER' ORDER BY day DESC LIMIT 1""",
        (run,),
    ).fetchone()
    if not row or row["state"] != "NORMAL" or current(db, run) != "NORMAL":
        return False
    review = json.loads(row["body"])
    return bool(
        review.get("source") == "REALTIME_PAPER"
        and review.get("days", 0) >= 30
        and review.get("version") == version
        and review.get("recent_fills", 0) > 0
        and (not account or review.get("account") == account)
    )


def current(db, run):
    rec = sql(
        db,
        "SELECT state FROM profit_watch WHERE run_id=? ORDER BY day DESC LIMIT 1",
        (run,),
    ).fetchone()
    return rec["state"] if rec else None


def require_promotion(db, run, report, target):
    if current(db, run) in BLOCK:
        raise ValueError("盈利能力监测已限制该版本，须重新验证新版本")
    for phase in ("backtest", "paper"):
        candidate = report[phase]["strategies"]["ensemble"]
        if candidate["frozen"] or candidate["metrics"]["max_drawdown"] >= policy.LIMIT:
            raise ValueError("盈利验证触及较严的账户回撤限制")
    if target == "paper":
        from .trials import reserved_dates
        from .validation_protocol import admission_error

        version = sql(
            db, "SELECT version FROM model_registry WHERE run_id=?", (run,)
        ).fetchone()
        if not version or admission_error(db, run, version["version"]):
            raise ValueError("没有同版本、同规则的长期独立影子交易证据")

        slots = reserved_dates(db, run)
        if len(slots) < policy.RULES["forward_sessions"]:
            raise ValueError("合格前瞻日期不足")
        m = report["backtest"]["strategies"]["ensemble"]["metrics"]
        if (
            len(report["backtest"]["dates"]) < policy.RULES["min_oos"]
            or (m.get("sharpe") or 0) < policy.RULES["sharpe"]
            or (m.get("calmar") or 0) < policy.RULES["calmar"]
            or m["net_return"] <= 0
        ):
            raise ValueError("历史验证长度或风险调整收益不足")


def comparison(run, first_day, report, sessions, paper_net):
    """Use only pre-observation windows in this run's own sealed ensemble."""
    if not report or report.get("run_id") != run:
        return None
    history = report.get("backtest", {})
    dates = history.get("dates", [])
    row = history.get("strategies", {}).get("ensemble", {})
    nav = np.asarray(row.get("nav", []), dtype=float)
    if (
        row.get("frozen", True)
        or not dates
        or dates[-1] >= first_day
        or len(nav) != len(dates)
        or len(nav) <= sessions
        or not np.isfinite(nav).all()
        or np.any(nav <= 0)
    ):
        return None
    returns = nav[sessions:] / nav[:-sessions] - 1
    median = float(np.median(returns))
    return dict(
        start=dates[0],
        end=dates[-1],
        windows=len(returns),
        median=median,
        delta=paper_net - median,
        percentile=float(np.mean(returns <= paper_net)),
    )


def observe(db, run, version, today, hard=False, report=None):
    rows = sql(
        db,
        "SELECT day,body FROM paper_days WHERE run_id=? ORDER BY day DESC LIMIT 251",
        (run,),
    ).fetchall()
    valid = [today]
    strict = today.get("reconciled") is True
    if strict:
        from .data import sessions
        from datetime import date, timedelta

        end = date.fromisoformat(today["day"])
        calendar = sessions(end - timedelta(days=420), end).index.strftime("%Y-%m-%d")
        if (
            not len(calendar)
            or calendar[-1] != today["day"]
            or today.get("archive")
            or not today.get("prospective")
            or not np.isfinite(today["daily_return"])
        ):
            raise ValueError("非真实前瞻交易日或收益不可信")
    for record in rows:
        day = json.loads(record["body"])
        if strict and (
            not day.get("reconciled")
            or day.get("day") != record["day"]
            or record["day"] != calendar[-len(valid) - 1]
            or not np.isfinite(day["daily_return"])
        ):
            hard = True
            break
        if not (
            day.get("timely")
            and day.get("prospective")
            and not day.get("archive")
            and day.get("model_version") == version
            and day.get("model_state") == "paper"
        ):
            break
        valid.append(day)
    return evaluate(db, run, version, valid, hard, report, strict)


def evaluate(db, run, version, valid, hard, report, strict):
    today = valid[0]
    r = np.array([v["daily_return"] for v in reversed(valid)])
    previous = current(db, run)
    state = policy.drift(r, hard, previous)
    if previous in BLOCK and state not in BLOCK:
        state = previous
    if previous == "SUSPENDED" and state == "DEGRADED":
        state = previous
    if strict and previous and len(valid) == 1:
        state = "RETIRED" if previous == "RETIRED" else "SUSPENDED"
    windows = {}
    from .validation_protocol import WINDOWS

    for n in WINDOWS:
        if len(r) < n:
            continue
        a = r[-n:]
        v = np.r_[1.0, np.cumprod(1 + a)]
        windows[str(n)] = dict(
            net=float(v[-1] - 1),
            drawdown=float((1 - v / np.maximum.accumulate(v)).max()),
            sharpe=float(a.mean() / a.std(ddof=1) * np.sqrt(252))
            if a.std() > 1e-12
            else None,
            cost_usd=sum(d.get("transaction_cost_cents", 0) for d in valid[:n]) / 100,
            comparison=comparison(
                run, valid[n - 1]["day"], report, n, float(v[-1] - 1)
            ),
        )
    return dict(
        state=state, days=len(r), windows=windows, version=version, day=today["day"]
    )


def account_day(db, book, event, report):
    """Only called for an authorized, audited virtual account after the close."""
    from .data import sessions
    from datetime import date, timedelta
    from .strategy_risk import LIMITS

    run, version, account = book["model"], book["version"], book["id"]
    day = event["day"]
    if (
        book["mode"] not in ("auto", "assisted", "daily")
        or event["kind"] != "DAY"
        or book["strategy"] != "ensemble"
        or event["account_id"] != account
        or not report
        or report.get("run_id") != run
    ):
        raise ValueError("模拟日结来源与验证对象不符")
    rows = sql(
        db,
        """SELECT day,body FROM profit_watch WHERE run_id=?
        ORDER BY day DESC LIMIT 251""",
        (run,),
    ).fetchall()
    if rows and rows[0]["day"] >= day:
        return
    end = date.fromisoformat(day)
    dates = sessions(end - timedelta(days=420), end).index.strftime("%Y-%m-%d")
    if not len(dates) or dates[-1] != day:
        raise ValueError("非交易日日结")
    past = []
    hard = (
        event.get("frozen")
        or event["current_dd"] >= policy.LIMIT
        or bool(set(event["positions"]) - set(event["prices"]))
    )
    for row in rows:
        saved = json.loads(row["body"])
        if saved.get("account") != account or saved.get("version") != version:
            break
        if row["day"] != dates[-len(past) - 2]:
            hard = True
            break
        past.append(saved["receipt"])
    last = past[0] if past else {}
    if book["mode"] == "daily":
        event = dict(event, cost=last.get("cost", 0) + event["transaction_cost_cents"])
    net = event["net_return"]
    change = (1 + net) / (1 + last.get("net", 0)) - 1
    if not np.isfinite(change) or event["cost"] < last.get("cost", 0):
        raise ValueError("模拟日结收益或成本异常")
    receipt = dict(
        day=day,
        seq=event["seq"],
        net=net,
        nav=event["nav"],
        cost=event["cost"],
        daily_return=change,
        chain=book["chain"],
        fills=book["fills"] - last.get("total_fills", 0),
        total_fills=book["fills"],
        transaction_cost_cents=event["cost"] - last.get("cost", 0),
    )
    records = [receipt, *past]
    watch = evaluate(
        db, run, version, records, hard or change <= -LIMITS.daily, report, True
    )
    watch.update(
        account=account,
        receipt=receipt,
        source="REALTIME_PAPER",
        recent_fills=sum(r["fills"] for r in records[:30]),
    )
    if watch["state"] == "NORMAL" and not watch["recent_fills"]:
        watch["state"] = "INSUFFICIENT_EVIDENCE"
    publish(db, run, watch)
    return watch


def publish(db, run, watch):
    now = utc()
    prior = current(db, run)
    sql(
        db,
        "INSERT INTO profit_watch VALUES(?,?,?,?,?)",
        (run, watch["day"], watch["state"], encode(watch), now),
    )
    if watch.get("source") == "REALTIME_PAPER" and watch.get("windows"):
        prior_reviews = sql(
            db,
            """SELECT day FROM validation_reviews WHERE run_id=?
            AND phase='REALTIME_PAPER' ORDER BY day DESC LIMIT 1""",
            (run,),
        ).fetchone()
        elapsed = sql(
            db,
            "SELECT count(*) AS n FROM profit_watch WHERE run_id=? AND day>?",
            (run, prior_reviews["day"] if prior_reviews else ""),
        ).fetchone()["n"]
        from .validation_protocol import REVIEW_DAYS

        if elapsed >= REVIEW_DAYS and watch["days"] >= 30:
            sql(
                db,
                "INSERT INTO validation_reviews VALUES(?,?,?,?,?,?)",
                (
                    run,
                    watch["day"],
                    "REALTIME_PAPER",
                    watch["state"],
                    encode(watch),
                    now,
                ),
            )
    if watch["state"] in BLOCK and prior != watch["state"]:
        sql(
            db,
            "INSERT INTO profit_feedback VALUES(?,?,?,?,?,?)",
            (
                uuid4().hex,
                run,
                "ensemble",
                "交易策略中心",
                watch["state"] + " · 暂停新增风险，归因并以新证据复验",
                now,
            ),
        )


def tasks(db, center=None):
    clause = "WHERE center=?" if center else ""
    return [
        dict(v)
        for v in sql(
            db,
            "SELECT * FROM profit_feedback "
            + clause
            + " ORDER BY created DESC LIMIT 100",
            (center,) if center else (),
        )
    ]
