"""Independent diagnostics on sealed daily ledgers. No order or account logic."""

from __future__ import annotations

import ctypes
from collections import Counter
from itertools import groupby

import numpy as np
import pandas as pd
from scipy.stats import norm, skew, kurtosis, jarque_bera

from . import backtest_analysis as analysis, robustness
from .backtest_data import RANGES
from .backtest_engine import NATIVE


def hac(values, attempts=1, lag=20):
    """Bartlett HAC interval for a mean, not an interval on terminal wealth."""
    x = np.asarray(values, dtype=float)
    n = len(x)
    if not n or not np.isfinite(x).all():
        return None
    z = x - x.mean()
    summary = dict(
        n=n,
        mean=float(x.mean()),
        ci=None,
        adjusted=None,
        p=None,
        p_adjusted=None,
        effective=None,
        autocorrelation=None,
    )
    if n < 5 or not np.ptp(x):
        return summary
    k = min(lag, n // 4)
    var = float(z @ z / n)
    cov = np.array([z[i:] @ z[:-i] / n for i in range(1, k + 1)])
    long = var + 2 * float(cov @ (1 - np.arange(1, k + 1) / (k + 1)))
    if long <= 1e-24:
        return summary
    se = (long / (n - 1)) ** 0.5
    p = float(2 * norm.sf(abs(x.mean()) / se))

    def interval(a):
        margin = float(norm.isf(0.025 / a) * se)
        return [summary["mean"] - margin, summary["mean"] + margin]

    return dict(
        summary,
        lag=k,
        ci=interval(1),
        adjusted=interval(attempts),
        p=p,
        p_adjusted=min(1.0, attempts * p),
        effective=min(n, n * var / long),
        autocorrelation=float(cov[0] / var),
    )


def compound(r):
    return float(np.prod(1 + np.asarray(r, float)) - 1)


def longest(flags):
    return max((len(list(v)) for k, v in groupby(flags) if k), default=0)


def _paths(r, starts, horizon, block, native=True):
    # Both implementations consume the same externally seeded block indices.
    out = np.empty((len(starts), 5), dtype=np.float64)
    if native and hasattr(NATIVE, "profit_paths"):
        fn = NATIVE.profit_paths
        ptr, size = ctypes.c_void_p, ctypes.c_size_t
        fn.argtypes = [ptr, size, ptr, size, size, size, ptr]
        fn.restype = ctypes.c_int
        if (
            r.dtype != np.float64
            or starts.dtype != np.uint32
            or not r.flags.c_contiguous
            or not starts.flags.c_contiguous
            or r.ndim != 1
            or starts.shape != (len(starts), (horizon + block - 1) // block)
        ):
            raise ValueError("路径输入形状或类型错误")
        if fn(
            r.ctypes.data,
            len(r),
            starts.ctypes.data,
            len(starts),
            horizon,
            block,
            out.ctypes.data,
        ):
            raise ValueError("路径参数超出计算边界")
        return out
    ix = ((starts[:, :, None] + np.arange(block)) % len(r)).reshape(len(starts), -1)[
        :, :horizon
    ]
    series = r[ix]
    nav = np.cumprod(1 + series, axis=1)
    high = np.maximum(1, np.maximum.accumulate(nav, axis=1))
    clock = np.arange(1, horizon + 1)
    peaks = np.maximum.accumulate(np.where(nav >= high, clock, 0), axis=1)
    durations = np.diff(peaks, axis=1, prepend=0).max(axis=1)
    out[:, 0] = nav[:, -1] - 1
    out[:, 1] = (1 - nav / high).max(axis=1)
    out[:, 2] = (
        clock - np.maximum.accumulate(np.where(series >= 0, clock, 0), axis=1)
    ).max(axis=1)
    out[:, 3] = np.where(durations > 1, durations, 0)
    out[:, 4] = nav[:, -1] < high[:, -1]
    return out


def simulate(returns, paths, seed, limit, capital, check=lambda: None):
    r = np.ascontiguousarray(returns, dtype=np.float64)
    if len(r) < 40:
        return None
    if not 100 <= paths <= 100000 or not np.isfinite(r).all() or (r <= -1).any():
        raise ValueError("模拟参数或收益序列错误")
    block, horizon = 20, 252
    rng = np.random.default_rng(seed)
    batches = []
    for a in range(0, paths, 512):
        check()
        offsets = rng.integers(
            len(r),
            size=(min(paths - a, 512), (horizon + block - 1) // block),
            dtype=np.uint32,
        )
        if a == 0:
            examples = offsets[:5].copy()
        batches.append(_paths(r, offsets, horizon, block))
    net, dd, streak, recovery, open_dd = np.concatenate(batches).T

    def quant(x):
        return np.quantile(x, [0.05, 0.5, 0.95]).tolist() if len(x) else None

    ix = ((examples[:, :, None] + np.arange(block)) % len(r)).reshape(5, -1)[
        :, :horizon
    ]
    return dict(
        paths=paths,
        seed=seed,
        block=block,
        horizon=horizon,
        observations=len(r),
        method="组合日收益循环区块抽样，截止首次冻结日。假设区块可交换，未重新执行风控，不代表未来盈利概率",
        runtime="Rust" if hasattr(NATIVE, "profit_paths") else "NumPy",
        loss=float((net < 0).mean()),
        positive=float((net > 0).mean()),
        mean_usd=float(capital * (1 + net.mean())),
        terminal_usd=quant(capital * (1 + net)),
        drawdowns=quant(dd),
        losing_streak=quant(streak),
        loss_above={str(i): float((net < -i / 100).mean()) for i in (10, 20, 50)},
        breach=float((dd >= limit).mean()),
        recovery=quant(recovery[recovery > 0]),
        underwater=float(open_dd.mean()),
        examples=np.cumprod(1 + r[ix], axis=1)[:, 6::7].tolist(),
    )


def trade_stats(trips, attempts=1):
    """Closed positions, net of costs. Cluster same-day exits before inference."""
    if not trips:
        return dict(
            count=0, dates=0, effective=0, expectation=None, ci=None, break_even=None
        )
    net = np.array([t["net"] for t in trips], float)
    cost = np.array([t["cost"] for t in trips], float)
    gross = net + cost
    wins, losses = gross[gross > 0], -gross[gross < 0]
    win, loss = float((gross > 0).mean()), float((gross < 0).mean())
    w = float(wins.mean()) if len(wins) else None
    mean_loss = float(losses.mean()) if len(losses) else None
    threshold = (
        float((mean_loss + cost.mean()) / (w + mean_loss))
        if w and mean_loss and len(wins) + len(losses) == len(net)
        else None
    )
    by_day, by_year, by_stock = Counter(), Counter(), Counter()
    counts = Counter()
    for row in trips:
        day = row["date"]
        counts[day] += 1
        by_day[day] += row["net"]
        by_year[day[:4]] += row["net"]
        by_stock[row["symbol"]] += row["net"]
    # Ratio-of-totals influence function. Unequal numbers of exits per day
    # must not turn an equally weighted trade mean into an equally weighted day mean.
    z = [
        (by_day[d] - counts[d] * net.mean()) * len(counts) / len(net)
        for d in sorted(counts)
    ]
    uncertainty = hac(z, attempts, lag=4)
    interval = (
        (np.array(uncertainty["ci"]) + net.mean()).tolist()
        if uncertainty["ci"]
        else None
    )
    win_error = Counter()
    for row in trips:
        win_error[row["date"]] += (
            (int(row["net"] > 0) - (net > 0).mean()) * len(counts) / len(net)
        )
    bounds = hac([win_error[d] for d in sorted(counts)], lag=4)
    top = np.sort(net[net > 0])[::-1]
    contribution = {}
    removed = {}
    for label, size in [
        ("top1", 1),
        ("top5", 5),
        ("top10", 10),
        ("top_pct", int(np.ceil(len(net) / 100))),
    ]:
        contribution[label] = float(top[:size].sum() / top.sum()) if len(top) else None
        removed[label] = float(net.sum() - top[:size].sum())
    for label, group in [("stock", by_stock), ("year", by_year)]:
        positive = sorted([v for v in group.values() if v > 0], reverse=True)
        contribution[label] = positive[0] / sum(positive) if positive else None
        removed[label] = float(net.sum() - (positive[0] if positive else 0))
        if label == "stock":
            contribution["stocks_5pct"] = (
                sum(positive[: int(np.ceil(len(group) / 20))]) / sum(positive)
                if positive
                else None
            )
    return dict(
        count=len(net),
        dates=len(counts),
        symbols=len(by_stock),
        effective=int(uncertainty["effective"] or 0),
        gross_win=win,
        gross_loss=loss,
        mean_win=w,
        mean_loss=mean_loss,
        net_win=float((net > 0).mean()),
        win_ci=np.clip(np.array(bounds["ci"]) + (net > 0).mean(), 0, 1).tolist()
        if bounds["ci"]
        else None,
        average_cost=float(cost.mean()),
        expectation=float(net.mean()),
        ci=interval,
        break_even=threshold,
        margin=win - threshold if threshold is not None else None,
        contribution=contribution,
        removed=removed,
        yearly=dict(by_year),
        stocks=dict(by_stock),
    )


def series_stats(
    days, nav, initial, reference, attempts, exposure, folds, comparison_days=None
):
    nav = np.asarray(nav, float)
    base = np.asarray(reference, float)
    if (
        len(nav) != len(days)
        or len(nav) != len(base)
        or len(nav) < 2
        or not np.isfinite([nav, base]).all()
        or min(nav.min(), base.min(), initial) <= 0
    ):
        raise ValueError("基准、日期与净值未对齐")
    dates = pd.DatetimeIndex(days)
    if not dates.is_unique or not dates.is_monotonic_increasing:
        raise ValueError("交易日期顺序错误")
    prices = np.r_[initial, nav]
    r = robustness.daily(prices)
    b = robustness.daily(np.r_[initial, base])
    sample = len(r) if comparison_days is None else comparison_days
    r_all = r
    r, b = r[:sample], b[:sample]
    excess = r - b
    beta = float(np.cov(r, b)[0, 1] / b.var(ddof=1)) if b.std() > 1e-12 else None
    alpha = None
    if beta is not None:
        residual = r - beta * b
        # HAC for regression intercept, including estimated slope.
        influence = (residual - residual.mean()) * (
            1 - b.mean() * (b - b.mean()) / b.var()
        )
        alpha = hac(influence + residual.mean(), attempts)
    risk = robustness.extended(prices, np.r_[initial, base])
    dd = 1 - prices / np.maximum.accumulate(prices)
    trough = int(np.argmax(dd))
    peak = int(np.flatnonzero(dd[: trough + 1] == 0)[-1])
    recovered = np.flatnonzero(dd[trough:] == 0)
    mdd = float(dd.max())

    def ratio(x):
        return float(x) if np.isfinite(x) else None

    risk.update(
        current=float(dd[-1]),
        mean_drawdown=float(dd.mean()),
        episodes=int(((dd[1:] > 0) & (dd[:-1] == 0)).sum()),
        max_recovery=int(recovered[0]) if len(recovered) else None,
        peak_to_trough=trough - peak,
        required_gain=mdd / (1 - mdd),
        tracking_error=float(excess.std(ddof=1) * np.sqrt(252)),
        beta=beta,
        alpha=float(alpha["mean"] * 252) if alpha else None,
        treynor=float(r.mean() * 252 / beta) if beta and abs(beta) > 1e-10 else None,
        omega=risk["profit_factor"],
        downside=float(np.sqrt(np.mean(np.minimum(r, 0) ** 2) * 252)),
        skew=ratio(skew(r)) if r.std() > 1e-12 else None,
        kurtosis=ratio(kurtosis(r)) if r.std() > 1e-12 else None,
    )
    r = r_all
    b = robustness.daily(np.r_[initial, base])
    windows = {}
    for name, n in [
        ("20d", 20),
        ("30d", 30),
        ("60d", 60),
        ("120d", 120),
        ("250d", 250),
        ("1y", 252),
        ("3y", 756),
        ("5y", 1260),
        ("10y", 2520),
    ]:
        if n > len(nav):
            continue
        sample = prices[n:] / prices[:-n] - 1
        windows[name] = dict(
            worst=float(sample.min()),
            best=float(sample.max()),
            median=float(np.median(sample)),
            positive=float((sample > 0).mean()),
            latest=float(sample[-1]),
            count=len(sample),
            worst_start=days[int(sample.argmin())],
            best_start=days[int(sample.argmax())],
        )
    ranges = {}
    for key, months in RANGES.items():
        start = dates[-1] - pd.DateOffset(months=months)
        if dates[0] > start + pd.Timedelta(days=5):
            continue
        i = int(dates.searchsorted(start, side="right"))
        if len(days) - i >= 2:
            ranges[key] = analysis.period_metrics(days[i:], nav[i:], prices[i])
    groups = {}
    s = pd.Series(r, index=dates)
    for label, unit in [
        ("day", "D"),
        ("week", "W-FRI"),
        ("month", "ME"),
        ("quarter", "QE"),
        ("year", "YE"),
    ]:
        v = s if unit == "D" else (1 + s).resample(unit).prod() - 1
        groups[label] = dict(
            count=len(v),
            positive=float((v > 0).mean()),
            worst=float(v.min()),
            best=float(v.max()),
            mean=float(v.mean()),
            losing=longest(v < 0),
            winning=longest(v > 0),
        )
    rounds = []
    for f in folds:
        first = int(dates.searchsorted(f["test"][0]))
        stop = int(dates.searchsorted(f["test"][1], side="right"))
        if first >= stop:
            raise ValueError("样本外窗口未对齐")
        ret = compound(r[first:stop])
        rounds.append(
            dict(
                start=days[first],
                end=days[stop - 1],
                net=ret,
                excess=ret - compound(b[first:stop]),
                invested=int(np.count_nonzero(exposure[first:stop])),
                days=stop - first,
            )
        )
    annual = analysis.period_metrics(days, nav, initial)
    control = analysis.period_metrics(days, base, initial)
    ix = np.unique(
        np.r_[np.arange(0, len(days), max(1, len(days) // 450)), len(days) - 1]
    )
    return dict(
        risk=risk,
        periods=ranges,
        distribution=groups,
        rolling=windows,
        folds=rounds,
        curve=[
            [
                days[i],
                float(nav[i] / initial),
                float(base[i] / initial),
                float(dd[i + 1]),
                float(prices[i + 1] / prices[i - 249] - 1) if i >= 249 else None,
            ]
            for i in ix
        ],
        cumulative_excess=annual["net_return"] - control["net_return"],
        annual_excess=annual["cagr"] - control["cagr"]
        if annual["cagr"] is not None
        else None,
        statistics=dict(
            daily=hac(r, attempts),
            excess=hac(excess, attempts),
            alpha=alpha,
            normality_p=float(jarque_bera(r).pvalue)
            if len(r) > 8 and r.std() > 1e-12
            else None,
        ),
    )
