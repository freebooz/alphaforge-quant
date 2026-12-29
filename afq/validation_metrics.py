"""Read-only analytics on one contiguous version and one evidence environment."""

import math
import numpy as np

from .strategy_evolution import WINDOWS


def trades(fills):
    executed = [f for f in fills if f.get("quantity")]
    return dict(
        fee=sum(f["fee_cents"] for f in executed) / 100,
        impact=sum(f["impact_cents"] for f in executed) / 100,
        traded=sum(abs(f["quantity"]) * f["price_cents"] for f in executed) / 100,
        sales=[f["pnl"] for f in executed if f.get("pnl") is not None],
        trades=len(executed),
    )


def returns(days, nav, base):
    if len(nav) != len(days) or len(base) != len(days) or min(nav + base) <= 0:
        raise ValueError("策略与基准日期或净值异常")
    return [
        dict(
            day=days[i],
            prior=nav[i - 1] / 100,
            change=nav[i] / nav[i - 1] - 1,
            benchmark=base[i] / base[i - 1] - 1,
        )
        for i in range(1, len(days))
    ]


def calc(rows, *, sample=False):
    r = np.array([d["change"] for d in rows], dtype=float)
    curve = np.r_[1.0, np.cumprod(1 + r)]
    dd = 1 - curve / np.maximum.accumulate(curve)
    std = r.std(ddof=int(sample)) if len(r) > 1 else 0
    downside = float(np.sqrt(np.mean(np.minimum(0, r) ** 2)))
    peak, losing, longest, underwater = 0, 0, 0, 0
    for i, x in enumerate(r, 1):
        if dd[i] == 0:
            peak = i
        underwater = max(underwater, i - peak)
        losing = losing + 1 if x < 0 else 0
        longest = max(longest, losing)
    net = float(curve[-1] - 1)
    has_base = all(d.get("benchmark") is not None for d in rows)
    base = np.cumprod([1 + d["benchmark"] for d in rows]) if has_base else None
    result = dict(
        days=len(rows),
        first=rows[0]["day"],
        day=rows[-1]["day"],
        net=net,
        drawdown=float(dd.max()),
        current_dd=float(dd[-1]),
        excess=float(curve[-1] - base[-1]) if has_base else None,
        sharpe=float(r.mean() / std * math.sqrt(252)) if std > 1e-10 else None,
        volatility=float(std * math.sqrt(252)) if len(r) > 1 else None,
        downside=downside * math.sqrt(252),
        sortino=float(r.mean() * math.sqrt(252) / downside) if downside > 0 else None,
        longest_loss=longest,
        underwater=underwater,
    )

    def total(key):
        if all(d.get(key) is not None for d in rows):
            return sum(d[key] for d in rows)

    fee, impact = total("fee"), total("impact")
    cost = fee + impact if fee is not None and impact is not None else total("cost")
    capital = rows[0].get("prior")
    profit = net * capital if capital else None
    gross = profit + cost if profit is not None and cost is not None else None
    result.update(
        cost=cost,
        fee=fee,
        impact=impact,
        gross=gross,
        profit=profit,
        erosion=cost / gross if gross and gross > 0 else None,
        trades=total("trades"),
    )
    if capital and total("traded") is not None:
        result["turnover"] = float(total("traded") / (capital * curve.mean()))
    if all("sales" in d for d in rows):
        sales = [v for d in rows for v in d["sales"]]
        gains = sorted((v for v in sales if v > 0), reverse=True)
        loss = [-v for v in sales if v < 0]
        result.update(
            sells=len(sales),
            expectation=sum(sales) / len(sales) / 100 if sales else None,
            win_rate=len(gains) / len(sales) if sales else None,
            factor=sum(gains) / sum(loss) if loss else None,
            concentration=sum(gains[:3]) / sum(gains) if gains else None,
            payoff=(sum(gains) / len(gains)) / (sum(loss) / len(loss))
            if gains and loss
            else None,
        )
    return result, [
        dict(
            day=d["day"],
            nav=float(curve[i + 1]),
            drawdown=float(dd[i + 1]),
            benchmark=float(base[i]) if has_base else None,
        )
        for i, d in enumerate(rows)
    ]


def analyze(rows, window, *, sample=False, operating=None):
    sizes = sorted(set(WINDOWS) | ({window} if window else set()))
    rolling = {
        str(n): calc(rows[-n:], sample=sample)[0] for n in sizes if n <= len(rows)
    }
    result = dict(rolling=rolling, available=len(rows), metrics={}, curve=[], prior={})
    if not rows or window > len(rows):
        return result
    selected = rows[-window:] if window else rows
    metrics, curve = calc(selected, sample=sample)
    if operating is not None and len(selected) == len(rows):
        capital = rows[0]["prior"]
        metrics.update(
            operating=operating, economic_net=metrics["net"] - operating / capital
        )
    if window and len(rows) >= 2 * window:
        result["prior"] = calc(rows[-2 * window : -window], sample=sample)[0]
    by_regime = {}
    for d in selected:
        if d.get("regime"):
            by_regime.setdefault(d["regime"], []).append(d["change"])
    regimes = {
        k: dict(days=len(v), net=math.prod(1 + x for x in v) - 1)
        for k, v in by_regime.items()
    }
    result.update(metrics=metrics, curve=curve, regimes=regimes)
    return result


def correlations(results, phase, window):
    series = {}
    for key, row in results.items():
        nav = np.asarray(row[phase]["nav"], dtype=float)
        daily = np.diff(nav) / nav[:-1]
        if len(daily) >= max(2, window) and daily[-window:].std() > 1e-10:
            series[key] = daily[-window:]
    if len(series) < 2 or len(set(map(len, series.values()))) != 1:
        return None
    return dict(
        keys=list(series), values=np.corrcoef(list(series.values())).round(4).tolist()
    )


def robustness(row, benchmark, limit):
    """Break down the historical tests. These never grant admission."""
    metrics = row["validation"]["metrics"]
    checks = {
        "分段正收益": min(row["folds"]) > 0 if row.get("folds") else None,
        "剔除前三笔盈利": metrics["without_best_three"] > 0
        if "without_best_three" in metrics
        else None,
    }
    sensitivity = []
    for key, label in (
        ("stress", "三倍成本 · 半容量"),
        ("capacity", "五倍资金 · 四分之一容量"),
        ("neighbor", "相邻止损参数"),
    ):
        test, control = row.get(key), benchmark.get(key)
        checks[label] = None
        if test and control:
            checks[label] = (
                test["net_return"] > max(0, control["net_return"])
                and test["max_drawdown"] < limit
            )
            sensitivity.append(
                dict(
                    name=label,
                    net=test["net_return"],
                    drawdown=test["max_drawdown"],
                    excess=test["net_return"] - control["net_return"],
                )
            )
    simulation = row["shadow"].get("simulation")
    checks["独立模拟回放"] = (
        None
        if not simulation
        else (
            simulation.get("mode") == "replay"
            and simulation.get("forward_days") == 0
            and simulation["net"] > 0
            and simulation["drawdown"] < limit
            and simulation["fills"] >= 30
            and simulation["status"] == "NORMAL"
            and not simulation["pending"]
        )
    )
    return dict(checks=checks, sensitivity=sensitivity)
