"""Authenticated research endpoints. Only the existing approvals can change paper decisions."""

import json
import math
from typing import Annotated, Literal
from uuid import uuid4

import numpy as np
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import factor_jobs as queue
from . import jobs, cn_lab, cn_cross, cn_matrix
from .data import utc
from .factor_engine import (
    ENGINE,
    FIELDS,
    FUNCTIONS,
    NEEDS,
    Engine,
    define,
    inputs,
    parse,
)
from .factor_study import defaults, open_panel
from .jobs import sql

router = APIRouter(prefix="/factors")
SID = Annotated[str, Field(pattern=r"^[0-9a-f]{20}$")]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Formula(Model):
    name: str = Field(min_length=1, max_length=50)
    category: str = Field(default="自定义", min_length=1, max_length=20)
    expr: str = Field(min_length=1, max_length=384)
    code: SID | None = None
    revision: int = Field(default=0, ge=0)
    enabled: bool = True


default = defaults("")


class Plan(Model):
    snapshot: SID
    horizon: Literal[1, 3, 5, 10, 20, 60, 120, 250] = 20
    population: int = Field(default=8, ge=1, le=32)
    generations: int = Field(default=2, ge=1, le=8)
    seed: int = Field(default=311, ge=0, le=999999)
    windows: list[Annotated[int, Field(ge=2, le=250)]] = Field(
        default=default["windows"], min_length=1, max_length=15
    )
    fields: list[str] = Field(default=default["fields"], min_length=1, max_length=15)
    operators: list[str] = Field(
        default=default["operators"], min_length=1, max_length=6
    )
    weights: list[float] = Field(
        default=default["weights"], min_length=8, max_length=10
    )
    manual: dict[SID, float] = Field(default_factory=dict, max_length=6)

    def checked(self):
        if not set(self.fields) <= FIELDS.keys() or not set(self.operators) <= set(
            default["operators"]
        ):
            raise ValueError("未知字段或搜索算子")
        if (
            len(self.weights) not in (8, 10)
            or min(self.weights) < 0
            or not math.isclose(sum(self.weights), 100)
        ):
            raise ValueError("评分权重必须为 10 项非负数且合计 100，兼容原 8 项")
        if self.manual and (
            len(self.manual) < 3 or any(not 0 < v <= 100 for v in self.manual.values())
        ):
            raise ValueError("选择 3–6 个正权重因子")
        return self.model_dump()


def invoke(f, *args):
    try:
        return f(*args)
    except (
        ValueError,
        SyntaxError,
        ArithmeticError,
        TypeError,
        KeyError,
        OSError,
    ) as e:
        raise HTTPException(422, str(e)[:180]) from None


@router.get("")
def dashboard():
    with jobs.connect() as db:
        studies = [
            dict(r)
            for r in sql(
                db,
                "SELECT id,created,changed,state,sid,note,seal FROM factor_studies ORDER BY created DESC LIMIT 40",
            )
        ]
        policy = dict(sql(db, "SELECT * FROM factor_policy WHERE id=1").fetchone())
        policy["config"] = json.loads(policy["config"])
        from .profit_watch import tasks
        from .factor_forward import ledger

        # Attribute only to the originating account. A model or strategy name
        # alone cannot prove which factor revision contributed to an outcome.
        feedback = [
            dict(rec)
            for rec in sql(
                db,
                """SELECT f.account, f.seq, a.mode, e.kind, e.symbol,
                          e.occurred, e.recorded, e.order_id, e.body
                   FROM sim_feedback f
                   JOIN sim_accounts a ON a.id=f.account
                   JOIN sim_events e ON e.account=f.account AND e.seq=f.seq
                   WHERE f.destination=? AND e.kind IN ('REVIEW','OUTCOME')
                   ORDER BY e.recorded DESC, f.account, f.seq DESC LIMIT 100""",
                ("因子库",),
            )
        ]
        for item in feedback:
            event = json.loads(item.pop("body"))
            cents = event.get("realized")
            item["realized_usd"] = cents / 100 if type(cents) is int else None
        return dict(
            observations=ledger(db),
            profit_feedback=tasks(db, "因子库"),
            simulation_feedback=feedback,
            engine=ENGINE,
            catalog=queue.catalog(db),
            studies=studies,
            needs=NEEDS,
            fields=sorted(FIELDS),
            operators=FUNCTIONS,
            policy=policy,
        )


@router.get("/versions/{code}")
def versions(code: SID):
    with jobs.connect() as db:
        return [
            json.loads(r["body"])
            for r in sql(
                db,
                "SELECT body FROM factor_versions WHERE code=? ORDER BY revision DESC",
                (code,),
            )
        ]


