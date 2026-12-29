"""Paired forward accounts. Each close commits orders before the next open."""

from __future__ import annotations

from dataclasses import asdict
import json

import numpy as np
import pandas as pd

from . import jobs, monitor, policy, profit_policy, trials
from .data import digest, HORIZON
from .execution import Ledger, intent
from .forward import update_book
from .research import weights, summarize
from .signals import ACCOUNT_TARGET, decide
from .strategy_risk import LIMITS
from .strategy_rules import encode
from .validation import risk_adjusted_band
from .validation_protocol import STAGES, LONG_TERM, binding


def _advance(name, prev, panel, forecasts, entry, due, terminal):
    axis = list(panel["close"].columns)
    day = str(panel["close"].index[-1].date())
    prices = np.rint(panel["close"].iloc[-1].to_numpy() * 100).astype(int).tolist()
    if prev:
        book = Ledger.restore(prev["ledger"])
        pending = prev["pending"]
        state = dict(prev["risk"])
        events = update_book(
            book,
            panel,
            len(panel["close"]) - 1,
            day,
            pending,
            axis,
            prior_nav=state["nav"],
        )
    else:
        book = Ledger(policy.CAPITAL, len(axis))
        state = dict(nav=policy.CAPITAL, peak=policy.CAPITAL)
        events = []
    breach = monitor.mark_to_market(state, book.nav(prices))
    if (
        breach
        or state["max_drawdown"] >= profit_policy.LIMIT
        or state["daily_return"] <= -LIMITS.daily
    ):
        book.freeze(breach or "影子账户触及独立回撤上限")
    for e in events:
        if e.get("quantity") and abs(e["quantity"]) > (
            panel["volume"][e["symbol"]].iloc[-1] * policy.ADV
        ):
            book.freeze("实际成交量不足以支持开盘参与率")
    if monitor.abnormal(
        panel, len(panel["close"]) - 1, "close", np.asarray(book.qty) > 0
    ):
        book.freeze("影子持仓行情异常")
    working = dict(state, axis=axis, day=day, pending=None, target=ACCOUNT_TARGET)
    reason = "观察窗口最后一日" if terminal else "本交易日不调仓"
    if not terminal and name == "ensemble":
        decision = decide(
            panel,
            working,
            book,
            forecasts,
            prices,
            due,
            entry,
            True,
            True,
            shadow_book=True,
        )
        reason = decision["reason"]
    elif not terminal and day[:7] != due[:7] and not book.frozen_reason:
        active = panel["member"].iloc[-1, :-1].to_numpy() if "member" in panel else None
        w = weights("equal", None, axis, active, target=ACCOUNT_TARGET)
        reason = "有效成分不足"
        if w:
            order = intent(w, book.qty, prices, state["nav"], LIMITS.single)
            capacity = np.floor(
                panel["volume"].iloc[-20:].mean().to_numpy() * policy.ADV
            )
            reason = order.rejected or "等权月末调仓"
            if not order.rejected and any(order.quantity):
                working["pending"] = dict(
                    order=asdict(order),
                    capacity=capacity.astype(int).tolist(),
                    decision=day,
                    due=due,
                    model_version=entry["version"],
                )
    return dict(
        risk=state,
        ledger=book.dump(),
        pending=working["pending"],
        events=events,
        reason=book.frozen_reason or reason,
    )


def step(previous, panel, predictions, entry, due, terminal, bound):
    day = str(panel["close"].index[-1].date())
    if (
        entry["state"] != "shadow"
        or not predictions
        or due <= day
        or any(
            p["decision"] != day
            or p.get("environment") in {"late-replay", "archive-replay"}
            or not pd.Timestamp(p["as_of"])
            <= pd.Timestamp(p["recorded_at"])
            < pd.Timestamp(p["expires_at"])
            for p in predictions
        )
    ):
        raise ValueError("影子账户只能使用开盘前冻结的当日预测")
    if previous and (previous["due"] != day or previous["binding"] != bound):
        raise ValueError("影子账户缺日或验证版本变化")
    ordered = sorted(predictions, key=lambda p: p["symbol"])
    return dict(
        environment="REALTIME_SHADOW",
        binding=bound,
        day=day,
        due=due,
        snapshot=ordered[0]["snapshot"],
        forecasts=digest(encode(ordered).encode()),
        **{
            k: _advance(
                k,
                previous[k] if previous else None,
                panel,
                ordered,
                entry,
                due,
                terminal,
            )
            for k in ("ensemble", "equal")
        },
    )


