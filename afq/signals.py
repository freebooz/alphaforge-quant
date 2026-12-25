"""Daily ranking, monthly targets and paper-only, fixed-quantity instructions."""

from dataclasses import asdict
import json
import numpy as np

from . import jobs
from .execution import intent
from .policy import ADV, SINGLE, TARGET, GROSS
from .research import weights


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


def decide(panel, state, book, forecasts, closes, next_day, entry, approved, timely):
    axis = state["axis"]
    active = panel["member"].iloc[-1, :-1].to_numpy() if "member" in panel else None
    signals, w = describe(forecasts, axis, active, exposure=state.get("target", TARGET))
    day = state["day"]
    result = dict(
        signals=signals,
        model_state=entry["state"],
        model_version=entry["version"],
        monthly=day[:7] != next_day[:7],
        due=next_day,
        executable=False,
    )
    if not timely:
        result["reason"] = "无及时登记的增量行情，仅保留预测"
    elif entry["state"] != "paper" or not approved:
        result["reason"] = "未通过模拟准入 · " + entry["reason"]
    elif not result["monthly"]:
        result["reason"] = "本交易日不调仓"
    elif w is None:
        result["reason"] = "有效成分不足"
    else:
        order = intent(
            w, book.qty, closes, state["nav"], SINGLE, bool(book.frozen_reason)
        )
        result["reason"] = order.rejected or order.restriction or "通过模拟风控"
        if not order.rejected:
            result["signals"], _ = describe(
                forecasts,
                axis,
                active,
                order.quantity,
                exposure=state.get("target", TARGET),
            )
            result["executable"] = any(order.quantity)
            if result["executable"]:
                capacity = (
                    np.floor(panel["volume"].iloc[-20:].mean().to_numpy() * ADV)
                    .astype(int)
                    .tolist()
                )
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
    return result


def latest(run):
    """The last replay signal is an explicit read-only preview, never an order."""
    from .registry import get
    from .data import reopen

    entry = get(run)
    report = jobs.sealed_report(run)
    with jobs.connect() as db:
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
            active = bool(
                current["pending"]
                and record.get("pending") == current["pending"]
                and entry["state"] == "paper"
            )
            if record.get("executable") and not active:
                record["reason"] = "在途委托已取消 · " + (
                    current["ledger"]["frozen_reason"] or entry["reason"]
                )
                for signal in record["signals"]:
                    signal.update(action="已撤销", quantity=0)
            return dict(
                day=record["day"],
                source="forward" if record.get("prospective") else "catchup",
                model_state=entry["state"],
                reason=record.get("reason", "历史补录，不产生新订单"),
                signals=record.get("signals", []),
                events=record["events"],
                due=record.get("due"),
                executable=active,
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
    raw, _ = reopen(jobs.ROOT, report["snapshot"]["snapshot"])
    tail = raw.loc[raw.date == day].set_index("symbol").loc[axis[:-1]]
    active = tail.member.to_numpy() if "member" in tail else None
    signals, _ = describe(
        [json.loads(r["body"]) for r in rows],
        axis,
        active,
        exposure=report["protocol"].get("target_exposure", GROSS),
    )
    return dict(
        day=day,
        source="paper-replay",
        model_state=entry["state"],
        reason="训练快照末日回放，仅供核对 · " + entry["reason"],
        signals=signals,
        events=[],
        executable=False,
    )
