"""Independent event comparison ledgers. No broker or account write access."""

from .rooms import current as room_context
from dataclasses import asdict
import json
from datetime import timedelta
import numpy as np
import pandas as pd

from . import (
    center_rights,
    data,
    jobs,
    model_event_eval as study,
    model_events as events,
    monitor,
)
from .execution import Ledger, intent
from .forward import update_book
from .policy import ADV, CAPITAL, SINGLE, TARGET, TOP_K, FORWARD_MIN
from .signals import economic_veto


def step(previous, panel, forecasts, day, due, stop):
    """Process yesterday's locked quantities before inspecting today's signals."""
    index = panel["close"].index
    axis = panel["close"].columns.tolist()
    if (
        len(index) < 20
        or str(index[-1].date()) != day
        or (
            previous
            and (
                previous["day"] != str(index[-2].date())
                or previous["axis"] != axis
                or previous["due"] != day
            )
        )
    ):
        raise ValueError("对照账本交易日或证券轴不连续")
    prices = np.rint(panel["close"].iloc[-1].to_numpy() * 100).astype(int).tolist()
    capacity = (
        np.floor(panel["volume"].iloc[-20:].mean().to_numpy() * ADV)
        .astype(int)
        .tolist()
    )
    members = panel["member"].iloc[-1] if "member" in panel else None
    pool = [
        s
        for s in axis[:-1]
        if s in forecasts
        and (members is None or members[s])
        and forecasts[s].get("eligible", False)
        and all(forecasts[s].get(g) for g in "ABC")
    ]
    for s in pool:
        for g in "ABC":
            prob, edge = forecasts[s][g]
            if not np.isfinite([prob, edge]).all() or not 0 <= prob <= 1:
                raise ValueError("对照预测不完整")
    abnormal = monitor.abnormal(
        panel, len(index) - 1, "close", [s in pool or s == room_context.get().benchmark for s in axis]
    )
    result = dict(
        day=day,
        due=due,
        axis=axis,
        paired=pool,
        groups={},
        stop_version=stop["version"],
    )
    for group in "ABC":
        old = previous["groups"][group] if previous else None
        book = Ledger.restore(old["ledger"]) if old else Ledger(CAPITAL, len(axis))
        state = (
            dict(old["state"])
            if old
            else dict(
                nav=CAPITAL,
                peak=CAPITAL,
                loss_streak=0,
                max_drawdown=0.0,
                impact=0,
                trades=0,
                peak_exposure=0.0,
                exposure_sum=0.0,
            )
        )
        if stop["frozen"] or (previous and previous["stop_version"] != stop["version"]):
            book.freeze("全局模拟风险控制")
        fills = (
            update_book(
                book,
                panel,
                len(index) - 1,
                day,
                old["pending"],
                axis,
                prior_nav=state["nav"],
            )
            if old
            else []
        )
        state["impact"] += sum(e.get("impact_cents", 0) for e in fills)
        state["trades"] += sum(bool(e.get("quantity")) for e in fills)
        nav = book.nav(prices)
        breach = monitor.mark_to_market(state, nav)
        if breach or monitor.abnormal(
            panel, len(index) - 1, "close", np.asarray(book.qty) > 0
        ):
            book.freeze(breach or "持仓行情异常")
        exposure = float(np.dot(prices, book.qty) / nav)
        state["peak_exposure"] = max(state["peak_exposure"], exposure)
        state["exposure_sum"] += exposure
        pending = None
        if due[:7] != day[:7] and pool and not abnormal and not book.frozen_reason:
            candidates = [
                s
                for s in pool
                if forecasts[s][group][0] > 0.5
                and forecasts[s][group][1] > 0
                and (group == "B" or forecasts[s].get("local_state") == 0)
            ]
            picks = sorted(candidates, key=lambda s: (-forecasts[s][group][1], s))[
                :TOP_K
            ]
            target = [TARGET / TOP_K if s in picks else 0.0 for s in axis]
            order = intent(target, book.qty, prices, nav, SINGLE)
            expected = [forecasts[s][group][1] if s in pool else 0.0 for s in axis[:-1]]
            if not order.rejected and economic_veto(order.quantity, prices, expected):
                order.quantity = [min(0, q) for q in order.quantity]
                order.restriction = "增量不足以覆盖交易成本"
            if not order.rejected and any(order.quantity):
                pending = dict(
                    order=asdict(order), capacity=capacity, decision=day, due=due
                )
        result["groups"][group] = dict(
            state=state, ledger=book.dump(), fills=fills, pending=pending
        )
    return result


def history(db, cohort):
    last = None
    count = 0
    for row in jobs.sql(
        db, "SELECT * FROM model_shadow_books WHERE cohort=? ORDER BY day", (cohort,)
    ):
        if data.digest(row["body"].encode()) != row["sha"]:
            raise ValueError("对照账本校验失败")
        item = json.loads(row["body"])
        if (
            item["parent"] != (last["sha"] if last else None)
            or item["day"] != row["day"]
            or item["cohort"] != cohort
            or item["frozen"] != row["frozen"]
            or not item["registered"]
            <= events._time(row["frozen"]).timestamp() * 1000
            < item["expires"]
            or last
            and last["due"] != item["day"]
        ):
            raise ValueError("对照账本记录不连续")
        item["sha"] = row["sha"]
        last = item
        count += 1
    return count, last


