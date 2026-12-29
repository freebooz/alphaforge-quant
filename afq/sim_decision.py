"""Convert a versioned strategy target into an account-local instruction."""

from copy import deepcopy
from decimal import Decimal
from math import isfinite
from .data import HORIZON
from .sim_engine import totals, millis, freshness
from .policy import VERSION
from .strategy_risk import LIMITS


def target_delta(b, s, target):
    p = b["positions"].get(s, {})
    pending = [
        o for o in b["orders"].values() if o["symbol"] == s and not o["protective"]
    ]
    buys = sum(o["left"] for o in pending if o["buy"])
    sells = sum(o["left"] for o in pending if not o["buy"])
    held = p.get("qty", 0)
    return dict(
        held=held,
        pending_buy=buys,
        pending_sell=sells,
        protected=p.get("locked", 0) - sells,
        target_qty=target,
        net=target - held - buys + sells,
    )


def sizing(e, v):
    b = e.b
    s = v["symbol"]
    price = v["close_cents"]
    target = min(
        Decimal("0.09"), max(Decimal(0), Decimal(str(v.get("target_weight") or 0)))
    )
    weight = Decimal(str((b.get("rotation") or {}).get("weight", 1)))
    if not 0 <= weight <= 1:
        raise ValueError("无效的策略风险权重")
    target *= weight
    nav = totals(b)["nav"]
    intent = target_delta(b, s, int(nav * target / price))
    delta = intent["net"]
    cap = (price * 102 + 99) // 100
    room = e.allowance(s, cap)
    if delta > 0:
        delta = min(delta, room)
    else:
        delta = max(
            delta, -intent["held"] + intent["protected"] + intent["pending_sell"]
        )
    return intent, delta, float(target), room


