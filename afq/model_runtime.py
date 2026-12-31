"""Read-only queue and monitoring views. No model inference on the polling path."""

import json
import math
import time
from datetime import datetime, timedelta, timezone
from statistics import median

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


def network_tail(epochs):
    """Only adjacent epochs in the latest fold/network form a useful trend."""
    start = len(epochs) - 1
    while start > 0:
        left, right = epochs[start - 1], epochs[start]
        if (
            any(left.get(k) != right.get(k) for k in ("fold", "network", "device", "epochs"))
            or left["step"] + 1 != right["step"]
            or left["epoch"] + 1 != right["epoch"]
        ):
            break
        start -= 1
    return epochs[start:]


def network_pace(epochs):
    """Estimate only the remaining scheduled epochs, not the whole job."""
    last = epochs[-1]
    window = epochs[-5:]
    times = [e.get("seconds") for e in window]
    if not all(isinstance(t, (int, float)) and math.isfinite(t) and t > 0 for t in times):
        return None
    typical = median(times)
    rates = [e.get("samples_per_second") for e in window]
    throughput = None
    if all(isinstance(r, (int, float)) and math.isfinite(r) and r >= 0 for r in rates):
        throughput = sum(r * t for r, t in zip(rates, times)) / sum(times)
    stopped = last.get("patience") is not None and last["wait"] >= last["patience"]
    left = 0 if stopped else max(0, last["epochs"] - last["epoch"])
    return dict(
        window=len(window), seconds=typical, samples_per_second=throughput,
        remaining=left * typical, early_stop=stopped and last["epoch"] < last["epochs"],
    )


def live():
    now = time.time()
    cutoff = datetime.fromtimestamp(now - 86400, timezone.utc).isoformat()
    device = resources.status(jobs.data_root())
    stamp = device.get("time")
    age = int(now - stamp) if type(stamp) in (int, float) and 0 < stamp <= now else None
    with jobs.connect() as db:
        # State changes reset updated_at, including a paused job being requeued.
        groups = {r["state"]: r for r in sql(
            db,
            """SELECT state,count(*) AS n,min(updated_at) AS oldest,
               count(CASE WHEN updated_at>=? THEN 1 END) AS recent,
               count(CASE WHEN lease>? THEN 1 END) AS leased
               FROM jobs GROUP BY state""",
            (cutoff, now),
        )}
        counts = {state: r["n"] for state, r in groups.items()}
        recent = {s: groups[s]["recent"] if s in groups else 0 for s in ("done", "failed")}
        row = sql(
            db,
            """SELECT id,note,updated_at,owner,lease FROM jobs
            WHERE state='running' ORDER BY lease DESC LIMIT 1""",
        ).fetchone()
        latest = sql(
            db,
            """SELECT id,state,note,updated_at FROM jobs
            WHERE state IN ('done','failed') ORDER BY updated_at DESC,id DESC LIMIT 1""",
        ).fetchone()
        task = None
        if row:
            attempts = sql(
                db,
                """SELECT count(*) AS n,max(CASE WHEN run_id=? THEN started_at END) AS started
                FROM trial_attempts WHERE job_id=?""",
                (row["owner"], row["id"]),
            ).fetchone()
            # The chart only needs the current network. Training accepts at most 50 epochs.
            epochs = network_tail(epoch_history(db, row["id"], row["owner"], limit=50))
            expired = row["lease"] <= now
            training = bool(not expired and epochs and epochs[-1]["at"] == row["updated_at"])
            task = dict(
                id=row["id"],
                note=row["note"],
                started=attempts["started"],
                updated=row["updated_at"],
                expired=expired,
                retries=max(0, attempts["n"] - 1),
                epochs=epochs,
                training=training,
                pace=network_pace(epochs) if training else None,
            )
        plan = sql(db, "SELECT enabled,body,note FROM automation WHERE id=1").fetchone()
        cfg = json.loads(plan["body"]) if plan else {}
        allowed = runtime_control.allowed(db, "training")
    alerts = []
    due, overdue, backlog = None, False, None
    if plan and plan["enabled"]:
        from .automation import market_backlog
        try:
            backlog = market_backlog(cfg)
            due, overdue = backlog["next_day"], backlog["missing"]
            if backlog["state"] == "证据冲突":
                alerts.append(f"行情证据冲突 · {due} · 请独立复核后再推进")
            elif backlog["missing_days"]:
                if backlog.get("prices_complete"):
                    alerts.append(f"行情逾期 · 量价已补齐至 {backlog['through']} · {backlog['missing_days']} 日待补完整证据")
                else:
                    alerts.append(f"行情逾期 · 最近 {cfg['day']} · 缺少 {backlog['first_missing']} 起共 {backlog['missing_days']} 个交易日")
        except (ValueError, KeyError, IndexError, TypeError):
            alerts.append("自动计划的行情日期无法核验")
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
        running=groups["running"]["leased"] if "running" in groups else 0,
        queued_since=groups["queued"]["oldest"] if "queued" in groups else None,
        recent=recent,
        last_result=(dict(id=latest["id"], state=latest["state"], at=latest["updated_at"])
                     if latest else None),
        allowed=allowed,
        enabled=bool(plan and plan["enabled"]),
        configured=bool(plan),
        note=plan["note"] if plan else "尚未绑定自动计划",
        triggers=cfg.get("trigger", []),
        day=cfg.get("day"),
        next_day=due,
        missing=overdue,
        backlog=backlog,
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
            """SELECT count(*) AS n FROM jobs
            WHERE job_key LIKE 'auto-%' AND created_at>=?""",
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
        registered=sum(states.values()),
        passed=sum(states.get(s, 0) for s in ("validated", "shadow", "paper")),
        reviews=reviews,
        warnings=warnings,
        monitored_run=cfg.get("monitor_run"),
        mean_seconds=sum(durations) / len(durations) if durations else None,
        drift_limit=monitor.DRIFT_LIMIT,
        window_days=monitor.HISTORY,
    )
