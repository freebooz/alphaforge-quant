"""Read-only local ledger replay. Exit 2 means an execution veto, 1 an integrity error."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from afq import jobs
from afq.validation_center import audit_record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True)
    args = parser.parse_args()
    uri = (jobs.ROOT / "jobs.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT * FROM historical_evidence WHERE run_id=?", (args.run,)
        ).fetchone()
        if not row:
            parser.error("未找到该任务的封存证据")
        result = audit_record(row)
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    return 2 if result["invalid_strategies"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
