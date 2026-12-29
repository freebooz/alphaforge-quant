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
        "SELECT body FROM paper_days WHERE run_id=? ORDER BY day DESC LIMIT 249",
        (run,),
    ).fetchall()
    valid = [today]
    for record in rows:
        day = json.loads(record["body"])
        if not (
            day.get("timely")
            and day.get("prospective")
            and not day.get("archive")
            and day.get("model_version") == version
            and day.get("model_state") == "paper"
        ):
            break
        valid.append(day)
    r = np.array([v["daily_return"] for v in reversed(valid)])
    previous = current(db, run)
    state = policy.drift(r, hard, previous)
    if previous in BLOCK and state not in BLOCK:
        state = previous
    if previous == "SUSPENDED" and state == "DEGRADED":
        state = previous
    windows = {}
    for n in (30, 60, 120, 250):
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


def publish(db, run, watch):
    now = utc()
    prior = current(db, run)
    sql(
        db,
        "INSERT INTO profit_watch VALUES(?,?,?,?,?)",
        (run, watch["day"], watch["state"], encode(watch), now),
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
