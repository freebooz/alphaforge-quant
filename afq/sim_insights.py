"""Read-side statistics. Missing samples and unmatched benchmarks stay null."""

import json
import numpy as np
from .backtest_analysis import period_metrics
from .jobs import sql
from .strategy_risk import LIMITS
from . import jobs, sim_monitor


def percentiles(v):
    return [round(float(x), 3) for x in np.percentile(v, [50, 95, 99])] if v else []


def mean(v):
    return float(np.mean(v)) if v else None


def outcomes(events):
    values = []
    for e in events:
        c = e.get("context", e)
        if c.get("probability") is not None and e.get("actual") is not None:
            values.append(
                (
                    c["probability"],
                    e["actual"],
                    c.get("prediction", c.get("expected")),
                    c.get("selected"),
                )
            )
    return dict(
        samples=len(values),
        direction=mean([(p > 0.5) == (v > 0) for p, v, _, _ in values]),
        brier=mean([(p - int(v > 0)) ** 2 for p, v, _, _ in values]),
        mae=mean([abs(v - y) for _, v, y, _ in values if y is not None]),
        selected=mean([v for _, v, _, t in values if t is True]),
        skipped=mean([v for _, v, _, t in values if t is False]),
    )


def portfolio(days, b, t):
    from .strategy_data import COHORT

    weights = {
        s: p["qty"] * p["mark"] / max(t["nav"], 1) for s, p in b["positions"].items()
    }
    pending = sum(o["reserve"] for o in b["orders"].values() if o["buy"])
    loss = sum(
        p["qty"] * max(0, p["mark"] - p["floor"]) + b["fee"]
        for p in b["positions"].values()
    )
    planned = sum(
        o["left"] * ((o["cap"] * b["stop"] + 9999) // 10000) + 2 * b["fee"]
        for o in b["orders"].values()
        if o["buy"]
    )
    sectors = {}
    for symbol, weight in weights.items():
        code = COHORT.get(symbol, "未核验") if b["day"] >= "2015-01-01" else "未核验"
        sectors[code] = sectors.get(code, 0) + weight
    result = dict(
        weights=weights,
        sectors=sectors,
        concentration=sum(x * x for x in weights.values()),
        largest=max(weights.values(), default=0),
        pending=pending,
        stop_loss=loss,
        pending_loss=planned,
        budget=int(t["nav"] * LIMITS.risk * b["scale"]),
        gap10=(t["market"] + pending + 9) // 10,
        volatility=None,
        correlated=[],
        samples=0,
    )
    if not weights:
        return result
    prices = np.array(
        [[d.get("prices", {}).get(s, np.nan) for s in weights] for d in days[-61:]],
        dtype=float,
    )
    if len(prices) < 2:
        return result
    ret = prices[1:] / prices[:-1] - 1
    ret = ret[np.isfinite(ret).all(axis=1)]
    result["samples"] = len(ret)
    if len(ret) < 20:
        return result
    w = np.array(list(weights.values()))
    cov = np.atleast_2d(np.cov(ret.T))
    result["volatility"] = float(np.sqrt(max(0, w @ cov @ w)))
    names = list(weights)
    for i in range(len(w)):
        for j in range(i):
            scale = np.sqrt(cov[i, i] * cov[j, j])
            if scale and cov[i, j] / scale >= 0.8:
                result["correlated"].append(
                    [names[j], names[i], round(float(cov[i, j] / scale), 3)]
                )
    return result


def summary(db, b, t, days):
    account = b["id"]

    def events(kind, limit=500):
        return [
            json.loads(r["body"])
            for r in sql(
                db,
                "SELECT body FROM sim_events WHERE account=? AND kind=? ORDER BY seq DESC LIMIT ?",
                (account, kind, limit),
            )
        ]

    counts = {
        r["kind"]: r["n"]
        for r in sql(
            db,
            "SELECT kind,count(*) AS n FROM sim_events WHERE account=? GROUP BY kind",
            (account,),
        )
    }
    reviews = events("REVIEW")
    closed = [e["realized"] for e in reviews]
    wins = [x for x in closed if x > 0]
    losses = [x for x in closed if x < 0]
    streak = worst = 0
    for v in closed:
        streak = streak + 1 if v < 0 else 0
        worst = max(worst, streak)
    fills = events("FILL")
    decisions = events("DECISION", 100)
    benchmark = [d["benchmark"] for d in days if d.get("benchmark")]
    # A coverage veto is recorded before an order number is allocated.
    vetoes = sql(
        db,
        "SELECT count(*) AS n FROM sim_events WHERE account=? AND kind='RISK_REJECTED' AND order_id=''",
        (account,),
    ).fetchone()["n"]
    order_count = counts.get("CREATED", 0) + vetoes
    rates = {
        k: counts.get(k, 0) / order_count if order_count else None
        for k in ("FILLED", "RISK_REJECTED", "EXPIRED", "CANCELLED")
    }
    partial = sql(
        db,
        "SELECT count(DISTINCT order_id) n FROM sim_events WHERE account=? AND kind='PARTIALLY_FILLED'",
        (account,),
    ).fetchone()["n"]
    rates["PARTIALLY_FILLED"] = partial / order_count if order_count else None
    perf = {}
    # Daily time-weighted performance excludes external cash flows.
    if len(days) >= 20:
        curve = np.array([1 + d["net_return"] for d in days])
        if np.min(curve) > 0:
            perf = period_metrics([d["day"] for d in days[1:]], curve[1:], curve[0])
            if len(days) < 252:
                perf.update(cagr=None, calmar=None)
            perf = {
                k: perf[k]
                for k in (
                    "cagr",
                    "volatility",
                    "var95",
                    "cvar95",
                    "sharpe",
                    "sortino",
                    "calmar",
                    "worst",
                )
            }
    excess = None
    if len(benchmark) == len(days) and len(days) >= 2:
        excess = (1 + days[-1]["net_return"]) / (1 + days[0]["net_return"]) - benchmark[
            -1
        ] / benchmark[0]
    monitor = b.get("monitor", {})
    return dict(
        counts=counts,
        process=sim_monitor.snapshot(jobs.data_root()),
        requests=order_count,
        rates=rates,
        samples=len(closed),
        wins=len(wins),
        losses=len(losses),
        win_rate=len(wins) / len(closed) if closed else None,
        expectation=mean(closed),
        average_win=mean(wins),
        average_loss=mean(losses),
        streak=worst,
        profit_factor=sum(wins) / -sum(losses) if losses else None,
        payoff=mean(wins) / -mean(losses) if wins and losses else None,
        worst_trade=min(losses, default=None),
        risk=perf,
        excess=excess,
        portfolio=portfolio(days, b, t),
        outcomes=outcomes(events("OUTCOME")),
        actual_fees=mean([x["fee"] for x in fills]),
        waiting_ms=mean([x["waiting_ms"] for x in fills if "waiting_ms" in x]),
        slippage_bp=mean(
            [
                x["slippage"] * 10000 / (abs(x["quantity"]) * x["reference"])
                for x in fills
            ]
        ),
        latencies=percentiles(monitor.get("latencies", [])),
        processed=monitor.get("events", 0),
        decision_us=percentiles(
            [v["duration_us"] for v in decisions if "duration_us" in v]
        ),
        recent_decisions=decisions[:12],
        last_fill=fills[0] if fills else None,
        comparison=next(iter(events("BACKTEST_COMPARISON", 1)), None),
        diagnostics=events("DIAGNOSTIC", 10),
        intraday=events("MARK", 390)[::-1],
        queues={
            key: sql(db, stmt, args).fetchone()["n"]
            for key, stmt, args in [
                ("incoming", "SELECT count(*) n FROM sim_inbox", ()),
                ("invalid", "SELECT count(*) n FROM sim_invalid_batches", ()),
                (
                    "recovery",
                    "SELECT count(*) n FROM sim_recovery WHERE account=?",
                    (account,),
                ),
                (
                    "outbox",
                    "SELECT count(*) n FROM sim_outbox WHERE account=? AND published IS NULL",
                    (account,),
                ),
            ]
        },
    )


def diagnose(engine):
    b = engine.b
    for key, kind, dest, label in (
        (
            "cost_samples",
            "TradingCostExceeded",
            "历史回测中心",
            "复核执行成本与成交容量",
        ),
        (
            "forecast_samples",
            "ModelDriftDetected",
            "AI模型训练中心",
            "用后续独立样本复核模型校准",
        ),
        (
            "trade_samples",
            "StrategyRevalidationRequired",
            "交易策略中心",
            "复核入场、退出与费用门槛",
        ),
    ):
        x = b.get(key, [])
        if len(x) < 20 or b.get("diagnosed", {}).get(key) == x[-1][0]:
            continue
        observed = mean([v[1] for v in x])
        control = mean([v[2] for v in x])
        if observed <= control:
            continue
        b.setdefault("diagnosed", {})[key] = x[-1][0]
        engine.log(
            "DIAGNOSTIC",
            diagnosis=kind,
            destination=dest,
            suggestion=label,
            n=len(x),
            start=x[0][0],
            end=x[-1][0],
            actual=observed,
            comparison=control,
            confidence="仅供研究",
            model=b["model"],
            version=b["version"],
            strategy=b["strategy"],
            paper_allowed=False,
        )


def sample(b, e):
    k = e["kind"]
    if k == "FILL":
        key = "cost_samples"
        value = e["cost"] - e["fee"]
        control = abs(e["quantity"]) * ((e["reference"] * b["slip"] + 9999) // 10000)
    elif k == "REVIEW":
        key = "trade_samples"
        value, control = -e["realized"], 0
    elif k == "OUTCOME" and (p := e.get("context", e).get("probability")) is not None:
        key = "forecast_samples"
        value, control = (p - int(e["actual"] > 0)) ** 2, 0.25
    else:
        return
    b[key] = (b.get(key, []) + [[e["at"], value, control]])[-60:]
