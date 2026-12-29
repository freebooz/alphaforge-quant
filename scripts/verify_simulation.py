"""Offline, isolated, repeatable simulation run on a checksummed archive.
Run from repo root with python -m scripts.verify_simulation. Never writes to the source DB.
"""

import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace

import numpy as np
import pandas as pd

from afq import jobs, trials, dynamic_data as dd, resources, profit_policy
from afq.backtest_data import Config, forecast, AI, NAMES, rules
from afq.backtest_engine import signals, Account, NATIVE
from afq.data import reopen, sessions, save, utc, HORIZON
from afq.sim_engine import new_book, verify, millis, Engine, totals
from afq.sim_store import read, reconcile, guard, sql, save as commit

SID = "58b2f29606e84545b5ca"
STRATEGIES = ["cash", "spy", "ma", "multi", "ai", "adaptive", "blend"]


def inputs(source):
    raw, meta = reopen(source, SID)
    if not meta["point_in_time"] or not meta["source"].startswith("SP500-data"):
        raise ValueError("要求真实时点归档")
    axis = meta["axis"]
    dates = pd.DatetimeIndex(sorted(raw.date.unique()))
    hours = sessions(dates[0], dates[-1])
    if not dates.equals(hours.index) or trials.protected(meta["start"], meta["end"]):
        raise ValueError("交易日不全或触及保留窗口")

    def col(name):
        return raw.pivot(index="date", columns="symbol", values=name)[axis].to_numpy()

    visible = raw.groupby("date").available_at.max()
    if (visible > hours.close + pd.Timedelta(minutes=5)).any():
        raise ValueError("历史字段晚于虚拟决策时间")
    member = col("member").astype(bool)
    p = dd.Panel(
        dates,
        axis,
        member,
        np.ones_like(member),
        np.zeros_like(member),
        *(
            col(k).astype(float)
            for k in ("open", "close", "high", "low", "volume", "split", "dividend")
        ),
    )
    m = dd.samples(p)
    daily = (p.close + p.dividend) * p.split / np.roll(p.close, 1, axis=0) - 1
    daily[0] = 0
    idx = np.cumprod(1 + daily, axis=0)
    active = m.warm & p.member
    active[:, -1] = False
    return meta, SimpleNamespace(
        p=p,
        days=dates.strftime("%Y-%m-%d").tolist(),
        opens=hours.open.astype(str).tolist(),
        closes=(hours.close + pd.Timedelta(minutes=5)).astype(str).tolist(),
        x=m.x,
        y=m.y,
        adv=m.adv,
        valid=m.valid,
        opening=m.openable,
        eligible=active,
        ma=idx / dd._rolling(idx, 20) - 1,
        daily=daily,
    )


def actions(e, t, i):
    from afq.sim_actions import split, dividend
    from fractions import Fraction

    b = e.b
    for s in sorted(
        b["positions"].keys() | {o["symbol"] for o in b["orders"].values()}
    ):
        j = t.p.symbols.index(s)
        ratio = Fraction(float(t.p.split[i, j])).limit_denominator(100)
        if ratio != 1:
            split(e, s, ratio, f"{s}/{i}/split")
        if t.p.dividend[i, j]:
            dividend(e, s, float(t.p.dividend[i, j]), f"{s}/{i}/dividend")


