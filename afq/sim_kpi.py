"""Read models for a single paper account. Amounts are integer US cents."""

from .rooms import current as room_context
import time
from contextlib import contextmanager
from . import forward, jobs, runtime_control, sim_monitor, sim_store, trading_control
from .data import utc
from .sim_engine import totals, runtime_state, freshness, date_at, calendar, millis
from .sim_insights import portfolio, percentiles
from .sim_kpi_events import cached, ratio
from .sim_kpi_analytics import (
    comparison as comparison,
    attribution,
    choose,
    curve_data,
    trading_summary,
)
from .sim_kpi_evidence import evaluation, reference
from .strategy_risk import LIMITS, brake, DRAWDOWN_WARNING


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
        lock, journal = cached(str(jobs.data_root()), uid)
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


def limits(b, t, hold, hits=None):
    nav = t["nav"]
    daily = max(0, 1 - nav / b["prior"])
    total = t["market"] + hold["pending"]
    cap = nav * LIMITS.gross * b["scale"]
    cash = t["available"] / nav
    rules = [
        ("gross", "总仓位含挂买", total / nav, cap / nav),
        ("single", "最大单股", hold["largest"], LIMITS.single),
        (
            "sector",
            "最大行业组",
            max(hold["sectors"].values(), default=0),
            LIMITS.sector,
        ),
        (
            "stop",
            "账户止损预算",
            (hold["stop_loss"] + hold["pending_loss"]) / nav,
            hold["budget"] / nav,
        ),
        ("daily", "今日亏损", daily, LIMITS.daily),
        ("weekly", "本周亏损", max(0, 1 - nav / b["week"]), LIMITS.weekly),
        ("monthly", "本月亏损", max(0, 1 - nav / b["month"]), LIMITS.monthly),
        ("reduce", "回撤减仓线", t["current_dd"], LIMITS.reduce),
        ("freeze", "回撤冻结线", t["current_dd"], LIMITS.freeze),
        ("streak", "连续亏损日", b["streak"], LIMITS.streak),
        ("names", "持仓数量", len(b["positions"]), LIMITS.names),
        ("reserve", "最低现金储备", cash, LIMITS.reserve),
        ("warning", "回撤预警线", t["current_dd"], DRAWDOWN_WARNING),
    ]
    items = []
    for code, label, value, limit in rules:
        minimum = code == "reserve"
        remaining = value - limit if minimum else limit - value
        use = max(0, 1 - value) / (1 - limit) if minimum else ratio(value, limit)
        level = (
            "超限"
            if remaining < -1e-10
            else "达限"
            if abs(remaining) < 1e-10
            else "预警"
            if (use or 0) >= 0.8
            else "关注"
            if (use or 0) >= 0.6
            else "正常"
        )
        items.append(
            dict(
                code=code,
                label=label,
                value=value,
                limit=limit,
                percent=code not in ("streak", "names"),
                use=use,
                remaining=remaining,
                minimum=minimum,
                level=level,
                triggered=(hits or {}).get(code),
            )
        )
    return items


