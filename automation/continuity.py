"""Operational observations from the deployed database, never from synthetic replay."""

from datetime import datetime, timezone
import time
from afq.data import utc, load
from afq import jobs
from afq.jobs import sql
from . import gate
from .contracts import CFG, sha
from .workflow import evidence, event, lock, proof, rollback


def detect_gap(db, state, now):
    previous = state["heartbeat"]
    if not previous:
        return
    gap = now - datetime.fromisoformat(previous).timestamp()
    if 0 <= gap < CFG["lease_seconds"]:
        return
    ref = evidence(
        db,
        "RECOVERY",
        dict(
            reason="HEARTBEAT_GAP" if gap > 0 else "CLOCK_REVERSED",
            gap_seconds=int(gap),
            previous_heartbeat=previous,
            observed_at=utc(),
            paused=bool(state["paused"]),
            active_release=state["active_release"],
            running_tasks=sql(
                db,
                """SELECT count(*) AS n FROM automation_tasks
                          WHERE status IN ('RUNNING','EVALUATING')""",
            ).fetchone()["n"],
        ),
    )
    event(db, "SCHEDULER_RECOVERED", ref)
    sql(db, "UPDATE automation_state SET health_due=0 WHERE id=1")


def observe(db, result):
    now = time.time()
    state = lock(db)
    try:
        worker = gate.age(
            gate.current_rule(db), now, load(jobs.data_root() / "worker.json")["time"]
        )
    except (KeyError, ValueError, TypeError, OSError, OverflowError, SyntaxError):
        worker = None
    stale = sql(
        db, "SELECT count(*) AS n FROM jobs WHERE state='running' AND lease<=?", (now,)
    ).fetchone()["n"]
    bridge = state["bridge"]
    alive = (
        bridge
        and 0 <= now - datetime.fromisoformat(bridge).timestamp() < CFG["lease_seconds"]
    )
    op = result["autonomous_operation"]
    valid = (
        alive
        and worker is not None
        and worker <= 90
        and not stale
        and not result["veto_issues"]
        and not result["invalid_evidence"]
        and not result["observations"].get("account_faults")
        and not state["paused"]
    )
    previous = sql(
        db, "SELECT * FROM automation_health ORDER BY observed DESC LIMIT 1"
    ).fetchone()
    recovery = sql(
        db,
        """SELECT created_at FROM automation_evidence WHERE kind IN ('RECOVERY','BASELINE')
                      ORDER BY created_at DESC LIMIT 1""",
    ).fetchone()
    started = (
        previous["since_time"]
        if valid
        and previous
        and previous["healthy"]
        and (
            not recovery
            or datetime.fromisoformat(recovery["created_at"]).timestamp()
            <= previous["observed"]
        )
        and 0 <= now - previous["observed"] < 2 * CFG["health_seconds"]
        else now
    )
    bucket = int(now // CFG["health_seconds"])
    sql(
        db,
        """INSERT INTO automation_health(bucket,observed,since_time,healthy,worker_age,stale_jobs,bridge)
           VALUES(?,?,?,?,?,?,?) ON CONFLICT(bucket) DO UPDATE SET observed=excluded.observed,
           healthy=excluded.healthy,since_time=excluded.since_time,worker_age=excluded.worker_age,
           stale_jobs=excluded.stale_jobs,bridge=excluded.bridge""",
        (bucket, now, started, int(bool(valid)), worker, stale, bridge),
    )
    op.update(
        observed_since=datetime.fromtimestamp(started, timezone.utc).isoformat(),
        calendar_days=int((now - started) // 86400),
        worker_age=worker,
        stale_jobs=stale,
        bridge_online=bool(alive),
        health_samples=sql(
            db, "SELECT count(*) AS n FROM automation_health"
        ).fetchone()["n"],
    )
    op["healthy"] = bool(valid)
    op["continuous_seconds"] = int(now - started) if valid else 0
    op["manual_interventions"] = sql(db, """SELECT count(*) AS n FROM automation_controls
        WHERE created_at>=? AND action IN ('cancel','pause','resume','rollback','start')""",
        (op["observed_since"],)).fetchone()["n"] if valid else None
    tasks = list(sql(db, """SELECT status FROM automation_tasks WHERE version=?
        AND priority IN ('P0','P1') AND updated_at>=?
        AND status NOT IN ('PENDING','READY','RUNNING','EVALUATING','CLAIMED')""",
        (state["version"], op["observed_since"])))
    jobs_done = list(sql(db, """SELECT state FROM jobs WHERE job_key LIKE 'auto-%'
        AND updated_at>=? AND state IN ('done','failed','cancelled')""", (op["observed_since"],)))
    total = len(tasks) + len(jobs_done)
    done = sum(r["status"] in ("COMPLETED", "RELEASED") for r in tasks)
    done += sum(r["state"] == "done" for r in jobs_done)
    op.update(critical_tasks=total, completed_tasks=done,
              critical_task_completion_rate=done/total if total and valid and not stale else None)
    if previous and previous["healthy"] and state["paused"]:
        event(db, "OBSERVATION_PAUSED", "调度已暂停，恢复后重新累计连续健康时长")
    elif previous and previous["healthy"] and not valid:
        event(
            db, "SYSTEM_ERROR", "宿主执行器、账户证据或业务进程异常，重置连续健康观察期"
        )
    result["observations"]["model_admission"] = bool(
        sql(db, "SELECT 1 FROM model_registry WHERE state='paper' LIMIT 1").fetchone()
    )
    if not result["observations"]["model_admission"]:
        result["pending_validation"].append(
            "没有已通过模拟准入的模型，禁止新增自动交易敞口"
        )
    return valid


def rollback_drill(db):
    """Exercise the live release manager with a savepoint. No transient pointer is committed."""
    state = lock(db)
    release = state["active_release"]
    if not release:
        return
    row = sql(db, "SELECT * FROM automation_releases WHERE id=?", (release,)).fetchone()
    marker = "rollback-test-" + release
    if sql(db, "SELECT 1 FROM automation_events WHERE dedup=?", (marker,)).fetchone():
        return
    record = proof(db, row["proof"])
    before = gate.current_rule(db)
    if not record["approved"] or record["artifact_digest"] != sha(before):
        raise ValueError("INVALID_EVIDENCE")
    db.execute("SAVEPOINT rollback_check")
    try:
        if (
            not rollback(db, "隔离事务回退演练")
            or gate.current_rule(db) != gate.ORIGINAL
        ):
            raise ValueError("ROLLBACK_FAILED")
    finally:
        db.execute("ROLLBACK TO SAVEPOINT rollback_check")
        db.execute("RELEASE SAVEPOINT rollback_check")
    if gate.current_rule(db) != before:
        raise ValueError("RECOVERY_FAILED")
    ref = evidence(
        db,
        "ROLLBACK_DRILL",
        dict(
            release=release,
            isolated=True,
            artifact_digest=sha(before),
            baseline=sha(gate.ORIGINAL),
            observed_at=utc(),
        ),
    )
    event(db, "ROLLBACK_VERIFIED", ref, dedup=marker)