def replay(t, c, name, targets, predictions, start, end, latency):
    e = new_book(
        "replay-" + name,
        NAMES[name],
        "replay",
        c.capital * 100,
        millis(t.opens[start]),
        strategy=name,
        fee=c.fee,
        slip=c.slippage + c.spread,
        stop=c.stop,
        trail=c.trail,
        take=c.take,
    )
    b = e.b
    b.update(snapshot=SID, strategy_version=rules.VERSION)
    axis = t.p.symbols
    revision = None
    returns = []
    for i in range(start, end):
        previous = totals(b)["nav"]
        e.advance(millis(t.opens[i]))
        actions(e, t, i)
        # An opening print has no known auction size. Capacity is an estimate from D-1.
        for phase in ("open", "close"):
            now = millis(t.opens[i] if phase == "open" else t.closes[i])
            e.advance(now)
            for j, s in enumerate(axis):
                if not t.valid[i, j]:
                    raise ValueError("不完整的验证快照")
                volume = int(t.adv[i - 1, j]) if phase == "open" else 0
                price = round(
                    float((t.p.opening if phase == "open" else t.p.close)[i, j]) * 100
                )
                tick = dict(
                    key=f"{i}-{j}-{phase}",
                    symbol=s,
                    phase=phase,
                    price=price,
                    at=now,
                    received=now,
                    volume=volume,
                    feed="replay",
                    volatility=float(t.x[i - 1, j, 3]),
                    mark_only=phase == "close",
                )
                st = time.perf_counter_ns()
                e.tick(tick)
                latency.append((time.perf_counter_ns() - st) / 1e6)
        nav = verify(b)["nav"]
        returns.append(nav / previous - 1)
        if i in targets and i < end - 1:
            weights, detail, key = targets[i]
            goal = weights[name]
            if name in AI:
                b["model"] = key
                _, mu, pr = predictions[i]
                for z, j in enumerate(np.flatnonzero(t.eligible[i])):
                    e.log(
                        "PREDICTION",
                        axis[j],
                        model=key,
                        probability=float(pr[z]),
                        expected=float(mu[z]),
                        horizon=HORIZON,
                        features=dict(
                            zip(dd.FEATURES, map(float, t.x[i, j]), strict=True)
                        ),
                        reference=b["quotes"][axis[j]]["price"],
                        selected=int(j) in goal,
                    )
            if name == "spy" and b["fills"]:
                goal = {
                    len(axis) - 1: b["positions"].get("SPY", {}).get("qty", 0)
                    * b["quotes"]["SPY"]["price"]
                    / nav
                }
            work = []
            for j, s in enumerate(axis):
                ref = b["quotes"][s]["price"]
                target = int(nav * goal.get(j, 0) / ref + 1e-8)
                held = b["positions"].get(s, {}).get("qty", 0)
                pending = sum(
                    o["left"] * (1 if o["buy"] else -1)
                    for o in b["orders"].values()
                    if o["symbol"] == s
                )
                qty = target - held - pending
                if name == "spy" and b["fills"] or pending:
                    qty = 0
                if qty > 0:
                    qty = min(qty, e.allowance(s, int(np.ceil(ref * 1.02))))
                signal = f"{name}-{i}-{s}"
                reason = NAMES[name] if qty else "持有或无可执行目标"
                if (
                    qty > 0
                    and name in ("ai", "adaptive")
                    and detail[j]["mu"] * qty * ref
                    <= 2 * (c.fee + qty * np.ceil(ref * b["slip"] / 10000))
                ):
                    qty = 0
                    reason = "预测收益不足以覆盖成本"
                e.log(
                    "DECISION",
                    s,
                    signal=signal,
                    model=b["model"],
                    target=target,
                    delta=qty,
                    reason=reason,
                    factors=detail.get(j),
                    pending=pending,
                    held=held,
                )
                if qty:
                    work.append((qty > 0, -goal.get(j, 0), s, qty, signal))
            for buy, _, s, qty, signal in sorted(work):
                e.place(s, buy, abs(qty), reason=NAMES[name], signal=signal, plan=True)
        if name in AI and i - HORIZON in predictions:
            k = i - HORIZON
            key, mu, pr = predictions[k]
            for z, j in enumerate(np.flatnonzero(t.eligible[k])):
                if np.isfinite(t.y[k, j]):
                    e.log(
                        "OUTCOME",
                        axis[j],
                        model=key,
                        decision=t.days[k],
                        prediction=float(mu[z]),
                        actual=float(t.y[k, j]),
                        probability=float(pr[z]),
                        selected=int(j) in targets[k][0][name],
                    )
        b["closing_bars"] = {
            s: [
                round(float(x[i, j]) * 100)
                for x in (t.p.opening, t.p.high, t.p.low, t.p.close)
            ]
            + [int(t.p.volume[i, j])]
            for j, s in enumerate(axis)
        }
        e.review()
        if (i - start + 1) % 21 == 0 or i == end - 1:
            with jobs.connect() as db:
                commit(db, e, revision)
            with jobs.connect() as db:
                row = sql(
                    db, "SELECT * FROM sim_accounts WHERE id=?", (b["id"],)
                ).fetchone()
                b = read(row)
                revision = row["revision"]
                reconcile(db, b)
            e = Engine(b)
    base_config = (
        c.model_copy(update=dict(stop=0, trail=0, take=0)) if name == "spy" else c
    )
    baseline = Account(t, base_config, name, "base").run(
        start, end, targets, lambda: None
    )
    e.log(
        "BACKTEST_COMPARISON",
        pnl=baseline.daily[-1][0] - b["initial"],
        delta=totals(b)["nav"] - baseline.daily[-1][0],
        strategy=name,
        fills=baseline.stats["fills"],
        cost=sum(baseline.cost.values()),
        start=t.days[start],
        end=t.days[end - 1],
        snapshot=SID,
    )
    with jobs.connect() as db:
        commit(db, e, revision)
        counts = {
            r["kind"]: r["n"]
            for r in sql(
                db,
                "SELECT kind,count(*) n FROM sim_events WHERE account=? GROUP BY kind",
                (b["id"],),
            )
        }
        checks = reconcile(db, b)
    return dict(
        strategy=name,
        model=b["model"],
        days=len(returns),
        net=checks["pnl"] / b["initial"],
        cash=b["cash"],
        fees=b["fees"],
        impact=b["impact"],
        slippage=b["slippage"],
        credit=b["credit"],
        realized=b["realized"],
        max_drawdown=b["drawdown"],
        counts=counts,
        restores=revision,
        history_pnl=baseline.daily[-1][0] - b["initial"],
        history_fills=baseline.stats["fills"],
        history_cost=sum(baseline.cost.values()),
        history_dd=baseline.drawdown,
        delta=checks["nav"] - baseline.daily[-1][0],
        drift=profit_policy.drift(returns),
        **checks,
    )


