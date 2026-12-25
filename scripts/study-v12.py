"""Re-run the two declared, already seen cohorts in a restored SQLite workspace."""

from pathlib import Path
import sys
import os
import argparse
import json

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from afq import jobs, forward
    from afq.data import reopen

    p = argparse.ArgumentParser()
    p.add_argument("--cohort", choices=["4", "12", "both"], default="both")
    p.add_argument("--batch", default="first")
    args = p.parse_args()
    if (
        os.getenv("AFQ_DB_HOST")
        or jobs.ROOT == (ROOT / "afq-data").resolve()
        or not (jobs.ROOT / "jobs.db").is_file()
    ):
        p.error("请先用 AFQ_DATA_DIR 指定已恢复的隔离 SQLite 副本")
    jobs.migrate()
    for label, sid in [("4", "b2f29d10c0101413344a"), ("12", "58b2f29606e84545b5ca")]:
        if args.cohort not in ("both", label):
            continue
        _, meta = reopen(jobs.ROOT, sid)
        assert len(meta["axis"]) == int(label) + 1 and meta["point_in_time"]
        path = jobs.ROOT / "snapshots" / sid / "bars.parquet"
        jid = jobs.submit("v12-" + args.batch + "-" + sid, 5, True, str(path))
        print("job", jid, "cohort", label, flush=True)
        jobs.run_one(jid)
        row = jobs.jobs(jid)[0]
        if row["state"] != "done":
            raise RuntimeError(row["note"])
        rid = row["run_id"]
        report = jobs.sealed_report(rid)
        account = forward.advance(rid, sid)
        assert not account["qualified_days"] and not account["outstanding"]
        print(
            json.dumps(
                dict(
                    run=rid,
                    cohort=label,
                    gate=report["gate"],
                    blockers=report["competition"]["blockers"],
                    runtime=report["runtime_seconds"],
                    paper_nav=account.get("nav_cents"),
                    qualified=account["qualified_days"],
                ),
                ensure_ascii=False,
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
