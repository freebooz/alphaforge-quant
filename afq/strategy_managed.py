"""Incremental virtual portfolio. One risk budget and one net order per security."""

from collections import Counter
from dataclasses import asdict
import math
import numpy as np

from .strategy_engine import Account, apportion
from .strategy_rules import Rule, preset
from .strategy_risk import LIMITS
from .strategy_audit import identity
from .policy import FEE, COST_BP


def budgets(weights, series):
    """Revisit every twenty sessions, using at least sixty returns; cap each step at 5pp."""
    names = sorted(weights)
    if len(names) < 2 or min(len(series[k]) for k in names) < 61:
        return weights
    nav = np.asarray([series[k][-121:] for k in names], float).T
    r = np.diff(nav, axis=0) / nav[:-1]
    dd = (1 - nav / np.maximum.accumulate(nav, axis=0)).max(0)
    cov = np.cov(r.T)
    risk = np.sqrt(
        np.maximum(1.0e-6, 0.5 * np.diag(cov) + 0.5 * np.maximum(cov, 0).mean(1))
    )
    quality = np.clip(r.mean(0) / risk * np.sqrt(252), -1, 1)
    score = (1 + 0.25 * quality) * np.maximum(0.1, 1 - dd / LIMITS.freeze) / risk
    score = np.where(r.std(0) > 1.0e-8, score, 0)
    if not np.isfinite(score).all() or score.sum() <= 0:
        return weights
    previous = np.array([weights[k] for k in names]) / 10000
    goal = 0.5 / len(names) + 0.5 * score / score.sum()
    delta = goal - previous
    result = previous + delta * min(0.25, 0.0499 / max(1.0e-9, np.max(abs(delta))))
    return apportion(
        10000, {k: max(1, round(float(v) * 1000000)) for k, v in zip(names, result)}
    )


def aggregate(books, weights):
    """Combine desired holdings, including unchanged positions, not buy/sell flags."""
    if (
        sum(weights.values()) != 10000
        or min(weights.values()) < 0
        or books.keys() != weights.keys()
    ):
        raise ValueError("子策略资金预算不闭合")
    result = {}
    for name, book in books.items():
        for row in book["rows"]:
            line = result.setdefault(
                row["symbol"], dict(weight=0.0, weights={}, intents={}, exit_edge=0.0)
            )
            w = weights[name] / 10000
            target = row["target"] * row["reference"] / book["nav"]
            if not 0 <= target <= 1 or name in line["intents"]:
                raise ValueError("子策略目标异常")
            line["intents"][name] = dict(
                held=row["held"],
                quantity=row["quantity"],
                target=row["target"],
                weight=target,
                reason=row["reason"],
            )
            line["weight"] += w * target
            line["weights"][name] = round(weights[name] * target * 10000)
            if row["quantity"] < 0:
                line["exit_edge"] += w * max(0, -(row["gross"] or 0))
    if any(v["intents"].keys() != books.keys() for v in result.values()):
        raise ValueError("子策略股票池不一致")
    return result


def settle(account, d, i, rule):
    """Settle yesterday's frozen instructions, then independently reconstruct NAV."""
    ledger = account.book
    before = ledger.cash + ledger.receivable
    qty = list(ledger.qty)
    fills = []
    if account.previous:
        if i <= 0 or account.previous != d.days[i - 1]:
            raise ValueError("交易日不连续")
        instructions = {**account.guards, **{r["symbol"]: r for r in account.pending}}
        if any(
            r["version"] != rule.key() or r["due"] != d.days[i]
            for r in instructions.values()
        ):
            raise ValueError("在途委托或保护指令不属于当前版本")
        fills = account.open(d, i)
        fills.extend(account.barriers(d, i, rule, instructions, fills, FEE, COST_BP))
        for j, ratio in enumerate(d.arrays["split"][i]):
            qty[j] *= int(ratio)
            before += round(qty[j] * float(d.arrays["dividend"][i][j] * 100))
        usage = Counter()
        for f in fills:
            q = f.get("quantity", 0)
            if not q:
                continue
            j = d.symbols.index(f["symbol"])
            usage[j] += abs(q)
            if (
                usage[j]
                > instructions[f["symbol"]]["capacity"] * d.arrays["split"][i][j]
                or sum(p["shares"] for p in f["allocations"].values()) != q
                or sum(p["fee"] for p in f["allocations"].values()) != FEE
                or f["fee_cents"] != FEE
                or f["decision"] != account.previous
            ):
                raise ValueError("成交分配或时序异常")
            before -= q * f["price_cents"] + FEE
            qty[j] += q
    account.mark(d, i)
    if (
        before != ledger.cash + ledger.receivable
        or qty != ledger.qty
        or min(qty) < 0
        or not ledger.cash >= account.unsettled + ledger.reserved >= 0
        or account.nav != before + sum(q * p for q, p in zip(qty, d.arrays["close"][i]))
        or any(
            sum(item["shares"] for item in s.sleeves.values()) != n
            for s, n in zip(account.pos, qty)
        )
    ):
        raise ValueError("连续组合逐日资金或持仓核对失败")
    return fills