def live(uid):
    with account(uid) as (db, b, h, revision):
        replay = b["mode"] == "replay"
        now = b["clock"] if replay else int(time.time() * 1000)
        t = totals(b)
        stop = forward.stop_status(db)
        control = runtime_control.read(db)
        enabled = runtime_control.permits(control, "simulation")
        permission = "OFF" if replay else trading_control.effective(db, b, stop)
        blocked = sim_store.admission(db, b)
        status = market(b, now)
        fault = jobs.sql(
            db, "SELECT reason FROM sim_faults WHERE account=?", (uid,)
        ).fetchone()
        stats = h.summary(b)
        diff = any(stats["checks"].values())
        hold = portfolio([], b, t)
        risk = limits(b, t, hold, h.rule_hits)
        risk_map = {x["code"]: x for x in risk}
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
        # Calendar alignment only changes at day rollover or a committed close.
        day = b["day"]
        if h.benchmark_cache is None or h.benchmark_cache[0] != day:
            closed = [v for d, v in h.days.items() if d < day]
            previous = closed[-1]["net_return"] if closed else 0
            end = h.days.get(day) or dict(day=day, net_return=0, benchmark=1)
            base = comparison([*closed, end])
            h.benchmark_cache = (day, previous, base, closed[0] if closed else None)
        _, previous, base, first = h.benchmark_cache
        aligned = base if day in h.days else None
        if status == "交易中":
            if missing or day != date_at(now):
                aligned = None
            elif base and day not in h.days and room_context.get().benchmark in fresh:
                aligned = dict(
                    base,
                    excess=(1 + t["net_return"]) / (1 + first["net_return"])
                    - quotes[room_context.get().benchmark]["price"] / first["benchmark"],
                )
        held = set(b["positions"])
        signals = {}
        for symbol, v in b["signals"].items():
            ctx = v.get("context") or {}
            if (
                ctx.get("model", b["model"]) != b["model"]
                or ctx.get("version", b["version"]) != b["version"]
            ):
                continue
            valid_until = millis(v["expires_at"]) if v.get("expires_at") else 0
            signals[symbol] = {
                k: v.get(k)
                for k in (
                    "id",
                    "delta",
                    "reason",
                    "approved",
                    "accepted",
                    "expires_at",
                    "probability",
                    "expected_return",
                    "prediction_status",
                    "order_id",
                )
            }
            signals[symbol].update(
                seq=(h.signals.get(v.get("id")) or {}).get("seq"),
                target=(ctx.get("position") or {}).get("target_qty"),
                valid=valid_until > now
                and v.get("prediction_status", "可用") == "可用",
            )
        series = attribution(b, t, h)
        if (
            diff
            or unknown
            or fault
            or current in ("ERROR", "RECONCILING", "STOPPED")
            or not enabled
            or b["status"] in ("PAUSED", "ARCHIVED", "EMERGENCY_STOP")
        ):
            permission = "OFF"
        elif permission == "PAPER_ENABLED" and (
            blocked
            or scale <= 0.5
            or b["issues"]
            or level == "行情降级"
            or missing
            and not replay
        ):
            permission = "REDUCE_ONLY"
        stats.update(
            metrics=t,
            signals=signals,
            prediction_coverage=ratio(
                sum(
                    s in watched and v["valid"] and v.get("probability") is not None
                    for s, v in signals.items()
                ),
                len(watched),
            ),
            attribution=series,
            capital=b["capital"],
            initial=b["initial"],
            net_deposits=b["deposit"] - b["withdrawal"],
            remaining_daily=max(
                0, round(b["prior"] * LIMITS.daily) - max(0, -t["today"])
            ),
            daily_amount=round(b["prior"] * LIMITS.daily),
            blocked=blocked,
            gap10=hold["gap10"],
            stop_loss=hold["stop_loss"],
            pending_loss=hold["pending_loss"],
            pending_buy=hold["pending"],
            drawdown_room=max(
                0,
                (LIMITS.reduce if t["current_dd"] < LIMITS.reduce else LIMITS.freeze)
                - t["current_dd"],
            ),
            covered_positions=len(held & fresh),
            streak=h.totals["streak"],
            today_rate=(1 + t["net_return"]) / (1 + previous) - 1,
            comparison=aligned,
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
            daily_use=risk_map["daily"]["use"],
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
        stats["recent"] = [
            x
            for x in stats["recent"]
            if x.get("model") in (None, b["model"])
            and x.get("version") in (None, b["version"])
        ]
        stats["orders"] = b["orders"]
        stats["latest_mark"] = next(reversed(h.marks.values()), None)
        return stats


def provider_budget(db):
    from . import model_events

    stamp = utc()
    config, _, _ = model_events._config()
    row = jobs.sql(
        db,
        """SELECT count(*) AS n,coalesce(sum(r.cost),0) AS paid,coalesce(sum(CASE WHEN r.state NOT IN ('COMPLETED','INSUFFICIENT') THEN 1 ELSE 0 END),0) AS failures,
        coalesce(sum(CASE WHEN r.cost IS NULL THEN c.reserved ELSE 0 END),0) AS held
        FROM model_event_calls c LEFT JOIN model_event_results r ON r.call_id=c.id
        WHERE c.started>=?""",
        (stamp[:10],),
    ).fetchone()
    return dict(
        calls=row["n"],
        failures=row["failures"],
        remaining=max(0, config.day - row["paid"] - row["held"]) / model_events.MICRO
        if config
        else None,
        cost=row["paid"] / model_events.MICRO,
        held=row["held"] / model_events.MICRO,
        limit=config.day / model_events.MICRO if config else None,
    )


def history(
    uid, window, start=None, end=None, quality_window="20", period="all", compare=False
):
    with account(uid) as (db, b, h, revision):
        t = totals(b)
        data = curve_data(b, h, window, start, end)
        if compare and window != "today":
            data["reference"] = reference(db, b, h, *choose(b, h, window, start, end))
        n = None if period == "all" else int(period)
        trades = trading_summary(h, b, n)
        if period == window:
            summary = data
        else:
            summary = curve_data(b, h, period)
        trades.update(
            samples=summary["samples"],
            sharpe=summary["performance"].get("sharpe"),
            excess=summary["performance"].get("excess"),
            asof=summary["asof"],
        )
        return dict(
            account=uid,
            revision=revision,
            seq=b["seq"],
            day=b["day"],
            model=b["model"],
            version=b["version"],
            generated=int(time.time() * 1000),
            trades=trades,
            **data,
            **evaluation(db, b, h, quality_window),
            portfolio=portfolio(list(h.prices), b, t),
            **health_data(db, uid),
        )


def health(uid):
    with jobs.connect() as db:
        from .sim_api import snapshot_read
        from fastapi import HTTPException

        snapshot_read(db)
        row = jobs.sql(
            db, "SELECT revision FROM sim_accounts WHERE id=?", (uid,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "模拟账户不存在")
        return dict(
            account=uid,
            revision=row["revision"],
            generated=int(time.time() * 1000),
            **health_data(db, uid),
        )


def health_data(db, uid):
    state = jobs.sql(
        db,
        "SELECT paused,heartbeat,bridge,next_wake,reason FROM automation_state WHERE id=1",
    ).fetchone()
    tasks = [
        dict(r)
        for r in jobs.sql(
            db,
            """SELECT owner,kind,status,reason,due,updated_at,attempts FROM automation_tasks
                WHERE status IN ('RUNNING','EVALUATING','CANDIDATE_READY','PENDING','READY','WAITING_FOR_BUDGET','WAITING_FOR_RESOURCE','WAITING_FOR_AUTH','COOLING_DOWN','BLOCKED','WAITING_FOR_APPROVAL')
                ORDER BY updated_at DESC LIMIT 12""",
        )
    ]
    success = jobs.sql(
        db,
        "SELECT MAX(updated_at) stamp FROM automation_tasks WHERE status IN ('COMPLETED','RELEASED')",
    ).fetchone()["stamp"]
    process = sim_monitor.snapshot(jobs.data_root())
    return dict(
        scheduler=dict(state) if state else None,
        tasks=tasks,
        last_success=success,
        provider=provider_budget(db),
        failures=process["failures"],
        timings=process["timings"],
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
    )
