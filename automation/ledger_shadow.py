"""Compare two read-only replays of the same frozen paper ledger. No order or release path."""

import json
import re
import sqlite3
import sys
import time

from afq.data import utc
from afq.jobs import sql
from . import gate
from .contracts import encode, policy_hash, sha
from .workflow import event, evidence, lock, proof

MAX_BYTES = 8 * 1024 * 1024
MAX_EVENTS = 25000


def _candidate(db):
    row = sql(
        db,
        """SELECT r.*,t.contract FROM automation_releases r JOIN automation_tasks t
        ON r.task_id=t.id WHERE r.status='WAITING_FOR_APPROVAL' AND t.kind='VERIFY'
        ORDER BY r.created_at DESC""",
    )
    for r in row:
        if json.loads(r["contract"])["path"] == gate.TRACE:
            return r


def _validate(db, row):
    approval = proof(db, row["proof"])
    dev = proof(db, approval["development"])
    review = proof(db, approval["review"])["result"]
    digest = sha(row["artifact"])
    original = gate.material(gate.TRACE)
    if dev["result"]["input_digest"] != sha(original):
        return "STALE_BASELINE"
    if (
        not approval["approved"]
        or approval["policy"] != policy_hash()
        or approval["version"] != row["baseline"]
        or not approval["tests"]["passed"]
        or review["status"] != "ACCEPT"
        or review["affected_file"] != gate.TRACE
        or any(
            value != digest
            for value in (
                row["digest"],
                approval["artifact_digest"],
                approval["tests"]["artifact_digest"],
                review["input_digest"],
                dev["meta"]["artifact_digest"],
            )
        )
        or gate.candidate(gate.TRACE, original, dev["result"]["edits"])
        != row["artifact"]
    ):
        return "INVALID_CANDIDATE"
    return "READY"


def _read(db):
    # Never return request credentials, broker configuration or other project tables.
    data = {"accounts": [], "events": []}
    size = 0
    for key, query in [
        (
            "accounts",
            "SELECT id,name,mode,revision,body,checksum FROM sim_accounts ORDER BY id",
        ),
        (
            "events",
            "SELECT account,seq,event_key,kind,symbol,order_id,occurred,recorded,body FROM sim_events ORDER BY account,seq",
        ),
    ]:
        for row in sql(db, query):
            entry = dict(row)
            size += len(encode(entry).encode()) + 1
            if size > MAX_BYTES - 128 or len(data[key]) >= MAX_EVENTS:
                return None
            data[key].append(entry)
    return data


def inspect(db, *, include_input=False):
    row = _candidate(db)
    if not row:
        return {}
    summary = dict(
        release=row["id"], artifact_digest=row["digest"], accounts=0, events=0, fills=0
    )
    try:
        summary["status"] = _validate(db, row)
    except (ValueError, KeyError, TypeError, SyntaxError):
        summary["status"] = "INVALID_CANDIDATE"
    if summary["status"] != "READY":
        return summary
    snap = _read(db)
    if snap is None:
        return dict(summary, status="LIMIT_EXCEEDED")
    summary.update(
        accounts=len(snap["accounts"]),
        events=len(snap["events"]),
        fills=sum(e["kind"] == "FILL" for e in snap["events"]),
        snapshot_digest=sha(encode(snap)),
    )
    if not snap["accounts"] or not snap["events"]:
        summary["status"] = "WAITING_FOR_DATA"
    if include_input:
        return summary, row["artifact"], snap
    return summary


def schedule(db, version, summary):
    if not summary:
        return {}
    sig = sha(encode([version, summary]))
    if sql(
        db,
        """INSERT INTO automation_shadow_checks(signature,version,release_id,summary,status,created_at)
                 VALUES(?,?,?,?,?,?) ON CONFLICT(signature) DO NOTHING""",
        (sig, version, summary["release"], encode(summary), summary["status"], utc()),
    ).rowcount:
        if summary["status"] != "READY":
            ref = evidence(db, "LEDGER_SHADOW", summary)
            sql(
                db,
                "UPDATE automation_shadow_checks SET result_id=? WHERE signature=?",
                (ref, sig),
            )
            event(db, "LEDGER_SHADOW", ref)
    row = sql(
        db,
        "SELECT status,result_id FROM automation_shadow_checks WHERE signature=?",
        (sig,),
    ).fetchone()
    return dict(summary, status=row["status"], evidence=row["result_id"])


