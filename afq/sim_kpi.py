"""Read models for a single paper account. Amounts are integer US cents."""

from datetime import datetime
from functools import lru_cache
import time
from contextlib import contextmanager
import numpy as np
from . import forward, jobs, runtime_control, sim_monitor, sim_store, trading_control
from .data import utc, sessions
from .sim_engine import totals, runtime_state, freshness, date_at, calendar, NY
from .sim_insights import portfolio, percentiles
from .sim_kpi_events import cached, quality, ratio
from .strategy_risk import LIMITS, brake


@contextmanager
def account(uid):
    from .sim_api import snapshot_read
    from fastapi import HTTPException

    with jobs.connect() as db:
        snapshot_read(db)
        row = jobs.sql(db, "SELECT * FROM sim_accounts WHERE id=?", (uid,)).fetchone()
        if not row:
            raise HTTPException(404, "模拟账户不存在")
        b = sim_store.read(row)
        lock, journal = cached(str(jobs.ROOT), uid)
        with lock:
            try:
                journal.ingest(db, b)
            except Exception:
                journal.__init__()
                raise
            yield db, b, journal, row["revision"]


def market(b, now):
    if b["mode"] == "replay":
        return "历史回放"
    day = date_at(now)
    session, start, end = calendar(day)[0]
    if day != session:
        return "休市"
    return "盘前" if now < start else "盘后" if now >= end else "交易中"


def valid(b, q, now):
    return bool(
        q
        and not q.get("halted")
        and q.get("feed") not in (None, "daily", "delayed_sip")
        and q.get("price", 0) > 0
        and 0 <= now - q.get("at", 0) <= freshness(b)
    )


@lru_cache(maxsize=64)
def session_dates(start, end):
    return tuple(sessions(start, end).index.strftime("%Y-%m-%d"))


def contiguous(days):
    return bool(days) and tuple(x["day"] for x in days) == session_dates(
        days[0]["day"], days[-1]["day"]
    )


def comparison(days):
    if len(days) < 2 or any(
        not d.get("benchmark") or d["benchmark"] <= 0 for d in days
    ):
        return None
    if not contiguous(days):
        return None
    first, last = days[0], days[-1]
    return dict(
        start=first["day"],
        end=last["day"],
        samples=len(days),
        excess=(1 + last["net_return"]) / (1 + first["net_return"])
        - last["benchmark"] / first["benchmark"],
    )


def limits(b, t, hold):
    nav = t["nav"]
    daily = max(0, 1 - nav / b["prior"])
    total = t["market"] + hold["pending"]
    cap = nav * LIMITS.gross * b["scale"]
    cash = t["available"] / nav
    rules = [
        ("总仓位含挂买", total / nav, cap / nav),
        ("最大单股", hold["largest"], LIMITS.single),
        ("最大行业组", max(hold["sectors"].values(), default=0), LIMITS.sector),
        (
            "账户止损预算",
            (hold["stop_loss"] + hold["pending_loss"]) / nav,
            hold["budget"] / nav,
        ),
        ("今日亏损", daily, LIMITS.daily),
        ("本周亏损", max(0, 1 - nav / b["week"]), LIMITS.weekly),
        ("本月亏损", max(0, 1 - nav / b["month"]), LIMITS.monthly),
        ("回撤减仓线", t["current_dd"], LIMITS.reduce),
        ("回撤冻结线", t["current_dd"], LIMITS.freeze),
        ("连续亏损日", b["streak"], LIMITS.streak),
        ("持仓数量", len(b["positions"]), LIMITS.names),
        ("最低现金储备", cash, LIMITS.reserve),
    ]
    return [
        dict(
            label=k,
            value=v,
            limit=limit,
            percent=i not in (9, 10),
            use=(
                max(0, 1 - v) / (1 - limit) if k == "最低现金储备" else ratio(v, limit)
            ),
        )
        for i, (k, v, limit) in enumerate(rules)
    ]


