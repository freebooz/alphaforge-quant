"""Private stdin RPC invoked by Docker exec, never mounted as a web endpoint."""

import json
import sys
from afq import jobs
from afq.runtime_control import allowed
from .contracts import encode
from . import workflow
from . import regression, ledger_shadow


def dispatch(req):
    with jobs.connect() as db:
        if req["op"] == "claim":
            task = workflow.claim(db, req["auth"], req["resources"])
            if (
                not task
                and req.get("probe")
                and allowed(db, "evolution")
                and req["resources"].get("disk_free_mb", 0) >= 2048
                and (req["resources"].get("memory_free_mb") or 0) >= 1500
                and not jobs.sql(
                    db, "SELECT 1 FROM jobs WHERE state='running'"
                ).fetchone()
                and not jobs.sql(
                    db,
                    "SELECT 1 FROM automation_tasks WHERE status IN ('RUNNING','EVALUATING')",
                ).fetchone()
            ):
                if req.get("ledger_shadow"):
                    shadow = ledger_shadow.take(db)
                    if shadow:
                        return shadow
                return regression.take(db)
            return task
        if req["op"] == "ledger_shadow":
            ledger_shadow.record(db, req["task"], req["outcome"])
            return True
        if req["op"] == "regression":
            regression.record(db, req["task"], req["outcome"])
            jobs.sql(db, "UPDATE automation_state SET health_due=0 WHERE id=1")
            return True
        if req["op"] == "pulse":
            return workflow.pulse(db, req["run"], req["meta"])
        if req["op"] == "finish":
            workflow.complete(
                db,
                req["run"],
                req["meta"],
                req.get("raw"),
                req.get("error"),
                req.get("checks"),
            )
            jobs.sql(db, "UPDATE automation_state SET health_due=0 WHERE id=1")
            return True
        raise ValueError("BAD_COMMAND")


if __name__ == "__main__":
    try:
        response = dict(data=dispatch(json.loads(sys.stdin.buffer.read(200000))))
    except ValueError as exc:
        response = dict(
            error="LEASE_LOST" if str(exc) == "LEASE_LOST" else "INVALID_REQUEST"
        )
    print(encode(response))
