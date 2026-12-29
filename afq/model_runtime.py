"""Read-only queue and monitoring views. No model inference on the polling path."""

import json
import time
from datetime import datetime, timedelta, timezone

from . import jobs, monitor, runtime_control, resources
from .data import utc
from .jobs import sql


def epoch_history(db, job, attempt, limit=800):
    # Starts at one again after a lease change. Never connect separate training runs.
    rows = sql(
        db,
        """SELECT step,recorded_at,body FROM model_training_epochs
        WHERE job_id=? AND attempt=? ORDER BY step DESC LIMIT ?""",
        (job, attempt, limit),
    )
    return list(
        reversed(
            [
                dict(json.loads(r["body"]), step=r["step"], at=r["recorded_at"])
                for r in rows
            ]
        )
    )


def live():
    now = time.time()
    device = resources.status(jobs.ROOT)
    age = max(0, round(now - device["time"])) if device.get("time") else None
    with jobs.connect() as db:
        counts = {
            r["state"]: r["n"]
            for r in sql(db, "SELECT state,count(*) AS n FROM jobs GROUP BY state")
        }
        row = sql(
            db,
            """SELECT id,note,updated_at,owner,lease FROM jobs
            WHERE state='running' ORDER BY lease DESC LIMIT 1""",
        ).fetchone()
        latest = sql(
            db,
            """SELECT state,note FROM jobs
            WHERE state IN ('done','failed') ORDER BY updated_at DESC LIMIT 1""",
        ).fetchone()
        task = None
        if row:
            attempts = sql(
                db,
                """SELECT count(*) AS n,max(started_at) AS started
                FROM trial_attempts WHERE job_id=?""",
                (row["id"],),
            ).fetchone()
            # The chart only needs the current network. Training accepts at most 50 epochs.
            epochs = epoch_history(db, row["id"], row["owner"], limit=50)
            task = dict(
                id=row["id"],
                note=row["note"],
                started=attempts["started"],
                updated=row["updated_at"],
                expired=row["lease"] < now,
                retries=max(0, attempts["n"] - 1),
                epochs=epochs,
                training=bool(epochs and epochs[-1]["at"] == row["updated_at"]),
            )
        plan = sql(db, "SELECT enabled,body,note FROM automation WHERE id=1").fetchone()
        cfg = json.loads(plan["body"]) if plan else {}
        allowed = runtime_control.allowed(db, "training")
    alerts = []
    if task and task["expired"]:
        alerts.append("训练租约已过期，请检查任务恢复状态")
    if (
        task or (allowed and (counts.get("queued") or (plan and plan["enabled"])))
    ) and (age is None or age > 90):
        alerts.append("训练进程心跳缺失，请检查资源监测")
    if latest and latest["state"] == "failed":
        alerts.append("最近一次训练失败 · " + latest["note"])
    if device.get("train_device") == "cuda" and device.get("gpu_available") is False:
        alerts.append("已指定 CUDA，但训练进程未检测到可用设备")
    return dict(
        as_of=utc(),
        task=task,
        counts=counts,
        allowed=allowed,
        enabled=bool(plan and plan["enabled"]),
        configured=bool(plan),
        note=plan["note"] if plan else "尚未绑定自动计划",
        triggers=cfg.get("trigger", []),
        day=cfg.get("day"),
        fresh=max(0, cfg.get("count", 0) - max(0, cfg.get("submitted", 0))),
        every=cfg.get("every"),
        device=device,
        age=age,
        alerts=alerts,
    )


def efficiency(db, cfg):
    now = datetime.now(timezone.utc)
    windows = []
    for days in (1, 7, 30):
        since = (now - timedelta(days=days)).isoformat()
        totals = dict(
            sql(
                db,
                """SELECT
            count(CASE WHEN state='done' THEN 1 END) AS done,
            count(CASE WHEN state='failed' THEN 1 END) AS failed
            FROM jobs WHERE updated_at>=?""",
                (since,),
            ).fetchone()
        )
        auto = sql(
            db,
            """SELECT count(*) AS n FROM trial_attempts t JOIN jobs j
            ON j.id=t.job_id WHERE j.job_key LIKE 'auto-%' AND t.started_at>=?""",
            (since,),
        ).fetchone()["n"]
        windows.append(dict(days=days, automatic=auto, **totals))
    durations = []
    states = {}
    for row in sql(
        db,
        """SELECT j.created_at,j.updated_at,m.state FROM jobs j
        JOIN model_registry m ON m.run_id=j.run_id WHERE j.state='done' AND j.updated_at>=?""",
        (since,),
    ):
        durations.append(
            (
                datetime.fromisoformat(row["updated_at"])
                - datetime.fromisoformat(row["created_at"])
            ).total_seconds()
        )
        states[row["state"]] = states.get(row["state"], 0) + 1
    reviews = {}
    for row in sql(
        db,
        """SELECT action,note,count(*) AS n,max(at_utc) AS last_at FROM audit
        WHERE action IN ('holdout','incremental-screen') AND at_utc>=?
        AND note IN ('passed','blocked') GROUP BY action,note""",
        (since,),
    ):
        view = reviews.setdefault(row["action"], dict(passed=0, blocked=0))
        view[row["note"]] = row["n"]
        if row["note"] == "passed":
            view["last_pass"] = row["last_at"]
    warnings = []
    health = cfg.get("monitor") or {}
    if not health.get("protected"):
        warnings.extend(health.get("blockers", []))
        if health.get("deteriorated"):
            warnings.append("到期预测的 Brier 已超过历史参考值 0.05 以上")
        if (health.get("drift") or 0) >= monitor.DRIFT_LIMIT:
            warnings.append("特征分布漂移达到重训触发阈值")
        for horizon, info in health.get("paths", {}).items():
            if info.get("declining"):
                warnings.append(f"{horizon} 日预测连续两个窗口退化")
    return dict(
        windows=windows,
        states=states,
        reviews=reviews,
        warnings=warnings,
        monitored_run=cfg.get("monitor_run"),
        mean_seconds=sum(durations) / len(durations) if durations else None,
        drift_limit=monitor.DRIFT_LIMIT,
        window_days=monitor.HISTORY,
    )
