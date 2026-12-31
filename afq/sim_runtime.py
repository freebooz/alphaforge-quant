"""Consume only collection-center receipts and versioned daily forecasts."""

import asyncio
import json
import logging
import os
import time
from decimal import Decimal, ROUND_HALF_UP

from . import center, jobs, vendors
from .data import digest, utc
from .jobs import sql
from .sim_engine import TTL, calendar, date_at, millis, runtime_state
from .sim_store import admission, cycle, lock, read, save, deliver
from .strategy_rules import encode
from .sim_decision import assess, confirm
from .sim_monitor import timed
from .sim_cost_audit import CostMismatch
from .autonomous_evaluation import verify_saved

LOG = logging.getLogger(__name__)


def accounts(db):
    return sql(
        db, "SELECT * FROM sim_accounts WHERE mode<>'replay' ORDER BY id"
    ).fetchall()


def coverage(db, cfg, *, include_exposure=False):
    priority = [[], [], [], [], [], []]
    exposure = {}
    for row in accounts(db):
        try:
            b = read(row)
        except (ValueError, KeyError, TypeError):
            continue
        if b["status"] == "ARCHIVED":
            continue
        if include_exposure:
            exposure[row["id"]] = sorted(set(b["positions"]) | {v["symbol"] for v in b["orders"].values()})
        for o in b["orders"].values():
            priority[0 if o["protective"] else 2].append(o["symbol"])
        priority[1].extend(b["positions"])
        priority[3].extend(b["signals"])
        priority[4].extend(b["watch"])
    from .runtime_control import read as read_system, permits
    control = read_system(db)
    if not permits(control, "simulation"):
        priority[3:5] = [[], []]
    if permits(control, "data"):
        priority[5] = center.focus(db, cfg)
    all_names = list(dict.fromkeys(s for group in priority for s in group))
    limit = max(0, min(30, int(os.getenv("AFQ_PUSH_LIMIT", "30"))))
    enabled = (
        cfg["enabled"]
        and os.getenv("AFQ_PUSH") == "1"
        and "alpaca" in vendors.allowed()
    )
    selected = all_names[:limit] if enabled else []
    return dict(
        selected=selected,
        **(dict(positions=list(dict.fromkeys(priority[1])), exposure=exposure,
                orders=sorted(set(priority[0]+priority[2])),
                reasons={s: [name for name, symbols in zip(
                    ("保护委托", "持仓", "活动委托", "信号", "账户自选", "系统重点"), priority
                ) if s in symbols] for s in all_names}) if include_exposure else {}),
        uncovered=all_names[len(selected) :],
        limit=limit,
        enabled=enabled,
    )