def live(uid):
    with account(uid) as (db, b, h, revision):
        replay = b["mode"] == "replay"
        now = b["clock"] if replay else int(time.time() * 1000)
        t = totals(b)
        stop = forward.stop_status(db)
        control = runtime_control.read(db)
        enabled = runtime_control.permits(control, "simulation")
        permission = "OFF" if replay else trading_control.effective(db, b, stop)
        status = market(b, now)
        fault = jobs.sql(
            db, "SELECT reason FROM sim_faults WHERE account=?", (uid,)
        ).fetchone()
        stats = h.summary(b)
        diff = any(stats["checks"].values())
        hold = portfolio([], b, t)
        risk = limits(b, t, hold)
        reason, scale = brake(
            t["nav"], b["peak"], b["prior"], b["week"], b["month"], b["streak"]
        )
        current = runtime_state(b, now, fault=bool(fault or diff))
        quotes = b["quotes"]
        watched = (
            set(b["positions"])
            | set(b["watch"])
            | {o["symbol"] for o in b["orders"].values()}
        )
        fresh = {s for s, q in quotes.items() if valid(b, q, now)}
        missing = sorted(set(b["positions"]) - fresh)
        latest = max(
            (
                q["at"]
                for q in quotes.values()
                if q.get("feed") not in (None, "daily", "delayed_sip")
                and q["at"] <= now
            ),
            default=None,
        )
        unknown = jobs.sql(
            db,
            "SELECT count(*) n FROM sim_broker WHERE account=? AND status IN ('UNKNOWN','RECONCILING')",
            (uid,),
        ).fetchone()["n"]
        if fault or diff or unknown or current == "RECONCILING":
            level = "待对账"
        elif current == "ERROR":
            level = "时钟异常"
        elif stop["frozen"] and not replay or b["status"] == "EMERGENCY_STOP":
            level = "已冻结"
        elif scale == 0 or b["status"] == "RESTRICTED":
            level = "限制新增"
        elif (
            scale <= 0.5 or b["status"] == "REDUCE_ONLY" or permission == "REDUCE_ONLY"
        ):
            level = "仅减仓"
        elif status == "交易中" and (
            missing or current in {"WARMING_UP", "DEGRADED"} or b["day"] != date_at(now)
        ):
            level = "行情降级"
        elif scale < 1 or b["issues"] or any((v["use"] or 0) >= 0.8 for v in risk):
            level = "预警"
        else:
            level = "正常"
        aligned = [v for d, v in h.days.items() if d < b["day"]]
        previous = aligned[-1]["net_return"] if aligned else 0
        end = h.days.get(b["day"])
        quote = quotes.get("SPY")
        if end:
            aligned.append(end)
        elif (
            status == "交易中"
            and b["day"] == date_at(now)
            and "SPY" in fresh
            and not missing
        ):
            aligned.append(
                dict(day=b["day"], net_return=t["net_return"], benchmark=quote["price"])
            )
        else:
            aligned = []
        if status == "交易中" and (missing or b["day"] != date_at(now)):
            aligned = []
        stats.update(
            metrics=t,
            today_rate=(1 + t["net_return"]) / (1 + previous) - 1,
            comparison=comparison(aligned),
            limits=risk,
            weights=hold["weights"],
            sectors=hold["sectors"],
            largest=hold["largest"],
            top5=sum(sorted(hold["weights"].values(), reverse=True)[:5]),
            level=level,
            permission=permission,
            simulation=enabled,
            system=control["state"],
            stop=stop,
            reason=fault["reason"]
            if fault
            else "资金或持仓差异"
            if diff
            else "券商回执待核对"
            if unknown
            else "行情缺失、过期或账务日未推进"
            if level == "行情降级"
            else reason or b["reason"] or b["risk"],
            runtime=current,
            unknown=unknown,
            market=status,
            account=uid,
            revision=revision,
            asof=now,
            seq=b["seq"],
            day=b["day"],
            asof_day=date_at(now),
            latest=latest,
            stale=missing,
            ttl=freshness(b),
            latencies=percentiles(b.get("monitor", {}).get("latencies", [])),
            watched=len(watched),
            covered=len(watched & fresh),
            partial=sum(o["left"] < o["qty"] for o in b["orders"].values()),
            active=len(b["orders"]),
            max_dd=b["drawdown"],
            position_count=len(b["positions"]),
            single_limit=LIMITS.single,
            daily_limit=LIMITS.daily,
            drawdown_limit=LIMITS.freeze,
            daily_use=risk[4]["use"],
            position_limit=LIMITS.names,
            status=b["status"],
            last_review=b["last_review"],
            model=b["model"],
            version=b["version"],
            strategy=b["strategy"],
            last_decision=b["last_decision"],
            checked=b.get("checked"),
            mode=b["mode"],
            cash=b["cash"],
            frozen=b["frozen"],
            realized=b["realized"],
            credit=b["credit"],
            costs={k: b[k] for k in ("fees", "spread", "slippage", "impact")},
        )
        # Avoid shipping lots, raw market messages and AI context in the live channel.
        stats["positions"] = {
            s: {k: v for k, v in p.items() if k not in ("lots", "sold")}
            for s, p in b["positions"].items()
        }
        stats["quotes"] = {
            s: {
                k: q.get(k)
                for k in (
                    "price",
                    "at",
                    "feed",
                    "halted",
                    "bid",
                    "ask",
                    "volume",
                    "received",
                    "sip_size",
                    "sip_at",
                )
            }
            | dict(stale=s not in fresh)
            for s, q in quotes.items()
            if s in watched
        }
        stats["orders"] = b["orders"]
        stats["latest_mark"] = next(reversed(h.marks.values()), None)
        return stats


