"""A persistent, daily, local paper account. Historical catch-up earns no forward credit."""

from __future__ import annotations
import json
import re

import numpy as np
import pandas as pd

from . import jobs
from .data import HORIZON, features, reopen, sessions, utc, validate, symbol_axis
from .execution import Ledger, Order, execute
from .data import digest
from .policy import CAPITAL, FREEZE, VERSION, TARGET, GROSS
from .feeds import timely
from .signals import decide


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


def status(run):
    with jobs.connect() as db:
        row = jobs.sql(
            db, "SELECT * FROM paper_accounts WHERE run_id=?", (run,)
        ).fetchone()
        if row is None:
            return {"initialized": False, "forward_days": 0}
        state = json.loads(row["body"])
        book = Ledger.restore(state["ledger"])
        counts = jobs.sql(
            db,
            """SELECT count(*) AS total,count(a.id) AS matured
            FROM paper_forecasts p LEFT JOIN paper_actuals a ON a.id=p.id WHERE p.run_id=?""",
            (run,),
        ).fetchone()
        return dict(
            initialized=True,
            managed=bool(
                jobs.sql(
                    db,
                    "SELECT 1 FROM jobs WHERE run_id=? AND job_key LIKE 'auto-%'",
                    (run,),
                ).fetchone()
            ),
            run_id=run,
            version=row["version"],
            snapshot=state["snapshot"],
            last_day=state["day"],
            forward_days=state["forward_days"],
            qualified_days=state.get("qualified_days", 0),
            pending=counts["total"] - counts["matured"],
            matured=counts["matured"],
            nav_cents=state["nav"],
            cash_cents=book.cash,
            receivable_cents=book.receivable,
            positions=dict(zip(state["axis"], book.qty, strict=True)),
            frozen_reason=book.frozen_reason,
            outstanding=state["pending"],
            mode="paper",
            live_trading=False,
        )


def account(run):
    with jobs.connect() as db:
        row = jobs.sql(
            db, "SELECT version,body FROM paper_accounts WHERE run_id=?", (run,)
        ).fetchone()
        if row is None:
            return None, None
        return row["version"], json.loads(row["body"])


def replace(db, run, version, state):
    updated = jobs.sql(
        db,
        "UPDATE paper_accounts SET body=?, version=version+1 WHERE run_id=? AND version=?",
        (encode(state), run, version),
    )
    if updated.rowcount != 1:
        raise ValueError("账户已更新，请重新读取")


def initialize(run, report):
    if report["protocol"]["version"] != VERSION:
        raise ValueError("旧版实验只读，请用新协议重新训练")
    meta = report["snapshot"]
    axis = report["protocol"]["axis"]
    state = dict(
        snapshot=meta["snapshot"],
        target=report["protocol"].get("target_exposure", TARGET),
        axis=axis,
        day=meta["end"],
        forward_days=0,
        nav=CAPITAL,
        peak=CAPITAL,
        pending=None,
        ledger=Ledger(CAPITAL, len(axis)).dump(),
    )
    out = jobs.ROOT / "runs" / run
    pred = pd.read_parquet(out / "predictions.parquet")
    labels = pd.read_parquet(out / "outcomes.parquet", columns=["id"])
    waiting = pred.loc[~pred.id.isin(labels.id)]
    with jobs.connect() as db:
        created = jobs.sql(
            db,
            "INSERT INTO paper_accounts VALUES(?,?,?) ON CONFLICT(run_id) DO NOTHING",
            (run, 0, encode(state)),
        )
        if created.rowcount:
            insert_predictions(db, run, waiting.to_dict("records"))
            jobs.audit(db, run, "paper-init", meta["snapshot"])


def insert_predictions(db, run, records):
    for r in records:
        jobs.sql(
            db,
            "INSERT INTO paper_forecasts VALUES(?,?,?,?,?,?)",
            (r["id"], run, r["decision"], r["symbol"], r["model"], encode(r)),
        )


