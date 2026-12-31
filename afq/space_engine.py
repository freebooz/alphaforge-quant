"""Partitioned daily research and historical paper replay. No order transport."""

import json
import time
from uuid import uuid4
from .jobs import sql, connect, sealed_report
from .data import utc
from . import center_rights


def check_uses(bars, *uses):
    for provider, prefix in (("hk_daily_v1", "hk_daily_v1@"), ("market_history", "market_history@"),
                             ("ellendan_cn", "ellendan/a-share-prices@")):
        if any(r["source"].startswith(prefix) for r in bars):
            center_rights.require([provider], *uses)
    providers = {r["source"] for r in bars if r["source"].startswith("tencent_") or r["source"] == "tushare_cn"}
    if any(r["source"].startswith("tdx_cn@") for r in bars):
        providers.add("tdx_cn")
    if any(r["source"].startswith("sina_cn@") for r in bars):
        providers.add("sina_cn")
    if providers:
        center_rights.require(providers, *uses)


INITIAL = 100_000 * 10000


def record(db, key, kind, body):
    ident = uuid4().hex
    sql(
        db,
        "INSERT INTO ws_records VALUES(?,?,?,?,?,?)",
        (*key, ident, kind, utc(), json.dumps(body, allow_nan=False)),
    )
    return ident


def index_history():
    """Reference sealed runs in place, without rewriting the original evidence."""
    with connect() as db:
        rows = sql(
            db,
            """SELECT run_id FROM jobs j WHERE state='done' AND run_id IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM ws_imports WHERE snapshot='run:'||j.run_id)
            ORDER BY created_at LIMIT 2""",
        ).fetchall()
    for row in rows:
        rid = row["run_id"]
        try:
            meta = sealed_report(rid)["snapshot"]
        except (ValueError, KeyError, OSError):
            continue
        if meta.get("calendar") != "XNYS":
            continue
        with connect() as db:
            sql(
                db,
                "INSERT INTO ws_spaces VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                (
                    "owner",
                    "US",
                    json.dumps(
                        dict(cash=INITIAL, equity=INITIAL, positions={}, day="")
                    ),
                    "[]",
                ),
            )
            if sql(
                db,
                "INSERT INTO ws_imports VALUES(?,?) ON CONFLICT DO NOTHING",
                ("run:" + rid, utc()),
            ).rowcount:
                record(
                    db,
                    ("owner", "US"),
                    "legacy",
                    dict(run=rid, snapshot=meta["snapshot"], symbol="US"),
                )


def series(db, market, symbol):
    return sql(
        db,
        """SELECT day,price,lot,source FROM ws_prices WHERE market=? AND symbol=?
        ORDER BY day DESC LIMIT 512""",
        (market, symbol),
    ).fetchall()[::-1]


def fit(bars, n, start=0):
    # Ridge regression of next-day return on trailing momentum. Expanding
    # window predictions are formed before seeing the next return.
    p = [b["price"] for b in bars]
    if len(p) < n + 12:
        raise ValueError(f"至少需要 {n + 12} 根日线")
    sx = sy = sxx = sxy = 0.0
    equity = 1.0
    held = 0
    errors = []
    for i in range(n, len(p)):
        x = p[i] / p[i - n] - 1
        count = i - n
        if count >= 10:
            beta = (sxy - sx * sy / count) / (sxx - sx * sx / count + 0.001)
            alpha = (sy - beta * sx) / count
            forecast = alpha + beta * x
        if i == len(p) - 1:
            break
        y = p[i + 1] / p[i] - 1
        if count >= 10 and i >= start:
            errors.append(abs(forecast - y))
            # One bar lag, 10 bp assumed cost per position change.
            equity *= 1 + held * y
            next_held = int(forecast > 0.001)
            equity *= 1 - 0.001 * abs(next_held - held)
            held = next_held
        sx += x
        sy += y
        sxx += x * x
        sxy += x * y
    return dict(
        day=bars[-1]["day"],
        lookback=n,
        alpha=alpha,
        beta=beta,
        forecast=forecast,
        mae=sum(errors) / len(errors),
        samples=count,
        validation=len(errors),
        gain=equity - 1,
    )


