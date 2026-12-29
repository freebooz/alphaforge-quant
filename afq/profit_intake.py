"""Consume immutable upstream events once. No search or parameter updates here."""

import json
from uuid import uuid4

from . import jobs, strategy_jobs, factor_jobs, profit_policy as policy
from .jobs import sql
from .data import utc, digest
from .strategy_rules import encode


def compare_versions(new, old):
    more_risk = new["max_drawdown"] > old["max_drawdown"]
    gain = new["net_return"] - old["net_return"]
    higher_ratio = (
        new.get("sharpe") is not None
        and old.get("sharpe") is not None
        and new["sharpe"] > old["sharpe"]
    )
    return dict(
        delta=gain,
        risk_increased=more_risk,
        improved=bool(
            gain > 0
            and higher_ratio
            and not more_risk
            and new["max_drawdown"] < policy.LIMIT
        ),
        auto_replace=False,
    )


def inspect(db, topic, source, seal):
    if topic == "factor":
        data = (factor_jobs.output(source) / (seal + ".json")).read_bytes()
        if digest(data) != seal:
            raise ValueError("因子证据校验失败")
        result = json.loads(data)
        return dict(
            summary="因子增量贡献复核",
            status=policy.GAP,
            candidates=[
                dict(
                    id=r["id"],
                    decline=r["decline"],
                    adjusted=r["adjusted"],
                    coverage=r["coverage"],
                    reason=r["veto"],
                    value="待增量对照",
                )
                for r in result["definitions"]
            ],
            blockers=result["veto"],
            count=result["tested"],
            seal=seal,
        )
    if topic == "strategy":
        result = strategy_jobs.read_report(db, source)
        rows = result["results"]
        candidates = []
        for k, row in rows.items():
            v = row["validation"]["metrics"]
            s = row["shadow"]["metrics"]
            denied = (
                v["max_drawdown"] >= policy.LIMIT
                or s["max_drawdown"] >= policy.LIMIT
                or (v["closed"] >= 30 and (v["expectation"] or 0) <= 0)
            )
            candidates.append(
                dict(
                    id=row["id"],
                    name=row["name"],
                    status=policy.FAIL if denied else policy.GAP,
                    net=v["net_return"],
                    historical_shadow=s["net_return"],
                    reasons=row["validation_result"]["blockers"],
                )
            )
        return dict(
            summary="新旧策略风险收益复核",
            status=policy.FAIL
            if all(x["status"] == policy.FAIL for x in candidates)
            else policy.GAP,
            comparison=compare_versions(
                rows["challenger"]["validation"]["metrics"],
                rows["adaptive"]["validation"]["metrics"],
            ),
            candidates=candidates,
            count=len(candidates),
            seal=seal,
        )
    report = jobs.sealed_report(source, readonly=True)
    blockers = report.get("validation", {}).get("blockers", [])
    return dict(
        summary="模型方向与样本外复核",
        status=policy.FAIL if not report["diagnostics"]["direction_ok"] else policy.GAP,
        blockers=blockers,
        count=1,
        seal=seal,
    )


def consume():
    sources = {
        "factor": ("factor_studies", "id", "seal", "state='done'", "因子库"),
        "strategy": ("strategy_evidence", "id", "seal", "1=1", "交易策略中心"),
        "model": ("run_seals", "run_id", "sha256", "1=1", "AI模型训练中心"),
    }
    for topic, (table, pk, field, cond, center) in sources.items():
        with jobs.connect() as db:
            row = sql(
                db,
                f"""SELECT {pk} AS source,{field} AS seal FROM {table} t WHERE {cond}
                AND NOT EXISTS(SELECT 1 FROM profit_triggers p WHERE p.topic=? AND p.source_id=t.{pk})
                ORDER BY {pk} LIMIT 1""",
                (topic,),
            ).fetchone()
            if not row:
                continue
            source = row["source"]
            try:
                data = inspect(db, topic, source, row["seal"])
            except (ValueError, KeyError, OSError, TypeError):
                data = dict(
                    status=policy.GAP,
                    summary="上游版本无法完整核验，须重新送审",
                    count=None,
                    seal=row["seal"],
                )
            now = utc()
            if sql(
                db,
                "INSERT INTO profit_triggers VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                (
                    topic,
                    source,
                    now,
                    encode(dict(data, paper_allowed=False, version=policy.VERSION)),
                ),
            ).rowcount:
                sql(
                    db,
                    "INSERT INTO profit_feedback VALUES(?,?,?,?,?,?)",
                    (
                        uuid4().hex,
                        source,
                        topic,
                        center,
                        data["summary"] + " · " + data["status"] + "，以新证据复验",
                        now,
                    ),
                )
