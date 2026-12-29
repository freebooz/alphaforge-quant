"""Convert a versioned strategy target into an account-local instruction."""

from copy import deepcopy
from decimal import Decimal
from math import isfinite
from .data import HORIZON
from .sim_engine import totals, millis, TTL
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


def assess(e, v, day, snapshot, selected, block):
    b = e.b
    s = v["symbol"]
    price = v["close_cents"]
    intent, delta, target, room = sizing(e, v)
    t = totals(b)
    q = b["quotes"].get(s, {})
    ref = q.get("price", price)
    cost = (
        2 * (b["fee"] + abs(delta) * ((price * b["slip"] + 9999) // 10000))
        if delta
        else 0
    )
    edge = float(v["expected_return"]) * price * abs(delta) - cost
    f = v.get("factor_values", {})
    checks = [
        (not block, block),
        (
            v.get("model_version", b["version"]) == b["version"]
            and v.get("run_id", b["model"]) == b["model"],
            "预测版本与账户不匹配",
        ),
        (v.get("horizon", HORIZON) == HORIZON, "预测周期不匹配"),
        (not (day.get("model_health") or {}).get("blockers"), "模型健康检查未通过"),
        (
            "factor_set_version" not in v
            or (v["factor_set_version"] and f and all(isfinite(x) for x in f.values())),
            "因子版本失效或特征缺失",
        ),
        (v.get("probability") is None or 0 <= v["probability"] <= 1, "预测概率无效"),
        (
            day.get("monthly") and not day.get("forecast_risk") and v["eligible"],
            day.get("forecast_risk") or "非调仓日或不在有效成分",
        ),
        (
            b["mode"] == "shadow" or (v["executable"] and v["quantity"] * delta > 0),
            day.get("reason") if not v["executable"] else "与策略方向不符",
        ),
        (
            s not in b.get("suspended", {}) and not q.get("halted"),
            "证券暂停或存在公司行动",
        ),
        (delta <= 0 or s in selected, "未取得实时监控额度"),
        (delta <= 0 or ref * 100 <= price * 102, "当前报价超过计划入场上限"),
        (delta <= 0 or isfinite(edge) and edge > 0, "预期收益不足以覆盖往返成本"),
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
            expected_net=edge if delta > 0 and isfinite(edge) else None,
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
        and b["clock"] - quote["at"] > TTL
    ):
        raise ValueError("提交前行情失效")
    if delta > 0 and quote["price"] * 100 > signal["close_cents"] * 102:
        raise ValueError("提交前价格偏离预测")
    result = e.place(
        s,
        delta > 0,
        abs(delta),
        signal=signal["id"],
        reason=signal["reason"],
        plan=True,
    )
    signal.update(accepted=True, order_id=result["id"], order_state=result["state"])
    if delta > 0 and result["state"] == "ACCEPTED":
        o = b["orders"][result["id"]]
        o["entry_ceiling"] = (signal["close_cents"] * 102) // 100
    return result