def append(db, run, report, entry, panel, predictions, today, count):
    slots = trials.reserved_dates(db, run, for_record=True)
    if (
        not 1 <= count <= len(slots)
        or slots[count - 1] != today["day"]
        or not (
            today["qualified"]
            and today["prospective"]
            and today["timely"]
            and not today.get("archive")
            and today["reconciled"]
        )
    ):
        raise ValueError("不能补录、跳日或在终检封存后写入影子成交")
    plan = jobs.sql(
        db, "SELECT policy FROM forward_plans WHERE run_id=?", (run,)
    ).fetchone()
    bound = json.loads(plan["policy"]).get("binding")
    if bound and bound != binding(db, run, entry["version"], report):
        raise ValueError("影子运行与登记候选不符")
    day = today["day"]
    if (
        day != str(panel["close"].index[-1].date())
        or today["model_version"] != entry["version"]
        or (bound and bound["axis"] != list(panel["close"].columns))
        or any(p["recorded_at"] != today["recorded_at"] for p in predictions)
        or len({p["snapshot"] for p in predictions}) != 1
    ):
        raise ValueError("影子预测时间、交易日、行情快照或版本不一致")
    prior = jobs.sql(
        db,
        """SELECT * FROM validation_shadow WHERE run_id=?
                        ORDER BY day DESC LIMIT 1""",
        (run,),
    ).fetchone()
    if (count == 1) != (prior is None) or (
        prior
        and (
            prior["day"] != slots[count - 2]
            or prior["seal"] != digest((prior["previous"] + prior["body"]).encode())
        )
    ):
        raise ValueError("独立影子账本链不连续")
    previous = prior["seal"] if prior else digest(encode([run, bound]).encode())
    result = step(
        json.loads(prior["body"]) if prior else None,
        panel,
        predictions,
        entry,
        today["due"],
        count == len(slots),
        bound,
    )
    body = encode(result)
    seal = digest((previous + body).encode())
    jobs.sql(
        db,
        "INSERT INTO validation_shadow VALUES(?,?,?,?,?,?)",
        (run, today["day"], result["snapshot"], previous, seal, body),
    )
    if count in STAGES:
        frozen = any(
            result[k]["ledger"]["frozen_reason"] for k in ("ensemble", "equal")
        )
        jobs.sql(
            db,
            "INSERT INTO validation_reviews VALUES(?,?,?,?,?,?)",
            (
                run,
                today["day"],
                "REALTIME_SHADOW",
                "SUSPENDED" if frozen else "INSUFFICIENT_EVIDENCE",
                encode(dict(sessions=count, seal=seal)),
                today["recorded_at"],
            ),
        )


def verify(run, report, panel, days, forecasts, plan):
    """Recreate every order from its prefix. Compare receipts before scoring any return."""
    bound = json.loads(plan["policy"]).get("binding")
    if not bound or len(days) != LONG_TERM:
        return dict(passed=False, reason="缺少长期冻结协议，不得用回放代替影子账本")
    with jobs.connect() as db:
        if not bound["seal"] or binding(db, run, bound["version"], report) != bound:
            raise ValueError("终检版本与注册时不符")
        rows = jobs.sql(
            db,
            """SELECT s.*,d.body AS paper FROM validation_shadow s
            JOIN paper_days d ON d.run_id=s.run_id AND d.day=s.day
            WHERE s.run_id=? ORDER BY s.day""",
            (run,),
        ).fetchall()
    if len(rows) != len(days):
        return dict(passed=False, reason="未逐日封存同版本影子账户")
    entry = dict(state="shadow", version=bound["version"], reason="")
    previous = None
    head = digest(encode([run, bound]).encode())
    nav = {k: [] for k in ("ensemble", "equal")}
    events = {k: [] for k in nav}
    periods, last = 0, -HORIZON
    times = panel["close"].index[-len(days) :]
    from .data import sessions

    cal = sessions(times[0], times[-1] + pd.Timedelta(days=14))
    for i, (row, (day, sid, recorded)) in enumerate(zip(rows, days, strict=True)):
        paper = json.loads(row["paper"])
        if (
            row["day"] != day
            or row["snapshot"] != sid
            or head != row["previous"]
            or paper["model_version"] != bound["version"]
            or paper["due"] != str(cal.index[i + 1].date())
            or any(
                pd.Timestamp(p["expires_at"]) != cal.open.iloc[i + 1]
                or p["recorded_at"] != recorded
                for p in forecasts[day]
            )
        ):
            raise ValueError(day + " · 影子预测登记或账户时序错误")
        prefix = {k: v.loc[: times[i]] for k, v in panel.items()}
        previous = step(
            previous,
            prefix,
            forecasts[day],
            entry,
            paper["due"],
            i == len(days) - 1,
            bound,
        )
        head = digest((head + encode(previous)).encode())
        if head != row["seal"] or row["body"] != encode(previous):
            raise ValueError(day + " · 独立影子委托、成交或余额与当日封存不符")
        for k in nav:
            account = previous[k]
            nav[k].append(account["risk"]["nav"])
            events[k].extend(account["events"])
        if (
            i - last >= HORIZON
            and i + HORIZON <= len(days)
            and any(e.get("quantity") for e in previous["ensemble"]["events"])
        ):
            periods += 1
            last = i
    metrics = {
        k: summarize(nav[k], times, events[k], previous[k]["ledger"]["dividends"])
        for k in nav
    }
    interval = risk_adjusted_band(nav["ensemble"], nav["equal"])
    cost = report["protocol"].get("annual_cost_usd")
    drag = cost * 100 / policy.CAPITAL if cost is not None else None
    m = metrics["ensemble"]
    minimum = report["protocol"]["trial"]["spec"]["independent_validation"][
        "minimum_excess"
    ]
    passed = bool(
        minimum is not None
        and drag is not None
        and m["net_return"] > drag
        and interval["low"] > drag + minimum
        and periods >= policy.MIN_PERIODS
        and (m["sharpe"] or 0) >= profit_policy.RULES["sharpe"]
        and (m["calmar"] or 0) >= profit_policy.RULES["calmar"]
        and all(
            metrics[k]["trades"]
            and not previous[k]["ledger"]["frozen_reason"]
            and metrics[k]["max_drawdown"] < profit_policy.LIMIT
            for k in nav
        )
    )
    return dict(
        passed=passed,
        sessions=len(days),
        head=head,
        binding=bound,
        minimum_excess=minimum,
        environment="REALTIME_SHADOW",
        periods=periods,
        interval=interval,
        after_operations=m["net_return"] - drag if drag is not None else None,
        **metrics,
    )
