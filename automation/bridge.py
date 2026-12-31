"""Private stdin RPC invoked by Docker exec, never mounted as a web endpoint."""

import json
import sys
from afq import jobs
from afq.runtime_control import allowed
from .contracts import encode
from . import workflow
from . import regression, ledger_shadow


def dispatch(req):
    """Only trusted scheduler RPC reaches this path. Route by durable lease identity."""
    from afq import rooms
    scopes=[rooms.DEFAULT,*rooms.active()]
    if len(scopes)==1:
        return _dispatch(req)
    if req["op"]=="claim":
        import time
        offset=int(time.time())%len(scopes)
        for room in scopes[offset:]+scopes[:offset]:
            with rooms.activate(room):
                result=_dispatch(req)
                if result:
                    return result
        return None
    if req["op"] in ("pulse","finish"):
        query="SELECT 1 FROM automation_runs WHERE id=?"
        values=(req["run"],)
    elif req["op"]=="regression":
        query="SELECT 1 FROM automation_regressions WHERE id=? AND generation=?"
        values=(req["task"]["id"],req["task"]["generation"])
    elif req["op"]=="ledger_shadow":
        query="SELECT 1 FROM automation_shadow_checks WHERE signature=? AND generation=? AND status='RUNNING'"
        values=(req["task"]["signature"],req["task"]["generation"])
    else:
        raise ValueError("BAD_COMMAND")
    matched=[]
    for room in scopes:
        with rooms.activate(room),jobs.connect() as db:
            if jobs.sql(db,query,values).fetchone():
                matched.append(room)
    if len(matched)!=1:
        raise ValueError("LEASE_LOST")
    with rooms.activate(matched[0]):
        return _dispatch(req)


def _dispatch(req):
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
