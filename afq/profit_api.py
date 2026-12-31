"""Profitability UI reads sealed evidence, never accepts metrics or authorization flags."""

from __future__ import annotations
import json
from fastapi import APIRouter, HTTPException
from . import jobs, profit_jobs as queue, profit_watch, profit_policy as policy
from .backtest_data import NAMES
from .data import load
from .jobs import sql
from .strategy_rules import encode

router = APIRouter(prefix="/profit")


@router.get("/independent")
def independent_status():
    from .validation_center import overview
    with jobs.connect() as db:
        return dict(overview(db), names=NAMES, rules=policy.RULES, live_trading=False)


@router.get("")
def dashboard():
    from .validation_center import overview
    latest = jobs.data_root() / "history/latest.json"
    dataset = load(latest)["snapshot"] if latest.exists() else None
    revision = queue.version()
    historical_code = queue.history.code_id()
    with jobs.connect() as db:
        runs = []
        for row in sql(
            db,
            """SELECT q.id,q.created,q.changed,q.state,q.note,q.backtest_id,q.rule_version,
            q.config,q.source,e.summary,e.next_validation,h.state AS upstream,h.progress,h.plan,h.note AS progress_note
            FROM profit_queue q JOIN historical_runs h ON q.backtest_id=h.id
            LEFT JOIN profit_evidence e ON q.id=e.validation_id ORDER BY q.created DESC LIMIT 60""",
        ):
            item = dict(row)
            cfg = json.loads(item.pop("config"))
            item["settings"] = cfg["settings"]
            plan = json.loads(item.pop("plan"))
            item["dataset"] = plan.get("dataset")
            item["stale"] = (
                not item["dataset"]
                or item["dataset"] != dataset
                or cfg["code"] != revision
                or plan.get("code") != historical_code
                or item["rule_version"] != policy.VERSION
            )
            item["summary"] = json.loads(item["summary"] or "{}")
            runs.append(item)
        holdouts = [
            dict(r)
            for r in sql(
                db,
                """SELECT p.run_id,p.registered_at,p.first_day,p.last_day,
            p.family,v.reviewed_at,CASE WHEN v.run_id IS NULL THEN 0 ELSE 1 END AS uses
            FROM forward_plans p LEFT JOIN forward_verdicts v ON p.run_id=v.run_id ORDER BY p.registered_at DESC LIMIT 60""",
            )
        ]
        watch = [
            dict(r) | dict(body=json.loads(r["body"]))
            for r in sql(
                db, "SELECT * FROM profit_watch ORDER BY day DESC,created DESC LIMIT 80"
            )
        ]
        feedback = profit_watch.tasks(db)
        independent = overview(db)
        events = [
            dict(
                topic=r["topic"],
                source_id=r["source_id"],
                created=r["created"],
                **json.loads(r["body"]),
            )
            for r in sql(
                db, "SELECT * FROM profit_triggers ORDER BY created DESC LIMIT 60"
            )
        ]
        registry = [
            dict(r)
            for r in sql(db, "SELECT run_id,state,version,reason FROM model_registry")
        ]
        risk = dict(
            sql(db, "SELECT frozen,reason FROM paper_stop WHERE id=1").fetchone()
        )
    return dict(
        names=NAMES,
        independent=independent,
        runs=runs,
        registry=registry,
        feedback=feedback,
        holdouts=holdouts,
        watch=watch,
        events=events,
        risk=risk,
        dataset=dataset,
        defaults=queue.Request().model_dump(),
        rules=policy.RULES,
        rule_version=policy.VERSION,
        live_trading=False,
    )


@router.post("", status_code=202)
def submit(body: queue.Request, repeat: bool = False):
    try:
        return dict(id=queue.register(body, repeat=repeat))
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(
            422, "请核对历史归档及验证计划 · " + str(exc)[:170]
        ) from None


@router.get("/{uid}")
def record(uid: str):
    try:
        with jobs.connect() as db:
            return queue.read(db, uid)
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(409, "证据不可用 · " + str(exc)[:150]) from None


@router.get("/{uid}/export")
def export_record(uid: str):
    # Preserve signed zeros and the ledger's original numeric precision in browsers.
    return {"document": encode(record(uid))}