def mature(db, run, dates, axis, y, sid, stamp):
    waiting = jobs.sql(
        db,
        """SELECT p.body FROM paper_forecasts p LEFT JOIN paper_actuals a ON p.id=a.id
        WHERE p.run_id=? AND a.id IS NULL""",
        (run,),
    ).fetchall()
    for row in waiting:
        p = json.loads(row["body"])
        i = dates.get_loc(pd.Timestamp(p["decision"]))
        if i + HORIZON >= len(dates):
            continue
        observed = float(y[i, axis.index(p["symbol"])])
        outcome = dict(
            observed_return=observed,
            error=observed - p["expected_return"],
            entry=str(dates[i + 1].date()),
            exit=str(dates[i + HORIZON].date()),
            snapshot=sid,
            ready_at=stamp,
        )
        jobs.sql(
            db,
            "INSERT INTO paper_actuals VALUES(?,?,?)",
            (p["id"], run, encode(outcome)),
        )


def update_book(book, panel, i, day, pending, axis):
    def field(name):
        return panel[name].iloc[i].tolist()

    splits = [int(s) for s in field("split")]
    dividends = [d * 100 for d in field("dividend")]
    opening = book.cash + book.receivable
    positions = [q * s for q, s in zip(book.qty, splits, strict=True)]
    accrued = sum(round(q * d) for q, d in zip(positions, dividends, strict=True))
    book.actions(
        splits,
        dividends,
        day=day,
        pay_dates=field("pay_date") if "pay_date" in panel else None,
    )
    events = []
    if pending:
        if pending["due"] != day:
            raise ValueError("订单已过期，冻结新增敞口")
        order = Order(**pending["order"])
        order.quantity = [q * s for q, s in zip(order.quantity, splits, strict=True)]
        limits = [v * s for v, s in zip(pending["capacity"], splits, strict=True)]
        events = execute(
            book,
            order,
            [round(p * 100) for p in field("open")],
            limits,
            axis,
            day,
            pending["decision"],
        )
    for event in events:
        if "quantity" in event:
            positions[axis.index(event["symbol"])] += event["quantity"]
            opening -= event["quantity"] * event["price_cents"] + event["fee_cents"]
    if (
        opening + accrued != book.cash + book.receivable
        or positions != book.qty
        or book.reserved
    ):
        raise ValueError("账户对账失败")
    return events


def predict(run, report, axis, x, names, day, sid, stamp):
    from .models import Forecast

    model = Forecast.reload(jobs.ROOT / "runs" / run / "models" / "fold-4", names, axis)
    active = None
    if report["protocol"]["version"] == VERSION:
        raw, _ = reopen(jobs.ROOT, sid)
        if "member" in raw:
            active = raw.pivot(index="date", columns="symbol", values="member")[
                axis[:-1]
            ].to_numpy(bool)
    outputs = model.predict(
        x, np.array([len(x) - 1]), report["protocol"]["names"], active=active
    )
    return [
        dict(
            id=f"{run}-{day}-{s}-forward",
            decision=day,
            snapshot=sid,
            symbol=s,
            recorded_at=stamp,
            as_of=stamp,
            model="fold-4",
            eligible=bool(active is None or active[-1, j]),
            environment="shadow",
            horizon=HORIZON,
            **{k: float(v[0, j]) for k, v in outputs.items()},
        )
        for j, s in enumerate(axis[:-1])
    ]


def fingerprint(state):
    ledger = {k: v for k, v in state["ledger"].items() if k != "frozen_reason"}
    return digest(
        encode(
            dict(
                day=state["day"],
                snapshot=state["snapshot"],
                axis=state["axis"],
                nav=state["nav"],
                peak=state["peak"],
                ledger=ledger,
            )
        ).encode()
    )


def reconcile(run, state, report):
    book = Ledger.restore(state["ledger"])
    if state["axis"] != report["protocol"]["axis"] or book.reserved:
        raise ValueError("证券或预留不一致")
    with jobs.connect() as db:
        row = jobs.sql(
            db,
            "SELECT snapshot,body FROM paper_days WHERE run_id=? ORDER BY day DESC LIMIT 1",
            (run,),
        ).fetchone()
    if row is None:
        meta = report["snapshot"]
        expected = Ledger(CAPITAL, len(state["axis"])).dump()
        expected["frozen_reason"] = book.frozen_reason
        if (
            state["snapshot"] != meta["snapshot"]
            or state["day"] != meta["end"]
            or state["nav"] != CAPITAL
            or state["peak"] != CAPITAL
            or book.dump() != expected
            or state["pending"] is not None
        ):
            raise ValueError("初始账本不一致")
        return
    rec = json.loads(row["body"])
    if (
        rec["day"] != state["day"]
        or row["snapshot"] != state["snapshot"]
        or rec["positions"] != book.qty
        or rec["nav_cents"] != state["nav"]
        or rec["cash_cents"] != book.cash
        or rec["receivable_cents"] != book.receivable
        or not rec["reconciled"]
        or rec.get("checkpoint", fingerprint(state)) != fingerprint(state)
        or (state["pending"] is not None and rec.get("pending") != state["pending"])
    ):
        raise ValueError("上一交易日账本核对失败")