def provider_budget(db):
    from . import model_events

    stamp = utc()
    config, _, _ = model_events._config()
    row = jobs.sql(
        db,
        """SELECT count(*) AS n,coalesce(sum(r.cost),0) AS paid,
        coalesce(sum(CASE WHEN r.cost IS NULL THEN c.reserved ELSE 0 END),0) AS held
        FROM model_event_calls c LEFT JOIN model_event_results r ON r.call_id=c.id
        WHERE c.started>=?""",
        (stamp[:10],),
    ).fetchone()
    return dict(
        calls=row["n"],
        cost=row["paid"] / model_events.MICRO,
        held=row["held"] / model_events.MICRO,
        limit=config.day / model_events.MICRO if config else None,
    )


def history(uid, window, start=None, end=None):
    with account(uid) as (db, b, h, revision):
        rows = list(h.days.values())
        t = totals(b)
        if window == "today":
            rows = list(h.marks.values())
            for i, x in enumerate(rows):
                rows[i] = dict(
                    x, day=datetime.fromtimestamp(x["at"] / 1000, NY).strftime("%H:%M")
                )
        elif window == "custom":
            if not start or not end or start > end:
                raise ValueError("请指定有效的日期区间")
            rows = [d for d in rows if start <= d["day"] <= end]
        elif window == "year":
            rows = [d for d in rows if d["day"][:4] == b["day"][:4]]
        elif window != "all":
            rows = rows[-int(window) :]
        benchmark = (
            all(x.get("benchmark") for x in rows) and len(rows) >= 2
            if window == "today"
            else comparison(rows) is not None
        )
        if rows:
            base = 1 + rows[0]["net_return"]
            peak = base
            curve = []
            for row in rows:
                v = 1 + row["net_return"]
                peak = max(peak, v)
                index = (
                    row["benchmark"] / rows[0]["benchmark"] - 1 if benchmark else None
                )
                curve.append(
                    dict(
                        day=row["day"],
                        nav=row["nav"],
                        gain=v / base - 1,
                        profit=row["today"],
                        drawdown=1 - v / peak,
                        benchmark=index,
                        excess=v / base - 1 - index if index is not None else None,
                    )
                )
        else:
            curve = []
        keys = list(h.days)
        if b["day"] not in h.days:
            keys.append(b["day"])
        outcomes = {
            str(n): quality([x for d in keys[-n:] for x in h.results.get(d, [])])
            for n in (20, 60, 120)
        }
        stats = {}
        if len(rows) >= 21 and window != "today" and contiguous(rows):
            returns = np.diff([1 + x["net_return"] for x in rows]) / np.array(
                [1 + x["net_return"] for x in rows[:-1]]
            )
            vol = float(returns.std(ddof=1))
            stats.update(
                volatility=vol * np.sqrt(252),
                sharpe=ratio(float(returns.mean()) * np.sqrt(252), vol),
            )
            if benchmark:
                market_returns = np.diff([x["benchmark"] for x in rows]) / np.array(
                    [x["benchmark"] for x in rows[:-1]]
                )
                active = returns - market_returns
                te = float(active.std(ddof=1))
                beta = ratio(
                    float(np.cov(returns, market_returns)[0, 1]),
                    float(market_returns.var(ddof=1)),
                )
                stats.update(
                    tracking=te * np.sqrt(252),
                    ir=ratio(float(active.mean()) * np.sqrt(252), te),
                    beta=beta,
                    alpha=float((returns.mean() - beta * market_returns.mean()) * 252)
                    if beta is not None
                    else None,
                )
        process = sim_monitor.snapshot(jobs.ROOT)
        return dict(
            account=uid,
            revision=revision,
            seq=b["seq"],
            day=b["day"],
            performance=stats,
            provider=provider_budget(db),
            curve=curve,
            benchmark=benchmark,
            events=list(h.markers),
            quality=outcomes,
            uptime=process["uptime_s"],
            streams=process["streams"],
            queues={
                k: jobs.sql(db, q, args).fetchone()["n"]
                for k, q, args in (
                    ("incoming", "SELECT count(*) n FROM sim_inbox", ()),
                    ("invalid", "SELECT count(*) n FROM sim_invalid_batches", ()),
                    (
                        "recovery",
                        "SELECT count(*) n FROM sim_recovery WHERE account=?",
                        (uid,),
                    ),
                    (
                        "outbox",
                        "SELECT count(*) n FROM sim_outbox WHERE account=? AND published IS NULL",
                        (uid,),
                    ),
                )
            },
            portfolio=portfolio(list(h.prices), b, t),
        )
