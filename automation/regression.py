"""Deterministic, offline regression probes. Only reproduced test failures reach an agent."""

import re
import time
from datetime import datetime, timezone
from afq.jobs import sql
from afq.data import utc
from .contracts import encode, sha
from . import gate
from .workflow import event, evidence, lock, enqueue, key


def schedule(db, version, result, previous):
    today = datetime.now(timezone.utc).date()
    # Distinct software revisions, calendar weeks or new consistency faults.
    # P&L and fluctuations in daily forecasts are not software defects.
    signature = sha(
        encode(
            [
                version,
                today.isocalendar()[:2],
                sorted(result["invalid_evidence"]),
                sorted(result["observations"]["account_faults"]),
            ]
        )
    )
    if not previous or previous.get("current_level", "") > result.get(
        "current_level", ""
    ):
        event(db, "BUSINESS_REVIEW", version, dedup="review-" + signature)
    sql(
        db,
        """INSERT INTO automation_regressions(id,version,signature,created_at)
          VALUES(?,?,?,?) ON CONFLICT(signature) DO NOTHING""",
        (key("CHECK"), version, signature, utc()),
    )


def take(db):
    state = lock(db)
    if state["paused"]:
        return None
    now = time.time()
    task = sql(
        db,
        """SELECT * FROM automation_regressions WHERE version=? AND lease<?
          AND finished IS NULL AND generation<3 ORDER BY created_at DESC LIMIT 1""",
        (state["version"], now),
    ).fetchone()
    if not task:
        return None
    sql(
        db,
        "UPDATE automation_regressions SET generation=generation+1,lease=? WHERE id=?",
        (now + 600, task["id"]),
    )
    return dict(
        kind="PROBE",
        id=task["id"],
        generation=task["generation"] + 1,
        version=state["version"],
    )


def record(db, task, outcome):
    state = lock(db)
    if not sql(
        db,
        """UPDATE automation_regressions SET finished=?,result=? WHERE id=? AND generation=?
        AND lease>? AND finished IS NULL AND version=?""",
        (
            utc(),
            encode(outcome),
            task["id"],
            task["generation"],
            time.time(),
            state["version"],
        ),
    ).rowcount:
        raise ValueError("LEASE_LOST")
    ref = evidence(db, "REGRESSION", outcome)
    if outcome["exit_code"] == 0 and outcome["passed"]:
        event(db, "REGRESSION_PASSED", ref)
        return
    event(db, "SYSTEM_ERROR", ref)
    if outcome["exit_code"] != 1 or state["paused"]:
        return
    for path, suite in gate.SUITES.items():
        failures = sorted(
            set(
                x
                for x in outcome["failures"]
                if re.fullmatch(re.escape(suite) + r"::test_[a-zA-Z0-9_]+", x)
            )
        )
        if not failures:
            continue
        enqueue(
            db,
            "BASELINE",
            path,
            state["version"],
            refs=[ref],
            extra={
                "failed_tests": failures[:10],
                "reproduction": "python -m pytest -q " + suite,
                "requirement": "独立确认失败确实源自所附模块，否则返回 INSUFFICIENT；禁止更改测试或放宽断言。",
            },
        )
