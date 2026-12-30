"""Authenticated AI control plane. No arbitrary destination, raw prompt, trade or shell access."""

import json
import math
import time
from uuid import uuid4
import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.concurrency import run_in_threadpool
from . import (
    ai_research,
    ai_service as svc,
    ai_transport as net,
    jobs,
    model_events,
    runtime_control,
)
from .data import utc
from .jobs import sql

router = APIRouter(prefix="/ai")


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    provider: str = ""
    revision: int = Field(ge=0, default=0)
    settings: svc.Settings | None = None
    key: SecretStr | None = None
    confirm: bool = False
    purpose: str = ""
    request_id: str = ""
    verdict: str = ""


def public(db, p):
    r = svc.row(db, p)
    cfg = svc.Settings.model_validate_json(r["config"]) if r else svc.Settings()
    return dict(
        provider=p,
        endpoint=net.BASE[p],
        revision=r["revision"] if r else 0,
        evaluation=ai_research.evaluation(db, p, cfg),
        configured=bool(r and r["health"] != "DELETED"),
        enabled=bool(r and r["enabled"]),
        credential=bool(r and r["credential"]),
        health=r["health"] if r else "NEW",
        checked=r["checked"] if r else "",
        models=json.loads(r["models"]) if r else [],
        settings=cfg.model_dump(),
        usage=svc.usage(db, p, utc()),
    )


