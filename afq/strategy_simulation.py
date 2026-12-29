"""Cross-check frozen research intents with the paper engine in isolated replay mode."""

from collections import Counter
from . import sim_actions
from .backtest_engine import lag
from .sim_decision import target_delta
from .sim_engine import new_book, millis, verify
from .policy import FEE, COST_BP, CAPITAL


def route(engine, row):
    """Only reduce the approved increment. Never chase a missed historical target."""
    b = engine.b
    if b["mode"] != "replay":
        raise ValueError("历史策略不可投递到运行中账户")
    s = row["symbol"]
    change = row["quantity"]
    ctx = target_delta(b, s, row["target"])
    if not change or ctx["protected"] or ctx["pending_buy"] or ctx["pending_sell"]:
        return
    if change > 0:
        if not row["eligible"] or row["reason"] != "风控通过" or not row["hits"]:
            raise ValueError("意图未通过研究风控")
        if ctx["held"] and row["reference"] * ctx["held"] <= b["positions"][s]["basis"]:
            return
        size = min(
            change,
            ctx["net"],
            engine.allowance(s, (row["reference"] * 102 + 99) // 100),
        )
        if size > 0 and row["gross"] * size * row["reference"] <= 2 * (
            b["fee"] + size * ((row["reference"] * b["slip"] + 9999) // 10000)
        ):
            return
    else:
        size = min(-change, -ctx["net"], ctx["held"])
    if size <= 0:
        return
    order = engine.place(
        s,
        change > 0,
        size,
        kind="open",
        signal=row["opportunity_id"],
        reason=row["reason"],
        plan=True,
    )
    if change > 0 and order["state"] == "ACCEPTED":
        b["orders"][order["id"]]["entry_ceiling"] = row["max_price"]
    return order


def simulate(d, records, rule, check):
    first, _ = d.windows["shadow"]
    e = new_book(
        "study-" + rule.key(),
        "策略历史模拟",
        "replay",
        CAPITAL,
        millis(d.expiry[first]),
        strategy=rule.key(),
        fee=FEE,
        slip=COST_BP,
        stop=rule.stop,
        trail=rule.trail,
        take=0 if rule.legs == ["hold"] else rule.profit,
    )
    b = e.b
    seen = set()
    decisions = Counter()
    reasons = Counter()
    receipts = []
    executions = []
    previous = {}
    nav = []
    for i, day in enumerate(records, first):
        cursor = len(e.events)
        if (i - first) % 50 == 0:
            check("模拟交易引擎核对 · " + d.days[i])
        if day["day"] != d.days[i]:
            raise ValueError("模拟交易日未对齐")
        e.advance(millis(d.expiry[i]))
        b["lag"] = lag(day["day"], "historical")
        for j, s in enumerate(d.symbols):
            ratio = int(d.arrays["split"][i][j])
            if ratio != 1:
                sim_actions.split(e, s, ratio, f"{i}/{s}/split")
            if d.arrays["dividend"][i][j]:
                pay = d.arrays["pay_date"][i, j] if "pay_date" in d.arrays else None
                sim_actions.dividend(
                    e, s, float(d.arrays["dividend"][i][j]), f"{i}/{s}/dividend", pay
                )
        sim_actions.pay(e)
        for phase, at in (("open", d.expiry[i]), ("close", d.clock[i])):
            now = millis(at)
            e.advance(now)
            for j, s in enumerate(d.symbols):
                row = previous.get(s)
                volume = (
                    int(d.capacity[i - 1][j] * d.arrays["split"][i][j])
                    if row and phase == "open"
                    else 0
                )
                e.tick(
                    dict(
                        key=f"{i}/{s}/{phase}",
                        symbol=s,
                        phase=phase,
                        price=d.arrays[phase][i][j],
                        at=now,
                        received=now,
                        volume=volume,
                        feed="replay",
                        mark_only=phase == "close",
                        volatility=(row["inputs"]["vol_20"] if row else None) or 0.02,
                    )
                )
        previous = {r["symbol"]: r for r in day["rows"]}
        if day["expiry"]:
            for r in sorted(day["rows"], key=lambda x: x["quantity"] > 0):
                if not r["quantity"]:
                    continue
                oid = r["opportunity_id"]
                if oid in seen:
                    raise ValueError("重复交易意图")
                seen.add(oid)
                result = route(e, r)
                decisions[result["state"] if result else "SKIPPED"] += 1
                if not result or result["state"] != "ACCEPTED":
                    reasons[
                        result["reason"] if result else "持仓、挂单或成本已变化"
                    ] += 1
                receipts.append(
                    dict(id=oid, day=day["day"], symbol=r["symbol"], order=result)
                )
        nav.append(verify(b)["nav"])
        for event in e.events[cursor:]:
            if event["kind"] == "FILL":
                executions.append(
                    dict(
                        day=day["day"],
                        **{
                            field: event[field]
                            for field in (
                                "symbol",
                                "execution_id",
                                "order_id",
                                "submitted",
                                "market_at",
                                "signal",
                                "quantity",
                                "reference",
                                "price",
                                "fee",
                                "slippage",
                                "spread",
                                "impact",
                                "cost",
                                "realized",
                                "held",
                                "capacity",
                                "consumed",
                            )
                        },
                    )
                )
    t = verify(b)
    result = dict(
        mode=b["mode"],
        days=len(nav),
        daily_nav=nav,
        executions=executions,
        submitted=len(seen),
        states=dict(decisions),
        reasons=dict(reasons),
        receipts=receipts,
        status=b["status"],
        status_reason=b["reason"],
        fills=b["fills"],
        cost_cents=t["cost"],
        nav_cents=t["nav"],
        pending=len(b["orders"]),
        net=t["net_return"],
        drawdown=b["drawdown"],
        forward_days=0,
    )
    from .strategy_audit import verify_simulation

    verify_simulation(records, result, CAPITAL)
    return result
