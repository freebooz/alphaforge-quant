"""Historical research endpoints share the existing /api/v1 access policy."""

import json
from typing import Literal
from fastapi import APIRouter, HTTPException, Query

from . import jobs, backtest_jobs as service
from .backtest_data import Config, NAMES, STRESS
from .data import digest, load
from .strategy_rules import encode

router = APIRouter(prefix="/historical")


def checked(fn, *args):
    try:
        return fn(*args)
    except FileNotFoundError:
        raise HTTPException(409, "缺少历史归档或回测证据，请在采集中心核对") from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("")
def index():
    with jobs.connect() as db:
        rows = jobs.sql(
            db,
            """SELECT id,state,note,priority,progress,created,changed,started,config,plan,checkpoints
                 FROM historical_runs ORDER BY created DESC LIMIT 50""",
        ).fetchall()
        counts = jobs.sql(
            db, "SELECT state,count(*) AS n FROM historical_runs GROUP BY state"
        ).fetchall()
    latest = jobs.data_root() / "history/latest.json"
    sid = load(latest)["snapshot"] if latest.exists() else None
    version = service.code_id()

    def task(row):
        plan = json.loads(row["plan"])
        return dict(row) | dict(
            config=json.loads(row["config"]),
            plan=plan,
            checkpoints=list(json.loads(row["checkpoints"])),
            revised=plan.get("dataset") != sid,
            code_changed=plan.get("code") != version,
        )

    return dict(
        names=NAMES,
        stress=STRESS,
        defaults=Config().model_dump(),
        dataset=sid,
        counts={r["state"]: r["n"] for r in counts},
        runs=[task(r) for r in rows],
    )


@router.post("/preview")
def preview(body: Config):
    plan = checked(service.pin, body)
    return plan | dict(
        fingerprint=digest((encode(body.model_dump()) + encode(plan)).encode())
    )


@router.post("", status_code=202)
def submit(
    body: Config,
    priority: int = Query(5, ge=1, le=9),
    repeat: bool = False,
    fingerprint: str | None = Query(None, pattern="^[a-f0-9]{64}$"),
):
    return {"id": checked(service.submit, body, priority, repeat, fingerprint)}


@router.post("/{jid}/{action}")
def control(jid: str, action: Literal["pause", "continue", "cancel"]):
    return checked(service.control, jid, action)


def evidence(jid):
    with jobs.connect() as db:
        r = jobs.sql(
            db, "SELECT * FROM historical_evidence WHERE run_id=?", (jid,)
        ).fetchone()
    if not r:
        raise HTTPException(404, "暂无封存证据")
    return r


@router.get("/{jid}/feedback")
def feedback(jid: str):
    return json.loads(evidence(jid)["feedback"])


@router.get("/{jid}/review")
def review(jid: str):
    """Only show downstream results linked to this exact sealed experiment."""
    from . import profit_jobs, profit_policy

    record = evidence(jid)
    with jobs.connect() as db:
        row = jobs.sql(
            db,
            """SELECT id,state,note FROM profit_queue WHERE backtest_id=?
               ORDER BY created DESC,id DESC LIMIT 1""",
            (jid,),
        ).fetchone()
        if not row:
            return dict(state="unreviewed", paper_allowed=False)
        result = dict(row) | dict(paper_allowed=False)
        if row["state"] != "done":
            return result
        audit = checked(profit_jobs.read, db, row["id"])
    if (
        audit.get("backtest_ids") != [jid]
        or audit.get("backtest_seal") != record["seal"]
    ):
        raise HTTPException(409, "审核引用的历史任务或证据摘要不匹配")
    latest = jobs.data_root() / "history/latest.json"
    dataset = load(latest)["snapshot"] if latest.exists() else None
    stale = (
        not dataset
        or dataset != audit["dataset_version"]
        or audit["plan"]["code"] != service.code_id()
        or audit["config"]["code"] != profit_jobs.version()
        or audit["validation_rule_version"] != profit_policy.VERSION
    )
    return result | dict(
        stale=stale,
        completed=audit["completed_at"],
        rule=audit["validation_rule_version"],
        results={
            k: {
                key: v[key]
                for key in (
                    "admission_status",
                    "validation_status",
                    "risk_level",
                    "evidence_confidence",
                    "feedback",
                )
            }
            for k, v in audit["results"].items()
        },
    )


@router.get("/{jid}")
def report(jid: str):
    from .validation_center import historical_review
    rec = evidence(jid)
    data = checked(service.get, rec["seal"])
    if data["backtest_id"] != jid or data["configuration_fingerprint"] != rec["fingerprint"]:
        raise HTTPException(409, "回放证据与任务不匹配")
    with jobs.connect() as db:
        audit = historical_review(db, jid)
    if audit and audit["seal"] == rec["seal"]:
        data["ledger_review"] = audit
    return data


@router.get("/{jid}/replay/{strategy}")
def replay(
    jid: str,
    strategy: str,
    offset: int = Query(0, ge=0),
    symbol: str | None = Query(None, pattern="^[A-Z0-9.-]{1,32}$"),
):
    from . import rooms
    symbol = symbol or rooms.current.get().benchmark
    record = report(jid)
    ledger = record["strategies"].get(strategy, {}).get("ledger")
    if not ledger or offset >= len(record["days"]):
        raise HTTPException(404, "无此回放或该任务为快速模式")
    # The chart and event stream end at the selected close, including across chunk boundaries.
    first = max(0, offset - 59)
    previous = []
    for n in range(first // 63, offset // 63 + 1):
        previous.extend(
            checked(service.get, ledger[n])[
                max(0, first - 63 * n) : offset - 63 * n + 1
            ]
        )
    return previous[-1] | dict(
        candles=[
            dict(
                day=d["day"],
                bar=d["bars"].get(symbol),
                trades=[
                    e["qty"]
                    for e in d["events"]
                    if e["symbol"] == symbol and e.get("price")
                ],
            )
            for d in previous
        ]
    )
