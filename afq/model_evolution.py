"""Bounded candidate experiments. Approval and rollback belong to the registry."""

import json
import sqlite3

from . import jobs, learning
from .data import digest, utc
from .policy import VERSION


def reserve(db, key, arguments, now):
    """Serialize identical work even when callers choose different request IDs."""
    plan = learning.recipe(
        arguments.get("window", 60), arguments.get("band_bp", 12), arguments["network"],arguments.get("cn_factors"),arguments.get("cn_bundle")
    )
    params = {
        **arguments,
        "plan": plan,
        "policy": VERSION,
        "automatic": key.startswith("auto-"),
    }
    if arguments["local"]:
        params.pop("offline")
    fingerprint = digest(json.dumps(params, sort_keys=True).encode())
    if isinstance(db, sqlite3.Connection):
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
    else:
        jobs.sql(db, "SELECT pg_advisory_xact_lock(?)", (int(fingerprint[:15], 16),))
    known = jobs.sql(
        db, "SELECT * FROM model_requests WHERE request_key=?", (key,)
    ).fetchone()
    if known:
        if known["fingerprint"] != fingerprint:
            raise ValueError("幂等键已绑定不同参数")
        return fingerprint, known["job_id"]
    if jobs.sql(db, "SELECT 1 FROM jobs WHERE job_key=?", (key,)).fetchone():
        raise ValueError("幂等键已绑定其他实验")
    row = jobs.sql(
        db,
        """SELECT m.job_id FROM model_requests m JOIN jobs j ON m.job_id=j.id
           WHERE m.fingerprint=? AND j.state NOT IN ('failed','cancelled') ORDER BY m.created_at DESC LIMIT 1""",
        (fingerprint,),
    ).fetchone()
    if row:
        jobs.sql(
            db,
            "INSERT INTO model_requests VALUES(?,?,?,?)",
            (key, fingerprint, row["job_id"], now),
        )
        jobs.audit(
            db, row["job_id"], "model-reuse", "相同快照和模型配置，复用已登记实验"
        )
        return fingerprint, row["job_id"]
    return fingerprint, None


def propose(cfg, reasons):
    """Use only the already settled unprotected monitoring blocks."""
    monitor = cfg.get("monitor", {})
    if monitor.get("protected"):
        raise ValueError("独立验证期间禁止候选优化")
    declined = [k for k, v in monitor.get("paths", {}).items() if v["declining"]]
    causes = {}
    for v in monitor.get("paths", {}).values():
        for block in v.get("windows", []):
            for cause, n in block.get("causes", {}).items():
                if cause != "命中":
                    causes[cause] = causes.get(cause, 0) + n
    old = cfg.get("experiment_window", 60)
    window = old
    if declined or monitor.get("deteriorated") or monitor.get("blockers"):
        window = 30 if old == 60 else 60
        idea = f"比较 {old} 日与 {window} 日上下文，检验方向退化能否缓解"
    elif monitor.get("drift", 0) and any("漂移" in x for x in reasons):
        window = 20 if old != 20 else 60
        idea = f"分布漂移后重新估计特征尺度，检验 {window} 日窗口的泛化误差"
    else:
        idea = "使用新增成熟样本更新模型，检验增量学习能否超过全量训练"
    return dict(
        reasons=reasons,
        declined=declined,
        causes=causes,
        previous_window=old,
        window=window,
        network=cfg["network"],
        idea=idea,
        watermark=cfg["snapshot"],
        criteria="同一时间段比较 Brier、收益误差、扣费后超额与回撤，晋级另需独立终检",
    )


def register(db, job, previous, proposal):
    jobs.sql(
        db,
        """INSERT INTO model_experiments VALUES(?,?,?,?) ON CONFLICT(job_id) DO NOTHING""",
        (
            job,
            previous,
            utc(),
            json.dumps(proposal, ensure_ascii=False, allow_nan=False, sort_keys=True),
        ),
    )