def run():
    guard()
    if os.getenv("AFQ_DB_HOST"):
        raise ValueError("只允许在隔离 SQLite 目录执行")
    start_wall = time.perf_counter()
    cpu = resources.cpu_seconds()
    meta, t = inputs(jobs.ROOT)
    folder = Path(tempfile.mkdtemp(prefix="paper-v4-", dir=jobs.BASE / ".dev"))
    print(folder, flush=True)
    jobs.ROOT = folder
    jobs.migrate()
    c = Config(
        strategies=STRATEGIES,
        top=4,
        step=21,
        test=126,
        gross=0.20,
        drawdown=0.10,
        stop=500,
        take=1000,
        trail=800,
        settlement="1",
    )
    end = len(t.days)
    start = end - 126
    folds, predictions = forecast(t, c, t.eligible, start, end)
    targets = signals(t, c, t.eligible, predictions, start, end)
    # Same target cap across the seven research sleeves, including the ETF.
    for weights, _, _ in targets.values():
        weights["spy"] = {j: 0.09 for j in weights["spy"]}
    rows = []
    latency = []
    for name in STRATEGIES:
        result = replay(t, c, name, targets, predictions, start, end, latency)
        rows.append(result)
        print(name, result["nav"], result["fills"], flush=True)
    with jobs.connect() as db:
        from json import loads

        outcomes = [
            loads(r["body"])
            for r in sql(
                db,
                "SELECT body FROM sim_events WHERE account='replay-ai' AND kind='OUTCOME'",
            )
        ]
        routing = {
            r["destination"]: r["n"]
            for r in sql(
                db,
                "SELECT destination,count(*) n FROM sim_feedback GROUP BY destination",
            )
        }

    def score(a):
        if not a:
            return None
        y = np.array([r["actual"] for r in a])
        mu = np.array([r["prediction"] for r in a])
        p = np.array([r["probability"] for r in a])
        return dict(
            n=len(a),
            hit=float(((p > 0.5) == (y > 0)).mean()),
            mae=float(abs(mu - y).mean()),
            actual=float(y.mean()),
            prediction=float(mu.mean()),
            brier=float(((p - (y > 0)) ** 2).mean()),
        )

    report = dict(
        created=utc(),
        snapshot=meta,
        forward_credit=0,
        mode="isolated_replay",
        config=c.model_dump(),
        start=t.days[start],
        end=t.days[-1],
        folds=folds,
        accounts=rows,
        feedback=routing,
        prediction=score(outcomes),
        unselected=score([v for v in outcomes if not v["selected"]]),
        wall_s=time.perf_counter() - start_wall,
        cpu_s=resources.elapsed_cpu(cpu),
        rss_mib=resources.resident_mb(),
        native_match=hasattr(NATIVE, "historical_match"),
        events=len(latency),
        engine_ms_p50_p95_p99=np.percentile(latency, [50, 95, 99]).tolist(),
    )
    save(folder / "evidence.json", report)
    print("Verified", folder, flush=True)


if __name__ == "__main__":
    run()
