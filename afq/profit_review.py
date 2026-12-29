"""Sealed evidence audit, attribution and independent judgments for historical strategies."""

from __future__ import annotations

from collections import Counter
import numpy as np
import pandas as pd
from . import backtest_jobs as history, profit_policy as policy, robustness
from .backtest_data import NAMES, AI
from .data import HORIZON
from .profit_metrics import simulate, trade_stats, series_stats, compound, hac


def active_length(row, initial, limit):
    prices = np.r_[initial, row["nav"]]
    hits = np.flatnonzero(1 - prices / np.maximum.accumulate(prices) >= limit)
    return int(hits[0]) if len(hits) else len(row["nav"])


def audit_ledger(days, row, config, check=lambda: None):
    """Read only ledger events. Realized P&L already includes all fills and fees."""
    problems = set()
    balances = Counter()
    fees = Counter()
    charged = set()
    trips = []
    symbols = set()
    count = cost = fills = 0
    frozen = None
    worst_name = 0
    isolated = {}
    init = config["capital"] * 100
    for part in row.get("ledger", []):
        check()
        for d in history.get(part):
            if count >= len(days) or d["day"] != days[count]:
                raise ValueError("日账缺失、重复或错序")
            if (
                d["nav"] != row["nav"][count]
                or d["nav"] != d["cash"] + d["exposure"] + d["receivable"]
                or d["nav"] != init + d["realized"] + d["unrealized"] + d["receivable"]
                or d["available"] != d["cash"] - d["unsettled"] - d["reserved"]
                or min(d["reserved"], d["unsettled"], d["available"]) < 0
            ):
                problems.add("账户净值、预留或结算资金不一致")
            count += 1
            if d["holdings"]:
                amounts = [h[0] * h[1] for h in d["holdings"].values()]
                worst_name = max(worst_name, max(amounts) / d["nav"])
                if sum(amounts) != d["exposure"]:
                    problems.add("持仓与账户敞口不符")
            for event in d["events"]:
                status = event["status"]
                symbol = event["symbol"]
                if status == "UNPRICED":
                    isolated[symbol] = dict(
                        day=d["day"], reason=event["reason"], value=event["value"] / 100
                    )
                if status == "VOLUME_BREACH":
                    problems.add("成交量超过日终实际成交参与率上限")
                if status == "RISK_CHECK" and frozen is None:
                    frozen = d["day"]
                if status == "DIVIDEND_RECEIVABLE":
                    balances[symbol] += event["amount"]
                if status not in ("FILLED", "PARTIALLY_FILLED"):
                    continue
                fills += 1
                symbols.add(symbol)
                if (
                    pd.Timestamp(event["time"]) <= pd.Timestamp(event["decision"])
                    or event["decision"][:10] >= d["day"]
                ):
                    problems.add("成交早于信号可用时间或同收盘成交")
                if event["qty"] > 0 and frozen:
                    problems.add("风控冻结后仍有新增成交")
                amount = event["commission"] + event["execution_cost"]
                due = config["fee"]
                if event.get("version", 0) >= 5:
                    if event["id"] in charged:
                        due = 0
                    charged.add(event["id"])
                if (
                    event["commission"] != due
                    or not event["qty"]
                    or event["price"] <= 0
                    or (event["price"] - event["reference"]) * event["qty"]
                    != event["execution_cost"]
                    or event["execution_cost"] < 0
                ):
                    problems.add("成交价格、滑点或佣金异常")
                cost += amount
                fees[symbol] += amount
                balances[symbol] += event["realized"]
                if not event["shares"]:
                    trips.append(
                        dict(
                            symbol=symbol,
                            date=d["day"],
                            net=balances.pop(symbol) / 100,
                            cost=fees.pop(symbol) / 100,
                        )
                    )
    m = row["metrics"]
    if count != len(days) or fills != m["trades"] or len(trips) != m["round_trips"]:
        problems.add("审计流水不完整")
    if cost != round(m["cost_usd"] * 100) or cost != round(
        sum(row["costs"].values()) * 100
    ):
        problems.add("成交成本与汇总重复或不一致")
    if row["unpriced"] or m["unresolved"]:
        problems.add("隔离持仓或未结清零股权益影响估值")
    if count:
        total = 0
        for name, position in d["holdings"].items():
            qty, price, _, stale = position
            if not stale:
                continue
            total += qty * price
            if name not in isolated:
                problems.add("缺少持仓隔离事件")
                continue
            isolated[name].update(
                shares=qty, last_price=price / 100, value=qty * price / 100
            )
        if total + round(m.get("fractional", 0) * 100) != round(m["unresolved"] * 100):
            problems.add("隔离持仓与未结清金额不符")
    return sorted(problems), trips, frozen, sorted(symbols), worst_name, isolated


