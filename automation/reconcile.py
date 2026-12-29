"""Re-evaluate a completed baseline misclassified during transport recovery.

Requires the original incident, the current generation, the exact result file and
a new isolated reproduction. Never re-open expired leases or authorize a release.
"""

import json
from afq import jobs
from afq.jobs import sql
from automation import workflow as wf
from automation.contracts import B, policy_hash, validate


def reconcile(request):
    with jobs.connect() as db:
        state = wf.lock(db)
        run = request["run"]
        t = sql(
            db,
            """SELECT t.* FROM automation_tasks t JOIN automation_runs r ON r.task_id=t.id
                    AND r.generation=t.generation WHERE r.id=? AND r.status='FAILED'
                    AND r.diagnostic='NETWORK_UNAVAILABLE' AND t.kind='BASELINE'
                    AND t.owner='AGENT_B' AND t.result_id IS NULL AND t.version=?
                    AND t.status IN ('WAITING_FOR_RESOURCE','READY')""",
            (run, state["version"]),
        ).fetchone()
        if not t:
            raise ValueError("NOT_RECOVERABLE")
        c = json.loads(t["contract"])
        incident = wf.proof(db, request["incident"])
        meta = incident["meta"]
        checks = request["checks"]
        if (
            incident["run"] != run
            or not meta.get("turn_completed")
            or meta.get("exit_code") != 0
            or "turn.failed" in meta["events"]
            or meta["events"][-1] != "turn.completed"
            or not meta.get("session_id")
            or meta.get("sandbox") != "read-only"
            or meta["workspace"] != B + "/" + run
            or not meta.get("pid")
            or not meta.get("usage")
            or c["policy_hash"] != policy_hash()
            or checks["artifact_digest"] != c["input_digest"]
            or not checks["reproduced"]
        ):
            raise ValueError("UNVERIFIED_RECOVERY")
        data = validate(
            dict(task_id=t["id"], owner=B, execution_id=run, **c), request["raw"]
        )
        ref = wf.evidence(
            db,
            "RECOVERED_RESULT",
            dict(
                result=data,
                meta=meta,
                checks=checks,
                incident=request["incident"],
                policy=c["policy_hash"],
            ),
            t["id"],
        )
        wf.transition(db, t, c, data, ref, checks, meta)
        sql(db, "UPDATE automation_tasks SET result_id=? WHERE id=?", (ref, t["id"]))
        sql(
            db,
            "UPDATE automation_runs SET status='COMPLETED',diagnostic='RECOVERED_AFTER_RECONNECT' WHERE id=?",
            (run,),
        )
        sql(db, "UPDATE automation_state SET health_due=0")
        wf.event(db, "SCHEDULER_RECOVERED", run)
        return ref
