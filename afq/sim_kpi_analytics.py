"""Return windows and account attribution from committed, cash-flow-adjusted values."""

from .rooms import current as room_context
from collections import Counter
from datetime import datetime
from .rooms import cached as lru_cache

import numpy as np

from .backtest_analysis import period_metrics
from .data import sessions
from zoneinfo import ZoneInfo
from .sim_engine import date_at, calendar
from .sim_kpi_events import ratio
from .strategy_data import COHORT


@lru_cache(maxsize=64)
def session_dates(start, end):
    return tuple(sessions(start, end).index.strftime("%Y-%m-%d"))


def contiguous(days):
    return bool(days) and tuple(x["day"] for x in days) == session_dates(
        days[0]["day"], days[-1]["day"]
    )


def comparison(days):
    if (
        len(days) < 2
        or not contiguous(days)
        or not all((x.get("benchmark") or 0) > 0 for x in days)
    ):
        return None
    a, z = days[0], days[-1]
    return dict(
        start=a["day"],
        end=z["day"],
        samples=len(days),
        excess=(1 + z["net_return"]) / (1 + a["net_return"])
        - z["benchmark"] / a["benchmark"],
    )


def choose(b, h, window, start, end):
    days = list(h.days.values())
    today = window == "today"
    if today:
        prev = next((x for x in reversed(days) if x["day"] < b["day"]), None)
        if prev and calendar(prev["day"])[1][0] != b["day"]:
            prev = None
        rows = [
            dict(x, day=datetime.fromtimestamp(x["at"] / 1000, ZoneInfo(room_context.get().zone)).strftime("%H:%M"))
            for x in h.marks.values()
            if date_at(x["at"]) == b["day"]
        ]
        # First trading session has a known capital base but no previous market close.
        if not prev and h.start and date_at(h.start) == b["day"]:
            prev = dict(day=b["day"], net_return=0, benchmark=None)
        return rows, prev
    if window == "custom":
        if not start or not end or start > end:
            raise ValueError("请指定有效的日期区间")
        rows = [x for x in days if start <= x["day"] <= end]
    elif window == "year":
        rows = [x for x in days if x["day"][:4] == b["day"][:4]]
    elif window == "all":
        rows = days
    else:
        rows = days[-int(window) :]
    if not rows:
        return [], None
    prior = next((x for x in reversed(days) if x["day"] < rows[0]["day"]), None)
    if prior and calendar(prior["day"])[1][0] != rows[0]["day"]:
        prior = None
    return rows, prior


def curve_data(b, h, window, start=None, end=None):
    rows, prior = choose(b, h, window, start, end)
    today = window == "today"
    points = ([prior] if prior else []) + rows
    aligned = bool(rows) and (today or contiguous(points))
    base = points[0] if points else None
    valid = (
        aligned
        and len(points) > 1
        and all((r.get("benchmark") or 0) > 0 for r in points)
    )
    curve = []
    peak = 1 + base["net_return"] if base else 1
    for row in rows:
        value = 1 + row["net_return"]
        peak = max(peak, value)
        index = row["benchmark"] / base["benchmark"] - 1 if valid else None
        gain = value / (1 + base["net_return"]) - 1
        curve.append(
            dict(
                day=row["day"],
                nav=row["nav"],
                gain=gain,
                profit=row["today"],
                drawdown=1 - value / peak,
                benchmark=index,
                excess=gain - index if valid else None,
                exposure=row.get("exposure"),
                cost=row.get("cost"),
            )
        )
    stats = performance(points, valid) if aligned and not today else {}
    events = (
        list(h.markers)
        if today
        else [m for row in rows for m in h.day_events.get(row["day"], ())]
    )
    return dict(
        curve=curve,
        benchmark=valid,
        performance=stats,
        events=events[-500:],
        event_count=len(events),
        samples=max(0, len(points) - 1),
        baseline=base and base["day"],
        prior=bool(prior),
        continuous=aligned,
        asof=rows[-1]["day"] if rows else None,
    )


