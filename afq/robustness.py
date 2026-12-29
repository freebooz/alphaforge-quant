"""Research diagnostics for the frozen family, outside the order path."""

from itertools import combinations
import numpy as np
from scipy.stats import norm, rankdata, skew, kurtosis

from .policy import ADV, CAPITAL, TARGET, TRIAL_BUDGET
from .research import replay


def daily(nav):
    v = np.asarray(nav, float)
    if len(v) < 2 or np.any(v <= 0) or not np.isfinite(v).all():
        raise ValueError("净值序列不完整")
    return np.diff(v) / v[:-1]


def extended(nav, reference):
    r, ref = daily(nav), daily(reference)
    if len(r) != len(ref):
        raise ValueError("对照区间不匹配")
    diff = r - ref
    wins = r[r > 0]
    losses = -r[r < 0]
    peak = nav[0]
    start = streak = recovery = longest = 0
    for i, v in enumerate(nav[1:], 1):
        streak = streak + 1 if v < nav[i - 1] else 0
        longest = max(streak, longest)
        if v >= peak:
            if i - start > 1:
                recovery = max(i - start, recovery)
            peak, start = v, i
    return dict(
        win_rate=float(np.mean(r > 0)),
        expected_daily=float(r.mean()),
        payoff=float(wins.mean() / losses.mean())
        if len(wins) and len(losses)
        else None,
        profit_factor=float(wins.sum() / losses.sum()) if len(losses) else None,
        longest_loss=longest,
        recovery_days=recovery,
        underwater_days=len(r) - start,
        information_ratio=float(diff.mean() / diff.std(ddof=1) * np.sqrt(252))
        if len(diff) > 1 and diff.std() > 1e-14
        else None,
        expected_shortfall=float(r[r <= np.quantile(r, 0.05)].mean()),
    )


def overfit(books, *, attempts=TRIAL_BUDGET):
    """Daily, unannualized Sharpe. CSCV uses contiguous slices, never retrains a model."""
    matrix = {
        k: daily(v["nav"])
        for k, v in books.items()
        if k not in ("spy", "cash", "equal") and np.std(v["nav"]) > 0
    }
    summary = dict(dsr=None, pbo=None, trials=attempts, variants=list(matrix))
    if len(matrix) < 2 or "ensemble" not in matrix or len(matrix["ensemble"]) < 160:
        return summary
    x = np.column_stack(list(matrix.values()))

    def ratio(a):
        return a.mean(axis=0) / a.std(axis=0, ddof=1).clip(min=1e-12)

    sharpe = ratio(x)
    n = max(2, attempts)
    gamma = np.euler_gamma
    hurdle = sharpe.std(ddof=1) * (
        (1 - gamma) * norm.ppf(1 - 1 / n) + gamma * norm.ppf(1 - 1 / (n * np.e))
    )
    r = matrix["ensemble"]
    sr = float(r.mean() / r.std(ddof=1))
    var = 1 - skew(r) * sr + (kurtosis(r, fisher=False) - 1) * sr**2 / 4
    if var > 0:
        summary["dsr"] = float(
            norm.cdf((sr - hurdle) * np.sqrt(len(r) - 1) / np.sqrt(var))
        )
    parts = np.array_split(np.arange(len(r)), 8)
    events = []
    for chosen in combinations(range(8), 4):
        train = np.concatenate([parts[i] for i in chosen])
        test = np.concatenate([parts[i] for i in range(8) if i not in chosen])
        best = np.argmax(ratio(x[train]))
        rank = rankdata(ratio(x[test]))[best] / (x.shape[1] + 1)
        events.append(rank <= 0.5)
    summary.update(
        pbo=float(np.mean(events)), splits=len(events), daily_hurdle=float(hurdle)
    )
    return summary


def stress(panel, pred, start, end, books, check):
    """Flat per-side spread and impact assumptions, not estimated execution prices."""
    grid = {}
    for capital, share, spread, impact in [
        (CAPITAL, ADV, 2, 3),
        (10 * CAPITAL, ADV / 2, 3, 7),
        (100 * CAPITAL, ADV / 4, 5, 15),
    ]:
        records = {}
        for strategy in ("equal", "ensemble"):
            check()
            result = replay(
                panel,
                pred,
                start,
                end - 1,
                strategy,
                target=TARGET,
                participation=share,
                cost_bp=5 + spread + impact,
                capital=capital,
            )
            records[strategy] = dict(
                **result["metrics"],
                frozen=result["frozen"],
                partial=sum(e.get("status") == "partial" for e in result["events"]),
            )
        ok = all(v["trades"] and not v["frozen"] for v in records.values())
        grid[str(capital // 100)] = dict(
            strategies=records,
            participation=share,
            spread_bp=spread,
            impact_bp=impact,
            passed=bool(
                ok
                and records["ensemble"]["net_return"]
                > max(0, records["equal"]["net_return"])
            ),
        )
    metrics = {}
    ref = books["equal"]["nav"]
    for k, v in books.items():
        exposure = v["exposure"]
        m = v["metrics"]
        metrics[k] = dict(
            **extended(v["nav"], ref),
            cost_fraction=(m["fee_usd"] + m["impact_usd"]) / (CAPITAL / 100),
            mean_exposure=float(np.mean(exposure)),
            max_exposure=max(exposure),
            operating_scenarios={
                str(cost): m["net_return"]
                - cost * (end - start) / 252 / (CAPITAL / 100)
                for cost in (0, 600, 2400)
            },
        )
    # The attribution is descriptive, estimated only after scores and accounts are frozen.
    market = daily(books["spy"]["nav"])
    style = np.column_stack(
        [
            daily(books[k]["nav"]) - daily(ref)
            for k in ("momentum", "low_vol", "moving_average")
        ]
    )
    factors = np.column_stack([np.ones(len(market)), market, style])
    coef = np.linalg.lstsq(factors, daily(books["ensemble"]["nav"]), rcond=None)[0]
    attrib = (
        dict(
            zip(
                ("intercept_daily", "market", "momentum", "low_vol", "moving_average"),
                coef.tolist(),
            )
        )
        if np.linalg.matrix_rank(factors) == 5
        else None
    )
    return dict(
        **overfit(books),
        capacity=grid,
        capacity_passed=all(v["passed"] for v in grid.values()),
        metrics=metrics,
        attribution=attrib,
    )
