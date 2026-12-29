"""Recover a completed evaluation after a transport or local probe failure.

Requires the original incident, the current generation, the exact result file and
a new isolated reproduction. Never re-open expired leases or authorize a release.
"""

import json
from afq import jobs
from afq.jobs import sql
from automation import gate, workflow as wf
from automation.contracts import B, policy_hash, sha, validate


def reconcile(request, *, pinned_result_digest=None):
    with jobs.connect() as db:
        state = wf.lock(db)
        run = request["run"]
        t = sql(
            db,
            """SELECT t.*,r.diagnostic,r.session_id,r.context_digest
                    FROM automation_tasks t JOIN automation_runs r ON r.task_id=t.id
                    AND r.generation=t.generation WHERE r.id=? AND r.status='FAILED'
                    AND t.owner='AGENT_B' AND t.result_id IS NULL AND t.version=?
                    AND ((r.diagnostic='NETWORK_UNAVAILABLE' AND t.kind='BASELINE'
                          AND t.status IN ('WAITING_FOR_RESOURCE','READY'))
                      OR (r.diagnostic='PROBE_FAILED' AND t.kind='VERIFY'
                          AND t.status='BLOCKED' AND t.reason='PROBE_FAILED'))""",
            (run, state["version"]),
        ).fetchone()
        if not t:
            raise ValueError("NOT_RECOVERABLE")
        c = json.loads(t["contract"])
        incident = wf.proof(db, request["incident"])
        meta = incident["meta"]
        checks = request["checks"]
        verification = t["kind"] == "VERIFY"
        if (
            incident["run"] != run
            or incident["reason"] != t["diagnostic"]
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
            or (not verification and not checks["reproduced"])
        ):
            raise ValueError("UNVERIFIED_RECOVERY")
        data = validate(
            dict(task_id=t["id"], owner=B, execution_id=run, **c), request["raw"]
        )
        if verification:
            # Only the ledger review can be recovered here. It still has to
            # pass transition(), shadow replay and separate release approval.
            # A trusted operator must pin the original file for older incidents
            # recorded before the host persisted result_digest.
            expected = meta.get("result_digest", pinned_result_digest)
            if (
                state["paused"] or state["policy_hash"] != policy_hash()
                or gate.version() != t["version"] or c["baseline_version"] != t["version"]
                or c["path"] != gate.TRACE or data["affected_file"] != gate.TRACE
                or sha(c["source"]) != c["input_digest"]
                or meta.get("artifact_digest") != c["input_digest"]
                or meta["session_id"] != t["session_id"]
                or meta.get("context_digest") != t["context_digest"]
                or sha(request["raw"]) != expected
                or not checks.get("image") or checks.get("passed") is not True
                or checks.get("checks") != {
                    f"{kind}.{field}": True
                    for kind in ("FILL", "INITIAL") for field in ("occurred", "event_key")
                }
                or (checks.get("regression") or {}).get("exit_code") != 0
                or not checks["regression"].get("output_sha256")
            ):
                raise ValueError("UNVERIFIED_RECOVERY")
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
            "UPDATE automation_runs SET status='COMPLETED',diagnostic=? WHERE id=?",
            ("RECOVERED_AFTER_PROBE" if verification else "RECOVERED_AFTER_RECONNECT", run),
        )
        sql(db, "UPDATE automation_state SET health_due=0")
        wf.event(db, "SCHEDULER_RECOVERED", run)
        return ref
