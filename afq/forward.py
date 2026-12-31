"""A persistent, daily, local paper account. Historical catch-up earns no forward credit."""

from __future__ import annotations
import json
import re
from time import perf_counter_ns

import numpy as np
import pandas as pd

from . import jobs, monitor, trials
from .data import HORIZON, reopen, sessions, utc, validate, symbol_axis
from .execution import Ledger, Order, execute
from .data import digest
from .policy import ADV, CAPITAL, FREEZE, VERSION, TARGET, GROSS
from .feeds import timely
from .signals import decide, preview_only


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


def stop_status(db=None):
    if db is None:
        with jobs.connect() as db:
            return stop_status(db)
    row = jobs.sql(
        db, "SELECT version,frozen,reason FROM paper_stop WHERE id=1"
    ).fetchone()
    if not row:
        raise ValueError("全局风险状态缺失")
    return dict(
        version=row["version"], frozen=bool(row["frozen"]), reason=row["reason"]
    )


def lock_stop(db, stop):
    # Serialize account commits with emergency stops, including a freeze-resume race.
    if not jobs.sql(
        db,
        "UPDATE paper_stop SET version=version WHERE id=1 AND version=? AND frozen=?",
        (stop["version"], int(stop["frozen"])),
    ).rowcount:
        raise ValueError("全局风控版本已变化")


def emergency(version, action, reason, actor):
    """Global release never clears the individual account freeze."""
    if action not in ("freeze", "resume") or not reason.strip():
        raise ValueError("需要有效操作和原因")
    if actor not in ("risk", "research", "dev", "trader") or (
        action == "resume" and actor != "risk"
    ):
        raise ValueError("全局恢复需要独立风控权限")
    frozen = int(action == "freeze")
    with jobs.connect() as db:
        if not jobs.sql(
            db,
            """UPDATE paper_stop SET version=version+1,frozen=?,reason=?
                   WHERE id=1 AND version=? AND frozen<>?""",
            (frozen, reason, version, frozen),
        ).rowcount:
            raise ValueError("全局控制版本或状态冲突")
        from .trading_control import disarm
        disarm(db, actor, reason, cancel=False, force=True)
        if frozen:
            from .sim_store import emergency as stop_accounts

            jobs.sql(db, "UPDATE sim_broker SET status='BLOCKED',changed=? WHERE status='QUEUED'",(utc(),))
            stop_accounts(db, reason)
            rows = jobs.sql(
                db, "SELECT run_id,version,body FROM paper_accounts ORDER BY run_id"
            ).fetchall()
            for row in rows:
                run = row["run_id"]
                try:
                    state = json.loads(row["body"])
                    book = Ledger.restore(state["ledger"])
                    book.freeze("全局紧急停止 · " + reason)
                    state.update(
                        pending=None,
                        ledger=book.dump(),
                        qualified_days=0,
                        risk_epoch=state.get("risk_epoch", 0) + 1,
                    )
                    replace(db, run, row["version"], state)
                except (KeyError, TypeError, ValueError, OverflowError):
                    # A damaged account may not prevent the global kill switch.
                    jobs.audit(
                        db, run, "freeze-conflict", "全局冻结生效，个别账本需单独复核"
                    )
        jobs.audit(
            db,
            "paper",
            "global-" + action,
            encode(dict(actor=actor, reason=reason, version=version)),
        )
        return stop_status(db)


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
            net_return=state["nav"] / CAPITAL - 1,
            daily_return=state.get("daily_return"),
            daily_pnl_cents=state.get("daily_pnl_cents"),
            max_drawdown=state.get("max_drawdown", 0 if row["version"] == 0 else None),
            gross_exposure=(state["nav"] - book.cash - book.receivable) / state["nav"],
            loss_streak=state.get("loss_streak", 0),
            model_health=state.get("feedback"),
            global_stop=stop_status(db),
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
        max_drawdown=0.0,
        loss_streak=0,
        pending=None,
        ledger=Ledger(CAPITAL, len(axis)).dump(),
    )
    out = jobs.data_root() / "runs" / run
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
            plan=report["protocol"].get("learning")
            if plan:
                from .path_feedback import register
                index=sessions(meta["start"],meta["end"]).index
                tail=pred[pred.decision>=str(index[-max(plan["periods"])].date())]
                register(db,run,tail.to_dict("records"),plan["periods"],index)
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