def advance(db, cfg):
    now = events._time(events.utc())
    pending = jobs.sql(
        db,
        """SELECT DISTINCT t.cohort,p.decision FROM model_event_trials t
        JOIN paper_forecasts p ON p.id=t.forecast_id
        LEFT JOIN model_shadow_books b ON b.day=p.decision AND b.cohort=t.cohort
        WHERE p.decision>=? AND b.day IS NULL ORDER BY p.decision""",
        ((now - timedelta(days=7)).date().isoformat(),),
    ).fetchall()
    if not pending:
        return
    sources = study._sources()
    forecasts = study._forecasts(db, now)
    for row in pending:
        cohort, day = row["cohort"], row["decision"]
        candidates = {
            pid: p
            for pid, p in forecasts.items()
            if pid[33:43] == day
            and study._cohort(p, cfg) == cohort
            and p["registered"] <= now.timestamp() * 1000 < p["expires"]
        }
        if not candidates:
            continue
        rows = [
            r for r in study._read(db, forecasts, cohort, sources) if r["day"] == day
        ]
        if (
            set(candidates) != {r["forecast_id"] for r in rows}
            or len({r["snapshot"] for r in rows}) != 1
        ):
            raise ValueError("对照预测缺少同一决策日的完整输入")
        _, prior = history(db, cohort)
        if not prior and not any(r["B"] and r["C"] for r in rows):
            continue
        sid = rows[0]["snapshot"]
        bars, meta = data.reopen(jobs.data_root(), sid)
        center_rights.snapshot(meta, "paper", "risk", "validation", "automated")
        if prior and (meta.get("feed") or {}).get("parent") != prior["snapshot"]:
            raise ValueError("对照快照与已冻结账本不匹配")
        chosen = {}
        for rec in rows:
            pid = rec["forecast_id"]
            raw = jobs.sql(
                db, "SELECT body FROM paper_forecasts WHERE id=?", (pid,)
            ).fetchone()
            local = json.loads(raw["body"])
            if rec["call_id"]:
                provider = jobs.sql(
                    db,
                    "SELECT provider FROM model_event_calls WHERE id=?",
                    (rec["call_id"],),
                ).fetchone()
                center_rights.require([provider["provider"]], "paper", "risk")
            chosen[local["symbol"]] = dict(
                rec,
                eligible=local.get("eligible", False),
                local_state=local.get("h20_state", 0),
            )
        panel = data.features(bars)[0]
        stop = jobs.sql(
            db, "SELECT version,frozen FROM paper_stop WHERE id=1"
        ).fetchone()
        due = str(
            data.sessions(day, pd.Timestamp(day) + pd.Timedelta(days=15))
            .index[1]
            .date()
        )
        item = step(prior, panel, chosen, day, due, stop)
        frozen = events.utc()
        expiry = min(p["expires"] for p in candidates.values())
        if events._time(frozen).timestamp() * 1000 >= expiry:
            raise ValueError("超过对照委托冻结截止时间")
        item.update(
            cohort=cohort,
            snapshot=sid,
            frozen=frozen,
            ids=sorted(candidates),
            registered=max(p["registered"] for p in candidates.values()),
            expires=expiry,
            parent=prior["sha"] if prior else None,
        )
        body = events._json(item)
        jobs.sql(
            db,
            """INSERT INTO model_shadow_books VALUES(?,?,?,?,?)
                     ON CONFLICT(cohort,day) DO NOTHING""",
            (cohort, day, frozen, body, data.digest(body.encode())),
        )


def measure(db, result, rows):
    count, last = history(db, result["cohort"])
    if not last:
        return
    if set(last["ids"]) != {r["forecast_id"] for r in rows if r["day"] == last["day"]}:
        raise ValueError("对照账本预测引用缺失")
    result.update(ledger_days=count, ledger_day=last["day"], ledger_sha=last["sha"])
    groups = result["groups"]
    valid = True
    for group, v in last["groups"].items():
        state = v["state"]
        book = Ledger.restore(v["ledger"])
        groups[group].update(
            paper_return=state["nav"] / CAPITAL - 1,
            transaction_cost=(book.fees + state["impact"]) / 100,
            max_drawdown=state["max_drawdown"],
            trades=state["trades"],
            max_exposure=state["peak_exposure"],
            mean_exposure=state["exposure_sum"] / count,
            frozen=bool(book.frozen_reason),
        )
        valid = valid and not book.frozen_reason and state["trades"] > 0
    a, c = groups["A"], groups["C"]
    paid = result["incremental_cost_usd"]
    result.update(
        reason="同条件影子账本已对账，仍需独立准入，保留本地模型", state="SHADOW"
    )
    if valid and paid is not None and result["samples"]:
        net = c["paper_return"] - a["paper_return"] - paid * 100 / CAPITAL
        result.update(
            incremental_return=net,
            improved=bool(
                min(count, result.get("days", 0)) >= FORWARD_MIN
                and net > 0
                and c["brier"] < a["brier"]
                and c["mean_exposure"] <= a["mean_exposure"]
                and c["max_exposure"] <= a["max_exposure"]
                and c["max_drawdown"] <= a["max_drawdown"]
            ),
        )
