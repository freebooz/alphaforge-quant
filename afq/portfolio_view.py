"""Read-only presentation of registry evidence. Writes still use the original locked checks."""

import json
from typing import Annotated

from fastapi import APIRouter, Query
import pandas as pd

from . import data, feeds, jobs, runtime_control, strategy_continuous as portfolios
from . import strategy_evolution as evolution, strategy_jobs as queue
from .jobs import sql
from .policy import FORWARD_MIN
from .strategy_rules import NAMES

router = APIRouter(prefix="/strategies")


def conditions(db, jid, mode, meta, common):
    existing = sql(
        db, "SELECT id FROM strategy_mandates WHERE study=? AND mode=?", (jid, mode)
    ).fetchone()
    reasons = list(common)
    if meta:
        try:
            portfolios.rights(meta, mode)
        except ValueError as exc:
            reasons.append(dict(message=str(exc), page="sources"))
        if mode == "observe":
            auto = sql(db, "SELECT enabled,body FROM automation WHERE id=1").fetchone()
            if not auto or not auto["enabled"]:
                reasons.append(
                    dict(message="自动日线计划尚未启用", page="runtime?tab=plan")
                )
            elif json.loads(auto["body"]).get("snapshot") != meta["snapshot"]:
                reasons.append(
                    dict(message="自动计划和研究使用的快照不同", page="plan")
                )
            if pd.Timestamp(data.utc()) >= feeds.clock(meta["end"])[1]:
                reasons.append(
                    dict(
                        message="已过首个观察日开盘时间，需使用新日线完成研究",
                        page="runtime?tab=strategy",
                    )
                )
    if (
        not existing
        and sql(
            db,
            """SELECT 1 FROM strategy_mandates m LEFT JOIN strategy_books b ON m.id=b.id
        WHERE m.mode=? AND (m.enabled=1 OR (m.mode='observe' AND b.seq>0))
        AND COALESCE(b.note,'')<>'历史演练完成'""",
            (mode,),
        ).fetchone()
    ):
        reasons.append(dict(message="同类型组合仍在运行或管理退出", page="portfolio"))
    return dict(
        existing=existing["id"] if existing else None,
        issues=reasons,
        ready=bool(meta and not reasons and not existing),
    )


def context(db, study=None):
    studies = [
        dict(r)
        for r in sql(
            db,
            """SELECT r.id,r.created,r.sid FROM strategy_runs r
        JOIN strategy_evidence e ON e.id=r.id WHERE r.state='done' ORDER BY r.created DESC""",
        )
    ]
    jid = study or (studies[0]["id"] if studies else None)
    common = []
    runtime = runtime_control.read(db)
    stop = sql(db, "SELECT frozen,reason FROM paper_stop WHERE id=1").fetchone()
    if not runtime_control.permits(runtime, "strategy"):
        common.append(
            dict(message="策略调度已暂停或不在运行时段", page="runtime?tab=schedule")
        )
    if stop["frozen"]:
        common.append(
            dict(
                message="全局风控已冻结 · " + (stop["reason"] or "请核验"), page="risk"
            )
        )
    runtime_issues = list(common)
    meta = None
    device = None
    try:
        if not jid or not any(s["id"] == jid for s in studies):
            raise ValueError(
                "请选择一份已封存的策略研究" if study else "暂无已封存的策略研究"
            )
        report = queue.read_report(db, jid)
        meta = report["meta"]
        device = report.get("runtime", {}).get("device")
        portfolios.sources(report["config"])
        queue.check_factors(db)
    except (KeyError, ValueError, OSError, TypeError) as exc:
        common.append(
            dict(
                message=str(exc)
                if isinstance(exc, ValueError)
                else "封存文件缺失或内容异常",
                page="runtime?tab=strategy",
            )
        )
    return dict(
        studies=studies,
        selected=jid,
        device=device,
        end=meta["end"] if meta else None,
        checked=data.utc(),
        runtime_issues=runtime_issues,
        names=NAMES,
        rules=dict(
            forward_days=FORWARD_MIN,
            minimum_gain=evolution.MIN_GAIN,
            windows=evolution.WINDOWS,
        ),
        modes={
            mode: conditions(db, jid, mode, meta, common) for mode in portfolios.MODES
        },
    )


@router.get("/portfolio-context")
def portfolio_context(
    study: Annotated[str, Query(pattern="^[a-f0-9]{32}$")] | None = None,
):
    with jobs.connect() as db:
        return context(db, study)
