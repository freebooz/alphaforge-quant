"""Comparable, net-of-cost historical evidence. No authorization to trade."""

from __future__ import annotations
from collections import Counter
import numpy as np
import pandas as pd

from . import validation
from .backtest_data import AI

CRISES = {
    "亚洲金融动荡": ("1997-07", "1998-12"),
    "互联网泡沫": ("2000-03", "2002-10"),
    "金融危机": ("2007-10", "2009-03"),
    "2011 波动": ("2011-07", "2011-10"),
    "2015–16 调整": ("2015-08", "2016-02"),
    "2018 四季度": ("2018-10", "2018-12"),
    "疫情冲击": ("2020-02", "2020-04"),
    "2022 调整": ("2022-01", "2022-12"),
    "银行业波动": ("2023-03", "2023-05"),
}


def bootstrap(returns, seed, paths, limit, check=lambda: None):
    """Circular blocks of complete portfolio days preserve within-block dependence."""
    n = len(returns)
    if n < 20:
        return None
    block = min(20, max(2, n // 5))
    rng = np.random.default_rng(seed)
    final = []
    draw = []
    streak = []
    for a in range(0, paths, 64):
        check()
        size = min(paths - a, 64)
        starts = rng.integers(n, size=(size, (n + block - 1) // block, 1))
        ix = ((starts + np.arange(block)) % n).reshape(size, -1)[:, :n]
        growth = np.cumprod(1 + returns[ix], axis=1)
        final.extend(growth[:, -1] - 1)
        high = np.maximum(1, np.maximum.accumulate(growth, axis=1))
        underwater = 1 - growth / high
        draw.extend(underwater.max(axis=1))
        clock = np.arange(n)
        streak.extend(
            (
                clock
                - np.maximum.accumulate(np.where(underwater == 0, clock, -1), axis=1)
            ).max(axis=1)
        )
    final = np.asarray(final)
    draw = np.asarray(draw)
    return dict(
        paths=paths,
        block=block,
        seed=seed,
        loss=float((final < 0).mean()),
        positive=float((final > 0).mean()),
        severe=float((final <= -0.3).mean()),
        breach=float((draw >= limit).mean()),
        mean=float(final.mean()),
        returns=np.quantile(final, [0.05, 0.5, 0.95]).tolist(),
        drawdowns=np.quantile(draw, [0.05, 0.5, 0.95]).tolist(),
        underwater=np.quantile(streak, [0.5, 0.95]).tolist(),
    )


def period_metrics(days, nav, initial):
    prior = np.r_[initial, nav[:-1]]
    returns = nav / prior - 1
    high = np.maximum(initial, np.maximum.accumulate(nav))
    dd = 1 - nav / high
    vol = float(returns.std(ddof=1))
    downside = float(np.sqrt(np.square(np.minimum(returns, 0)).mean()))
    net = float(nav[-1] / initial - 1)
    years = (pd.Timestamp(days[-1]) - pd.Timestamp(days[0])).days / 365.2425
    cagr = (1 + net) ** (1 / years) - 1 if years >= 0.25 else None
    var = float(np.quantile(returns, 0.05))
    return dict(
        net_return=net,
        final_usd=float(nav[-1] / 100),
        cagr=cagr,
        max_drawdown=float(dd.max()),
        trough=days[int(dd.argmax())],
        volatility=vol * 252**0.5,
        worst=float(returns.min()),
        duration=int(
            (
                np.arange(len(nav))
                - np.maximum.accumulate(np.where(dd == 0, np.arange(len(nav)), -1))
            ).max()
        ),
        sharpe=float(returns.mean() / vol * 252**0.5) if vol else None,
        sortino=float(returns.mean() / downside * 252**0.5) if downside else None,
        calmar=cagr / float(dd.max()) if cagr is not None and dd.max() else None,
        var95=-var,
        cvar95=-float(returns[returns <= var].mean()),
        minimum_usd=float(nav.min() / 100),
    )


def intervals(days, nav, initial, bounds):
    a, b = (
        np.searchsorted(days, bounds[0]),
        np.searchsorted(days, bounds[1], side="right"),
    )
    if a >= b:
        return None
    return float(nav[b - 1] / (nav[a - 1] if a else initial) - 1)


def summarize(acc, days, folds, check=lambda: None):
    nav, exposure, uncertain = np.asarray(acc.daily).T
    init = acc.initial
    stats = acc.stats
    metrics = period_metrics(days, nav, init)
    pnl = np.array(acc.closed)
    wins = pnl[pnl > 0]
    losses = pnl[pnl < 0]
    cost = sum(acc.cost.values())
    metrics.update(
        volume_breaches=stats["volume_breaches"],
        initial=init / 100,
        gross_return=metrics["net_return"] + cost / init,
        trades=stats["fills"],
        orders=acc.serial,
        batches=stats["lots"],
        round_trips=len(pnl),
        wins=len(wins),
        losses=len(losses),
        flat=len(pnl) - len(wins) - len(losses),
        win_rate=len(wins) / len(pnl) if len(pnl) else None,
        payoff=float(-wins.mean() / losses.mean())
        if len(losses) and len(wins)
        else None,
        profit_factor=float(-wins.sum() / losses.sum()) if len(losses) else None,
        partial=stats["partial"],
        fill_rate=stats["filled_orders"] / acc.serial if acc.serial else None,
        fractional=acc.fractional / 100,
        dividend=(acc.credit - acc.fractional) / 100,
        cost_usd=cost / 100,
        turnover=float(stats["turnover"] / nav.mean()),
        utilization=float((exposure / nav).mean()),
        peak_exposure=float((exposure / nav).max()),
        receivable=acc.credit / 100,
        realized=acc.realized_total / 100,
        unrealized=float((nav[-1] - init - acc.credit - acc.realized_total) / 100),
        unresolved=float(uncertain[-1] / 100),
        unresolved_loss_return=float((nav[-1] - uncertain[-1]) / init - 1),
        frozen=acc.frozen,
    )
    if acc.scenario != "base":
        return metrics
    r = nav / np.r_[init, nav[:-1]] - 1
    series = pd.Series(r, index=pd.DatetimeIndex(days))
    monthly = (1 + series).resample("ME").prod() - 1
    annual = (1 + series).resample("YE").prod() - 1
    by_symbol = Counter(acc.by_symbol)
    for j, mark in acc.mark.items():
        by_symbol[j] += acc.book.qty[j] * mark - acc.basis[j]
    if sum(by_symbol.values()) != nav[-1] - init:
        raise ValueError("逐股损益与净资产不符")
    periods = np.array(days)
    windows = [intervals(periods, nav, init, f["test"]) for f in folds]
    crises = {
        k: intervals(periods, nav, init, (a + "-01", b + "-31"))
        for k, (a, b) in CRISES.items()
        if days[0][:7] <= a and days[-1][:7] >= b
    }
    notes = []
    if acc.name != "cash" and len(pnl) < 20:
        notes.append("完整往返不足20次")
    if uncertain.max():
        notes.append("存在隔离持仓")
    if acc.frozen:
        notes.append("触发风险冻结")
    if len(windows) >= 3 and np.mean(np.array(windows) < 0) > 0.5:
        notes.append("过半样本外窗口亏损")
    if len(annual) >= 3 and annual.max() > max(0, annual.sum()) * 0.8:
        notes.append("年度收益集中")
    return dict(
        metrics=metrics,
        nav=nav.tolist(),
        exposure=exposure.tolist(),
        stats=dict(stats),
        costs={k: n / 100 for k, n in acc.cost.items()},
        reasons=dict(acc.reasons),
        risks=notes,
        monthly=dict(zip(monthly.index.strftime("%Y-%m"), monthly.tolist())),
        annual=dict(zip(annual.index.strftime("%Y"), annual.tolist())),
        crises=crises,
        windows=windows,
        unpriced=[acc.t.p.symbols[j] for j in sorted(acc.stale)],
        contribution={acc.t.p.symbols[j]: v / 100 for j, v in by_symbol.items()},
        simulation=bootstrap(r, acc.c.seed, acc.c.paths, acc.c.drawdown, check),
    )


def bounds(t, c, active, plan):
    ready = np.flatnonzero(active.any(axis=1))
    if not len(ready):
        raise ValueError("没有满足预热要求的历史成分")
    first = int(ready[0])
    warm = first + (c.train + 2 * 20 + 63 + 4 if AI.intersection(c.strategies) else 0)
    a = max(warm, t.days.index(plan["available"][0]))
    b = t.days.index(plan["available"][1]) + 1
    if b - a < 2:
        raise ValueError("扣除预热、训练与标签隔离后无可回测区间")
    return a, b


def review(rows):
    verdicts = {}
    if "equal" in rows:
        for name, result in rows.items():
            if name in {"cash", "equal", "spy"}:
                continue
            pair = {"ensemble": result, "equal": rows["equal"]}
            test = validation.compare(
                {
                    k: dict(
                        metrics=r["metrics"],
                        frozen=bool(
                            r["metrics"]["unresolved"] or r["metrics"]["frozen"]
                            or r.get("independent", {}).get("invalid_reasons")
                        ),
                    )
                    for k, r in pair.items()
                }
            )
            verdicts[name] = {k: v for k, v in test.items() if k != "strategies"}
    return dict(
        status="research_only",
        invalid={k: v["independent"]["invalid_reasons"] for k, v in rows.items()
                 if v.get("independent", {}).get("invalid_reasons")},
        paper_allowed=False,
        comparisons=verdicts,
        reasons=[
            "历史成分可成交子集存在选择偏差",
            "归档缺少逐时接收与修订版本、派息支付日和完整退市对价",
            "历史研究不能替代独立保留集与真实前瞻观察",
        ],
    )