def performance(points, benchmark):
    if len(points) < 2:
        return {}
    v = np.array([1 + x["net_return"] for x in points])
    stats = dict(
        net_return=float(v[-1] / v[0] - 1),
        max_drawdown=float(np.max(1 - v / np.maximum.accumulate(v))),
    )
    if benchmark:
        stats["excess"] = stats["net_return"] - (
            points[-1]["benchmark"] / points[0]["benchmark"] - 1
        )
    if len(points) < 21:
        return stats
    full = period_metrics([r["day"] for r in points[1:]], v[1:], v[0])
    for key in ("volatility", "sharpe", "sortino", "cagr", "calmar"):
        stats[key] = (
            full.get(key)
            if key not in ("cagr", "calmar") or len(points) >= 253
            else None
        )
    if benchmark:
        returns = np.diff(v) / v[:-1]
        market = np.array([x["benchmark"] for x in points], dtype=float)
        bench = np.diff(market) / market[:-1]
        active = returns - bench
        te = float(active.std(ddof=1))
        beta = ratio(float(np.cov(returns, bench)[0, 1]), float(bench.var(ddof=1)))
        stats.update(
            tracking=te * np.sqrt(252),
            ir=ratio(float(active.mean()) * np.sqrt(252), te),
            beta=beta,
            alpha=float((returns.mean() - beta * bench.mean()) * 252)
            if beta is not None
            else None,
        )
    return {
        k: float(x) if x is not None and np.isfinite(x) else None
        for k, x in stats.items()
    }


def attribution(b, t, h):
    # Released basis includes acquisition fees. Embedded prices already contain execution costs.
    live = {s: p["qty"] * p["mark"] - p["basis"] for s, p in b["positions"].items()}
    prev = next((r for d, r in reversed(h.closes.items()) if d < b["day"]), {})
    names = sorted(
        set(live)
        | (set(prev) - set(h.aliases.values()))
        | set(h.realized)
        | set(h.dividends)
        | set(h.by_symbol)
    )
    sectors = Counter()
    rows = []
    for s in names:
        old = prev.get(h.aliases.get(s, s), 0)
        mark = live.get(s, 0)
        realized = h.realized[s]
        received = h.dividends[s]
        amount = realized + mark + received
        day = h.by_symbol[s] + mark - old + h.income[s]
        sector = COHORT.get(s, "未核验") if b["day"] >= "2015-01-01" else "未核验"
        sectors[sector] += amount
        rows.append(
            dict(
                symbol=s,
                sector=sector,
                realized=realized,
                unrealized=mark,
                dividends=received,
                change=mark - old,
                total=amount,
                today=day,
            )
        )
    total = sum(r["total"] for r in rows)
    today = sum(r["today"] for r in rows)
    return dict(
        rows=rows,
        sectors=dict(sectors),
        total=total,
        today=today,
        realized=sum(h.realized.values()),
        dividends=sum(h.dividends.values()),
        change=sum(r["change"] for r in rows),
        unassigned=t["pnl"] - total,
        day_gap=t["today"] - today,
        rotated=h.rotated,
    )


def execution_metrics(h, points):
    """Match backtest units and exclude all trades on the opening baseline day."""
    rows = points[1:]
    daily = Counter()
    for r in rows:
        daily.update(h.daily_execution.get(r["day"], {}))
    n = len(rows)
    nav = [r.get("nav") for r in rows]
    exposure = [r.get("exposure") for r in rows]
    win = ratio(daily["profit"], daily["wins"])
    loss = ratio(daily["loss"], daily["losses"])
    return dict(
        win_rate=ratio(daily["wins"], daily["closed"]),
        payoff=ratio(win, loss) if win is not None else None,
        profit_factor=ratio(daily["profit"], daily["loss"]),
        trades=daily["trades"],
        frequency=ratio(daily["trades"], n),
        holding_days=ratio(daily["duration"], daily["timed"] * 86400000),
        turnover=ratio(daily["amount"] * n, sum(nav)) if all(nav) else None,
        slip_bp=ratio(10000 * daily["slippage"], daily["reference"]),
        cost_usd=daily["cost"] / 100,
        utilization=ratio(sum(exposure), n) if None not in exposure else None,
    )


def trading_summary(h, b, n):
    # Include intraday executions once, irrespective of whether the current day is closed.
    keys = list(h.days)
    if b["day"] not in h.days:
        keys.append(b["day"])
    active = keys[-n:] if n else keys
    totals = Counter()
    last = 0
    daily = h.reviews
    for key in active:
        sums = daily.get(key)
        if not sums:
            continue
        totals.update(sums)
        if sums["closed"] == abs(sums["streak"]) and last * sums["streak"] > 0:
            last += sums["streak"]
        else:
            last = sums["streak"]
    if not n:
        totals = h.totals
        last = totals["streak"]
    win = ratio(totals["profit"], totals["wins"])
    loss = ratio(totals["loss"], totals["losses"])
    return dict(
        closed=totals["closed"],
        wins=totals["wins"],
        losses=totals["losses"],
        flat=totals["closed"] - totals["wins"] - totals["losses"],
        start=active[0] if active else None,
        end=b["day"],
        streak=last,
        win_rate=ratio(totals["wins"], totals["closed"]),
        payoff=ratio(win, loss) if win is not None else None,
        profit_factor=ratio(totals["profit"], totals["loss"]),
        expectation=ratio(totals["profit"] - totals["loss"], totals["closed"]),
    )
