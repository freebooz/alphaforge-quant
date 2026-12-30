"""Reconcile controller evidence with immutable results, isolated runs and reservations."""
from afq.jobs import sql
from .contracts import A, B, policy_hash
from .workflow import proof


def verified(db, row):
    data = proof(db, row["id"])
    if not isinstance(data, dict):
        raise ValueError("INVALID_EVIDENCE")
    return data


def collect(db):
    policy = policy_hash()
    valid, refs, paired = {}, {}, []
    restored, wakes = set(), set()
    blocked = False
    for item in sql(db, """SELECT kind,detail FROM automation_events
                        WHERE kind IN ('AUTOMATIC_WAKEUP','DUPLICATE_BLOCKED')"""):
        if item["kind"] == "AUTOMATIC_WAKEUP":
            wakes.add(item["detail"])
        else:
            blocked = True
    rows = sql(db, """SELECT r.*,t.parent,t.owner,t.iteration_id,t.result_id,u.mode,
        u.reserved_micros,u.account,u.status AS usage_status,u.confirmed_micros
        FROM automation_runs r JOIN automation_tasks t ON t.id=r.task_id
        LEFT JOIN automation_usage u ON u.id=r.id
        WHERE r.status='COMPLETED' AND t.result_id IS NOT NULL""").fetchall()
    for r in rows:
        result = proof(db, r["result_id"])
        meta = result["meta"]
        if (result["policy"] == policy and r["agent_id"] == r["owner"]
                and result["result"]["execution_id"] == r["id"]
                and result["result"]["task_id"] == r["task_id"]
                and r["session_id"] and meta["session_id"] == r["session_id"]
                and meta["sandbox"] == ("workspace-write" if r["owner"] == A else "read-only")
                and meta["workspace"] == r["workspace"] == r["owner"] + "/" + r["id"]
                and meta["exit_code"] == 0 and meta["turn_completed"] is True):
            valid[r["task_id"]] = r
            refs[r["result_id"]] = r
    for r in valid.values():
        parent = valid.get(r["parent"])
        if (parent and r["owner"] == B and parent["owner"] == A
                and parent["iteration_id"] == r["iteration_id"]
                and parent["ended_at"] <= r["started_at"]):
            paired.append(r)
    gates = []
    rolled = []
    for row in sql(db, """SELECT id,kind,task_id FROM automation_evidence
            WHERE kind IN ('CONTEXT_RESTORED','GATE','ROLLBACK_DRILL')"""):
        data = verified(db, row)
        if row["kind"] == "CONTEXT_RESTORED":
            r = valid.get(row["task_id"])
            if (r and r["id"] == data["run"] and r["context_digest"] == data["digest"]
                    and r["generation"] > 1 and data["checkpoint"]):
                restored.add(r["id"])
        elif row["kind"] == "GATE":
            b = refs.get(data["review"])
            a = refs.get(data["development"])
            if (b and a and b in paired and b["parent"] == a["task_id"]
                    and b["task_id"] == row["task_id"] and data["policy"] == policy
                    and type(data["approved"]) is bool and data["artifact_digest"]
                    and (not data["approved"] or data["tests"]["passed"] is True)):
                gates.append((row["id"], data["approved"]))
        elif data["isolated"] is True:
            release = sql(db, "SELECT digest,proof FROM automation_releases WHERE id=?",
                          (data["release"],)).fetchone()
            if release and release["digest"] == data["artifact_digest"]:
                rolled.append((release["proof"], row["id"]))
    ids = set(gates)
    evidence = dict(gates=[i for i, _ in gates], accepted=sum(ok for _, ok in gates),
                    rejected=sum(not ok for _, ok in gates),
                    rollback=[i for g, i in rolled if (g, True) in ids])
    owners = {r["owner"] for r in valid.values()}
    pair = bool(paired)
    dual = dict(
        agent_a_execution_verified=A in owners, agent_b_execution_verified=B in owners,
        automatic_wakeup_verified=any(r["id"] in wakes for r in paired),
        task_handover_verified=pair,
        session_isolation_verified=pair and len({r["session_id"] for r in valid.values()}) == len(valid),
        permission_isolation_verified=pair and len(valid) == len(rows),
        context_recovery_verified=bool(restored),
        duplicate_prevention_verified=blocked and pair and len(valid) == len(rows),
        anti_cheating_verified=bool(gates) and len(valid) == len(rows),
        budget_control_verified=pair and all(r["account"] == r["agent_id"] and (
            (r["mode"] == "subscription" and r["reserved_micros"] == 0
             and r["usage_status"] in ("UNRECONCILED", "SETTLED") and not r["confirmed_micros"])
            or (r["mode"] == "paid" and r["usage_status"] == "SETTLED"
                and 0 <= r["confirmed_micros"] <= r["reserved_micros"])) for r in rows))
    return dual, evidence