def fold_issues(days, folds):
    if not days or any(b <= a for a, b in zip(days, days[1:])):
        return ["样本外交易日重复或错序"]
    if not folds:
        return []
    offset = 0
    for f in folds:
        a, b = f["training"]
        c, d = f["validation"]
        first, last = f["test"]
        if not (
            a <= b < f["maturity"] < c <= d < f["validation_maturity"] < first <= last
            and offset < len(days)
            and first == days[offset]
            and last in days
            and f["published"][:10] == first
        ):
            return ["训练、标签成熟、发布或测试区间重叠"]
        offset = days.index(last) + 1
    return [] if offset == len(days) else ["样本外区间不连续"]


def historical_events(days, r, exposure):
    from .backtest_analysis import CRISES

    events = {
        "高通胀观察期": ("1978-01", "1982-12"),
        "1987 股灾": ("1987-10", "1987-10"),
        **CRISES,
        "2010 闪电崩盘（需分钟数据）": ("2010-05", "2010-05"),
    }
    result = {}
    for name, (a, b) in events.items():
        if days[0][:7] > a or days[-1][:7] < b or "分钟" in name:
            result[name] = None
            continue
        i, j = np.searchsorted(days, [a + "-01", b + "-32"])
        result[name] = dict(
            before=compound(r[i - 63 : i]) if i >= 63 else None,
            during=compound(r[i:j]),
            after=compound(r[j : j + 63]) if len(days) - j >= 63 else None,
            invested=int(np.count_nonzero(exposure[i:j])),
            sessions=int(j - i),
        )
    return result


