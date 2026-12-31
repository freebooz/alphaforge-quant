"""Deterministic scheduler. No model access or order submission from this module."""

from datetime import datetime
import json
import os
import sqlite3
import sys
import time
from afq import jobs
from afq.jobs import sql
from afq.data import utc
from . import budget, gate, ledger_shadow
from .reports import report
from .regression import schedule
from .review import schedule_review
from .continuity import detect_gap, observe, rollback_drill
from .contracts import A, B, CFG, encode, policy_hash, sha
from .workflow import (
    lock,
    event,
    evidence,
    enqueue,
    change,
    rollback,
    stamp,
    recover,
    key,
)


def handle_controls(db):
    for row in sql(
        db,
        "SELECT * FROM automation_controls WHERE processed IS NULL ORDER BY created_at,id",
    ).fetchall():
        action = row["action"]
        if action in ("pause", "start", "resume"):
            sql(
                db,
                "UPDATE automation_state SET paused=? WHERE id=1",
                (int(action == "pause"),),
            )
        elif action == "cancel":
            t = sql(
                db,
                "SELECT * FROM automation_tasks WHERE id=? AND owner='AGENT_A'",
                (row["task_id"],),
            ).fetchone()
            if t and t["status"] not in (
                "COMPLETED",
                "RELEASED",
                "REJECTED",
                "CANDIDATE_READY",
            ):
                for r in sql(
                    db,
                    "SELECT id FROM automation_runs WHERE task_id=? AND ended_at IS NULL",
                    (t["id"],),
                ).fetchall():
                    budget.settle(db, r["id"])
                    sql(
                        db,
                        "UPDATE automation_runs SET ended_at=?,status='CANCELLED' WHERE id=?",
                        (utc(), r["id"]),
                    )
                change(db, t, "CANCELLED", "OPERATOR")
        elif action == "rollback":
            rollback(db, "手动回退至内置稳定版本")
        elif action in ("evaluate", "health"):
            sql(db, "UPDATE automation_state SET health_due=0 WHERE id=1")
        event(
            db,
            "MANUAL_TRIGGER",
            action + " " + (row["task_id"] or ""),
            source=row["actor"],
        )
        sql(
            db,
            "UPDATE automation_controls SET processed=? WHERE id=?",
            (utc(), row["id"]),
        )


def metrics(db):
    accounts = budget.accounts(db)
    from .operational_proofs import collect
    try:
        dual, evidence = collect(db)
    except (KeyError, TypeError, AttributeError, ValueError):
        dual, evidence = {}, dict(invalid=True)
    cost = dict(
        agent_a_cost=accounts[0]["confirmed_usd"],
        agent_b_cost=accounts[1]["confirmed_usd"],
        investment_ai_cost=accounts[2]["confirmed_usd"],
        currency="USD",
        reserved_cost=sum(r["reserved_usd"] for r in accounts),
        remaining_budget=accounts[0]["remaining_usd"],
    )
    return dual, cost, evidence


def evaluate_now(db, version, *, defer=False):
    from afq.autonomous_evaluation import evaluate, finalize

    dual, cost, artifacts = metrics(db)
    result = evaluate(db, version, dual, cost, defer=True)
    if artifacts.get("invalid"):
        result["invalid_evidence"].append("双 Agent 运行与签章证据不一致")
    else:
        # Software gate decisions are never counted as accepted investment strategies.
        result["observations"]["agent_gates"] = artifacts
        result["self_evolution"]["rollback_verified"] = bool(artifacts["rollback"])
        result["evidence_references"].extend(artifacts["rollback"])
    if not defer:
        finalize(result)
    result["evaluation_id"] = key("EVAL")
    result["artifact_digest"] = version
    latest = sql(
        db, "SELECT iteration_id FROM automation_tasks ORDER BY updated_at DESC LIMIT 1"
    ).fetchone()
    result["iteration_id"] = latest["iteration_id"] if latest else None
    result["optimization_tasks"] = [
        dict(r)
        for r in sql(
            db,
            """SELECT id,priority,status,objective FROM automation_tasks
        WHERE status NOT IN ('COMPLETED','RELEASED','REJECTED','CANCELLED') ORDER BY priority,updated_at DESC LIMIT 30""",
        )
    ]
    result["evidence_references"] += [
        r["id"]
        for r in sql(
            db,
            "SELECT id FROM automation_evidence WHERE kind='GATE' ORDER BY created_at DESC LIMIT 10",
        )
    ]
    result["observations"]["predictions_recorded"] = sql(
        db, "SELECT COUNT(*) AS n FROM paper_forecasts"
    ).fetchone()["n"]
    result["observations"]["outcomes_recorded"] = sql(
        db, "SELECT COUNT(*) AS n FROM paper_actuals"
    ).fetchone()["n"]
    return result


