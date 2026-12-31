"""Credential custody and shared micro-USD admission controls."""

from __future__ import annotations
import os
import re
import sqlite3
from decimal import Decimal
from typing import Literal
from uuid import uuid4
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from . import jobs, runtime_control, ai_transport as transport
from .jobs import sql
from .data import utc

MICRO = 1_000_000


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    model: str = Field(default="", max_length=120)
    grants: list[str] = Field(default_factory=list, max_length=8)
    events: bool = False
    automatic: bool = False
    retention: bool = False
    priority: int = Field(default=100, ge=1, le=999)
    prompt: Literal["ops-v1", "review-v1"] = "ops-v1"
    day: float = Field(default=0, ge=0, le=1000000)
    month: float = Field(default=0, ge=0, le=1000000)
    single: float = Field(default=0, ge=0, le=10000)
    input_rate: float = Field(default=0, ge=0, le=1000000)
    cached_rate: float = Field(default=0, ge=0, le=1000000)
    output_rate: float = Field(default=0, ge=0, le=1000000)
    max_input: int = Field(default=8192, ge=1024, le=32768)
    max_output: int = Field(default=1024, ge=128, le=4096)
    interval: int = Field(default=3600, ge=60, le=86400)
    daily_calls: int = Field(default=1000, ge=1, le=100000)
    daily_tokens: int = Field(default=2000000, ge=1152, le=1000000000)
    concurrency: int = Field(default=3, ge=1, le=10)

    def limits(self, provider, revision):
        from .model_events import Config

        local = provider == "Ollama"
        rates = tuple(
            Decimal(str(x))
            for x in (self.input_rate, self.cached_rate, self.output_rate)
        )
        if not self.retention or not self.model:
            raise ValueError("请先选择模型并确认数据处理条件")
        if not local and (
            min(rates) <= 0
            or rates[1] > rates[0]
            or not 0 < self.single <= self.day <= self.month
        ):
            raise ValueError("请核实三项正费率及单次、日、月预算的大小关系")

        def money(x):
            return int(Decimal(str(x)) * MICRO)

        cfg = Config(
            self.model,
            money(self.day),
            money(self.month),
            (Decimal(0),) * 3 if local else rates,
            self.max_input,
            self.max_output,
            self.interval,
            revision,
            money(self.single),
            self.daily_calls,
            self.daily_tokens,
            self.concurrency,
        )
        if (
            cfg.reserve > cfg.single
            or self.max_input + self.max_output > self.daily_tokens
        ):
            raise ValueError("最大请求的预占费用或 Token 数超过限额")
        return cfg


def master_ready():
    return bool(re.fullmatch("[0-9a-fA-F]{64}", os.getenv("AFQ_AI_MASTER", "")))


def vault():
    if not master_ready():
        raise HTTPException(409, "服务端缺少加密主密钥，请通过项目启动脚本初始化")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(bytes.fromhex(os.environ["AFQ_AI_MASTER"]))


def encrypt(provider, key):
    nonce = os.urandom(12)
    return (nonce + vault().encrypt(nonce, key.encode(), provider.encode())).hex()


def decrypt(provider, value):
    if not value:
        return ""
    box = vault()
    try:
        blob = bytes.fromhex(value)
        return box.decrypt(blob[:12], blob[12:], provider.encode()).decode()
    except Exception:
        raise HTTPException(409, "无法读取密钥，请检查主密钥或替换服务凭据") from None


def lock(db):
    if isinstance(db, sqlite3.Connection):
        db.execute("BEGIN IMMEDIATE")
    else:
        db.execute("SELECT pg_advisory_xact_lock(45510377)")


def row(db, p):
    return sql(db, "SELECT * FROM ai_services WHERE provider=?", (p,)).fetchone()


def audit(db, actor, provider, action, revision):
    sql(
        db,
        "INSERT INTO ai_audit VALUES(?,?,?,?,?,?)",
        (uuid4().hex, utc(), actor, provider, action, revision),
    )


def check_version(db, p, revision):
    r = row(db, p)
    if (r["revision"] if r else 0) != revision:
        raise HTTPException(409, "配置已变化，请重新打开服务设置")
    return r


