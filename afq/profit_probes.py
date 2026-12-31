"""Experiments requested by the validator and executed by the existing daily engine."""

from __future__ import annotations

import numpy as np
import pandas as pd
from . import (
    backtest_jobs as history,
    backtest_analysis as analysis,
    competition,
    dynamic_data,
    jobs,
)
from .backtest_data import Config, RANGES, AI
from .backtest_engine import Account, signals
from .data import HORIZON, load
from .profit_metrics import hac, compound

SIZES = (1000, 5000, 10000, 50000, 100000, 500000, 1000000, 5000000, 10000000)
EVENTS = ("互联网泡沫", "金融危机", "2018 四季度", "疫情冲击", "2022 调整")


def crisis_probes(t, first, end, config, name, targets, check):
    """Carry the same account through the lead-in, crisis and aftermath.

    These conditional replays are not appended to the main performance series.
    """
    days = np.asarray(t.days)
    result = {}
    for event in EVENTS:
        a, b = analysis.CRISES[event]
        lo, hi = map(int, np.searchsorted(days, [a + "-01", b + "-32"]))
        if lo - 63 < first or hi + 63 > end or hi <= lo:
            continue
        account = Account(t, config, name, "probe").run(
            lo - 63, hi + 63, targets, check
        )
        nav, exposure, uncertain = np.asarray(account.daily).T
        r = np.diff(np.r_[account.initial, nav]) / np.r_[account.initial, nav[:-1]]
        result[event] = dict(
            before=compound(r[:63]),
            during=compound(r[63:-63]),
            after=compound(r[-63:]),
            invested=int(np.count_nonzero(exposure[63:-63])),
            sessions=hi - lo,
            drawdown=account.drawdown,
            frozen=account.frozen,
            unresolved=float(uncertain[-1] / 100),
            volume_breaches=account.stats["volume_breaches"],
            start=t.days[lo - 63],
            end=t.days[hi + 62],
        )
    return result


def prediction_evidence(t, active, preds, attempts):
    if not preds:
        return {}, {}
    indices = sorted(preds)
    scores = np.full((len(indices), active.shape[1]), np.nan)
    probabilities = np.full_like(scores, np.nan)
    for row, i in enumerate(indices):
        _, mu, pr = preds[i]
        scores[row, active[i]] = mu
        probabilities[row, active[i]] = pr
    labels = t.y[indices]
    ok = active[indices] & np.isfinite(labels)
    if not ok.any():
        return {}, {}
    result = competition.evaluate(probabilities, scores, scores, labels, ok)
    result["majority"] = max(result["up_share"], 1 - result["up_share"])
    result["omitted"] = int(active[indices].sum() - ok.sum())
    result["days"] = len(indices)
    result["passed"] = (
        result["accuracy"] > result["majority"]
        and not result["degenerate"]
        and result["mcc"] > 0
    )
    factors = {}
    for j, name in enumerate(dynamic_data.FEATURES):
        ic = competition.series_ic(t.x[indices, :, j], labels, ok, rank=True)
        values = ic[np.isfinite(ic)]
        stat = hac(values, attempts, lag=4)
        supporting = bool(
            stat
            and stat["adjusted"]
            and np.prod(stat["adjusted"]) > 0
            and len(values) >= 30
        )
        factors[name] = dict(
            rank_ic=stat,
            status="存在截面相关性" if supporting else "证据不足",
            economic_value="待剔除对照与成本复核",
        )
    return result, factors


def regimes(t, start, end, returns, live):
    # Use only yesterday's SPY features, never the realized test return for classification.
    v = t.x[start - 1 : end - 1, -1, 3]
    m = t.x[start - 1 : end - 1, -1, 2]
    masks = {
        "强势上涨": m >= 0.15,
        "上涨": (m >= 0.03) & (m < 0.15),
        "震荡": abs(m) < 0.03,
        "下跌": (m <= -0.03) & (m > -0.15),
        "持续下跌": m <= -0.15,
        "高波动": v >= 0.02,
        "低波动": v < 0.008,
        "极端波动": v >= 0.04,
    }
    return {
        k: dict(
            days=int(mask.sum()),
            net=compound(returns[mask]) if mask.any() else None,
            mean=float(returns[mask].mean()) if mask.any() else None,
        )
        for k, category in masks.items()
        for mask in [category & live]
    }


def summary(m):
    return {
        k: m[k]
        for k in (
            "net_return",
            "cagr",
            "max_drawdown",
            "trades",
            "fill_rate",
            "utilization",
            "cost_usd",
            "frozen",
            "unresolved",
            "volume_breaches",
            "sharpe",
            "partial",
            "final_usd",
        )
    }