def tick():
    from afq.sim_store import guard

    guard()
    if (
        CFG["mode"] != "PAPER_TRADING_ONLY"
        or CFG["budget"]["allow_automatic_paid_fallback"]
    ):
        raise ValueError("UNSAFE_MODE")
    now = time.time()
    from afq import rooms
    if rooms.current.get()!=rooms.DEFAULT:
        with jobs.connect() as db:
            lock(db)
            handle_controls(db)
            if lock(db)["paused"]:
                recover(db,now)
                sql(db,"UPDATE automation_state SET heartbeat=? WHERE id=1",(utc(),))
                return
    version = gate.version()
    policy = policy_hash()
    with jobs.connect() as db:
        s = lock(db)
        from afq.runtime_control import allowed

        if not allowed(db, "evolution", lock=True):
            handle_controls(db)
            recover(db, now)
            sql(db, "UPDATE automation_state SET heartbeat=? WHERE id=1", (utc(),))
            return
        detect_gap(db, s, now)
        if s["version"] != version or s["policy_hash"] != policy:
            if s["active_release"] and s["policy_hash"] != policy:
                rollback(db, "验收策略已变更")
            event(db, "SYSTEM_STARTED", version)
            evidence(
                db,
                "BASELINE",
                dict(
                    version=version,
                    policy_hash=policy,
                    mode=CFG["mode"],
                    revision=os.getenv("AFQ_REVISION"),
                ),
            )
            sql(
                db,
                "UPDATE automation_state SET version=?,policy_hash=?,health_due=0 WHERE id=1",
                (version, policy),
            )
            for path in (gate.TRACE, gate.AGE):
                # An unrelated frontend build is not new evidence about the same defect.
                prior = sql(
                    db,
                    """SELECT contract,status FROM automation_tasks WHERE kind='BASELINE'
                             AND objective=? ORDER BY created_at DESC LIMIT 1""",
                    (gate.RULES[path],),
                ).fetchone()
                seen = json.loads(prior["contract"]) if prior else {}
                if (
                    seen.get("input_digest") != sha(gate.material(path))
                    or seen.get("policy_hash") != policy
                    or prior["status"] in ("READY", "PENDING", "EVALUATING")
                ):
                    enqueue(db, "BASELINE", path, version)
        handle_controls(db)
        recover(db, now)
        s = lock(db)
        if s["active_release"]:
            try:
                if not gate.probe(gate.current_rule(db))["passed"]:
                    raise ValueError("REGRESSION")
                rollback_drill(db)
            except (ValueError, KeyError, SyntaxError):
                rollback(db, "发布摘要或复验失败")
        due = s["health_due"] <= now
        sql(
            db,
            "UPDATE automation_state SET heartbeat=?,next_wake=? WHERE id=1",
            (utc(), stamp(now + CFG["poll_seconds"])),
        )
    if not due:
        return
    # Do not hold the queue mutex while replaying the accounting stream.
    with jobs.connect() as db:
        db.execute(
            "BEGIN"
            if isinstance(db, sqlite3.Connection)
            else "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
        )
        result = evaluate_now(db, version, defer=True)
        shadow = ledger_shadow.inspect(db)
    with jobs.connect() as db:
        state = lock(db)
        if state["version"] != version or state["health_due"] > time.time():
            return
        prev = json.loads(state["evaluation"]) if state["evaluation"] else {}
        observe(db, result)
        from afq.autonomous_evaluation import finalize
        finalize(result)
        if shadow:
            result["observations"]["ledger_shadow"] = ledger_shadow.schedule(
                db, version, shadow
            )
        schedule(db, version, result, prev)
        schedule_review(db, state, result)
        obs = result["observations"]
        last = prev.get("observations", {})
        for field, kind in [
            ("outcomes_recorded", "PREDICTION_MATURED"),
            ("predictions_recorded", "NEW_MARKET_DATA"),
            ("models", "MODEL_CHANGED"),
            ("account_errors", "RISK_EVENT"),
        ]:
            if last.get(field) != obs.get(field):
                event(db, kind, field, dedup=sha(encode([kind, obs.get(field)])))
        if prev.get("current_level", "") > result["current_level"]:
            event(db, "MODEL_DEGRADATION", result["current_level"])
        if (
            not prev
            or any(
                prev.get(k) != result.get(k)
                for k in (
                    "engineering",
                    "current_level",
                    "recommended_action",
                    "investment_thresholds",
                    "self_evolution",
                    "evaluated_version",
                    "iteration_id",
                    "veto_issues",
                    "dual_agent",
                    "observations",
                    "optimization_tasks",
                    "cost",
                )
            )
            or prev["evaluation_time"][:10] != utc()[:10]
        ):
            evidence(db, "EVALUATION", result)
            today = datetime.fromisoformat(result["evaluation_time"]).date()
            period = "iteration"
            if not prev or prev["evaluation_time"][:10] != str(today):
                period = "daily"
                if prev:
                    previous = datetime.fromisoformat(prev["evaluation_time"]).date()
                    if previous.isocalendar()[:2] != today.isocalendar()[:2]:
                        event(db, "WEEKLY_REVIEW", str(today))
                        period = "weekly"
                    if previous.month != today.month or previous.year != today.year:
                        event(db, "MONTHLY_REVIEW", str(today))
                        period = "monthly"
            report(db, result, period)
        sql(
            db,
            "UPDATE automation_state SET evaluation=?,health_due=?,reason=? WHERE id=1",
            (
                encode(result),
                time.time() + CFG["health_seconds"],
                result["recommended_action"],
            ),
        )


def is_healthy():
    with jobs.connect() as db:
        row = sql(db, "SELECT heartbeat FROM automation_state WHERE id=1").fetchone()
    return (
        row
        and row["heartbeat"]
        and 0
        <= time.time() - datetime.fromisoformat(row["heartbeat"]).timestamp()
        < CFG["lease_seconds"]
    )


if __name__ == "__main__":
    if "--health" in sys.argv:
        sys.exit(0 if is_healthy() else 1)
    tick()
    from afq import rooms
    rooms.each(tick)
