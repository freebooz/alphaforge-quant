"""Local evidence only. Pipe to docker compose exec -T api python - in UTF-8.
Run after audit-workspace-data.py. No external calls, order submission or task creation.
"""
from collections import Counter
import json
import os

from afq import (archive_diagnostics, center_governance as gov, center_rights,
                 data, jobs, lake, model_readiness, vendors)


def inspect():
    if os.getenv("AFQ_MODE") != "paper" or not os.getenv("AFQ_DB_HOST"):
        raise ValueError("仅支持本机 PostgreSQL 模拟环境")
    report = dict(as_of=data.utc(), grants={}, snapshots=[], streams=[])
    for provider in sorted(center_rights.CAPABILITIES):
        info = center_rights.rights(provider)
        report["grants"][provider] = dict(permissions=info["uses"], registered=bool(info["evidence"]),
                                            expires=info["expires"], collect=info["collect"])
    report["repair_sources"] = sorted(vendors.allowed() & {"alpaca","twelve","massive"})
    report["download"] = center_rights.archive_download()
    tables = ("model_registry model_training_epochs model_experiments factor_studies strategy_runs "
              "historical_runs validation_reviews validation_shadow forward_slots forward_plans "
              "forward_verdicts paper_actuals paper_forecasts paper_accounts sim_accounts sim_events "
              "sim_inbox sim_feedback market_partitions market_checks").split()
    with jobs.connect() as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.execute("SET LOCAL statement_timeout='30s'")
        report["tables"] = {t:db.execute("select count(*) n from "+t).fetchone()["n"]
                            if db.execute("select has_table_privilege(current_user,%s,'SELECT') ok",
                                          (t,)).fetchone()["ok"] else None for t in tables}
        current = [json.loads(r["manifest"]) for r in gov.query(db,gov.LATEST)]
        cases = gov.query(db,"SELECT stream,reason FROM center_incidents WHERE resolved IS NULL")
    blocked = {c["stream"]:c["reason"] for c in cases}
    for m in current:
        ok = gov.integrity(m)
        purposes = {k:gov.assess(m,k,ok) for k in gov.LIMITS}
        report["streams"].append(dict(id=m["id"],stream=m["stream"],provider=m["provider"],
            rows=m["rows"],asset=gov.asset(m),verified=ok,incident=blocked.get(m["stream"]),
            start=m.get("first"),last=m.get("last"),checks=purposes))
        if m["stream"]!="archive" or not ok:
            continue
        report["member_window"] = archive_diagnostics.inspect_archive(m)
        with lake.engine() as con:
            coverage=lake.partfile(jobs.ROOT/"center",m,"coverage",True)
            con.from_parquet(str(coverage)).create_view("coverage")
            report["instruments"]=[dict(symbol=r[0],first=str(r[1]),last=str(r[2]),
                expected=r[3],full=r[4],duplicates=r[5],unusual=r[6]) for r in con.execute(
                """select ticker,cast(first_day as date),cast(last_day as date),expected,
                complete_days,duplicates,unusual_actions from coverage order by ticker""").fetchall()]
            raw=jobs.ROOT/"raw"/"history"/m["raw_cache"]
            con.from_parquet(str(raw/"prices.parquet")).create_view("bars")
            # An outlier warrants investigation, never automatic deletion.
            query="""
                WITH grouped AS (
                    SELECT ticker,date,open,high,low,close,volume,source,
                           lag(close) over (partition by ticker order by date) prev
                    FROM bars WHERE hash(ticker)%8=?
                )
                SELECT count(*),count(*) filter(where close is null or not isfinite(close) or close<=0),
                       count(*) filter(where volume is null or not isfinite(volume) or volume<=0),
                       count(*) filter(where high<greatest(open,low,close) or low>least(open,high,close)),
                       count(*) filter(where prev>0 and abs(close/prev-1)>.3),
                       count(*) filter(where source='carried-patch')
                FROM grouped"""
            groups=[con.execute(query,[i]).fetchone() for i in range(8)]
            stats=[sum(column) for column in zip(*groups,strict=True)]
            report["raw_checks"]=dict(zip(("rows","bad_close","missing_or_zero_volume",
                 "range_conflicts","move_over_30pct","carried"),stats,strict=True))
    for f in sorted((jobs.ROOT/"snapshots").glob("*/manifest.json")):
        raw,m=data.reopen(jobs.ROOT,f.parent.name)
        result=dict(snapshot=m["snapshot"],symbols=m.get("symbols"),rows=len(raw),
                    dates=raw.date.nunique(),duplicate=int(raw.duplicated(["date","symbol"]).sum()),
                    pit=m.get("point_in_time"),received=m.get("received_verified"),
                    forward=m.get("forward_eligible"),sha256=m["sha256"],purposes={})
        try:
            frame=data.validate(raw)
            result.update(validated=len(frame),start=str(frame.date.min().date()),
                          last=str(frame.date.max().date()),postdated=int((frame.available_at>data.utc()).sum()))
        except (ValueError,TypeError,KeyError) as exc:
            result["validation_error"]=type(exc).__name__
        for k in gov.LIMITS:
            try:
                center_rights.snapshot(m,k,root=jobs.ROOT)
                result["purposes"][k]="通过来源与父链检查"
            except ValueError as exc:
                result["purposes"][k]=str(exc)
        report["snapshots"].append(result)
    state=model_readiness.inspect_training()
    report["training"]={k:state[k] for k in ("version","ready","blockers","snapshots","budget_left")}
    report["notices"]=dict(Counter(blocked.values()))
    return report


if __name__=="__main__":
    print(json.dumps(inspect(),ensure_ascii=False,allow_nan=False,default=str))