def probe(report, attempts, capitals, step_check, checkpoint):
    plan = report["plan"]
    history.check_holdout(plan)
    c = Config(**report["config"])
    from .center_rights import historical
    historical(plan,c)
    if history.code_id() != plan["code"]:
        raise ValueError("回测代码版本变化，保留旧批次并重新提交")
    meta = load(jobs.data_root() / "history" / plan["dataset"] / "manifest.json")
    coverage = dynamic_data.audit_archive(jobs.data_root(), meta)
    t = history.prepare(jobs.data_root(), plan, step_check)
    active = history.universe(t, c)
    start, end = analysis.bounds(t, c, active, plan)
    if (
        t.days[start:end] != report["days"]
        or int(active[start:end].any(axis=0).sum()) != report["stocks"]
    ):
        raise ValueError("重放交易日或股票池不一致")
    folds, preds, seal = history.predict_cached(
        t, c, active, start, end, plan, step_check
    )
    if seal != report["predictions"] or folds != report["folds"]:
        raise ValueError("模型或预测版本不符")
    model, factors = prediction_evidence(t, active, preds, attempts)
    # Frictionless ETF total-return reference, never granted simulated fills.
    market = t.daily[start:end, -1].astype(float)
    coverage["spy_total_return"] = (
        compound(market) if np.isfinite(market).all() else None
    )
    if coverage["spy_total_return"] is not None:
        wealth = np.r_[1.0, np.cumprod(1 + market)]
        coverage["spy_total_drawdown"] = float(
            (1 - wealth / np.maximum.accumulate(wealth)).max()
        )
        coverage["spy_total_cagr"] = float(wealth[-1] ** (252 / len(market)) - 1)
    coverage.update(
        used_symbols=np.asarray(t.p.symbols)[active[start:end].any(axis=0)].tolist(),
        first=t.days[0],
        versions={name: item["sha256"] for name, item in meta["sources"].items()},
    )
    params = c.model_copy(update={"mode": "research"})
    targets = signals(t, c, active, preds, start, end)

    def experiment(name, config, first, target):
        account = Account(t, config, name, "probe").run(first, end, target, step_check)
        result = analysis.summarize(account, t.days[first:end], [], step_check)
        return summary(result) | dict(
            costs={k: v / 100 for k, v in account.cost.items()},
            profit_usd=result["final_usd"] - config.capital,
            from_day=t.days[first],
        )

    tests = {}
    index = pd.DatetimeIndex(t.days)
    for name, record in report["strategies"].items():

        def evaluate(name=name, record=record):
            size = {
                str(c.capital): summary(record["metrics"])
                | dict(
                    costs=record["costs"],
                    profit_usd=record["metrics"]["final_usd"] - c.capital,
                    from_day=t.days[start],
                )
            }
            for capital in capitals:
                if capital != c.capital:
                    size[str(capital)] = experiment(
                        name,
                        params.model_copy(update={"capital": capital}),
                        start,
                        targets,
                    )
            nearby = {}
            if name not in ("cash", "spy", "equal"):
                for top in (c.top - 1, c.top + 1):
                    if not 1 <= top <= 30:
                        continue
                    conf = params.model_copy(update={"top": top})
                    nearby[str(top)] = experiment(
                        name, conf, start, signals(t, conf, active, preds, start, end)
                    )
            scenarios = {}
            for key, changes in (
                ("slippage3", dict(slippage=3 * c.slippage)),
                (
                    "combined",
                    dict(
                        slippage=c.slippage * 5,
                        spread=c.spread * 10,
                        participation=c.participation / 10,
                    ),
                ),
            ):
                scenarios[key] = experiment(
                    name, params.model_copy(update=changes), start, targets
                )
            # Independent start-date probes always start flat. The underlying walk-forward
            # evaluation above retains holdings, cash, pending orders and risk stops.
            horizons = {}
            for key, months in (RANGES.items() if name != "cash" else ()):
                date = index[end - 1] - pd.DateOffset(months=months)
                first = int(index.searchsorted(date, side="right"))
                if first < start or end - first < 2:
                    continue
                horizons[key] = experiment(name, params, first, targets)
            nav = np.r_[c.capital * 100, record["nav"]]
            # Classify only dates with capital at risk, including the exit day.
            exposure = np.r_[0, record["exposure"]]
            live = (exposure[1:] > 0) | (exposure[:-1] > 0)
            return dict(
                capital=size,
                nearby=nearby,
                scenarios=scenarios,
                horizons=horizons,
                regimes=regimes(t, start, end, np.diff(nav) / nav[:-1], live),
                crisis_probes=crisis_probes(
                    t, start, end, params, name, targets, step_check
                ),
            )

        tests[name] = checkpoint("probe/" + name, evaluate)
    history.check_holdout(plan)
    return dict(
        coverage=coverage,
        model=model,
        factors=factors,
        tests=tests,
        features=list(dynamic_data.FEATURES),
        recipes=["Ridge", "Logistic"] if AI.intersection(c.strategies) else [],
        horizon=HORIZON,
    )