def take(db):
    state = lock(db)
    if state["paused"]:
        return
    now = time.time()
    row = sql(
        db,
        """SELECT * FROM automation_shadow_checks WHERE version=?
        AND status IN ('READY','RUNNING') AND lease<=? ORDER BY created_at DESC LIMIT 1""",
        (state["version"], now),
    ).fetchone()
    if not row:
        return
    sig = row["signature"]
    current = inspect(db, include_input=True)
    if not isinstance(current, tuple) or encode(current[0]) != row["summary"]:
        sql(
            db,
            "UPDATE automation_shadow_checks SET status='STALE' WHERE signature=?",
            (sig,),
        )
        sql(db, "UPDATE automation_state SET health_due=0 WHERE id=1")
        return
    if row["generation"] >= 3:
        ref = evidence(db, "LEDGER_SHADOW", dict(current[0], status="TIMED_OUT"))
        sql(
            db,
            "UPDATE automation_shadow_checks SET status='TIMED_OUT',result_id=? WHERE signature=?",
            (ref, sig),
        )
        event(db, "SHADOW_BLOCKED", ref)
        return
    summary, source, snap = current
    sql(
        db,
        """UPDATE automation_shadow_checks SET generation=generation+1,lease=?,status='RUNNING'
               WHERE signature=?""",
        (now + 420, sig),
    )
    return dict(
        kind="LEDGER_SHADOW",
        signature=sig,
        generation=row["generation"] + 1,
        source=source,
        snapshot=snap,
        summary=summary,
        version=state["version"],
    )


def record(db, task, outcome):
    state = lock(db)
    row = sql(
        db,
        """SELECT * FROM automation_shadow_checks WHERE signature=? AND generation=?
        AND version=? AND lease>? AND status='RUNNING'""",
        (task["signature"], task["generation"], state["version"], time.time()),
    ).fetchone()
    if not row:
        raise ValueError("LEASE_LOST")
    summary = json.loads(row["summary"])
    a, b = outcome["stable"], outcome["candidate"]
    if not re.fullmatch("sha256:[a-f0-9]{64}", outcome["image"]):
        raise ValueError("IMAGE_UNAVAILABLE")
    for check in (a, b):
        if (
            check.get("snapshot_digest") != summary["snapshot_digest"]
            or set(check)
            != {"verified", "snapshot_digest", "digest", "fills", "accounts", "events"}
            or not re.fullmatch("[a-f0-9]{64}", check["digest"])
        ):
            raise ValueError("INVALID_SHADOW")
    ok = (
        a == b
        and a["verified"] is True
        and all(a[k] == summary[k] for k in ("accounts", "events", "fills"))
    )
    status = "MATCH" if ok else "DIVERGED"
    current = _candidate(db)
    if (
        not current
        or current["id"] != row["release_id"]
        or current["digest"] != sha(current["artifact"])
        or current["digest"] != summary["artifact_digest"]
    ):
        status = "STALE"
    ref = evidence(
        db,
        "LEDGER_SHADOW",
        dict(summary, status=status, version=state["version"], outcome=outcome),
    )
    sql(
        db,
        "UPDATE automation_shadow_checks SET status=?,result_id=?,lease=0 WHERE signature=?",
        (status, ref, row["signature"]),
    )
    sql(db, "UPDATE automation_state SET health_due=0 WHERE id=1")
    event(db, "LEDGER_SHADOW" if status == "MATCH" else "SHADOW_BLOCKED", ref)


def replay(snap):
    """Runs inside each disposable container. Never connect to the application DB."""
    from afq import sim_store

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    result = []
    verified = False
    try:
        db.executescript("""CREATE TABLE sim_events(account,seq,event_key,kind,symbol,order_id,occurred,recorded,body,
                PRIMARY KEY(account,seq), UNIQUE(account,event_key));""")
        db.executemany(
            """INSERT INTO sim_events VALUES(:account,:seq,:event_key,:kind,:symbol,:order_id,:occurred,:recorded,:body)""",
            snap["events"],
        )
        db.execute("PRAGMA query_only=ON")
        for row in snap["accounts"]:
            book = sim_store.read(row)
            check = sim_store.reconcile(db, book)
            result.append(check)
        verified = bool(
            result
            and snap["events"]
            and all(r["verified"] for r in result)
            and sum(r["seq"] for r in result) == len(snap["events"])
        )
    except (
        sqlite3.Error,
        KeyError,
        IndexError,
        ValueError,
        TypeError,
        ArithmeticError,
        AssertionError,
    ):
        verified = False
    finally:
        db.close()
    return dict(
        verified=verified,
        snapshot_digest=sha(encode(snap)),
        digest=sha(encode(result)),
        fills=sum(r["fills"] for r in result),
        accounts=len(result),
        events=len(snap["events"]),
    )


if __name__ == "__main__":
    print(encode(replay(json.loads(sys.stdin.buffer.read(MAX_BYTES)))))