def review(name, report, probes, expenses, attempts, config, check):
    row = report["strategies"][name]
    days = report["days"]
    c = report["config"]
    initial = c["capital"] * 100
    m = row["metrics"]
    invalid, trips, frozen, stocks, worst, quarantined = audit_ledger(
        days, row, c, check
    )
    invalid.extend(fold_issues(days, report["folds"]))
    from .independent_ledger import verify_history
    ledger = verify_history(days, c, row, (d for part in row["ledger"] for d in history.get(part)))
    if row.get("independent") != ledger or not (report.get("causality") or {}).get("passed"):
        invalid.append("独立复算或截断未来数据核验缺失")
    invalid.extend(x for x in ledger["invalid_reasons"] if x not in invalid)
    if name in AI and not report["folds"]:
        invalid.append("模型缺少样本外验证折")
    plan = report["plan"]
    if (
        c["settlement"] != "historical"
        or c["participation"] > 0.001
        or c["mode"] != "audit"
        or c["fee"] <= 0
        or c["slippage"] <= 0
    ):
        invalid.append("执行假设低于审查要求")
    missing = ["缺少完整退市对价、历史修订、接收时点与用途授权凭据"]
    if plan["incomplete_days"]:
        missing.append("历史成分行情缺口，存在幸存者偏差")
    ref = report["strategies"][config["benchmark"]]
    if ref["metrics"]["frozen"] or ref["unpriced"]:
        missing.append("基准已冻结或估值不完整，收益差仅作描述")
    nav = np.r_[initial, row["nav"]]
    r = robustness.daily(nav)
    if abs(compound(r) - m["net_return"]) > 1e-8:
        invalid.append("复利净收益与账本不符")
    folds = report["folds"] or [
        dict(test=[days[i], days[min(i + 251, len(days) - 1)]])
        for i in range(0, len(days), 252)
    ]
    limit = min(c["drawdown"], policy.LIMIT)
    common = min(active_length(row, initial, limit), active_length(ref, initial, limit))
    stats = series_stats(
        days, row["nav"], initial, ref["nav"], attempts, row["exposure"], folds, common
    )
    strategy = probes["tests"][name]
    trades = trade_stats(trips, attempts)
    periods = 0
    prev = -HORIZON
    mapping = {d: i for i, d in enumerate(days)}
    for t in trips:
        if mapping[t["date"]] - prev >= HORIZON:
            prev = mapping[t["date"]]
            periods += 1
    stop = mapping[frozen] + 1 if frozen else len(r)
    # Frozen cash must not artificially dilute the risk distribution.
    simulation = simulate(
        r[:stop], config["paths"], c["seed"], limit, c["capital"], check
    )
    controls = policy.CONTROLS
    common = min(stop, active_length(ref, initial, limit))
    active_excess = r[:common] - robustness.daily(np.r_[initial, ref["nav"]])[:common]
    stats["statistics"]["excess"] = hac(active_excess, attempts)
    stats["statistics"]["daily"] = hac(r[:stop], attempts)
    stats["statistics"]["comparison_days"] = common
    # CSCV splits must be aligned across all competing variants. A cash-only
    # tail after a stop can otherwise yield artificial ties in every split.
    family = min(
        (
            active_length(v, initial, limit)
            for k, v in report["strategies"].items()
            if k not in controls
        ),
        default=0,
    )
    books = {
        ("ensemble" if k == name else k): dict(nav=[initial, *v["nav"][:family]])
        for k, v in report["strategies"].items()
    }
    diagnostic = (
        robustness.overfit(books, attempts=attempts) if name not in controls else {}
    )
    diagnostic["common_sessions"] = family
    if family < 160:
        diagnostic["reason"] = "共同未冻结区间不足 160 日，不估计 DSR 和 PBO"
    costs = expenses["incremental_cents"]
    after = (nav[-1] - initial - costs) / initial if costs is not None else None
    pressure = row["stress"] | strategy["scenarios"]
    scenarios = [v for key, v in pressure.items() if key not in ("zero", "best")]

    def viable(x):
        return bool(
            x["trades"]
            and not x["frozen"]
            and not x["unresolved"]
            and not x.get("volume_breaches")
            and x["net_return"] > 0
            and x["max_drawdown"] < limit
        )

    capacity = strategy["capital"]
    viable_sizes = []
    for k, v in capacity.items():
        v["after_operations"] = (
            None if costs is None else (v["profit_usd"] - costs / 100) / int(k)
        )
        if viable(v) and (costs is None or v["after_operations"] > 0):
            viable_sizes.append(int(k))
    neighbor = list(strategy["nearby"].values())
    isolated = (
        len(neighbor) == 2
        and m["net_return"] > 0
        and max(v["net_return"] for v in neighbor) <= 0
    )
    regimes = [v for v in strategy["regimes"].values() if v["days"] >= 20]
    lower = strategy["regimes"]["持续下跌"]
    concentrated = any(
        (trades.get("contribution", {}).get(k) or 0) > 0.5
        for k in ("stock", "year", "top5")
    )
    independent_days = min(periods, trades["effective"])
    model = probes["model"]
    inputs = dict(
        strategy=name,
        invalid=invalid,
        missing=missing,
        limit=limit,
        metrics=m,
        trades=trades,
        days=stop,
        effective=independent_days,
        statistics=stats["statistics"],
        independent=False,
        oos_days=stop if report["folds"] else 0,
        model_ok=model.get("passed") if name in AI else None,
        positive_years=stats["distribution"]["year"]["positive"],
        concentrated=concentrated,
        overfit=isolated,
        bear_loss=(lower["net"] or 0) <= -limit,
        stress_ready=len(scenarios) >= 5 and simulation is not None,
        stress_breach=any(x["max_drawdown"] >= limit or x.get("volume_breaches") for x in scenarios)
        or any(x["drawdown"] >= limit or x.get("volume_breaches")
               for x in strategy["crisis_probes"].values()),
        stress_fraction=sum(map(viable, scenarios)) / len(scenarios)
        if scenarios
        else None,
        costs_complete=expenses["complete"],
        after_operations=after,
        capacity=viable_sizes,
        capacity_fraction=len(viable_sizes) / len(capacity),
        regime_fraction=sum(v["net"] > 0 for v in regimes) / len(regimes)
        if regimes
        else None,
        cost_failure=m["net_return"] > 0
        and any(
            pressure[k]["net_return"] <= 0 for k in ("high", "double") if k in pressure
        ),
    )
    peak = m["peak_exposure"]
    reverse = dict(
        market_drop=limit / peak if peak >= limit else None,
        single_drop=limit / worst if worst >= limit else None,
        cost_multiple=1 + (m["final_usd"] - c["capital"]) / m["cost_usd"]
        if m["cost_usd"] and m["final_usd"] >= c["capital"]
        else None,
        cost_room=m["final_usd"] - c["capital"],
        largest_tested=max(viable_sizes, default=None),
        instantaneous={
            "market_5": -0.05 * peak,
            "market_10": -0.1 * peak,
            "market_30": -0.3 * peak,
            "market_50": -0.5 * peak,
            "single_20": -0.20 * worst,
            "single_total_loss": -worst,
        },
        basis="按历史最高敞口、从净值峰值开始静态估算；成本边界固定成交，不是保证止损价或真实容量",
    )
    return dict(
        name=NAMES[name],
        ledger_verification=ledger,
        invalid_reasons=invalid,
        evidence_type=plan.get("evidence_type"),
        strategy_id=name,
        strategy_version=plan["strategy_version"],
        metrics=m,
        **stats,
        trade_stats=trades,
        effective_sample_size=independent_days,
        independent_periods=periods,
        freeze_date=frozen,
        traded_symbols=stocks,
        quarantined=quarantined,
        costs=row["costs"],
        after_operations=after,
        annual=row["annual"],
        monthly=row["monthly"],
        simulation=simulation,
        overfitting=diagnostic,
        stress=pressure,
        crises=historical_events(days, r, row["exposure"]),
        reverse=reverse,
        contribution=row["contribution"],
        paper_trading_period=None,
        paper_difference=None,
        **strategy,
        **policy.score(inputs),
        **policy.assess(inputs),
    )