@router.get("")
def overview(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with jobs.connect() as db:
        services = [public(db, p) for p in net.BASE]
        events = model_events.status(db)
        today = utc()[:10]
        query = """SELECT id,started,provider,model,purpose,state,elapsed_ms,cost,tokens FROM ai_requests
            UNION ALL SELECT c.id,c.started,'OpenAI',c.model,'events',coalesce(r.state,'RESERVED'),
            r.elapsed_ms,r.cost,r.input_tokens+r.output_tokens FROM model_event_calls c
            LEFT JOIN model_event_results r ON c.id=r.call_id"""
        records = [dict(r) for r in sql(db, query + " ORDER BY started DESC LIMIT 50")]
        total = success = 0
        latencies = []
        for v in sql(
            db,
            "SELECT state,elapsed_ms FROM (" + query + ") q WHERE started>=?",
            (today,),
        ):
            if v["state"] == "RESERVED":
                continue
            total += 1
            success += v["state"] in ("COMPLETED", "INSUFFICIENT")
            if v["elapsed_ms"] is not None:
                latencies.append(v["elapsed_ms"])
        latencies.sort()
        audit = [
            dict(r)
            for r in sql(db, "SELECT * FROM ai_audit ORDER BY stamp DESC LIMIT 40")
        ]
        findings = [
            dict(v)
            for v in sql(
                db,
                """SELECT a.id,a.started,a.provider,a.model,a.purpose,
            a.prompt,a.evidence,a.result,r.verdict FROM ai_requests a LEFT JOIN ai_reviews r
            ON a.id=r.request_id WHERE a.state='COMPLETED' AND a.purpose<>'probe'
            ORDER BY a.started DESC LIMIT 30""",
            )
        ]
        trend = [
            dict(v)
            for v in sql(
                db,
                """SELECT substr(started,1,10) AS day,count(*) AS n,
            sum(cost) AS cost FROM ("""
                + query
                + """) q GROUP BY substr(started,1,10)
            ORDER BY day DESC LIMIT 7""",
            )
        ]
    return dict(
        services=services,
        master=svc.master_ready(),
        centers=runtime_control.NAMES,
        prompts=net.PROMPTS,
        records=records,
        findings=findings,
        trend=trend,
        audit=audit,
        day=today,
        success=success / total if total else None,
        p95=latencies[math.ceil(0.95 * len(latencies)) - 1] if latencies else None,
        events={
            k: events[k]
            for k in (
                "enabled",
                "state",
                "reason",
                "model",
                "sources",
                "day_limit_usd",
                "month_limit_usd",
            )
        },
    )


def failure(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return "HTTP_" + str(exc.response.status_code)
    if isinstance(exc, httpx.TimeoutException):
        return "TIMEOUT"
    if isinstance(exc, httpx.HTTPError):
        return "NETWORK"
    return "INVALID_RESPONSE"


def connect(actor, cmd):
    p = cmd.provider
    with jobs.connect() as db:
        r = svc.check_version(db, p, cmd.revision)
        if not r or r["health"] == "DELETED":
            raise HTTPException(409, "请先保存服务")
        key = svc.decrypt(p, r["credential"])
        if not key and p != "Ollama":
            raise HTTPException(409, "请先保存 API Key")
    try:
        models = net.models(p, key)
        state = "CONNECTED" if models else "EMPTY"
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
        models, state = [], failure(exc)
    with jobs.connect() as db:
        svc.lock(db)
        current = svc.check_version(db, p, cmd.revision)
        selected = json.loads(current["config"])["model"]
        if selected and state == "CONNECTED" and selected not in models:
            state = "NO_MODEL"
        if state == "CONNECTED" and current["health"] == "VERIFIED":
            state = "VERIFIED"
        sql(
            db,
            """UPDATE ai_services SET models=?,checked=?,health=? WHERE provider=?""",
            (json.dumps(models), utc(), state, p),
        )
        svc.audit(db, actor, p, "connect/" + state, cmd.revision)
    return dict(state=state)


def reserve(actor, cmd, probe):
    p = cmd.provider
    purpose = "probe" if probe else cmd.purpose
    if not cmd.confirm or (not probe and purpose not in runtime_control.NAMES):
        raise HTTPException(422, "需确认推理请求及业务范围")
    with jobs.connect() as db:
        svc.lock(db)
        r = svc.check_version(db, p, cmd.revision)
        if not r or r["health"] not in ("CONNECTED", "VERIFIED", "DRAFT"):
            raise HTTPException(409, "请先检查连接")
        settings = svc.Settings.model_validate_json(r["config"])
        if settings.model not in json.loads(r["models"]):
            raise HTTPException(409, "请选择已获取的模型")
        if not probe and (
            not r["enabled"]
            or r["health"] != "VERIFIED"
            or purpose not in settings.grants
        ):
            raise HTTPException(403, "服务未启用或业务未授权")
        cfg = settings.limits(p, cmd.revision)
        key = svc.decrypt(p, r["credential"])
        if not key and p != "Ollama":
            raise HTTPException(409, "未配置密钥")
        counters = dict(center="synthetic", running=1, waiting=2, failed=False)
        if not probe:
            center = next(
                c
                for c in runtime_control.overview(db)["centers"]
                if c["key"] == purpose
            )
            counters = ai_research.counters(center)
            if actor == "auto":
                ai_research.guard(db, p, settings, counters)
        path, body = net.payload(p, settings, counters)
        if len(json.dumps(body).encode()) + 256 > cfg.max_input:
            raise HTTPException(422, "输入上限不足以容纳诊断模板")
        stamp = utc()
        if svc.denied(cfg, svc.usage(db, p, stamp)):
            raise HTTPException(409, "费用、调用次数、Token 或并发额度不足")
        uid = uuid4().hex
        sql(
            db,
            """INSERT INTO ai_requests
            (id,started,provider,model,purpose,actor,revision,prompt,evidence,reserved,tariff,state)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,'RESERVED')""",
            (
                uid,
                stamp,
                p,
                cfg.model,
                purpose,
                actor,
                cmd.revision,
                settings.prompt,
                json.dumps(counters),
                cfg.reserve,
                settings.model_dump_json(),
            ),
        )
    return uid, cfg, key, path, body


def run(actor, cmd, probe):
    p = cmd.provider
    uid, cfg, key, path, body = reserve(actor, cmd, probe)
    start = time.monotonic()
    cost = tokens = result = None
    try:
        data = net.call(p, key, path, body)
        n, c, o = net.usage(p, data)
        if (
            not all(type(t) is int and 0 <= t <= 10_000_000 for t in (n, c, o))
            or not n
            or c > n
        ):
            raise ValueError
        tokens, cost = n + o, cfg.price(n, c, o)
        if n > cfg.max_input or o > cfg.max_output:
            state = "OVER_LIMIT"
        else:
            result = net.extract(p, data)
            if key and key in json.dumps(result):
                raise ValueError
            state = "COMPLETED"
    except (
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
    ) as exc:
        result, state = None, failure(exc)
    ms = round((time.monotonic() - start) * 1000)
    with jobs.connect() as db:
        svc.lock(db)
        sql(
            db,
            """UPDATE ai_requests SET state=?,finished=?,elapsed_ms=?,tokens=?,cost=?,result=?
            WHERE id=?""",
            (
                state,
                utc(),
                ms,
                tokens,
                cost,
                json.dumps(result, ensure_ascii=False),
                uid,
            ),
        )
        if probe:
            sql(
                db,
                "UPDATE ai_services SET checked=?,health=? WHERE provider=? AND revision=?",
                (utc(), "VERIFIED" if state == "COMPLETED" else state, p, cmd.revision),
            )
        elif state in ("HTTP_401", "HTTP_403", "OVER_LIMIT"):
            sql(
                db,
                "UPDATE ai_services SET enabled=0,health=?,revision=revision+1 WHERE provider=? AND revision=?",
                (state, p, cmd.revision),
            )
        svc.audit(
            db, actor, p, ("probe/" if probe else "diagnose/") + state, cmd.revision
        )
    return dict(state=state, ms=ms, tokens=tokens, cost=cost, result=result)


def execute(actor, action, cmd):
    if action == "review":
        if cmd.verdict not in ("accept", "reject"):
            raise HTTPException(422, "无效评价")
        with jobs.connect() as db:
            svc.lock(db)
            r = sql(
                db,
                """SELECT a.* FROM ai_requests a LEFT JOIN ai_reviews b ON a.id=b.request_id
                WHERE a.id=? AND a.state='COMPLETED' AND a.purpose<>'probe' AND b.request_id IS NULL""",
                (cmd.request_id,),
            ).fetchone()
            if not r:
                raise HTTPException(409, "该建议不存在或已评审")
            sql(
                db,
                "INSERT INTO ai_reviews VALUES(?,?,?,?)",
                (cmd.request_id, utc(), actor, cmd.verdict),
            )
            svc.audit(db, actor, r["provider"], "review/" + cmd.verdict, r["revision"])
        return dict(state="SAVED")
    if cmd.provider not in net.BASE:
        raise HTTPException(422, "未登记服务")
    if action == "connect":
        return connect(actor, cmd)
    if action in ("probe", "diagnose"):
        return run(actor, cmd, action == "probe")
    if action not in ("save", "pause", "delete", "enable") or (
        action == "save" and not cmd.settings
    ):
        raise HTTPException(422, "无效操作")
    if action in ("enable", "delete") and not cmd.confirm:
        raise HTTPException(422, "请确认操作")
    with jobs.connect() as db:
        svc.configure(
            db,
            actor,
            cmd.provider,
            cmd.revision,
            action,
            cmd.settings,
            cmd.key.get_secret_value() if cmd.key else "",
        )
    return dict(state="SAVED")


@router.post("/{action}")
async def change(action: str, request: Request):
    # Avoid echoing submitted secrets in FastAPI's default 422 response.
    if (
        request.headers.get("content-type", "").split(";")[0].strip()
        != "application/json"
    ):
        raise HTTPException(415, "仅接受 JSON")
    body = await request.body()
    if len(body) > 16384:
        raise HTTPException(413, "配置内容过长")
    try:
        cmd = Command.model_validate_json(body)
        return await run_in_threadpool(execute, request.state.role, action, cmd)
    except ValueError:
        raise HTTPException(422, "请检查模型、费率、预算、留存确认及请求限额") from None