def update_book(book, panel, i, day, pending, axis, *, prior_nav=None):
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
        opens = [round(p * 100) for p in field("open")]
        relevant = [q or h for q, h in zip(order.quantity, book.qty, strict=True)]
        if monitor.abnormal(panel, i, "open", np.array(relevant, dtype=bool)):
            book.freeze("开盘异常跳空，暂停模拟交易")
        if prior_nav and book.nav(opens) <= prior_nav * (1 - monitor.DAILY_STOP):
            book.freeze("开盘损失达到限制")
        if book.frozen_reason:
            events.append(
                dict(
                    day=day,
                    decision=pending["decision"],
                    status="cancelled",
                    reason=book.frozen_reason,
                )
            )
        else:
            from .strategy_risk import LIMITS
            options = {"limit": LIMITS.single} if "model_version" in pending else {}
            events = execute(book, order, opens, limits, axis, day, pending["decision"], **options)
            if options and any(
                e.get("quantity") and abs(e["quantity"]) > panel["volume"][e["symbol"]].iloc[i] * ADV
                for e in events
            ):
                book.freeze("实际成交量不足以支持开盘参与率")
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

    model = Forecast.reload(jobs.data_root() / "runs" / run / "models" / "fold-4", names, axis)
    active = None
    if report["protocol"]["version"] == VERSION:
        raw, _ = reopen(jobs.data_root(), sid)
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
                **{
                    k: state[k]
                    for k in (
                        "loss_streak",
                        "max_drawdown",
                        "feedback",
                        "daily_return",
                        "daily_pnl_cents",
                    )
                    if k in state
                },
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
            reopen(jobs.data_root(), sid)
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
    old, _ = reopen(jobs.data_root(), state["snapshot"])
    new, meta = reopen(jobs.data_root(), sid)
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
    from .learning import inputs,require_enabled
    plan=report["protocol"].get("learning")
    if plan:
        if plan.get("network"):
            from .center_rights import snapshot
            snapshot(meta,"factor","validation","paper","risk",*(("automated",) if owner else ()))
        with jobs.connect() as db:
            require_enabled(db,plan)
    started = perf_counter_ns()
    panel, names, x, y = inputs(new,plan)
    features_us = (perf_counter_ns() - started) // 1000
    dates = panel["close"].index
    last = dates[-1]
    cal = sessions(last, last + pd.Timedelta(days=14))
    stamp = pd.Timestamp(utc())
    if stamp < cal.close.iloc[0] + pd.Timedelta(minutes=5):
        raise ValueError("未到收盘决策时刻")
    book = Ledger.restore(state["ledger"])
    stop = stop_status()
    if stop["frozen"]:
        book.freeze("全局紧急停止 · " + stop["reason"])
    state["target"] = report["protocol"].get(
        "target_exposure", TARGET if report["protocol"]["version"] == VERSION else GROSS
    )
    blockers = report.get("competition", {}).get("blockers", [])
    from . import profit_watch

    with jobs.connect() as db:
        from . import runtime_daily
        grant = runtime_daily.permit(db,run,entry["version"],stop)
        blocked = profit_watch.current(db,run) in profit_watch.BLOCK
        if entry["state"] == "paper":
            from .validation_protocol import admission_error
            from .signals import ACCOUNT_TARGET
            blocked = blocked or bool(admission_error(db, run, entry["version"]))
            if grant and not profit_watch.full_weight(db,run,entry["version"],runtime_daily.PREFIX+run):
                state["target"] = min(state["target"], ACCOUNT_TARGET * profit_watch.LIMITED_WEIGHT)
    approved = report["diagnostics"]["direction_ok"] and not blockers and not blocked
    if not approved and entry["state"] == "paper":
        book.freeze("模型准入或退化检查未通过")
    if state["pending"] and (
        entry["state"] != "paper"
        or state["pending"].get("model_version") != entry["version"]
    ):
        raise ValueError("在途委托的授权已失效")
    records = []
    for i in range(dates.get_loc(pd.Timestamp(state["day"])) + 1, len(dates)):
        day = str(dates[i].date())
        unverified = bool(state["pending"]) and (
            # Legacy plans have no account-scoped authorization.
            not grant or state["pending"].get("account_grant") != grant
            or bool(book.frozen_reason)
            or state["pending"].get("stop_version", 0) != stop["version"]
            or "archive" in meta.get("feed", {})
            or i != len(dates) - 1
            or not timely(
                meta, state["snapshot"], stamp, cal.close.iloc[0], cal.open.iloc[1]
            )
        )
        events = update_book(
            book,
            panel,
            i,
            day,
            None if unverified else state["pending"],
            axis,
            prior_nav=state["nav"],
        )
        if unverified:
            events.append(
                dict(
                    day=day,
                    decision=state["pending"]["decision"],
                    status="cancelled",
                    reason="行情或风控状态不允许执行，取消在途模拟委托",
                )
            )
            book.freeze("未核验行情不能模拟在途成交")
        closes = np.rint(panel["close"].iloc[i].to_numpy() * 100).astype(int).tolist()
        nav = book.nav(closes)
        state.update(pending=None, day=day)
        breach = monitor.mark_to_market(state, nav)
        if breach:
            book.freeze(breach)
        if monitor.abnormal(panel, i, "close", np.asarray(book.qty) > 0):
            book.freeze("持仓出现异常行情")
        records.append(
            dict(
                day=day,
                events=events,
                daily_pnl_cents=state["daily_pnl_cents"],
                daily_return=state["daily_return"],
                max_drawdown=state["max_drawdown"],
                loss_streak=state["loss_streak"],
                gross_exposure=(nav - book.cash - book.receivable) / nav,
                transaction_cost_cents=sum(
                    e.get("fee_cents", 0) + e.get("impact_cents", 0) for e in events
                ),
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
    health = monitor.feedback(run, panel, names, x, y, report)
    state["feedback"] = health
    if health["blockers"] and entry["state"] == "paper":
        book.freeze("模型保护 · " + health["blockers"][0])
    if stamp < cal.open.iloc[1] or archive:
        started = perf_counter_ns()
        forecasts = predict(run, report, axis, x, names, day, sid, stamp.isoformat())
        inference_us = (perf_counter_ns() - started) // 1000
        generated = pd.Timestamp(utc())
        if not archive and generated >= cal.open.iloc[1]:
            raise ValueError("超过下次开盘时间")
        for p in forecasts:
            p["recorded_at"] = generated.isoformat()
            p["as_of"] = pd.Timestamp(new["available_at"].max()).isoformat()
            p["expires_at"] = cal.open.iloc[1].isoformat()
            if plan and plan.get("network"):
                if health.get("deteriorated") or health.get("blockers"):
                    p["h20_state"]=8
                elif panel["volume"][p["symbol"]].tail(20).mean()*ADV < 1:
                    p["h20_state"]=9
            if archive:
                p["environment"] = "archive-replay"
        records[-1]["archive"] = archive
        on_time = not archive and len(records) == 1 and timely(
            meta, state["snapshot"], stamp, cal.close.iloc[0], cal.open.iloc[1]
        )
        if on_time:
            state["forward_days"] += 1
            records[-1]["prospective"] = True
        elif not archive:
            for p in forecasts:
                p["environment"] = "late-replay"
        # Only the account that was explicitly permitted may record a paper day.
        qualified = (
            on_time
            and not archive
            and entry["state"] == "shadow"
            and not book.frozen_reason
            and approved
            and trials.eligible_slot(run, day, prior_days)
        )
        if qualified:
            state["qualified_days"] = prior_days + 1
        started = perf_counter_ns()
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
                approved,
                on_time,
            ),
        )
        records[-1]["pipeline_us"] = dict(
            features=features_us, inference=inference_us,
            strategy=(perf_counter_ns() - started) // 1000,
        )
        if state["pending"]:
            if grant:
                state["pending"].update(account_grant=grant,stop_version=stop["version"])
            else:
                state["pending"] = None
                preview_only(records[-1])
                records[-1]["account_target"] = True
        if not archive and on_time:
            # A separate paper account may size a new plan only before expiry.
            # Carry the actual decision-time inputs, never a corrected later bar.
            for signal in records[-1]["signals"]:
                j = axis.index(signal["symbol"])
                signal["close_cents"] = int(closes[j])
                signal["factor_values"] = {
                    name: float(value) for name,value in zip(names,x[-1,j],strict=True)
                    if np.isfinite(value)
                }
                signal["factor_set_version"] = report["protocol"]["version"]
                signal["factor_complete"] = len(signal["factor_values"]) == len(names)
    state.update(snapshot=sid, ledger=book.dump())
    records[-1].update(
        checkpoint=fingerprint(state),
        pending=state["pending"],
        frozen_reason=book.frozen_reason,
        model_health=health,
        stop_version=stop["version"],
    )
    with jobs.connect() as db:
        if owner:
            from .automation import assert_owner

            assert_owner(db, owner)
        lock_stop(db, stop)
        if grant and grant != runtime_daily.permit(db,run,entry["version"],stop):
            raise ValueError("交易授权已变化，拒绝提交日线成交")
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
        if grant and records[-1].get("prospective") and records[-1].get("timely"):
            receipt = records[-1]
            uid = runtime_daily.PREFIX + run
            profit_watch.account_day(db, dict(
                mode="daily", strategy="ensemble", model=run, version=entry["version"],
                id=uid, chain=receipt["checkpoint"], fills=len(book.seen),
            ), dict(
                day=day, seq=version+1, account_id=uid, kind="DAY",
                net_return=nav/CAPITAL-1, nav=nav, current_dd=state["max_drawdown"],
                positions=[s for s,q in zip(axis,book.qty,strict=True) if q], prices=axis,
                transaction_cost_cents=receipt["transaction_cost_cents"],
                frozen=bool(book.frozen_reason),
            ), report)
        if records[-1]["qualified"]:
            from .validation_shadow import append
            append(db, run, report, entry, panel, forecasts, records[-1], state["qualified_days"])
            if pd.Timestamp(utc()) >= cal.open.iloc[1]:
                raise ValueError("影子委托未在下一次开盘前封存")
        mature(db, run, dates, axis, y, sid, utc())
        if plan:
            from .path_feedback import register,settle
            register(db,run,forecasts,plan["periods"],dates)
            settle(db,run,panel,plan,sid,utc())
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

        stop = stop_status()
        if stop["frozen"]:
            raise ValueError("全局紧急停止尚未解除")
        if get(run)["state"] in ("rejected", "quarantined"):
            raise ValueError("候选模型未获准入")
        from . import profit_watch
        with jobs.connect() as db:
            if profit_watch.current(db,run) in profit_watch.BLOCK:
                raise ValueError("盈利监测限制仍有效，须复核新版本")
        reconcile(run, state, jobs.sealed_report(run))
        data, _ = reopen(jobs.data_root(), state["snapshot"])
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
        from . import trading_control, runtime_daily
        lock_stop(db, stop if action=="resume" else stop_status(db))
        replace(db, run, version, state)
        if trading_control.grant(db)["account"]==runtime_daily.PREFIX+run:
            trading_control.disarm(db,actor,reason,cancel=False)
        jobs.audit(
            db, run, action, encode(dict(actor=actor, reason=reason, version=version))
        )
    return status(run)