def revise(f):
    d = define(f.name.strip(), f.category.strip(), f.expr, "人工")
    if not d["name"] or not d["category"]:
        raise ValueError("名称和分类不能为空")
    code = f.code or uuid4().hex[:20]
    with jobs.connect() as db:
        queue.lock(db)
        entries = queue.catalog(db)
        old = next((x for x in entries if x["code"] == code), None)
        if f.code and (not old or old["revision"] != f.revision):
            raise ValueError("版本冲突，请刷新")
        if old and old["revision"] == 0:
            sql(
                db,
                "INSERT INTO factor_versions VALUES(?,?,?,?)",
                (code, 0, queue.encode(old), utc()),
            )
        if f.enabled and any(
            x["id"] == d["id"] and x["code"] != code and x["enabled"] for x in entries
        ):
            raise ValueError("计算公式已存在")
        d.update(
            code=code,
            revision=(old["revision"] if old else 0) + 1,
            enabled=f.enabled,
            stamp=utc(),
        )
        sql(
            db,
            "INSERT INTO factor_versions VALUES(?,?,?,?)",
            (code, d["revision"], queue.encode(d), d["stamp"]),
        )
        jobs.audit(db, code, "factor-revision", str(d["revision"]))
    return d


@router.post("/versions")
def save_version(body: Formula):
    return invoke(revise, body)


def preview(sid, f):
    d = define(f.name, f.category, f.expr, "预览")
    panel, active, meta = open_panel(sid)
    v = Engine(inputs(panel, active), active).compute(parse(f.expr)).where(active)
    if not np.isfinite(v.to_numpy(float)).any():
        raise ValueError("INSUFFICIENT_HISTORY · 没有可用值")
    if v.max().max() == v.min().min():
        raise ValueError("常量因子")
    return dict(
        definition=d,
        axis=list(v.columns),
        dates=[str(t.date()) for t in v.index[-60:]],
        values=json.loads(
            v.tail(60).to_json(orient="values", double_precision=14, date_format="iso")
        ),
    )


@router.post("/preview/{sid}")
def view(sid: SID, body: Formula):
    return invoke(preview, sid, body)


@router.post("/studies")
def study(body: Plan):
    with jobs.connect() as db:
        return dict(id=invoke(queue.submit, db, invoke(body.checked)))


@router.post("/policy/{version}/{enabled}")
def configure(version: int, enabled: bool, body: Plan):
    cfg = invoke(body.checked)
    with jobs.connect() as db:
        if enabled:
            invoke(queue.preflight, db, body.snapshot)
        if not sql(
            db,
            "UPDATE factor_policy SET enabled=?, version=version+1, config=? WHERE version=? AND id=1",
            (int(enabled), queue.encode(cfg), version),
        ).rowcount:
            raise HTTPException(409, "调度配置已更新")
        jobs.audit(db, "factors", "schedule", queue.encode(cfg) if enabled else "off")
    return {"enabled": enabled}


@router.post("/studies/{jid}/{action}")
def control(jid: str, action: Literal["pause", "continue", "stop"]):
    with jobs.connect() as db:
        invoke(queue.control, db, jid, action)
    return {"id": jid}


@router.get("/studies/{jid}")
def result(jid: str):
    with jobs.connect() as db:
        row = sql(db, "SELECT * FROM factor_studies WHERE id=?", (jid,)).fetchone()
    if not row:
        raise HTTPException(404, "任务不存在")
    cfg = json.loads(row["config"])
    cfg.pop("definitions")
    data = dict(id=jid, state=row["state"], note=row["note"], params=cfg)
    if row["state"] == "done":
        try:
            report = queue.read_report(row["id"], row["seal"])
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            raise HTTPException(409, "研究证据或关联矩阵不一致") from None
        data.update(
            report=report,
            seal=row["seal"],
            integrity=dict(
                verified=True,
                matrices=len(report.get("combo", {}).get("artifacts", {})),
                legacy=report.get("protocol") != queue.PROTOCOL,
            ),
        )
    return data


@router.get("/cn/local")
def cn_local():
    result=cn_lab.history()
    from .cn_snapshot import latest
    config=cn_lab.profile(details=True)
    result.update(selected=config["names"],mode=config["mode"],revision=latest(),portable=sorted(cn_matrix.ALL),cross=sorted(cn_matrix.ALL))
    return result

@router.post("/cn/cross")
def cn_cross_section(body:cn_cross.Check):
    return cn_cross.evaluate(body)

@router.post("/cn/local")
def cn_compute(body:cn_lab.Selection):
    return cn_lab.run(body)

@router.post("/cn/selection")
def cn_select(body:cn_lab.Binding):
    from . import rooms
    if not rooms.bound.get():raise HTTPException(403,"请进入中国市场")
    return dict(selected=cn_lab.profile(body))
