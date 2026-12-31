"""Prospective paper evaluation only. Approval never enables trading."""
from datetime import datetime
import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import field_validator, BaseModel, ConfigDict, Field

from . import jobs, rooms
from .data import digest, utc
from .jobs import sql

router = APIRouter(prefix="/targets")


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    minimum_predictions: int = Field(gt=0, le=100000000)
    minimum_trades: int = Field(gt=0, le=100000000)
    minimum_excess_return: float = Field(ge=0)
    maximum_drawdown: float = Field(gt=0, lt=1)
    single_trade_risk: float = Field(gt=0, lt=1)
    observation_days: int = Field(ge=252, le=10000)
    benchmark: Literal["SPY", "510300", "02800"]
    fees: Literal["ledger_v4"]
    comparison: Literal["net_minus_price_return"]
    statistical_test: Literal["paired_daily_t"]
    significance: float = Field(gt=0, lt=1)


    @field_validator("benchmark")
    @classmethod
    def market_benchmark(cls, value):
        if value != rooms.current.get().benchmark:
            raise ValueError("投资目标基准与当前市场不符")
        return value


class Proposal(BaseModel):
    revision: int = Field(ge=0)
    target: Target


class Review(BaseModel):
    revision: int = Field(gt=0)
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    approved: bool = Field(strict=True)
    reason: str = Field(min_length=2, max_length=240, pattern=r"\S")


def seal(revision, stamp, author, body):
    return digest(json.dumps([revision, stamp, author, body], ensure_ascii=False).encode())


def history(db, approved_only=False):
    where = " WHERE r.approved=1" if approved_only else ""
    rows = sql(db, """SELECT g.*,r.digest AS reviewed_digest,r.reviewed,r.reviewer,r.approved,r.reason
        FROM investment_goals g LEFT JOIN investment_reviews r ON r.revision=g.revision"""
        + where + " ORDER BY g.revision DESC LIMIT " + ("1" if approved_only else "30"))
    result = []
    for row in rows:
        r = dict(row)
        if (seal(r["revision"], r["proposed"], r["author"], r["body"]) != r["digest"]
                or (r["reviewed"] and (r["reviewed_digest"] != r["digest"]
                    or r["reviewer"] != "validator" or r["author"] not in ("research", "dev")
                    or datetime.fromisoformat(r["reviewed"]) < datetime.fromisoformat(r["proposed"])))):
            raise ValueError("投资目标凭证不一致")
        r["target"] = Target.model_validate_json(r.pop("body")).model_dump()
        result.append(r)
    return result


def current(db):
    rows = history(db, True)
    if rows:
        r = rows[0]
        return dict(r["target"], registered_at=r["reviewed"], revision=r["revision"], digest=r["digest"])


@router.get("")
def targets():
    with jobs.connect() as db:
        return dict(history=history(db), active=current(db))


@router.post("")
def propose(body: Proposal, request: Request):
    actor = request.state.role
    if actor not in ("research", "dev"):
        raise HTTPException(403, "需研究身份")
    with jobs.connect() as db:
        records = history(db)
        if (records and records[0]["approved"] is None) or body.revision != (records[0]["revision"] if records else 0):
            raise HTTPException(409, "存在待审核目标或版本已变更")
        revision = body.revision + 1
        stamp = utc()
        value = body.target.model_dump_json()
        signature = seal(revision, stamp, actor, value)
        if not sql(db, """INSERT INTO investment_goals VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING""",
                   (revision, stamp, actor, value, signature)).rowcount:
            raise HTTPException(409, "版本冲突")
        jobs.audit(db, signature, "goal-proposed", str(revision))
        return dict(revision=revision, digest=signature)


@router.post("/review")
def review(body: Review, request: Request):
    if request.state.role != "validator":
        raise HTTPException(403, "需独立验证身份")
    with jobs.connect() as db:
        rows = history(db)
        stamp = utc()
        if (not rows or rows[0]["approved"] is not None
                or rows[0]["digest"] != body.digest or rows[0]["revision"] != body.revision
                or stamp < rows[0]["proposed"] or not sql(db, """INSERT INTO investment_reviews
                VALUES(?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                (body.revision, stamp, "validator", body.digest, int(body.approved), body.reason)).rowcount):
            raise HTTPException(409, "版本或摘要不符、时钟异常或已审核")
        jobs.audit(db, body.digest, "goal-approved" if body.approved else "goal-rejected", str(body.revision))
        return dict(revision=body.revision, approved=body.approved)
