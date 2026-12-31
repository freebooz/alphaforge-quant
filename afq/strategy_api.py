"""Strategy research is reachable under the existing local API role policy."""

from dataclasses import asdict
from typing import Annotated, Literal
import json
from fastapi import APIRouter, HTTPException, Header
from pydantic import Field

from . import jobs, strategy_jobs as queue, strategy_continuous as portfolios
from .jobs import sql
from .data import load
from .strategy_rules import (
    NAMES,
    VERSION,
    REGIMES,
    NO_BUY,
    preset,
    Strict,
    Rule,
    Plan,
    encode,
)
from .strategy_risk import LIMITS

router = APIRouter(prefix="/strategies")
ID = Annotated[str, Field(pattern="^[a-f0-9]{32}$")]


class Entry(Strict):
    code: str = Field("", pattern="^([a-f0-9]{20})?$")
    revision: int = Field(0, ge=0)
    name: str = Field(min_length=1, max_length=60)
    rule: Rule
    enabled: bool = True
    restore: int | None = Field(None, ge=1)


class Policy(Strict):
    version: int = Field(ge=0)
    enabled: bool
    plan: Plan | None = None


class Rotation(Strict):
    incumbent: ID
    candidate: ID
    version: int = Field(ge=1)


class Mandate(Strict):
    study: ID
    mode: Literal["rehearsal", "observe"]


class MandateControl(Strict):
    revision: int = Field(ge=1)
    enabled: bool


@router.get("/continuous")
def portfolios_list():
    with jobs.connect() as db:
        return call(portfolios.overview, db)


@router.post("/continuous", status_code=202)
def enroll_portfolio(body: Mandate):
    with jobs.connect() as db:
        return dict(id=call(portfolios.register, db, body.study, body.mode))


@router.get("/continuous/{uid}")
def portfolio_day(uid: ID, seq: int | None = None):
    with jobs.connect() as db:
        return call(portfolios.detail, db, uid, seq)


@router.post("/continuous/{uid}")
def portfolio_control(uid: ID, body: MandateControl):
    with jobs.connect() as db:
        call(portfolios.control, db, uid, body.revision, body.enabled)
        return dict(revision=body.revision + 1, enabled=body.enabled)


@router.get("/rotation")
def accounts():
    from .strategy_rotation import overview
    from .policy import FORWARD_MIN

    with jobs.connect() as db:
        return dict(accounts=overview(db), sessions=FORWARD_MIN)


@router.post("/rotation/{account}")
def register(
    account: ID,
    body: Rotation,
    key: str = Header(alias="Idempotency-Key", pattern="^[a-zA-Z0-9._-]{1,100}$"),
):
    from .sim_store import transact
    from .strategy_rotation import enroll

    def apply(db, engine, stop, now):
        enroll(db, engine, stop, **body.model_dump())
        return engine, engine.b["rotation"]

    return call(transact, account, key, body.model_dump(), apply)


def call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (ValueError, KeyError, OSError, TypeError) as exc:
        raise HTTPException(422, str(exc)[:160]) from None


@router.get("")
def dashboard():
    with jobs.connect() as db:
        runs = [
            dict(r)
            for r in sql(
                db,
                "SELECT id,state,created,changed,sid,note,elapsed FROM strategy_runs ORDER BY created DESC LIMIT 60",
            )
        ]
        policy = dict(sql(db, "SELECT * FROM strategy_schedule WHERE id=1").fetchone())
        policy["config"] = json.loads(policy["config"])
        versions = queue.versions(db)
        risk = dict(
            sql(db, "SELECT frozen,reason FROM paper_stop WHERE id=1").fetchone()
        )
        sources = []
        from . import center_rights

        for f in sorted(
            (jobs.data_root() / "snapshots").glob("*/manifest.json"),
            key=lambda f: f.stat().st_mtime,
            reverse=True,
        ):
            meta = load(f)
            if meta.get("point_in_time"):
                blocked = ""
                try:
                    center_rights.snapshot(
                        meta, "factor", "training", "backtest", "validation"
                    )
                except ValueError as exc:
                    blocked = str(exc)
                sources.append(
                    {"blocked": blocked}
                    | {
                        k: meta[k]
                        for k in ("snapshot", "symbols", "start", "end", "rows")
                    }
                )
        from .profit_watch import tasks

        return dict(
            profit_feedback=tasks(db, "交易策略中心"),
            engine=VERSION,
            versions=versions,
            runs=runs,
            policy=policy,
            limits=asdict(LIMITS),
            risk=risk,
            sources=sources,
            presets=[
                dict(code=k, name=name, rule=preset(k).model_dump())
                for k, name in NAMES.items()
            ],
            regimes=[k for k in REGIMES if k not in NO_BUY],
        )


@router.post("/versions", status_code=201)
def create(body: Entry):
    with jobs.connect() as db:
        return call(queue.save_version, db, **dict(body))


@router.post("/runs", status_code=202)
def submit(body: Plan):
    with jobs.connect() as db:
        return dict(id=call(queue.submit, db, body))


@router.post("/schedule")
def schedule(body: Policy):
    if body.enabled and not body.plan:
        raise HTTPException(422, "请先冻结研究参数")
    with jobs.connect() as db:
        if body.enabled:
            meta = call(
                load, jobs.data_root() / "snapshots" / body.plan.snapshot / "manifest.json"
            )
            if not meta.get("point_in_time"):
                raise HTTPException(422, "需要逐日成分快照")
            from . import center_rights

            call(
                center_rights.snapshot,
                meta,
                "factor",
                "training",
                "backtest",
                "validation",
                "automated",
            )
        if not sql(
            db,
            "UPDATE strategy_schedule SET enabled=?,config=?,version=version+1 WHERE id=1 AND version=?",
            (
                int(body.enabled),
                encode(body.plan.model_dump() if body.plan else {}),
                body.version,
            ),
        ).rowcount:
            raise HTTPException(409, "计划已变化")
        jobs.audit(db, "strategy", "schedule", str(body.enabled))
    return dict(enabled=body.enabled)


@router.post("/runs/{jid}/extend", status_code=202)
def extend(jid: ID):
    with jobs.connect() as db:
        return dict(id=call(queue.extend, db, jid))


@router.post("/runs/{jid}/{action}")
def control(jid: ID, action: Literal["pause", "continue", "cancel"]):
    with jobs.connect() as db:
        return dict(state=call(queue.control, db, jid, action))


@router.get("/runs/{jid}")
def report(jid: ID):
    with jobs.connect() as db:
        return call(queue.read_report, db, jid)


@router.get("/runs/{jid}/review")
def review(jid: ID, key: str):
    from .strategy_review import review as independent

    with jobs.connect() as db:
        result = call(queue.read_report, db, jid)
    if key not in result["results"]:
        raise HTTPException(404, "未知策略")
    return call(independent, queue.folder(jid), result, key)


@router.get("/runs/{jid}/trace")
def trace(
    jid: ID, key: str, phase: Literal["validation", "shadow"] = "shadow", day: str = ""
):
    with jobs.connect() as db:
        r = call(queue.read_report, db, jid)
    if key not in r["results"]:
        raise HTTPException(404, "未知策略")
    seal = r["results"][key]["traces"][phase]
    from .strategy_review import trace as verified

    records = call(verified, queue.folder(jid), r, key, phase)
    record = next((v for v in records if v["day"] == day), None) if day else records[-1]
    if not record:
        raise HTTPException(404, "该交易日没有记录")
    trades = [event for rec in records for event in rec["fills"]]
    return dict(
        record=record, trades=trades, dates=[rec["day"] for rec in records], sha256=seal
    )
