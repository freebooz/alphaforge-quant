"""Daily ranking, monthly targets and paper-only, fixed-quantity instructions."""

from .rooms import current as room_context
from dataclasses import asdict
import json
import numpy as np
import pandas as pd

from . import jobs, monitor
from .execution import intent
from .policy import ADV, TARGET, GROSS, FEE, COST_BP, TOP_K
from .strategy_risk import LIMITS
from .data import HORIZON
from .research import weights, constrain_increases, PREDICTION_STATES

# The account-local sizing function caps each target at nine percent.
ACCOUNT_TARGET = min(TARGET, LIMITS.gross, TOP_K * min(0.09, LIMITS.single))


def estimate_cost(quantity, price):
    """One-way decision-close estimate in cents, conservatively rounded."""
    return (
        FEE + abs(quantity) * ((int(price) * COST_BP + 9999) // 10000)
        if quantity
        else 0
    )


def economic_veto(quantities, closes, expected):
    """Only increases need incremental edge; do not block a pure reduction."""
    if not any(q > 0 for q in quantities):
        return ""
    edge = sum(
        q * p * r
        for q, p, r in zip(quantities[:-1], closes[:-1], expected, strict=True)
    )
    costs = sum(estimate_cost(q, p) for q, p in zip(quantities, closes, strict=True))
    if not np.isfinite(edge) or edge <= costs:
        return "预期增量不足以覆盖估计交易费用"
    return ""


def annotate(result, axis, closes, held, *, blocked=False):
    for signal in result["signals"]:
        j = axis.index(signal["symbol"])
        q = signal["quantity"]
        if q > 0:
            action = "增持" if held[j] else "买入"
        elif q < 0:
            action = "减持" if held[j] + q > 0 else "卖出"
        elif blocked or not signal["eligible"]:
            action = "禁止交易"
        else:
            action = "持有" if held[j] else "观望"
        allowed = bool(result["executable"] and q)
        signal.update(
            suggested_action=action,
            expected_cost_cents=estimate_cost(q, closes[j]),
            model_version=result["model_version"],
            risk_check="允许模拟" if allowed else "禁止交易" if blocked else "观察",
            executable=allowed,
            reason=result["reason"],
        )


def describe(predictions, axis, active=None, quantity=None, *, exposure=TARGET):
    rows = {p["symbol"]: p for p in predictions}
    if len(rows) != len(predictions) or set(rows) != set(axis[:-1]):
        raise ValueError("预测证券与账户不符")
    score = [rows[s]["ensemble"] for s in axis[:-1]]
    target = weights("ensemble", score, axis, active, target=exposure)
    signals = []
    for i, s in enumerate(axis[:-1]):
        p = rows[s]
        q = int(quantity[i]) if quantity is not None else 0
        signals.append(
            dict(
                id=p["id"],
                market=room_context.get().exchange,
                currency=room_context.get().currency,
                name=p.get("name"),
                decision=p["decision"],
                recorded_at=p.get("recorded_at"),
                as_of=p.get("as_of"),
                expires_at=p.get("expires_at"),
                model=p["model"],
                run_id=p["id"].split("-", 1)[0],
                horizon=p.get("horizon", HORIZON),
                expected_excess=p.get("h20_excess"),
                path_probabilities={k:p.get("h20_"+k) for k in ("up","flat","down")},
                disagreement=p.get("disagreement"),
                prediction_status=PREDICTION_STATES[int(p.get("h20_state",0))],
                extreme_probability=p.get("h20_extreme"),
                stop_probability=p.get("h20_stop"),
                liquidity_probability=p.get("h20_illiquid"),
                opportunity=p.get("opportunity"),
                return_interval=[p.get("h20_lower"),p.get("h20_upper")],
                interval_center=p.get("h20_return"),
                confidence=2 * abs(p["probability"] - 0.5),
                uncertainty=p.get("h20_uncertainty"),
                forecast_volatility=p.get("h20_volatility"),
                forecast_drawdown=p.get("h20_drawdown"),
                forecast_net=p.get("h20_net"),
                symbol=s,
                score=p["ensemble"],
                probability=p["probability"],
                expected_return=p["expected_return"],
                q10=p["q10"],
                eligible=bool(active is None or active[i]),
                target_weight=target[i] if target else None,
                action=("买入" if q > 0 else "卖出" if q < 0 else "持有")
                if quantity is not None
                else "观察",
                quantity=q,
            )
        )
    return sorted(signals, key=lambda r: -r["score"]), target


def decide(panel, state, book, forecasts, closes, next_day, entry, approved, timely,
           *, shadow_book=False):
    axis = state["axis"]
    active = panel["member"].iloc[-1, :-1].to_numpy() if "member" in panel else None
    exposure = min(state.get("target", TARGET), ACCOUNT_TARGET)
    signals, w = describe(forecasts, axis, active, exposure=exposure)
    day = state["day"]
    guard = monitor.forecast_risk(signals)
    if monitor.abnormal(
        panel,
        len(panel["close"]) - 1,
        "close",
        [*(active if active is not None else [True] * (len(axis) - 1)), True],
    ):
        guard = "行情异常，暂停新增模拟风险"
    result = dict(
        signals=signals,
        model_state=entry["state"],
        model_version=entry["version"],
        monthly=day[:7] != next_day[:7],
        due=next_day,
        executable=False,
        forecast_risk=guard,
    )
    if book.frozen_reason:
        result["reason"] = "账户已冻结 · " + book.frozen_reason
    elif not timely:
        result["reason"] = "无及时登记的增量行情，仅保留预测"
    elif entry["state"] != ("shadow" if shadow_book else "paper") or not approved:
        result["reason"] = "未通过模拟准入 · " + entry["reason"]
    elif not result["monthly"]:
        result["reason"] = "本交易日不调仓"
    elif guard:
        result["reason"] = guard
    elif w is None:
        result["reason"] = "有效成分不足"
    else:
        order = intent(
            w, book.qty, closes, state["nav"], LIMITS.single, bool(book.frozen_reason)
        )
        indexed = {p["symbol"]: p for p in forecasts}
        constrain_increases(order,[indexed[s].get("h20_state",0) for s in axis[:-1]])
        capacity = (
            np.floor(panel["volume"].iloc[-20:].mean().to_numpy() * ADV)
            .astype(int)
            .tolist()
        )
        if not order.rejected:
            if any(q and not v for q, v in zip(order.quantity, capacity, strict=True)):
                order.rejected = "成交容量不足"
            else:
                order.rejected = economic_veto(
                    order.quantity,
                    closes,
                    [indexed[s]["expected_return"] for s in axis[:-1]],
                )
        result["reason"] = order.rejected or order.restriction or "通过模拟风控"
        if not order.rejected:
            result["signals"], _ = describe(
                forecasts,
                axis,
                active,
                order.quantity,
                exposure=exposure,
            )
            result["executable"] = any(order.quantity)
            if result["executable"]:
                state["pending"] = dict(
                    order=asdict(order),
                    capacity=capacity,
                    decision=day,
                    due=next_day,
                    model_version=entry["version"],
                )
            else:
                result["reason"] = "已达目标仓位"
        result["decision"] = dict(
            weights=dict(zip(axis, w, strict=True)), reason=result["reason"]
        )
    annotate(
        result,
        axis,
        closes,
        book.qty,
        blocked=bool(
            guard
            or book.frozen_reason
            or not approved
            or not timely
            or (
                result["monthly"]
                and entry["state"] == "paper"
                and not result["executable"]
                and result["reason"] != "已达目标仓位"
            )
        ),
    )
    return result


def preview_only(record):
    """A target and its estimated costs can be inspected, never submitted directly."""
    reason = "仅发布信号，委托由授权的模拟账户执行"
    record.update(executable=False, reason=reason)
    for signal in record["signals"]:
        if signal.get("executable"):
            signal.update(executable=False, risk_check="仅供观察", reason=reason)


def latest(run):
    """The last replay signal is an explicit read-only preview, never an order."""
    from .registry import get
    from .data import reopen
    from . import forward, feeds

    entry = get(run)
    with jobs.connect() as db:
        from .trials import blinded
        if blinded(db,run):
            return dict(day=None,source="shadow",model_state=entry["state"],
                        reason="独立终检封存前隐藏预测与交易",signals=[],events=[],executable=False)
        report = jobs.sealed_report(run)
        row = jobs.sql(
            db,
            "SELECT body FROM paper_days WHERE run_id=? ORDER BY day DESC LIMIT 1",
            (run,),
        ).fetchone()
        if row:
            record = json.loads(row["body"])
            current = json.loads(
                jobs.sql(
                    db, "SELECT body FROM paper_accounts WHERE run_id=?", (run,)
                ).fetchone()["body"]
            )
            stop = forward.stop_status(db)
            expired = bool(
                record.get("due")
                and pd.Timestamp(forward.utc()) >= feeds.clock(record["day"])[1]
            )
            from . import runtime_daily
            active = bool(
                current["pending"]
                and current["pending"].get("account_grant")
                and current["pending"]["account_grant"] == runtime_daily.permit(db,run,entry["version"],stop)
                and record.get("executable")
                and record.get("pending") == current["pending"]
                and entry["state"] == "paper"
                and current["pending"].get("model_version") == entry["version"]
                and current["pending"].get("stop_version", 0) == stop["version"]
                and not current["ledger"]["frozen_reason"]
                and not stop["frozen"]
                and not expired
            )
            if not record.get("executable") and any(
                item.get("executable") for item in record.get("signals", [])
            ):
                preview_only(record)
            if record.get("executable") and not active:
                record["reason"] = (
                    "信号已过期，等待对应交易日对账"
                    if expired and current["pending"]
                    else "在途委托已取消 · "
                    + (current["ledger"]["frozen_reason"] or entry["reason"])
                )
                for signal in record["signals"]:
                    signal.update(
                        action="已过期" if expired else "已撤销",
                        quantity=0,
                        suggested_action="禁止交易",
                        executable=False,
                        reason=record["reason"],
                        expected_cost_cents=0,
                        risk_check="禁止交易",
                    )
            return dict(
                day=record["day"],
                source="forward" if record.get("prospective") else "catchup",
                model_state=entry["state"],
                reason=record.get("reason", "历史补录，不产生新订单"),
                signals=record.get("signals", []),
                events=record["events"],
                due=record.get("due"),
                executable=active,
                expired=expired,
                model_health=record.get("model_health"),
                forecast_risk=record.get("forecast_risk"),
            )
        day = report["snapshot"]["end"]
        rows = jobs.sql(
            db,
            "SELECT body FROM paper_forecasts WHERE run_id=? AND decision=? AND model='fold-4' ORDER BY symbol",
            (run, day),
        ).fetchall()
    if not rows:
        return dict(
            day=day,
            source="none",
            model_state=entry["state"],
            reason="尚未初始化",
            signals=[],
            events=[],
            executable=False,
        )
    axis = report["protocol"]["axis"]
    raw, _ = reopen(jobs.data_root(), report["snapshot"]["snapshot"])
    tail = raw.loc[raw.date == day].set_index("symbol").loc[axis[:-1]]
    active = tail.member.to_numpy() if "member" in tail else None
    signals, _ = describe(
        [json.loads(r["body"]) for r in rows],
        axis,
        active,
        exposure=report["protocol"].get("target_exposure", GROSS),
    )
    reason = "训练快照末日回放，仅供核对 · " + entry["reason"]
    annotate(
        dict(
            signals=signals,
            model_version=entry["version"],
            executable=False,
            reason=reason,
        ),
        axis,
        [0] * len(axis),
        [0] * len(axis),
        blocked=True,
    )
    expires = feeds.clock(day)[1].isoformat()
    for signal in signals:
        signal["expires_at"] = expires
    return dict(
        day=day,
        source="paper-replay",
        expired=True,
        model_state=entry["state"],
        reason=reason,
        signals=signals,
        events=[],
        executable=False,
    )
