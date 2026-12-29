"""HTTP adapters for versioned forward simulation and review."""

import json
import re
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from . import jobs

router = APIRouter()


class Sync(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    snapshot_id: str = Field(pattern="^[0-9a-f]{20}$")


class Decision(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: int = Field(ge=0)
    reason: str = Field(min_length=2, max_length=180, pattern=r"\S")


class Risk(Decision):
    run_id: str = Field(pattern="^[0-9a-f]{32}$")


class Review(Decision):
    target: Literal["validated", "shadow", "paper", "rejected"]


def invoke(fn, *args):
    try:
        return fn(*args)
    except ValueError as exc:
        raise HTTPException(409, str(exc)[:180]) from None
    except (OSError, KeyError):
        raise HTTPException(409, "账户证据不完整") from None


@router.get("/paper/{rid}/forward")
def forward_status(rid: str):
    from .forward import status

    return status(rid)


@router.post("/paper/{rid}/sync")
def sync(rid: str, body: Sync):
    from .forward import advance

    return invoke(advance, rid, body.snapshot_id)


@router.get("/paper/{rid}/review")
def forward_review(rid: str):
    from .supervision import review
    from .trials import blinded

    with jobs.connect() as db:
        if blinded(db,rid):
            row = jobs.sql(db, """SELECT policy, (SELECT count(*) FROM validation_shadow
                WHERE run_id=?) AS n FROM forward_plans WHERE run_id=?""",(rid,rid)).fetchone()
            return dict(sealed=False, passed=False, qualified=row["n"],
                        required=json.loads(row["policy"])["sessions"], reason="终检未封存，仅显示观察进度")

    return invoke(review, rid, invoke(jobs.sealed_report, rid))


@router.get("/paper/{rid}/days")
def days(rid: str, limit: int = 50):
    from .trials import blinded
    with jobs.connect() as db:
        if blinded(db,rid):
            return []
        rows = jobs.sql(
            db,
            "SELECT body FROM paper_days WHERE run_id=? ORDER BY day DESC LIMIT ?",
            (rid, max(1, min(250, limit))),
        )
        return [json.loads(r["body"]) for r in rows]


@router.get("/paper/{rid}/portfolio")
def portfolio(
    rid: str,
    method: Literal["equal", "risk_parity", "minimum_variance", "risk_budget", "cost"],
):
    from .portfolio import preview

    return invoke(preview, rid, method)


@router.post("/risk/freeze")
@router.post("/risk/resume")
def risk(request: Request, body: Risk):
    from .forward import control

    return invoke(
        control,
        body.run_id,
        body.version,
        request.url.path.split("/")[-1],
        body.reason,
        request.state.role,
    )


@router.get("/risk/global")
def global_risk():
    from .forward import stop_status

    return invoke(stop_status)


@router.post("/risk/global/freeze")
@router.post("/risk/global/resume")
def global_control(request: Request, body: Decision):
    from .forward import emergency

    return invoke(
        emergency,
        body.version,
        request.url.path.split("/")[-1],
        body.reason,
        request.state.role,
    )


@router.get("/models/{rid}/state")
def model_state(rid: str):
    from .registry import get

    return invoke(get, rid)


@router.post("/models/{rid}/review")
def review(request: Request, rid: str, body: Review):
    from .registry import transition

    return invoke(
        transition, rid, body.version, body.target, request.state.role, body.reason
    )


@router.post("/models/{rid}/rollback")
def rollback(request: Request, rid: str, body: Decision):
    from .registry import transition

    return invoke(
        transition, rid, body.version, "quarantined", request.state.role, body.reason
    )


def lookup_forecast(pid):
    if not re.fullmatch(r"[0-9a-f]{32}-[A-Z0-9.\-a-z]{1,64}", pid):
        return None, None
    with jobs.connect() as db:
        from .trials import blinded
        if blinded(db,pid[:32]) and pid.endswith("-forward"):
            return None, None
        row = jobs.sql(
            db,
            """SELECT p.body AS forecast,a.body AS actual FROM paper_forecasts p
                LEFT JOIN paper_actuals a ON p.id=a.id WHERE p.id=?""",
            (pid,),
        ).fetchone()
    if not row:
        return None, None
    pred=json.loads(row["forecast"])
    actual=json.loads(row["actual"]) if row["actual"] else None
    if actual:
        from .trials import protected
        if protected(pred["decision"],actual["exit"]):
            actual=None
    return pred,actual