def advance(run, sid, *, owner=None):
    if not re.fullmatch("[a-f0-9]{32}", run):
        raise ValueError("运行编号无效")
    from .registry import get, transition

    entry = get(run)
    if entry["state"] == "quarantined":
        raise ValueError("模型已隔离")
    try:
        report = jobs.sealed_report(run)
    except ValueError:
        transition(run, entry["version"], "quarantined", "system", "模型证据损坏")
        raise
    version, state = account(run)
    if not owner and sid != (
        state["snapshot"] if state else report["snapshot"]["snapshot"]
    ):
        with jobs.connect() as db:
            if jobs.sql(
                db,
                "SELECT 1 FROM jobs WHERE run_id=? AND job_key LIKE 'auto-%'",
                (run,),
            ).fetchone():
                raise ValueError("自动账户只接受已登记的日线，禁止手动更换快照")
    if state is None:
        initialize(run, report)
        version, state = account(run)
    try:
        reconcile(run, state, report)
        if sid != state["snapshot"]:
            process(run, sid, report, version, state, entry, owner)
        else:
            reopen(jobs.ROOT, sid)
        if entry["state"] == "shadow":
            from .supervision import finalize

            finalize(run, report)
    except (
        ValueError,
        AssertionError,
        KeyError,
        RuntimeError,
        OSError,
        TypeError,
        IndexError,
        OverflowError,
    ) as exc:
        current, _ = account(run)
        if current != version or get(run)["version"] != entry["version"]:
            raise ValueError("账户或模型版本发生变化，请重试") from exc
        control(run, version, "freeze", "数据、模型或账本不一致", "system")
        raise ValueError("账户已冻结，请核查行情、模型及账本") from exc
    return status(run)


