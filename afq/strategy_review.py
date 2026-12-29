"""Read-only adapter from sealed strategy traces to the independent profit policy."""

import gzip
import json
from collections import defaultdict

import numpy as np

from . import profit_policy, profit_metrics
from .data import digest
from .strategy_risk import LIMITS


def trace(folder, report, key, phase):
    row = report["results"][key]
    seal = row["traces"][phase]
    buf = (folder / (seal + ".json.gz")).read_bytes()
    if digest(buf) != seal:
        raise ValueError("决策记录校验失败")
    days = json.loads(gzip.decompress(buf))
    if (
        [d["day"] for d in days] != report["windows"][phase]
        or [d["nav"] for d in days] != row[phase]["nav"]
        or any(d["rule"] != row["id"] for d in days)
    ):
        raise ValueError("决策版本或账户日期不一致")
    if "audit" in row[phase]:
        from .strategy_audit import verify

        result = verify(
            days,
            report["capital"],
            report["fee"],
            report["bps"],
            report["models"],
            report["meta"]["snapshot"],
        )
        if result != row[phase]["audit"]:
            raise ValueError("复算结果与研究记录不符")
    simulation = row[phase].get("simulation") or {}
    if "executions" in simulation:
        from .strategy_audit import verify_simulation

        verify_simulation(days, simulation, report["capital"])
    return days


def round_trips(days):
    # An exit split over multiple days is one position cycle. Cash dividends
    # are credited to NAV separately, not attributed to a sale in this sample.
    pending = defaultdict(lambda: dict(cost=0, net=0))
    trips = []
    for day in days:
        held = {s["symbol"]: s["held"] for s in day["rows"]}
        # Reverse today's fills to recover the post-split opening inventory.
        # A buy and a protective exit can share the same trading session.
        for event in day["fills"]:
            if event.get("quantity"):
                held[event["symbol"]] -= event["quantity"]
        for event in day["fills"]:
            if not event.get("quantity"):
                continue
            symbol = event["symbol"]
            held[symbol] += event["quantity"]
            if held[symbol] < 0:
                raise ValueError("成交后持仓为负")
            if event["quantity"] < 0 and symbol not in pending:
                raise ValueError("未匹配到入场成交")
            part = pending[symbol]
            part["cost"] += event["fee_cents"] + event["impact_cents"]
            part["net"] += event["pnl"] or 0
            if not held[symbol]:
                trips.append(
                    dict(
                        symbol=symbol,
                        date=day["day"],
                        net=part["net"] / 100,
                        cost=part["cost"] / 100,
                    )
                )
                del pending[symbol]
    return trips


def review(folder, report, key):
    row = report["results"][key]
    validation = row["validation"]
    records = trace(folder, report, key, "validation")
    if "audit" in row["shadow"]:
        trace(folder, report, key, "shadow")
    attempts = report["attempts"]
    trips = round_trips(records)
    t = profit_metrics.trade_stats(trips, attempts)

    def daily(book):
        v = np.asarray(book["nav"], float)
        return np.diff(v) / v[:-1]

    excess = profit_metrics.hac(
        daily(validation) - daily(report["results"]["hold"]["validation"]), attempts
    )
    m = validation["metrics"]
    positive = sum(v["net"] for v in trips if v["net"] > 0)
    negative = -sum(v["net"] for v in trips if v["net"] < 0)
    annual = list(validation.get("annual", {}).values())
    # Older studies have only the daily curve.
    if not annual:
        yearly = defaultdict(lambda: 1.0)
        for item, ret in zip(records[1:], daily(validation)):
            yearly[item["day"][:4]] *= 1 + ret
        annual = [v - 1 for v in yearly.values()]
    opex = report["expenses"]
    shadow = daily(row["shadow"])
    drift = profit_policy.drift(shadow, hard=row["shadow"]["frozen"])
    evidence = dict(
        strategy=key,
        limit=min(report["limits"]["freeze"], LIMITS.freeze),
        invalid=[],
        missing=[
            "历史预选池，缺少全市场覆盖和独立时点证明",
            "完整往返按成交净损益统计，股息另计入净值",
        ],
        metrics=dict(
            m,
            cagr=m["annual"],
            frozen=validation["frozen"],
            profit_factor=positive / negative if negative else None,
        ),
        trades=t,
        statistics=dict(excess=excess),
        effective=min(
            t["effective"], len(records) // report["config"]["plan"]["horizon"]
        ),
        days=len(records),
        oos_days=len(records),
        independent=False,
        positive_years=sum(v > 0 for v in annual) / len(annual),
        concentrated=bool(trips and t["removed"]["top5"] <= 0),
        stress_ready=False,
        stress_breach=row["stress"]["max_drawdown"] >= LIMITS.freeze,
        costs_complete=opex["complete"],
        after_operations=(
            m["final_usd"] - opex["incremental_cents"] / 100 - report["capital"] / 100
            if opex["complete"]
            else None
        ),
        cost_failure=m["net_return"] > 0 >= row["stress"]["net_return"],
        paper_verified=False,
        monitored=False,
    )
    return dict(
        policy=profit_policy.VERSION,
        rule=row["id"],
        trades=t,
        excess=excess,
        decision=profit_policy.assess(evidence),
        score=profit_policy.score(evidence),
        historical_drift=drift,
    )