def advance(
    saved,
    rule,
    d,
    i,
    start,
    due,
    *,
    targets=None,
    weights=None,
    cap=1.0,
    exit_only=False,
):
    account = Account.restore(saved) if saved else Account(len(d.symbols))
    prior = account.nav
    fills = settle(account, d, i, rule)
    version = rule.key()
    d.sleeve_weights = {version: weights} if weights else {}
    current = np.array(account.book.qty) * d.arrays["close"][i] / account.nav
    market = d.market[i]
    reasons = []
    if (i - start) % rule.interval == 0:
        reasons.append("周期")
    if i > start:
        if d.regimes[i] != d.regimes[i - 1]:
            reasons.append("市场变化")
        if any(
            d.events.get((i, j)) != d.events.get((i - 1, j))
            for j in range(len(d.symbols))
        ):
            reasons.append("事件变化")
        if any(
            abs(d.rows[i][j]["prob"] - p) >= 0.10
            for j, p in enumerate(getattr(account, "probs", []))
        ):
            reasons.append("预测变化")
    if targets and any(
        abs(current[j] - targets[s]["weight"]) >= 0.02 for j, s in enumerate(d.symbols)
    ):
        reasons.append("偏离目标")
    if market and market.reduction(current, account.scale) < 1:
        reasons.append("风险超限")
    if not market or not cap:
        account.brake = account.brake or "观察中，暂停新增"
    account.probs = [r["prob"] for r in d.rows[i]]
    rows = account.decide(
        d, i, rule, start, targets=targets, rebalance=bool(reasons), risk_cap=cap
    )
    for r in rows:
        symbol = r["symbol"]
        if exit_only:
            r.update(
                quantity=-r["held"],
                target=0,
                action="退出" if r["held"] else "等待",
                reason="切换前退出" if r["held"] else "切换前暂停新增",
                net_estimate=None,
            )
        r["opportunity_id"] = identity(d.meta["snapshot"], version, d.days[i], symbol)
        if not due:
            continue
        order = dict(r, decision=d.days[i], due=due, version=version, model=d.model[i])
        if r["held"]:
            account.guards[symbol] = order
        if r["quantity"]:
            account.pending.append(order)
    by = {r["symbol"]: r for r in rows}
    target = (
        np.array([by[s]["target"] * by[s]["reference"] for s in d.symbols])
        / account.nav
    )
    now = market.measure(current) if market else None
    goal = market.measure(target) if market else None
    lines = []
    for r in rows:
        j = d.symbols.index(r["symbol"])
        position = account.pos[j]
        change = float(target[j] - current[j])
        cost = (
            FEE + abs(r["quantity"]) * math.ceil(r["reference"] * COST_BP / 10000)
            if r["quantity"]
            else 0
        )
        lines.append(
            dict(
                r,
                current_weight=float(current[j]),
                target_weight=float(target[j]),
                change=change,
                risk_share=now["risk_share"][j] if now else None,
                estimated_cost=cost,
                expected_gain=round(change * (r["gross"] or 0) * account.nav) - cost
                if r["gross"] is not None
                else None,
                sleeves=asdict(position)["sleeves"],
            )
        )
    ledger = account.book
    return account.dump(), dict(
        version=version,
        nav=account.nav,
        prior=prior,
        cash=ledger.cash,
        available=ledger.cash - account.unsettled - ledger.reserved,
        unsettled=account.unsettled,
        receivable=ledger.receivable,
        drawdown=1 - account.nav / account.peak,
        daily_return=account.nav / prior - 1,
        scale=min(cap, account.scale),
        brake=account.brake,
        exposure=float(current.sum()),
        risk=now,
        target_risk=goal,
        rebalance=reasons,
        fees=sum(
            f["fee_cents"] + f["impact_cents"] for f in fills if f.get("quantity")
        ),
        fills=fills,
        rows=lines,
        orders=len(account.pending),
        guards=len(account.guards),
        frozen=account.frozen,
    )


def step(state, d, i, due):
    """Each sleeve runs alone as a benchmark. Only the managed book spends the budget."""
    saved = state["books"]
    paused = state.get("paused", False)
    cancelled = []
    if paused and "managed" in saved:
        book = saved["managed"]
        cancelled = [r["symbol"] for r in book["pending"] if r["quantity"] > 0]
        book["pending"] = [r for r in book["pending"] if r["quantity"] < 0]
    rule = Rule(**state["active"]["rule"])
    start = state["start"]
    weights = state["weights"]
    subs = {}
    for name in sorted(weights):
        k = "leg-" + name
        saved[k], subs[name] = advance(saved.get(k), preset(name), d, i, start, due)
        curve = state["series"].setdefault(name, [])
        curve.append(subs[name]["nav"])
        del curve[:-121]
    if state["sessions"] and state["sessions"] % 20 == 0:
        weights = state["weights"] = budgets(weights, state["series"])
    targets = aggregate(subs, weights) if state["active"]["blend"] else None
    cap = (
        0.0
        if paused
        else {"warning": 0.5, "suspended": 0.0, "retiring": 0.0}.get(
            state["health"], 1.0
        )
    )
    saved["managed"], managed = advance(
        saved.get("managed"),
        rule,
        d,
        i,
        start,
        due,
        targets=targets,
        weights=weights if targets else None,
        cap=cap,
        exit_only=state["health"] == "retiring",
    )
    record = dict(
        day=d.days[i],
        due=due,
        regime=d.regimes[i],
        model=d.model[i],
        snapshot=d.meta["snapshot"],
        cancelled=cancelled,
        daily_market=float(d.ref_returns[i]),
        managed=managed,
        budgets=weights,
        sleeves={
            k: dict(
                nav=v["nav"],
                fees=v["fees"],
                exposure=v["exposure"],
                daily_return=v["daily_return"],
            )
            for k, v in subs.items()
        },
    )
    if (
        state.get("pair")
        and not paused
        and state["pair"].get("outcome") != "awaiting_cost"
    ):
        for name in ("base", "candidate"):
            spec = state["pair"][name]
            saved[name], rec = advance(
                saved.get(name),
                Rule(**spec["rule"]),
                d,
                i,
                state["pair"]["start"],
                due,
                targets=targets if spec["blend"] else None,
                weights=weights if spec["blend"] else None,
            )
            record[name] = rec
    return record
