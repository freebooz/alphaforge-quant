"""Matched close observations for a single verified automatic account."""
from .rooms import current as room_context
from datetime import datetime, timezone
import json
import math
import statistics

from . import data
from .jobs import sql


def matched_returns(db, account, first, end, target):
    rows = sql(db, """SELECT body FROM sim_events WHERE account=? AND kind='MARK'
                     ORDER BY seq""", (account,)).fetchall()
    cal = data.sessions(first[:10], end)
    marks = {}
    for row in rows:
        e = json.loads(row["body"])
        at = datetime.fromtimestamp(e["at"] / 1000, timezone.utc)
        day = at.date().isoformat()
        if day not in cal.index or at < datetime.fromisoformat(first):
            continue
        lag = (cal.close.loc[day] - at).total_seconds()
        if not 0 <= lag <= 300:
            continue
        value, price = 1 + e["net_return"], e.get("benchmark")
        if price and price > 0 and value > 0 and math.isfinite(value) and math.isfinite(price):
            marks[day] = (value, price)
    aligned = sorted(marks)
    result = dict(paired_closes=len(aligned), benchmark=room_context.get().benchmark, comparison="net_minus_price_return")
    if len(aligned) < 2:
        return result
    expected = cal.index[cal.index > cal.index[0]].strftime("%Y-%m-%d").tolist()
    if aligned != expected:
        return dict(result, missing_closes=len(set(expected) - set(aligned)))
    points = [marks[d] for d in aligned]
    net, bench = (points[-1][i] / points[0][i] - 1 for i in (0, 1))
    returns = [b[0] / a[0] - 1 for a, b in zip(points, points[1:])]
    excess = [r - (b[1] / a[1] - 1) for r, a, b in zip(returns, points, points[1:])]
    peak, dd = 0, 0
    for value, _ in points:
        peak = max(peak, value)
        dd = max(dd, 1 - value / peak)
    regimes = {}
    for row in sql(db, """SELECT body FROM sim_events WHERE account=? AND kind='DECISION'
                     ORDER BY seq""", (account,)):
        event = json.loads(row["body"])
        signal = event.get("signal") or {}
        regime = (signal.get("context") or {}).get("market_regime")
        day = datetime.fromtimestamp(event["at"]/1000, timezone.utc).date().isoformat()
        if signal.get("approved") and regime in ("高波动", "上涨", "下跌") and day in marks:
            regimes.setdefault(day, regime)
    groups = {}
    for day, gain in zip(aligned[1:], excess):
        if day in regimes:
            groups.setdefault(regimes[day], []).append(gain)
    result["regime_days"] = {k: len(v) for k, v in groups.items()}
    result["cross_cycle_verified"] = sum(len(v) >= 10 and sum(v) > 0 for v in groups.values()) >= 2
    sd = statistics.stdev(returns) if len(returns) >= 2 else 0
    result.update(net_return=net, benchmark_return=bench, excess_return=net-bench,
                  maximum_drawdown=dd, sharpe_ratio=statistics.mean(returns)*math.sqrt(252)/sd if sd else None)
    if (target and target.get("statistical_test") == "paired_daily_t"
            and datetime.fromisoformat(target["registered_at"]) < datetime.fromisoformat(first)
            and len(returns) >= max(252, target["observation_days"]) and statistics.stdev(excess)):
        from scipy.stats import ttest_1samp
        p = float(ttest_1samp(excess, 0, alternative="greater").pvalue)
        if math.isfinite(p):
            result.update(statistical_test="paired_daily_t", p_value=p,
                          statistical_evidence="SUFFICIENT" if p < target["significance"] else "INSUFFICIENT")
    return result
