"""Select a healthy *already approved* paper account for monitoring, never place orders."""

import json

from . import jobs, forward, profit_watch


def pick(cfg, observed, meta):
    """Called only after advancing all registered accounts to one verified snapshot.

    Keep questions of replacement eligibility separate from the independent ledgers.
    A new approved account can supersede an older one. Failed models cannot promote
    a research challenger, unfreeze a ledger, or transfer cash or pending orders.
    """
    previous = cfg.get("paper_monitor")
    healthy = None
    primary = None
    failures = {}
    with jobs.connect() as db:
        if forward.stop_status(db)["frozen"]:
            reason = "全局风控已冻结"
        else:
            reason = ""
        for rid in observed:
            row = jobs.sql(
                db,
                """SELECT m.state, a.body FROM model_registry m
                       LEFT JOIN paper_accounts a ON m.run_id=a.run_id WHERE m.run_id=?""",
                (rid,),
            ).fetchone()
            if row is None or row["state"] != "paper":
                if rid == previous:
                    failures[rid] = "已隔离或撤销资格"
                continue
            primary = primary or rid
            state = json.loads(row["body"]) if row["body"] else {}
            feedback = state.get("feedback", {})
            ledger = state.get("ledger", {})
            error = reason
            if not error and (
                state.get("axis") != cfg["axis"]
                or state.get("snapshot") != meta["snapshot"]
                or state.get("day") != meta["end"]
            ):
                error = "账户日期或股票池不一致"
            if not error and ("frozen_reason" not in ledger or ledger["frozen_reason"]):
                error = ledger.get("frozen_reason") or "账本缺少风控状态"
            if not error and profit_watch.current(db, rid) in profit_watch.BLOCK:
                error = "盈利监测已限制"
            if not error and (
                feedback.get("protected")
                or feedback.get("deteriorated")
                or feedback.get("blockers")
            ):
                error = "保护区间或到期指标异常"
            if error:
                failures[rid] = error
            elif not healthy:
                healthy = rid

    # A prior paper account removed by quarantine may not be in 'observed'.
    if (
        not previous
        and not healthy
        and not failures
        and not cfg.get("paper_monitor_stopped")
    ):
        return None if reason else next(iter(observed), None)
    source = previous or primary
    if source and source != healthy and (source in failures or source not in observed):
        event = dict(
            day=meta["end"],
            source=source,
            target=healthy,
            reason=failures.get(source, "已隔离或撤销资格"),
            snapshot=meta["snapshot"],
        )
        if previous or not cfg.get("paper_monitor_stopped"):
            cfg["last_recovery"] = event
    cfg.update(paper_monitor=healthy, paper_monitor_stopped=not healthy)
    return healthy
