"""Separate permission target for the end-of-day forward book."""

import json

from . import center_rights, forward, jobs, profit_watch
from .data import load
from .jobs import sql
from .validation_protocol import admission_error

PREFIX = "daily-"


def book(db, uid):
    run = uid.removeprefix(PREFIX)
    row = sql(
        db,
        """SELECT m.version,a.body FROM model_registry m JOIN paper_accounts a
               ON a.run_id=m.run_id WHERE m.run_id=? AND m.state='paper'""",
        (run,),
    ).fetchone()
    if not row:
        raise ValueError("日线模拟账户尚未准入")
    state = json.loads(row["body"])
    ledger = forward.Ledger.restore(state["ledger"])
    return dict(
        id=uid,
        name="日线模拟 · " + run[:8],
        mode="daily",
        model=run,
        version=row["version"],
        strategy="ensemble",
        status="RESTRICTED" if ledger.frozen_reason else "NORMAL",
        positions={
            s: dict(qty=n, locked=0)
            for s, n in zip(state["axis"], ledger.qty, strict=True)
            if n
        },
        state=state,
        issues=[],
        scale=1,
    )


def check(db, b, add):
    run = b["model"]
    state = b["state"]
    try:
        forward.reconcile(run, state, jobs.sealed_report(run))
        add("日线账本核对", "")
    except (ValueError, KeyError, OSError):
        add("日线账本核对", "缺少有效封存与账本核对证据")
    add(
        "模型、策略和盈利准入",
        admission_error(db, run, b["version"], account_id=b["id"])
        or (
            "盈利监测暂停增仓"
            if profit_watch.current(db, run) in profit_watch.BLOCK
            else ""
        ),
    )
    try:
        meta = load(jobs.data_root() / "snapshots" / state["snapshot"] / "manifest.json")
        center_rights.snapshot(meta, "paper", "risk")
        add("日线行情授权", "")
    except (ValueError, KeyError, OSError):
        add("日线行情授权", "缺少有效模拟及风控授权")


def permit(db, run, version, stop):
    from . import trading_control as trading

    g = trading.grant(db)
    if g["account"] != PREFIX + run or g["mode"] != "PAPER_ENABLED" or stop["frozen"]:
        return None
    b = book(db, g["account"])
    if b["version"] == version and trading.effective(db, b, stop) == "PAPER_ENABLED":
        return g["version"]
    return None


def cancel(db, uid):
    if not uid.startswith(PREFIX):
        return
    run = uid.removeprefix(PREFIX)
    row = sql(db, "SELECT * FROM paper_accounts WHERE run_id=?", (run,)).fetchone()
    if row:
        try:
            state = json.loads(row["body"])
            if state.get("pending"):
                state["pending"] = None
                forward.replace(db, run, row["version"], state)
        except (ValueError, TypeError, KeyError):
            jobs.audit(db, run, "trade-fault", "日线账本异常，授权已收回，请人工核对")