def cents(v):
    return int((Decimal(str(v)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def ingest(db, items, part, received, feed):
    if not sql(
        db, "SELECT 1 FROM sim_accounts WHERE mode<>'replay' LIMIT 1"
    ).fetchone():
        return
    rows = []
    for item in items:
        k = item["T"]
        if k not in ("q", "t", "s", "b", "u"):
            continue
        at = millis(item["t"])
        arrived = millis(item.get("_received", received))
        if at > arrived:
            continue
        s = vendors.symbol(item["S"])
        identity = [feed, s, k, item["t"], item.get("x"), item.get("i")]
        r = dict(
            key=digest(encode(identity).encode()),
            symbol=s,
            feed=feed,
            at=at,
            received=arrived,
            volume=0,
            mark_only=True,
            part=part,
        )
        if k in ("b", "u"):
            if at + 60000 > arrived:
                continue
            prices = [cents(item[x]) for x in ("o", "h", "l", "c")]
            op, high, low, close = prices
            if (
                not (0 < low <= min(op, close) <= max(op, close) <= high)
                or item["v"] < 0
            ):
                continue
            r.update(
                bar_start=at,
                at=at + 60000,
                price=close,
                ohlc=prices,
                volume=int(item["v"]),
                mark_only=k == "u",
                correction=k == "u",
            )
        elif k == "q":
            bid, ask = cents(item["bp"]), cents(item["ap"])
            if not 0 < bid <= ask or min(item["bs"], item["as"]) <= 0:
                continue
            r.update(
                price=(ask + bid) // 2,
                bid=bid,
                ask=ask,
                bid_size=item["bs"],
                ask_size=item["as"],
                quote_at=at,
            )
        elif k == "s":
            r.update(status=item.get("sc", ""), status_only=True)
        else:
            if not item.get("i") or cents(item["p"]) <= 0 or item["s"] <= 0:
                continue
            r.update(price=cents(item["p"]), volume=int(item["s"]), mark_only=False)
        rows.append(r)
    if rows:
        sql(
            db,
            "INSERT INTO sim_inbox VALUES(?,?,?) ON CONFLICT(part) DO NOTHING",
            (part, received, encode(rows)),
        )


def consume(e, row):
    b = e.b
    s = row["symbol"]
    if (
        s not in b["watch"]
        and s not in b["positions"]
        and s not in b["signals"]
        and not any(o["symbol"] == s for o in b["orders"].values())
    ):
        return
    q = b["quotes"].get(s, {})
    tick = row.copy()
    if row.get("bar_start"):
        if row["feed"] == "delayed_sip":
            return
        if row.get("correction"):
            if row["at"] > b.setdefault("corrections", {}).get(s, 0):
                e.log("BAR_CORRECTED", s, bar=row, reason="更正仅留档，禁止追溯成交")
                b["corrections"][s] = row["at"]
            return
        if b.get("precision") != "L2":
            # Retain complete minute bars for charts without adding liquidity to the tick lane.
            if row.get("ohlc") and row["bar_start"] > b.setdefault("charted", {}).get(
                s, 0
            ):
                e.log(
                    "BAR",
                    s,
                    ohlc=row["ohlc"],
                    volume=row["volume"],
                    bar_start=row["bar_start"],
                    bar_end=row["at"],
                    feed=row["feed"],
                )
                b["charted"][s] = row["bar_start"]
            return
        e.tick(tick)
        return
    if b.get("precision") == "L2" and not row.get("status_only"):
        return
    if row.get("status_only"):
        if row["feed"] == "iex" and row["at"] >= q.get("at", 0):
            resumed = row["status"] in ("T", "R", "3")
            if resumed:
                b["quotes"].pop(s, None)
                e.log("RESUME_QUOTE", s, reason="等待恢复后的有效报价")
            else:
                tick.update(price=q.get("price", 1), halted=True)
                if not q:
                    b["quotes"][s] = dict(at=row["at"], halted=True, feed=row["feed"])
                e.tick(tick)
        return
    if not row["mark_only"] and row["feed"] == "iex":
        if 0 <= row["at"] - q.get("quote_at", 0) <= TTL:
            for key in ("bid", "ask", "bid_size", "ask_size", "quote_at"):
                tick[key] = q[key]
        # Quote updates do not replenish capacity. Only subsequent distinct prints do.
        if not tick.get("bid") or tick["ask"] - tick["bid"] > tick["price"] * 0.02:
            tick["mark_only"] = True
    e.tick(tick)


def execute(e, signal):
    return confirm(e, signal)


def mature(db, e):
    b = e.b
    for pid, s in list(b.get("awaiting", {}).items()):
        origin = b.get("old_predictions", {}).get(pid, b["model"])
        r = sql(
            db,
            "SELECT body FROM paper_actuals WHERE id=? AND run_id=?",
            (pid, origin),
        ).fetchone()
        if r:
            actual = json.loads(r["body"])
            if millis(actual["ready_at"]) > b["clock"] or actual["exit"] > b["day"]:
                continue
            context = b.get("outcome_context", {}).pop(pid, {})
            e.log(
                "OUTCOME",
                s,
                prediction_id=pid,
                model=origin,
                context=context,
                actual=actual["observed_return"],
                **actual,
            )
            del b["awaiting"][pid]
            b.get("old_predictions", {}).pop(pid, None)


def plan(db, e, selected, stop):
    b = e.b
    if not b["model"] or b["status"] == "PAUSED":
        return
    row = sql(
        db,
        "SELECT body,snapshot FROM paper_days WHERE run_id=? ORDER BY day DESC LIMIT 1",
        (b["model"],),
    ).fetchone()
    if not row or row["snapshot"] == b["last_decision"]:
        return
    day = json.loads(row["body"])
    b.update(last_decision=row["snapshot"], signals={})
    if (
        day.get("archive")
        or b["mode"] == "shadow" and not day.get("qualified")
        or not day.get("timely")
        or not day.get("prospective")
        or day.get("model_version") != b["version"]
        or day.get("stop_version") != stop["version"]
        or not day.get("signals")
        or b.get("switched_at")
        and any(
            not v.get("recorded_at") or millis(v["recorded_at"]) <= b["switched_at"]
            for v in day["signals"]
        )
        or day.get("frozen_reason")
        and b["mode"] != "shadow"
    ):
        e.log("WAIT", reason="无及时、同版本且未冻结的前瞻信号")
        return
    signals = day["signals"]
    if not all(
        v.get("close_cents")
        and v.get("expires_at")
        and millis(v["as_of"])
        <= millis(v["recorded_at"])
        <= b["clock"]
        < millis(v["expires_at"])
        for v in signals
    ):
        e.log("WAIT", reason="预测输入缺失、时间异常或建议已失效")
        return
    block = admission(db, b)
    from . import profit_watch
    limited = b["mode"] in {"auto","assisted"} and not profit_watch.full_weight(
        db,b["model"],b["version"],b["id"]
    )
    for v in sorted(signals, key=lambda x: x["quantity"] > 0):
        if limited:
            # Never enlarge a smaller signal or charge the rotation haircut twice.
            cap = 0.09 * profit_watch.LIMITED_WEIGHT
            if (b.get("rotation") or {}).get("weight", 1) > profit_watch.LIMITED_WEIGHT:
                v = dict(v, target_weight=min(cap, v.get("target_weight") or 0))
        s = v["symbol"]
        b.setdefault("awaiting", {})[v["id"]] = s
        price = v["close_cents"]
        if not b["quotes"].get(s, {}).get("halted") and b["quotes"].get(s, {}).get(
            "at", -1
        ) <= millis(v["as_of"]):
            b["quotes"][s] = dict(
                at=millis(v["as_of"]),
                price=price,
                feed="daily",
                received=millis(v["recorded_at"]),
            )
        started = time.perf_counter_ns()
        signal = assess(e, v, day, row["snapshot"], selected, block)
        b["signals"][s] = signal
        pos = signal["context"]["position"]
        b.setdefault("outcome_context", {})[v["id"]] = dict(
            expected=v["expected_return"],
            probability=v.get("probability"),
            selected=signal["approved"],
            version=b["version"],
            horizon=v.get("horizon"),
            factor_version=v.get("factor_set_version"),
            regime=signal["context"].get("market_regime"),
            strategy_version=v.get("strategy_version"),
            prediction_status=v.get("prediction_status"),
            reason=signal["reason"],
            decision=v.get("decision"),
            strategy=b["strategy"],
        )
        e.log(
            "DECISION",
            s,
            signal=signal.copy(),
            snapshot=row["snapshot"],
            held=pos["held"],
            pending=pos["pending_buy"] - pos["pending_sell"],
            cause=v["id"],
            pipeline_us=day.get("pipeline_us"),
            duration_us=(time.perf_counter_ns() - started) // 1000,
        )
        if signal["approved"] and b["mode"] in {"auto", "shadow"} and e.permitted(signal["delta"] > 0):
            execute(e, signal)


def buffer(db, uid, parts, reason):
    for part in parts:
        sql(
            db,
            """INSERT INTO sim_recovery(account,part,received,payload,reason) VALUES(?,?,?,?,?)
            ON CONFLICT(account,part) DO NOTHING""",
            (uid, part["part"], part["received"], part["payload"], reason),
        )


def messages(db, parts):
    ticks, invalid = [], []
    for row in parts:
        try:
            batch = json.loads(row["payload"])
            if not isinstance(batch, list):
                raise ValueError("行情批次不是列表")
            for t in batch:
                if (
                    not isinstance(t, dict)
                    or not isinstance(t.get("symbol"), str)
                    or not isinstance(t.get("key"), str)
                    or not t["key"]
                    or t.get("feed") not in ("iex", "sip", "delayed_sip")
                    or any(
                        type(t.get(k)) is not int for k in ("at", "received", "volume")
                    )
                    or not 0 < t["at"] <= t["received"]
                    or t["volume"] < 0
                    or not t.get("status_only")
                    and (type(t.get("price")) is not int or t["price"] < 1)
                ):
                    raise ValueError("行情事件字段异常")
            ticks.extend(batch)
        except (ValueError, TypeError, KeyError) as exc:
            invalid.append(row["part"])
            sql(
                db,
                "INSERT INTO sim_invalid_batches VALUES(?,?,?,?,?) ON CONFLICT(part) DO NOTHING",
                (
                    row["part"],
                    row["received"],
                    row["payload"],
                    type(exc).__name__,
                    utc(),
                ),
            )
    ticks.sort(key=lambda t: (t["received"], t["at"], not t.get("status_only", False)))
    return ticks, invalid


@timed("cycle")
def run_once(audit=False):
    with jobs.connect() as db:
        if not sql(
            db, "SELECT 1 FROM sim_accounts WHERE mode<>'replay' LIMIT 1"
        ).fetchone():
            return
        stop = lock(db)
        # Failed publication must not roll back protective fills or consume the outbox.
        sql(db, "SAVEPOINT publish_feedback")
        try:
            deliver(db)
        except Exception:
            sql(db, "ROLLBACK TO SAVEPOINT publish_feedback")
            LOG.exception("Simulation feedback deferred")
        sql(db, "RELEASE SAVEPOINT publish_feedback")
        rows = accounts(db)
        parts = sql(
            db, "SELECT * FROM sim_inbox ORDER BY received,part LIMIT 8"
        ).fetchall()
        from .runtime_control import allowed
        monitoring = allowed(db, "simulation")
        selected = coverage(db, center.config(db))["selected"]
        now = int(time.time() * 1000)
        ticks, invalid = messages(db, parts)
        faults = {r["account"] for r in sql(db, "SELECT account FROM sim_faults")}
        for row in rows:
            failed = row["id"] in faults
            if failed and not audit:
                buffer(db, row["id"], parts, "等待恢复")
                continue
            sql(db, "SAVEPOINT simulation_account")
            try:
                old = read(row)
                if old["status"] == "ARCHIVED":
                    sql(db, "RELEASE SAVEPOINT simulation_account")
                    continue
                e = cycle(db, row, stop, now, audit=audit or not old.get("checked"))
                if invalid:
                    if e.b["status"] == "NORMAL":
                        e.restrict("RESTRICTED", "行情批次损坏，暂停增仓")
                    e.log(
                        "DATA_GAP",
                        parts=invalid,
                        reason="原始批次已隔离，继续处理有效行情与保护退出",
                    )
                if audit or not old.get("checked"):
                    e.b["checked"] = now
                    mature(db, e)
                if failed:
                    e.restrict("RESTRICTED", "核验恢复，须检查未覆盖期间的持仓和委托")
                    buffer(db, row["id"], parts, "隔离恢复")
                    backlog = sql(
                        db,
                        "SELECT * FROM sim_recovery WHERE account=? ORDER BY received,part LIMIT 8",
                        (row["id"],),
                    ).fetchall()
                    recovered, corrupt = messages(db, backlog)
                    if corrupt:
                        e.log(
                            "DATA_GAP",
                            parts=corrupt,
                            reason="恢复队列存在损坏的行情批次",
                        )
                    for tick in recovered:
                        consume(e, tick)
                    for part in backlog:
                        sql(
                            db,
                            "DELETE FROM sim_recovery WHERE account=? AND part=?",
                            (row["id"], part["part"]),
                        )
                    if not sql(
                        db, "SELECT 1 FROM sim_recovery WHERE account=?", (row["id"],)
                    ).fetchone():
                        sql(db, "DELETE FROM sim_faults WHERE account=?", (row["id"],))
                    e.log(
                        "RECOVERED",
                        parts=len(backlog),
                        reason="恢复前已对账，过期行情不补成交",
                    )
                for order in list(e.b["orders"].values()):
                    if order["buy"] and order["symbol"] not in selected:
                        e.cancel(order, "订阅覆盖不足")
                if not failed:
                    for tick in ticks:
                        consume(e, tick)
                    if monitoring:
                        plan(db, e, selected, stop)
                b = e.b
                state = runtime_state(b, now)
                if state != b.get("phase"):
                    e.log("SESSION", prior=b.get("phase", "INITIALIZING"), status=state)
                    b["phase"] = state
                if (
                    calendar(date_at(now))[0][0] == date_at(now)
                    and now > calendar(date_at(now))[0][2] + 300000
                ):
                    e.review()
                if (
                    e.events
                    or ticks
                    or audit
                    or b["day"] != old["day"]
                    or not old.get("checked")
                ):
                    filled = b["fills"] != old["fills"]
                    recheck = (
                        audit or failed or not old.get("checked") or filled
                        or b["day"] != old["day"]
                        or any(ev["kind"] in {"DAY", "SPLIT", "RENAME", "DIVIDEND_PAID", "DIVIDEND_RECEIVABLE"}
                               for ev in e.events)
                    )
                    save(db, e, row["revision"])
                    if filled:
                        from .sim_store import reconcile

                        reconcile(db, b)
                    if recheck:
                        # A mismatch rolls back this account only, including staged outputs.
                        verify_saved(db, b)
            except (
                ValueError,
                KeyError,
                TypeError,
                ArithmeticError,
                TimeoutError,
                RuntimeError,
            ) as exc:
                LOG.exception("Simulation suspended for %s", row["id"])
                sql(db, "ROLLBACK TO SAVEPOINT simulation_account")
                buffer(db, row["id"], parts, type(exc).__name__)
                sql(
                    db,
                    "UPDATE sim_recovery SET attempts=attempts+1 WHERE account=?",
                    (row["id"],),
                )
                sql(
                    db,
                    "INSERT INTO sim_faults VALUES(?,?,?) ON CONFLICT(account) DO NOTHING",
                    (row["id"], type(exc).__name__, utc()),
                )
                jobs.audit(
                    db, row["id"], "simulation-blocked",
                    str(exc) if isinstance(exc, CostMismatch) else "事件或对账异常，单独隔离",
                )
            sql(db, "RELEASE SAVEPOINT simulation_account")
        for r in parts:
            sql(db, "DELETE FROM sim_inbox WHERE part=?", (r["part"],))


async def serve(stop):
    next_audit = 0
    while not stop.is_set():
        try:
            audit = time.monotonic() >= next_audit
            await asyncio.to_thread(run_once, audit)
            from . import rooms
            await asyncio.to_thread(rooms.each, run_once, audit)
            if audit:
                next_audit = time.monotonic() + 300
        except Exception:
            LOG.exception("Simulation recovery pending")
            next_audit = 0
            await asyncio.sleep(5)
        await asyncio.sleep(1)