def run_one(key, kind):
    with connect() as db:
        # Claim, model publication and checkpoint commit together. Rollback requeues after crash.
        now = time.time()
        if not sql(
            db,
            """UPDATE ws_tasks SET checked=? WHERE uid=? AND market=? AND kind=?
            AND state='active' AND checked<? AND EXISTS(SELECT 1 FROM ws_users WHERE id=? AND enabled=1
            AND ','||markets||',' LIKE ?) AND EXISTS(SELECT 1 FROM ws_markets WHERE market=? AND enabled=1)
            AND EXISTS(SELECT 1 FROM runtime_system WHERE id=1 AND state='RUNNING')""",
            (now, *key, kind, now - 30, key[0], "%," + key[1] + ",%", key[1]),
        ).rowcount:
            return
        task = sql(
            db,
            "SELECT * FROM ws_tasks WHERE uid=? AND market=? AND kind=?",
            (*key, kind),
        ).fetchone()
        symbol = task["symbol"]
        bars = series(db, key[1], symbol)
        auto = kind == "auto"
        state = "active" if auto else "done"
        try:
            if auto and bars and task["note"] == bars[-1]["day"]:
                return
            check_uses(bars, "training", "factor", "backtest", "validation")
            windows = [task["lookback"]]
            parent = None
            generation = 1
            if auto:
                previous = sql(
                    db,
                    """SELECT id,body FROM ws_records WHERE uid=? AND market=?
                    AND kind='auto' ORDER BY created DESC LIMIT 1""",
                    key,
                ).fetchone()
                if previous:
                    prior = json.loads(previous["body"])
                    if prior["symbol"] == symbol:
                        parent = previous["id"]
                        generation = prior.get("generation", 1) + 1
                        last = prior["model"]["lookback"]
                        windows.extend(
                            [
                                last,
                                max(1, last - 1),
                                min(120, last + 1),
                                min(120, last * 2),
                            ]
                        )
                windows = sorted(set(windows + [2, 5, 10, 20]))
                windows = [n for n in windows if len(bars) >= 12 + n] or [2]
            # Compare all candidates on exactly the same out-of-sample dates.
            start = max(windows) + 10
            models = [fit(bars, n, start) for n in windows]
            best = min(models, key=lambda m: m["mae"])
            note = best["day"]
            record(
                db,
                key,
                kind,
                dict(
                    symbol=symbol,
                    model=best,
                    parent=parent,
                    generation=generation,
                    candidates=models,
                    inputs=[[b["day"], b["source"]] for b in bars],
                ),
            )
        except ValueError as exc:
            note = str(exc)
            state = "active" if auto else "failed"
        sql(
            db,
            "UPDATE ws_tasks SET state=?,note=? WHERE uid=? AND market=? AND kind=?",
            (state, note, *key, kind),
        )


def pending():
    with connect() as db:
        return [
            ((r["uid"], r["market"]), r["kind"])
            for r in sql(
                db,
                """SELECT t.* FROM ws_tasks t JOIN ws_users u ON t.uid=u.id JOIN ws_markets m
            ON t.market=m.market WHERE u.enabled=1 AND m.enabled=1 AND t.state='active'
            AND ','||u.markets||',' LIKE '%,'||t.market||',%' AND checked<? ORDER BY checked LIMIT 12""",
                (time.time() - 30,),
            ).fetchall()
        ]


def replay(db, key, space, order):
    if not sql(
        db,
        """SELECT 1 FROM runtime_system CROSS JOIN paper_stop
            WHERE runtime_system.state='RUNNING' AND paper_stop.frozen=0""",
    ).fetchone():
        raise ValueError("系统暂停或模拟账户已冻结")
    book = json.loads(space["portfolio"])
    if book.get("paused"):
        raise ValueError("当前工作空间已暂停模拟回放")
    # A historical order always executes on a later available bar.
    bar = sql(
        db,
        """SELECT * FROM ws_prices WHERE market=? AND symbol=? AND day>?
        ORDER BY day LIMIT 1""",
        (key[1], order.symbol, order.day.isoformat()),
    ).fetchone()
    if (
        not bar
        or not sql(
            db,
            "SELECT 1 FROM ws_prices WHERE market=? AND symbol=? AND day=?",
            (key[1], order.symbol, order.day.isoformat()),
        ).fetchone()
    ):
        raise ValueError("缺少决策日或后续交易日行情")
    if order.day.isoformat() < book["day"]:
        raise ValueError("不可回到已结算日期之前")
    check_uses([bar], "paper", "risk")
    shares = order.lots * bar["lot"]
    pos = book["positions"]
    amount = shares * bar["price"]
    fee = (amount + 999) // 1000
    if order.side == "buy":
        exposure = (pos.get(order.symbol, 0) + shares) * bar["price"]
        if exposure * 100 > book["equity"] * book.get("cap", 100):
            raise ValueError("超过单证券持仓限额")
        if amount + fee > book["cash"]:
            raise ValueError("可用模拟资金不足")
        book["cash"] -= amount + fee
        pos[order.symbol] = pos.get(order.symbol, 0) + shares
    else:
        if pos.get(order.symbol, 0) < shares:
            raise ValueError("可卖数量不足")
        book["cash"] += amount - fee
        pos[order.symbol] -= shares
    book["day"] = bar["day"]
    value = book["cash"]
    for symbol, qty in pos.items():
        price = sql(
            db,
            """SELECT price FROM ws_prices WHERE market=? AND symbol=? AND day<=?
            ORDER BY day DESC LIMIT 1""",
            (key[1], symbol, bar["day"]),
        ).fetchone()["price"]
        value += qty * price
    book["equity"] = value
    sql(
        db,
        "UPDATE ws_spaces SET portfolio=? WHERE uid=? AND market=?",
        (json.dumps(book), *key),
    )
    return record(
        db,
        key,
        "paper",
        dict(
            **order.model_dump(mode="json"),
            fill=bar["day"],
            price=bar["price"],
            shares=shares,
            fee=fee,
            equity=value,
        ),
    )