def process(run, sid, report, version, state, entry, owner):
    old, _ = reopen(jobs.ROOT, state["snapshot"])
    new, meta = reopen(jobs.ROOT, sid)
    axis = state["axis"]
    if axis != symbol_axis(new.symbol.unique()) or meta["end"] <= state["day"]:
        raise ValueError("请使用同一证券轴的后续快照")
    new = validate(new)
    if (
        str(new.date.max().date()) != meta["end"]
        or str(old.date.max().date()) != state["day"]
    ):
        raise ValueError("行情日期不一致")
    pd.testing.assert_frame_equal(
        old, new.iloc[: len(old)], check_exact=True, check_dtype=False, check_like=True
    )
    panel, names, x, y = features(new)
    dates = panel["close"].index
    last = dates[-1]
    cal = sessions(last, last + pd.Timedelta(days=14))
    stamp = pd.Timestamp(utc())
    if stamp < cal.close.iloc[0] + pd.Timedelta(minutes=5):
        raise ValueError("未到收盘决策时刻")
    book = Ledger.restore(state["ledger"])
    state["target"] = report["protocol"].get(
        "target_exposure", TARGET if report["protocol"]["version"] == VERSION else GROSS
    )
    if state["pending"] and (
        entry["state"] != "paper"
        or state["pending"].get("model_version") != entry["version"]
    ):
        raise ValueError("在途委托的授权已失效")
    records = []
    for i in range(dates.get_loc(pd.Timestamp(state["day"])) + 1, len(dates)):
        day = str(dates[i].date())
        unverified = bool(state["pending"]) and (
            "archive" in meta.get("feed", {})
            or i != len(dates) - 1
            or not timely(
                meta, state["snapshot"], stamp, cal.close.iloc[0], cal.open.iloc[1]
            )
        )
        events = update_book(
            book, panel, i, day, None if unverified else state["pending"], axis
        )
        if unverified:
            events.append(
                dict(
                    day=day,
                    decision=state["pending"]["decision"],
                    status="cancelled",
                    reason="缺少及时批次，取消在途模拟委托",
                )
            )
            book.freeze("未核验行情不能模拟在途成交")
        closes = np.rint(panel["close"].iloc[i].to_numpy() * 100).astype(int).tolist()
        nav = book.nav(closes)
        state.update(pending=None, nav=nav, peak=max(nav, state["peak"]), day=day)
        if nav <= state["peak"] * (1 - FREEZE):
            book.freeze("模拟账户达到最大回撤限制")
        records.append(
            dict(
                day=day,
                events=events,
                nav_cents=nav,
                cash_cents=book.cash,
                receivable_cents=book.receivable,
                positions=book.qty.copy(),
                reconciled=True,
                prospective=False,
                qualified=False,
            )
        )
    forecasts = []
    prior_days = state.get("qualified_days", 0)
    state["qualified_days"] = 0
    archive = "archive" in meta.get("feed", {})
    if stamp < cal.open.iloc[1] or archive:
        forecasts = predict(run, report, axis, x, names, day, sid, stamp.isoformat())
        generated = pd.Timestamp(utc())
        if not archive and generated >= cal.open.iloc[1]:
            raise ValueError("超过下次开盘时间")
        for p in forecasts:
            p["recorded_at"] = generated.isoformat()
            if archive:
                p["environment"] = "archive-replay"
        if not archive:
            state["forward_days"] += 1
            records[-1]["prospective"] = True
        records[-1]["archive"] = archive
        on_time = len(records) == 1 and timely(
            meta, state["snapshot"], stamp, cal.close.iloc[0], cal.open.iloc[1]
        )
        qualified = on_time and entry["state"] == "shadow" and not book.frozen_reason
        if qualified:
            state["qualified_days"] = prior_days + 1
        records[-1].update(
            qualified=qualified,
            recorded_at=generated.isoformat(),
            timely=on_time,
            risk_epoch=state.get("risk_epoch", 0),
            **decide(
                panel,
                state,
                book,
                forecasts,
                closes,
                str(cal.index[1].date()),
                entry,
                report["diagnostics"]["direction_ok"],
                on_time,
            ),
        )
    state.update(snapshot=sid, ledger=book.dump())
    records[-1].update(checkpoint=fingerprint(state), pending=state["pending"])
    with jobs.connect() as db:
        if owner:
            from .automation import assert_owner

            assert_owner(db, owner)
        if not jobs.sql(
            db,
            "UPDATE model_registry SET version=version WHERE run_id=? AND version=? AND state=?",
            (run, entry["version"], entry["state"]),
        ).rowcount:
            raise ValueError("模型版本变化")
        if forecasts and not archive and pd.Timestamp(utc()) >= cal.open.iloc[1]:
            raise ValueError("超过预测提交时限")
        replace(db, run, version, state)
        for r in records:
            jobs.sql(
                db,
                "INSERT INTO paper_days VALUES(?,?,?,?)",
                (run, r["day"], sid, encode(r)),
            )
        insert_predictions(db, run, forecasts)
        mature(db, run, dates, axis, y, sid, utc())
        jobs.audit(db, run, "paper-sync", sid)


def control(run, version, action, reason, actor):
    actual, state = account(run)
    if state is None or version != actual:
        raise ValueError("请核对账户版本")
    book = Ledger.restore(state["ledger"])
    if action == "freeze":
        book.freeze(reason)
        state["pending"] = None
        state["risk_epoch"] = state.get("risk_epoch", 0) + 1
        state["qualified_days"] = 0
    elif action == "resume" and actor == "risk" and book.frozen_reason:
        from .registry import get

        if get(run)["state"] in ("rejected", "quarantined"):
            raise ValueError("候选模型未获准入")
        reconcile(run, state, jobs.sealed_report(run))
        data, _ = reopen(jobs.ROOT, state["snapshot"])
        last = data[data.date == data.date.max()].set_index("symbol").loc[state["axis"]]
        if (
            book.nav(np.rint(last.close * 100)) != state["nav"]
            or book.reserved
            or state["nav"] <= state["peak"] * (1 - FREEZE)
        ):
            raise ValueError("对账或风险复核未通过")
        book.frozen_reason = ""
    else:
        raise ValueError("无效状态或无权操作")
    state["ledger"] = book.dump()
    with jobs.connect() as db:
        replace(db, run, version, state)
        jobs.audit(
            db, run, action, encode(dict(actor=actor, reason=reason, version=version))
        )
    return status(run)