def economics(b, v, delta):
    """Gross forecast at decision close. Count adverse drift and round trip once."""
    price = v["close_cents"]
    quote = b["quotes"].get(v["symbol"], {})
    ref = quote.get("price", price)
    bid, ask = quote.get("bid", ref), quote.get("ask", ref)
    units = abs(delta)
    cost = (
        (
            2 * b["fee"]
            + units
            * (
                2 * ((max(price, ask) * b["slip"] + 9999) // 10000)
                + max(0, ask - bid)
                + max(0, ref - price)
            )
        )
        if units
        else 0
    )
    expected = v.get("expected_return")
    edge = (
        expected * price * units - cost
        if type(expected) in (float, int) and isfinite(expected)
        else None
    )
    return cost, edge, 0 < bid <= ask and max(ref, ask) * 100 <= price * 102


def assess(e, v, day, snapshot, selected, block):
    b = e.b
    s = v["symbol"]
    price = v["close_cents"]
    intent, delta, target, room = sizing(e, v)
    t = totals(b)
    q = b["quotes"].get(s, {})
    cost, edge, valid_price = economics(b, v, delta)
    f = v.get("factor_values", {})
    checks = [
        (not block, block),
        (
            v.get("model_version") == b["version"] and v.get("run_id") == b["model"],
            "预测版本与账户不匹配",
        ),
        (v.get("horizon") == HORIZON, "预测周期不匹配"),
        (not (day.get("model_health") or {}).get("blockers"), "模型健康检查未通过"),
        (
            v.get("factor_set_version") == VERSION
            and f
            and isinstance(f, dict)
            and all(type(x) in (int, float) and isfinite(x) for x in f.values())
            and bool(v.get("factor_complete", True)),
            "因子版本失效或特征缺失",
        ),
        (
            v.get("probability") is not None and 0 <= v["probability"] <= 1,
            "预测概率无效",
        ),
        (
            day.get("monthly") and not day.get("forecast_risk") and v["eligible"],
            day.get("forecast_risk") or "非调仓日或不在有效成分",
        ),
        (
            b["mode"] == "shadow" or (v["executable"] and v["quantity"] * delta > 0)
            or (day.get("account_target") is True and day.get("model_state") == "paper"
                and getattr(e,"permission","OFF") == "PAPER_ENABLED"
                and b["mode"] in {"auto","assisted"} and (delta < 0 or v["quantity"] > 0)),
            day.get("reason") if not v["executable"] else "与策略方向不符",
        ),
        (
            s not in b.get("suspended", {}) and not q.get("halted"),
            "证券暂停或存在公司行动",
        ),
        (delta <= 0 or s in selected, "未取得实时监控额度"),
        (
            delta <= 0 or v.get("prediction_status", "可用") == "可用",
            "模型弃权，禁止新增风险",
        ),
        (
            q
            and (q.get("feed") == "daily" or 0 <= b["clock"] - q["at"] <= freshness(b)),
            "提交前行情失效",
        ),
        (delta <= 0 or valid_price, "当前报价超过计划入场上限或盘口异常"),
        (
            delta <= 0 or edge is not None and isfinite(edge) and edge > 0,
            "预期收益不足以覆盖往返成本",
        ),
        (delta <= 0 or not intent["protected"], "已有保护性退出指令"),
        (delta <= 0 or not intent["pending_sell"], "存在冲突卖单"),
        (delta >= 0 or not intent["pending_buy"], "存在冲突买单"),
        (delta != 0, "已达到目标或无可用预算"),
        (b["status"] == "NORMAL", b["reason"] or "账户暂停"),
    ]
    why = next((msg or "策略禁止执行" for ok, msg in checks if not ok), "")
    reason = why or "已核对目标、待成交数量与成本，等待后续有效成交事件"
    # Explanations and all inputs are sealed before any cash reservation.
    context = deepcopy(
        dict(
            snapshot=snapshot,
            model=b["model"],
            version=b["version"],
            strategy=b["strategy"],
            decision_time=b["clock"],
            as_of=v["as_of"],
            available=v["recorded_at"],
            expires_at=v["expires_at"],
            factor_version=v.get("factor_set_version"),
            factors=f,
            market=q,
            market_regime=(day.get("model_health") or {}).get("regime"),
            account=t,
            position=intent,
            pending=[
                dict(
                    id=o["id"], left=o["left"], protective=o["protective"], buy=o["buy"]
                )
                for o in b["orders"].values()
                if o["symbol"] == s
            ],
            checks=[dict(passed=bool(ok), constraint=msg) for ok, msg in checks],
            risk=dict(
                allowance=room,
                scale=b["scale"],
                single=LIMITS.single,
                gross=LIMITS.gross,
                reserved=b["frozen"],
                plan_loss=abs(delta) * ((price * b["stop"] + 9999) // 10000) + cost,
            ),
            expected_cost=cost,
            expected_net=edge
            if delta > 0 and edge is not None and isfinite(edge)
            else None,
        )
    )
    return dict(
        **{
            **v,
            "delta": delta,
            "target": target,
            "approved": not why,
            "reason": reason,
        },
        context=context,
        explanation=f"目标 {intent['target_qty']} 股，已有 {intent['held']} 股，挂买 {intent['pending_buy']} 股，挂卖 {intent['pending_sell']} 股，本次净委托 {delta if not why else 0} 股。{reason}",
    )


def confirm(e, signal):
    b = e.b
    s = signal["symbol"]
    if millis(signal["expires_at"]) <= b["clock"] or signal.get("accepted"):
        raise ValueError("建议已执行或过期")
    if not signal["approved"] or b["status"] != "NORMAL":
        raise ValueError("交易建议未通过复核")
    context = signal["context"]
    intent, delta, _, _ = sizing(e, signal)
    if (
        context["model"] != b["model"]
        or context["version"] != b["version"]
        or intent != context["position"]
        or delta != signal["delta"]
        or not delta
    ):
        raise ValueError("账户、模型或目标变化，建议已失效")
    quote = b["quotes"].get(s, {})
    if (
        quote.get("halted")
        or not quote
        or quote.get("feed") != "daily"
        and not 0 <= b["clock"] - quote["at"] <= freshness(b)
    ):
        raise ValueError("提交前行情失效")
    cost, edge, valid_price = economics(b, signal, delta)
    if delta > 0 and not valid_price:
        raise ValueError("提交前价格偏离预测")
    if delta > 0 and (edge is None or not isfinite(edge) or edge <= 0):
        raise ValueError("提交前收益不足以覆盖最新成本")
    result = e.place(
        s,
        delta > 0,
        abs(delta),
        signal=signal["id"],
        reason=signal["reason"],
        plan=True,
    )
    signal.update(
        accepted=True,
        order_id=result["id"],
        order_state=result["state"],
        confirmed_cost=cost,
    )
    if delta > 0 and result["state"] == "ACCEPTED":
        o = b["orders"][result["id"]]
        o["entry_ceiling"] = (signal["close_cents"] * 102) // 100
        o["factor_version"] = signal["factor_set_version"]
    return result
