"""Read-only audit in the Compose API container, with counts and no credentials.

PowerShell: Get-Content -Raw -Encoding UTF8 scripts/audit-workspace-data.py |
    docker compose exec -T api python -
"""
from collections import Counter
import json
import os
from pathlib import Path

from afq import center, center_governance as governance, data, equity_archive, history, jobs, lake


def audit():
    if os.environ.get("AFQ_MODE") != "paper" or not os.getenv("AFQ_DB_HOST"):
        raise ValueError("仅支持本项目的 PostgreSQL 模拟环境")
    root = jobs.ROOT
    result = dict(as_of=data.utc(), mode="paper")
    with jobs.connect() as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.execute("SET LOCAL statement_timeout='30s'")
        result["tables"] = {}
        for name in ("market_partitions", "center_parts", "center_reviews", "center_tasks",
                     "jobs", "model_registry", "factor_studies", "strategy_runs",
                     "historical_runs", "validation_reviews", "sim_accounts",
                     "paper_accounts", "automation_runs"):
            if db.execute("SELECT has_table_privilege(current_user,%s,'SELECT') AS ok",
                          (name,)).fetchone()["ok"]:
                result["tables"][name] = db.execute("SELECT count(*) AS n FROM " + name).fetchone()["n"]
        result["tasks"] = governance.query(db, """SELECT provider,state,count(*) AS n
              FROM center_tasks GROUP BY provider,state ORDER BY provider,state""")
        result["incidents"] = governance.query(db, """SELECT state,reason,count(*) AS n
              FROM center_incidents WHERE resolved IS NULL GROUP BY state,reason""")
        versions = [json.loads(r["manifest"]) for r in governance.query(db, governance.LATEST)]
    invalid = [m["stream"] for m in versions if not governance.integrity(m)]
    result["current"] = dict(streams=len(versions), unverified=invalid,
                             rows=sum(m["rows"] for m in versions))
    result["providers"] = [p["provider"] for p in governance.sources() if p["ready"]]
    archive = next((m for m in versions if m["stream"] == "archive"), None)
    if archive:
        src, receipt = lake.archive_source(root)
        sid = archive["archive"]
        if not (sid == receipt["archive"] and receipt["source_files"] == archive["source_files"]):
            raise ValueError("归档和采集分区版本不符")
        meta = data.load(root / "history/latest.json")
        for group, folder in ((meta["checksums"], root / "history" / sid), (meta["sources"], src)):
            for name, item in group.items():
                expected = item["sha256"] if isinstance(item, dict) else item
                if Path(name).name != name or history.checksum(folder / name) != expected:
                    raise ValueError("历史文件摘要不符")
        result["history"] = dict(snapshot=sid, sessions=meta["expected_sessions"],
                                 members={k: meta["members"].get(k) for k in (
                                     "tickers", "observed", "end", "full_ohlcv", "excluded", "missing")},
                                 windows=governance.windows(root, sid, str(center.dates()[1])))
        result["archive"] = {k: archive[k] for k in (
            "first", "last", "rows", "securities", "zero", "full", "expected", "missing", "gaps")}
        result["admission"] = {}
        for purpose in governance.LIMITS:
            check = governance.assess(archive, purpose, "archive" not in invalid)
            result["admission"][purpose] = {k: check[k] for k in ("admitted", "veto", "score", "minimum")}
    result["snapshots"] = []
    for path in (root / "snapshots").glob("*/manifest.json"):
        frame, info = data.reopen(root, path.parent.name)
        if len(frame) != info["rows"] or frame.duplicated(["date", "symbol"]).any():
            raise ValueError("快照记录总量或唯一性异常")
        result["snapshots"].append({k: info.get(k) for k in (
            "snapshot", "start", "end", "rows", "forward_eligible", "received_verified")})
    doc = equity_archive.inventory(root)
    if doc:
        totals = Counter()
        for code, row in doc["securities"].items():
            if code != row["code"] or sum(p["rows"] for p in row["parts"]) != row["rows"]:
                raise ValueError("目录与分区不一致")
            totals.update({k: row[k] for k in ("rows", "full", "gaps")})
            totals.update(dict(instruments=1, partitions=len(row["parts"])))
            for p in row["parts"]:
                sha = p["sha256"]
                equity_archive.checked(equity_archive.block(root / "browse-us", sha), sha)
        if any(doc["summary"][k] != count for k, count in totals.items()):
            raise ValueError("独立浏览库汇总不一致")
        result["browse"] = doc["summary"]
    result["samples"] = equity_archive.sample_page(root, 0, 0)["series"]
    return result


if __name__ == "__main__":
    report = audit()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["current"]["unverified"]:
        raise SystemExit(1)