def configure(db, actor, p, revision, action, cfg=None, key=""):
    lock(db)
    old = check_version(db, p, revision)
    if action != "save" and not old:
        raise HTTPException(404, "服务尚未配置")
    rev = revision + 1
    if action in ("save", "delete"):
        if action == "delete":
            cfg, key = Settings(), ""
        if (
            set(cfg.grants) - set(runtime_control.NAMES)
            or (cfg.model and not re.fullmatch(transport.MODEL, cfg.model))
            or (cfg.events and (p != "OpenAI" or "training" not in cfg.grants))
        ):
            raise HTTPException(422, "请检查模型标识、业务授权和事件分析开关")
        if key and (p == "Ollama" or not re.fullmatch(r"[!-~]{12,512}", key)):
            raise HTTPException(422, "密钥格式无效")
        saved = old["credential"] if old and action == "save" else ""
        credential = encrypt(p, key) if key else saved
        keep = old and not key and action == "save"
        sql(
            db,
            """INSERT INTO ai_services VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(provider) DO UPDATE SET revision=excluded.revision,config=excluded.config,
            credential=excluded.credential,enabled=0,checked=excluded.checked,models=excluded.models,
            health=excluded.health""",
            (
                p,
                rev,
                cfg.model_dump_json(),
                credential,
                0,
                old["checked"] if keep else "",
                old["models"] if keep else "[]",
                "DELETED" if action == "delete" else "DRAFT",
            ),
        )
    else:
        if action == "enable":
            cfg = Settings.model_validate_json(old["config"])
            cfg.limits(p, revision)
            if not cfg.grants or old["health"] != "VERIFIED":
                raise HTTPException(409, "请授权业务并通过当前配置的推理测试")
            if cfg.events and not re.fullmatch("gpt-[a-zA-Z0-9._-]{1,80}", cfg.model):
                raise HTTPException(409, "自动事件分析仅支持 GPT 系列模型")
        sql(
            db,
            "UPDATE ai_services SET revision=?,enabled=? WHERE provider=?",
            (rev, int(action == "enable"), p),
        )
    audit(db, actor, p, "rotate" if key and revision else action, rev)


def event_config(db):
    r = row(db, "OpenAI")
    if not r:
        return None
    cfg = Settings.model_validate_json(r["config"])
    if not r["enabled"] or not cfg.events or "training" not in cfg.grants:
        return None, "DISABLED", "控制面板未授权自动事件分析"
    if r["health"] != "VERIFIED":
        return None, "BLOCKED", "请重新验证当前模型和凭据"
    if not master_ready() or not r["credential"]:
        return None, "BLOCKED", "事件服务凭据不可用"
    return (
        cfg.limits("OpenAI", r["revision"]),
        "CONFIGURED",
        "已授权，等待来源与预算核验",
    )


def event_key(cfg):
    if not cfg.revision:
        from . import rooms
        return os.getenv("OPENAI_API_KEY", "") if rooms.current.get()==rooms.DEFAULT else ""
    with jobs.connect() as db:
        r = row(db, "OpenAI")
        if (
            r
            and r["enabled"]
            and r["health"] == "VERIFIED"
            and r["revision"] == cfg.revision
        ):
            return decrypt("OpenAI", r["credential"])
    return ""


def usage(db, p, stamp):
    query = """SELECT started,coalesce(cost,reserved) AS amount, cost,
        coalesce(tokens,0) AS units,finished FROM ai_requests WHERE provider=? AND started>=?"""
    args = [p, stamp[:7]]
    if p == "OpenAI":
        query += """ UNION ALL SELECT c.started,coalesce(r.cost,c.reserved),r.cost,
            coalesce(r.input_tokens+r.output_tokens,0),r.finished FROM model_event_calls c
            LEFT JOIN model_event_results r ON r.call_id=c.id WHERE c.started>=?"""
        args.append(stamp[:7])
    result = sql(
        db,
        """SELECT count(*) AS calls,sum(amount) AS month,
        sum(CASE WHEN cost IS NULL THEN amount ELSE 0 END) AS held,
        sum(CASE WHEN started>=? THEN amount ELSE 0 END) AS day,
        count(CASE WHEN started>=? THEN 1 END) AS requests,
        sum(CASE WHEN started>=? THEN units ELSE 0 END) AS tokens,
        count(CASE WHEN started>=? AND cost IS NULL THEN 1 END) AS unconfirmed,
        count(CASE WHEN finished IS NULL THEN 1 END) AS active FROM ("""
        + query
        + ") q",
        [stamp[:10]] * 4 + args,
    ).fetchone()
    return {k: int(v or 0) for k, v in dict(result).items()}


def denied(cfg, used):
    if used["day"] + cfg.reserve > cfg.day or used["month"] + cfg.reserve > cfg.month:
        return True
    if not cfg.revision:
        return False
    return (
        cfg.reserve > cfg.single
        or used["requests"] >= cfg.daily_calls
        or used["active"] >= cfg.concurrency
        or used["tokens"] + (1 + used["unconfirmed"]) * (cfg.max_input + cfg.max_output)
        > cfg.daily_tokens
    )
