"""Operations console. Agents cannot submit results or commands through HTTP."""

from datetime import datetime
import json
import time
from typing import Literal
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from . import jobs
from .jobs import sql
from .data import utc
from automation import budget
from automation.contracts import A, B, CFG
from automation.workflow import proof, key

from .investment_goals import router as targets_router

router = APIRouter(prefix="/autonomous")
router.include_router(targets_router)


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "start", "pause", "resume", "evaluate", "health", "cancel", "rollback"
    ]
    task_id: str | None = Field(default=None, pattern="^TASK-[a-f0-9]{32}$")


def fresh(stamp):
    return (
        stamp
        and 0
        <= time.time() - datetime.fromisoformat(stamp).timestamp()
        < CFG["lease_seconds"]
    )


@router.get("")
def snapshot():
    with jobs.connect() as db:

        def rows(stmt, *args):
            return [dict(r) for r in sql(db, stmt, args)]

        s = rows("SELECT * FROM automation_state WHERE id=1")[0]
        state = (
            "OFFLINE"
            if not fresh(s["heartbeat"])
            else "PAUSED"
            if s["paused"]
            else "RUNNING"
        )
        reason = s["reason"] if fresh(s["bridge"]) else "宿主执行器心跳未到达"
        agents = []
        for agent in (A, B):
            last = rows(
                """SELECT r.*,t.iteration_id,t.reason FROM automation_runs r JOIN automation_tasks t
                     ON r.task_id=t.id WHERE agent_id=? ORDER BY started_at DESC LIMIT 1""",
                agent,
            )
            entry = last[0] if last else dict(agent_id=agent)
            if not last or entry["ended_at"]:
                # A retired baseline stays in task history. Its terminal
                # status must not be attached to a replacement run.
                pending = rows(
                    """SELECT status,reason,id AS task_id,iteration_id FROM automation_tasks
                    WHERE owner=? AND status IN ('PENDING','READY','WAITING_FOR_AUTH',
                      'WAITING_FOR_RESOURCE','WAITING_FOR_BUDGET','COOLING_DOWN','BLOCKED')
                    AND NOT (status='BLOCKED' AND reason='STALE_BASELINE' AND version<>?)
                    ORDER BY CASE WHEN status='BLOCKED' THEN 1 ELSE 0 END,updated_at DESC LIMIT 1""",
                    agent, s["version"],
                )
                if pending:
                    if entry.get("task_id") != pending[0]["task_id"]:
                        entry = dict(agent_id=agent)
                    entry.update(pending[0])
                else:
                    entry["status"] = "IDLE" if fresh(s["bridge"]) else "OFFLINE"
                    entry["reason"] = ""
            agents.append(entry)
        return dict(
            scheduler=dict(
                state=state,
                reason=reason,
                heartbeat=s["heartbeat"],
                next_wake=s["next_wake"],
                version=s["version"],
                executor_heartbeat=s["bridge"],
            ),
            agents=agents,
            evaluation=json.loads(s["evaluation"]) if s["evaluation"] else None,
            tasks=rows("""SELECT id,iteration_id,owner,priority,status,objective,attempts,reason,updated_at,
                       parent,kind FROM automation_tasks ORDER BY updated_at DESC LIMIT 100"""),
            evidence=rows(
                "SELECT id,kind,digest,created_at,task_id FROM automation_evidence ORDER BY created_at DESC LIMIT 100"
            ),
            events=rows(
                "SELECT id,kind,created_at,detail FROM automation_events ORDER BY created_at DESC LIMIT 100"
            ),
            releases=rows(
                "SELECT id,status,digest,created_at,reason FROM automation_releases ORDER BY created_at DESC LIMIT 50"
            ),
            models=rows("""SELECT m.run_id AS id,m.state AS status,'模型' AS kind,j.created_at
                FROM model_registry m JOIN jobs j ON m.run_id=j.run_id ORDER BY j.created_at DESC LIMIT 30""")
            + rows("""SELECT code AS id,'已登记' AS status,'策略' AS kind,MAX(stamp) AS created_at
                       FROM strategy_versions GROUP BY code ORDER BY MAX(stamp) DESC LIMIT 30"""),
            budget=budget.accounts(db),
            resources=json.loads(s["resources"]) if fresh(s["bridge"]) else {},
            budget_history=rows("""SELECT day,account,count(*) AS runs,
                CASE WHEN count(output_tokens)=count(*) THEN SUM(input_tokens+output_tokens) END AS tokens,
                CASE WHEN count(confirmed_micros)=count(*) THEN SUM(confirmed_micros)/1000000.0 END AS confirmed_usd
                FROM automation_usage GROUP BY day,account ORDER BY day DESC LIMIT 90"""),
        )


@router.get("/pipeline-events")
def pipeline_events(after: int = 0):
    from .business_events import replay
    with jobs.connect() as db:
        try:
            return replay(db, after)
        except ValueError as exc:
            raise HTTPException(409, "事件游标或摘要不一致") from exc


@router.get("/evidence/{uid}")
def detail(uid: str):
    with jobs.connect() as db:
        try:
            return proof(db, uid)
        except ValueError:
            raise HTTPException(409, "证据不存在或摘要不一致") from None


@router.post("/control")
def control(body: Control, request: Request):
    if request.state.role == "risk" and body.action != "rollback":
        raise HTTPException(403, "风控身份仅可回退版本")
    if (body.action == "cancel") != bool(body.task_id):
        raise HTTPException(422, "取消开发任务时必须指定任务编号")
    if body.action == "rollback" and request.state.role not in ("dev", "risk"):
        raise HTTPException(403, "需风控权限")
    with jobs.connect() as db:
        if (
            body.action == "rollback"
            and not sql(
                db,
                "SELECT 1 FROM automation_state WHERE id=1 AND active_release IS NOT NULL",
            ).fetchone()
        ):
            raise HTTPException(409, "当前没有可回退的自动发布版本")
        if (
            body.task_id
            and not sql(
                db,
                "SELECT 1 FROM automation_tasks WHERE id=? AND owner='AGENT_A'",
                (body.task_id,),
            ).fetchone()
        ):
            raise HTTPException(404, "开发任务不存在")
        uid = key("CTRL")
        sql(
            db,
            "INSERT INTO automation_controls VALUES(?,?,?,?,?,NULL)",
            (uid, body.action, body.task_id, request.state.role, utc()),
        )
    return dict(id=uid, message="控制请求已入队，等待后台调度器执行。")
