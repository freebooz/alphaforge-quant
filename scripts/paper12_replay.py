"""Replay frozen historical bars through an isolated automatic plan. No clock edits."""

from pathlib import Path
import json
import os
import tempfile

import pandas as pd

from afq import automation, data, feeds, forward, jobs, portfolio, signals, trials


def require(valid, message):
    if not valid:
        raise RuntimeError(message)


def execute(root):
    jobs.ROOT = root
    os.environ.update(AFQ_DATA_DIR=str(root), AFQ_MODE="paper", AFQ_ARCHIVE_POLL="0")
    os.environ.pop("AFQ_DB_HOST", None)
    jobs.migrate()
    # The already-seen V1.1 source is only a regression input.
    full, meta = data.reopen(jobs.BASE / "afq-data", "58b2f29606e84545b5ca")
    added = full.date.unique()[-20:]
    seed = root / "research-inputs" / "90aebdc6efb550d21a4a" / "truncated.parquet"
    seed.parent.mkdir(parents=True)
    full[full.date < added[0]].to_parquet(seed, index=False)
    _, source = data.snapshot(root, seed, True)
    automation.start(source["snapshot"], "Archive-Replay", 1, 20)
    automation.tick()
    initial = automation.status()
    jobs.run_one(initial["job"])
    automation.tick()
    seed_state = automation.status()
    rid = seed_state["run"]
    require(rid and not seed_state["live_trading"], seed_state["note"])
    for i, day in enumerate(added, 1):
        label = str(pd.Timestamp(day).date())
        payload = full[full.date == day].to_csv(index=False).encode("utf8")
        proof = dict(snapshot=meta["snapshot"], sha256=meta["sha256"], day=label)
        feeds.publish(payload, label, "Archive-Replay", archive=proof)
        require(
            feeds.publish(payload, label, "Archive-Replay", archive=proof)["duplicate"],
            "duplicate",
        )
        automation.tick()
        state = automation.status()
        require(state["day"] == label and state["count"] == i, state["note"])
        status = forward.status(rid)
        require(
            not status["outstanding"]
            and not status["qualified_days"]
            and not status["forward_days"]
            and status["cash_cents"] == 10_000_000,
            "archived data moved risk or received prospective credit",
        )
        if i == 10:
            jobs.migrate()
            require(
                forward.advance(rid, state["snapshot"]) == status,
                "non-idempotent restart",
            )
        print(i, label, status["matured"], flush=True)
    last, _ = data.reopen(root, state["snapshot"])
    pd.testing.assert_frame_equal(
        full, last, check_dtype=False, check_exact=False, rtol=1e-10, atol=1e-9
    )
    daily = signals.latest(rid)
    require(
        daily["source"] == "catchup"
        and len(daily["signals"]) == 12
        and not daily["executable"],
        "risk",
    )
    require(status["matured"] == 480 and status["pending"] == 240, "outcome count")
    previews = {}
    for method in portfolio.METHODS:
        try:
            previews[method] = portfolio.preview(rid, method)
        except ValueError as exc:
            previews[method] = dict(blocked=str(exc))
    automation.tick()
    next_job = automation.status()
    require(next_job["job"] != initial["job"], next_job["note"])
    jobs.run_one(next_job["job"])
    automation.tick()
    final = automation.status()
    require(final["challenger"] and final["run"] == rid, final["note"])
    automation.tick()
    require(len(jobs.jobs()) == 2, "duplicate retraining")
    with jobs.connect() as db:
        days = [
            json.loads(r["body"])
            for r in jobs.sql(
                db, "SELECT body FROM paper_days WHERE run_id=? ORDER BY day", (rid,)
            )
        ]
    require(
        len(days) == 20
        and all(d["reconciled"] and d["archive"] and not d["events"] for d in days),
        "incomplete replay",
    )
    return dict(
        source=meta["snapshot"],
        seed=source["snapshot"],
        snapshot=state["snapshot"],
        run=rid,
        challenger=final["challenger"],
        first=days[0]["day"],
        last=days[-1]["day"],
        daily_records=len(days),
        archivals_only=True,
        rechecked_days=sum(d["reconciled"] for d in days),
        status=status,
        previews=previews,
        monitor=state["monitor"],
        trigger=next_job["trigger"],
        seed_evolution=seed_state["last_evolution"],
        evolution=final["last_evolution"],
        trials=trials.summary(),
        live_trading=final["live_trading"],
    )


if __name__ == "__main__":
    parent = jobs.BASE / ".dev" / "v12-paper"
    parent.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="replay-", dir=parent))
    print(folder, flush=True)
    result = execute(folder)
    data.save(folder / "summary.json", result)
    print("OK", result["run"], result["challenger"], result["trigger"])
