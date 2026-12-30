"""Fault injection only. No subprocess here is credited as a real Codex run."""

from concurrent.futures import ThreadPoolExecutor
import json
import time
from uuid import uuid4
import pytest
from afq import jobs
from afq.data import utc
from automation import budget, gate, scheduler, workflow as wf
from automation.contracts import A, B, encode, sha
from automation.executor import classify

RULE = "int(now - stamp) if stamp <= now else None"


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    jobs.migrate()
    version = gate.version()
    # The queue models one immutable deployed image. Concurrent edits to the
    # host checkout are not releases. Upgrade tests explicitly change the digest.
    monkeypatch.setattr(gate, "version", lambda: version)
    with jobs.connect() as db:
        db.execute(
            "UPDATE automation_state SET heartbeat=?,version=?,policy_hash=?",
            (utc(), version, wf.policy_hash()),
        )
        wf.enqueue(db, "BASELINE", gate.AGE, version)
    return version


def claim(auth="AVAILABLE"):
    with jobs.connect() as db:
        return wf.claim(db, auth, dict(disk_free_mb=4096, memory_free_mb=4096))


def finish(t, verdict="ACCEPT", tamper=False):
    data = {
        k: t[k] for k in ("task_id", "execution_id", "input_digest", "baseline_version")
    }
    data["limitations"] = ["隔离测试"]
    source = t["source"]
    if t["owner"] == A:
        data.update(
            status="CANDIDATE_READY",
            root_cause="clamp",
            edits=[dict(path=gate.AGE, before=source, after=RULE)],
            tests=["boundary"],
        )
        source = RULE
    else:
        data.update(
            status="DEFECT" if t["kind"] == "BASELINE" else verdict,
            affected_file=gate.AGE,
            expected="None",
            actual="0",
            finding="clock",
            risks=[],
            reproduction="42,43",
            acceptance=["future returns None"],
        )
    meta = dict(
        pid=123,
        session_id=str(uuid4()),
        sandbox="workspace-write" if t["owner"] == A else "read-only",
        workspace=t["workspace"],
        turn_completed=True,
        exit_code=0,
        artifact_digest=sha(source if not tamper else "wrong"),
    )
    with jobs.connect() as db:
        wf.complete(
            db,
            t["execution_id"],
            meta,
            encode(data),
            checks=dict(gate.probe(source), reproduced=True),
        )


def test_handover_auto_release_and_recovery_rollback(queue):
    b = claim()
    assert b["owner"] == B
    finish(b)
    a = claim()
    assert a["owner"] == A
    finish(a)
    independent = claim()
    assert independent["owner"] == B and independent["source"] == RULE
    assert len({t["workspace"] for t in [b, a, independent]}) == 3
    finish(independent)
    assert claim() is None
    with jobs.connect() as db:
        assert gate.current_rule(db) == RULE
        assert gate.age(gate.current_rule(db), 42, 43) is None
        assert wf.rollback(db, "fault")
        assert gate.current_rule(db) == gate.ORIGINAL
        assert not wf.rollback(db, "duplicate")
        assert (
            db.execute(
                "SELECT COUNT(*) FROM automation_evidence WHERE kind='ROLLBACK'"
            ).fetchone()[0]
            == 1
        )
        with pytest.raises(ValueError):
            wf.complete(db, a["execution_id"], {})


def test_handover_rejection_cannot_publish_or_loop(queue):
    finish(claim())
    finish(claim())
    finish(claim(), "REJECT")
    rework = claim()
    assert rework["round"] == 2
    finish(rework)
    assert not claim()
    with jobs.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM automation_releases").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT reason FROM automation_tasks WHERE id=?", (rework["task_id"],)
            ).fetchone()[0]
            == "DUPLICATE_CANDIDATE"
        )


def test_handover_artifact_and_evidence_tamper(queue):
    finish(claim())
    finish(claim(), tamper=True)
    with jobs.connect() as db:
        assert (
            db.execute(
                "SELECT status FROM automation_tasks WHERE owner='AGENT_A'"
            ).fetchone()[0]
            == "COOLING_DOWN"
        )
        ev = wf.evidence(db, "TEST", {"a": 1})
        db.execute("UPDATE automation_evidence SET body='{}' WHERE id=?", (ev,))
        with pytest.raises(ValueError, match="INVALID_EVIDENCE"):
            wf.proof(db, ev)


def test_recovery_lease_fencing_and_atomic_claim(queue):
    with ThreadPoolExecutor(max_workers=4) as pool:
        winners = [t for t in pool.map(lambda _: claim(), range(4)) if t]
    assert len(winners) == 1
    t = winners[0]
    with jobs.connect() as db:
        wf.pulse(db, t["execution_id"], dict(steps=2))
        db.execute("UPDATE automation_tasks SET lease=0")
        wf.recover(db, time.time())
        db.execute("UPDATE automation_tasks SET due=0")
    fresh = claim()
    assert fresh["generation"] == 2 and json.loads(fresh["checkpoint"])["steps"] == 2
    with pytest.raises(ValueError, match="LEASE_LOST"):
        finish(t)
    finish(fresh)
    with jobs.connect() as db:
        assert not wf.enqueue(db, "BASELINE", gate.AGE, queue)
        assert (
            db.execute(
                "SELECT count(*) FROM automation_tasks WHERE owner='AGENT_A'"
            ).fetchone()[0]
            == 1
        )


def test_recovery_auth_no_busy_loop(queue):
    assert not claim("AUTHENTICATION_EXPIRED")
    assert not claim()
    with jobs.connect() as db:
        assert tuple(
            db.execute("SELECT attempts,status FROM automation_tasks").fetchone()
        ) == (0, "WAITING_FOR_AUTH")
        assert db.execute("SELECT count(*) FROM automation_usage").fetchone()[0] == 0


def test_recovery_three_faults_stop(queue):
    for _ in range(3):
        t = claim()
        with jobs.connect() as db:
            wf.complete(db, t["execution_id"], {}, error="TIMEOUT")
            db.execute("UPDATE automation_tasks SET due=0")
    assert not claim()
    with jobs.connect() as db:
        assert (
            db.execute("SELECT status FROM automation_tasks").fetchone()[0] == "BLOCKED"
        )


def test_budget_settlement_and_unknown_cost(queue):
    with jobs.connect() as db:
        assert not budget.reserve(db, "paid", A, mode="paid", micros=1)
        assert not budget.reserve(db, "missing", A, mode="paid")
        assert not budget.reserve(db, "external", "INVESTMENT_AI")
        assert not budget.reserve(
            db, "strict", B, policy={"strict_request_limit": True}
        )
        assert budget.reserve(db, "sub", A)
        budget.settle(db, "sub")
        row = budget.accounts(db)[0]
        assert row["confirmed_usd"] is None and row["daily_tokens"] is None
        assert budget.reserve(db, "sub2", A)
        assert budget.reserve(db, "sub3", A)
        assert not budget.reserve(db, "sub4", A)


def test_budget_agent_b_subscription_quota(queue):
    with jobs.connect() as db:
        assert [r["max_runs"] for r in budget.accounts(db)] == [3, None, 0]
        assert budget.daily_limit(B, "paid") == 6
        assert not budget.reserve(db, "paid-b", B, mode="paid", micros=1)
        for i in range(6):
            assert budget.reserve(db, f"review-{i}", B)
            budget.settle(db, f"review-{i}")
        review = budget.accounts(db)[1]
        assert review["daily_runs"] == 6 and review["max_runs"] is None
        for i in range(6, 100):
            assert budget.reserve(db, f"review-{i}", B)
        assert not budget.reserve(db, "review-99", B)
        assert budget.accounts(db)[1]["daily_runs"] == 100
        assert budget.reserve(db, "dev", A)


def test_budget_only_resumes_agent_b_local_count_waits(queue, monkeypatch):
    with jobs.connect() as db:
        wf.recover(db, time.time())
        task = db.execute("SELECT * FROM automation_tasks").fetchone()
        assert task["owner"] == B
        due = time.time() + 3600
        for owner, reason in [(A, "BUDGET_EXHAUSTED"), (B, "QUOTA_EXHAUSTED")]:
            db.execute("UPDATE automation_tasks SET owner=?", (owner,))
            wf.change(db, task, "WAITING_FOR_BUDGET", reason, due)
            wf.recover(db, time.time())
            assert db.execute("SELECT due FROM automation_tasks").fetchone()["due"] == due
        wf.change(db, task, "WAITING_FOR_BUDGET", "BUDGET_EXHAUSTED", due)
        with monkeypatch.context() as policy:
            policy.setitem(budget.CFG["budget"], "strict_request_limit", True)
            wf.recover(db, time.time())
            assert db.execute("SELECT due FROM automation_tasks").fetchone()["due"] == due
    assert claim()["task_id"] == task["id"]


def test_budget_concurrent_reservations(queue):
    policy = dict(
        paid_api_enabled=True, margin=0.1, daily_limit_usd=1, monthly_limit_usd=2
    )

    def take(name):
        with jobs.connect() as db:
            return budget.reserve(
                db, name, name, mode="paid", micros=700000, policy=policy
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = list(pool.map(take, [A, B]))
    assert winners.count(True) == 1
    with jobs.connect() as db:
        run = [A, B][winners.index(True)]
        budget.settle(db, run)
        assert budget.remaining(db, policy) == 200000
        budget.settle(db, run, confirmed=400000)
        assert budget.remaining(db, policy) == 500000


@pytest.mark.parametrize(
    "path,after",
    [
        ("AGENTS.md", "unsafe"),
        ("automation/goals/ultimate-goal.md", "override"),
        ("tests/test_simulation.py", "skip"),
        (gate.AGE, "open('holdout')"),
        (gate.AGE, "0"),
        (gate.AGE, "True"),
    ],
)
def test_handover_disallow_protected_changes(path, after):
    with pytest.raises(ValueError):
        gate.candidate(
            gate.AGE,
            gate.ORIGINAL,
            [dict(path=path, before=gate.ORIGINAL, after=after)],
        )


def test_handover_exit_zero_and_spoof(queue):
    t = claim()
    with jobs.connect() as db:
        wf.complete(db, t["execution_id"], dict(exit_code=0), raw="{}")
        assert (
            db.execute("SELECT status FROM automation_tasks").fetchone()[0]
            == "COOLING_DOWN"
        )
        assert not db.execute("SELECT * FROM automation_releases").fetchall()


def test_recovery_restart_and_pause(queue):
    with jobs.connect() as db:
        db.execute(
            "INSERT INTO automation_controls VALUES('x','pause',NULL,'dev',?,NULL)",
            (utc(),),
        )
    scheduler.tick()
    assert claim() is None
    scheduler.tick()
    with jobs.connect() as db:
        assert wf.lock(db)["paused"] and wf.lock(db)["evaluation"]
        assert (
            db.execute(
                "SELECT count(*) FROM automation_events WHERE kind='MANUAL_TRIGGER'"
            ).fetchone()[0]
            == 1
        )
        assert not db.execute("SELECT 1 FROM automation_runs").fetchall()


def test_budget_error_classification():
    assert classify("429 insufficient_quota") == "QUOTA_EXHAUSTED"
    assert classify("429 too many requests") == "RATE_LIMITED"
    assert classify("401 unauthorized") == "AUTHENTICATION_EXPIRED"


def test_recovery_completed_reconnect_vs_fatal():
    import io
    from types import SimpleNamespace
    from automation.executor import AgentExecutor

    def collect(events):
        executor = AgentExecutor.__new__(AgentExecutor)
        executor.meta = dict(usage={}, events=[], steps=0, turn_completed=False)
        executor.task = dict(owner=B)
        executor.last_errors = []
        executor.proc = SimpleNamespace(
            stdout=io.BytesIO(b"".join(encode(e).encode() + b"\n" for e in events)),
            stderr=io.BytesIO(),
            returncode=0,
            wait=lambda timeout: 0,
        )
        executor.collect_events()
        return executor.meta

    retry = dict(type="error", message="stream disconnected, reconnecting")
    success = dict(type="turn.completed", usage=dict(input_tokens=12, output_tokens=3))
    assert collect([retry, success])["reconnects"] == 1
    with pytest.raises(RuntimeError):
        collect([retry])
    with pytest.raises(RuntimeError):
        collect([retry, dict(type="turn.failed"), success])


def test_handover_stream_result_is_validated_before_host_write(queue, tmp_path, monkeypatch):
    import io
    from types import SimpleNamespace
    from automation import executor as host

    monkeypatch.setattr(host, "RUNTIME", tmp_path / "agents")
    task = claim()
    agent = host.AgentExecutor(transport=lambda request: True)
    result = {k: task[k] for k in ("task_id", "execution_id", "input_digest", "baseline_version")}
    raw = encode(dict(result, status="DEFECT", finding="未来时间", affected_file=task["path"],
                      reproduction="42,43", expected="None", actual="0",
                      limitations=[], acceptance=[], risks=[]))
    events = [
        dict(type="item.completed", item=dict(type="agent_message", text="checking")),
        dict(type="item.completed", item=dict(type="agent_message", text=raw)),
        dict(type="turn.completed", usage={}),
    ]

    def start(cmd, **kwargs):
        assert "-o" not in cmd and "--output-schema" in cmd and "read-only" in cmd
        return SimpleNamespace(
            stdin=io.BytesIO(), stdout=io.BytesIO(b"".join(encode(e).encode() + b"\n" for e in events)),
            stderr=io.BytesIO(), pid=123, returncode=0, wait=lambda timeout: 0,
        )

    monkeypatch.setattr(host.subprocess, "Popen", start)
    monkeypatch.setattr(host, "verify", lambda *args: {"passed": True})
    agent.start(task)
    agent.collect_events()
    assert agent.last_message == raw and not agent.result.exists()
    for bad in (None, "错" * host.CFG["max_output_bytes"], raw.replace(task["task_id"], "other")):
        agent.last_message = bad
        with pytest.raises(ValueError):
            agent.collect_result()
        assert not agent.result.exists()
    agent.last_message = raw
    assert agent.collect_result()[0] == raw
    assert agent.result.read_text(encoding="utf8") == raw
    with pytest.raises(FileExistsError):
        agent.collect_result()


def test_handover_recover_failed_ledger_probe_once_without_releasing(queue):
    from automation.reconcile import reconcile

    with jobs.connect() as db:
        db.execute("UPDATE automation_tasks SET status='COMPLETED'")
        source = gate.material(gate.TRACE)
        parent = wf.enqueue(db, "DEVELOP", gate.TRACE, queue)
        dev = wf.evidence(db, "RESULT", dict(
            meta=dict(artifact_digest=sha(source)), checks=dict(passed=True)
        ), parent)
        db.execute("UPDATE automation_tasks SET status='CANDIDATE_READY',result_id=? WHERE id=?",
                   (dev, parent))
        tid = wf.enqueue(db, "VERIFY", gate.TRACE, queue, parent=parent, artifact=source)
        db.execute("UPDATE automation_tasks SET attempts=? WHERE id=?",
                   (wf.CFG["max_attempts"] - 1, tid))
    t = claim()
    assert t["task_id"] == tid
    run = t["execution_id"]
    raw = encode(dict(
        task_id=tid, execution_id=run, input_digest=sha(source), baseline_version=queue,
        status="ACCEPT", affected_file=gate.TRACE, limitations=[], risks=[],
        finding="replay", expected="ok", actual="ok", reproduction="test", acceptance=["trace"]
    ))
    meta = dict(pid=123, session_id=str(uuid4()), sandbox="read-only", workspace=t["workspace"],
                exit_code=0, turn_completed=True, usage=dict(input_tokens=42, output_tokens=5),
                events=["turn.completed"], artifact_digest=sha(source),
                context_digest=sha(t["context"]), result_digest=sha(raw))
    with jobs.connect() as db:
        wf.complete(db, run, meta, error="PROBE_FAILED")
        incident = db.execute("SELECT id FROM automation_evidence WHERE kind='INCIDENT'").fetchone()[0]
    checks = dict(artifact_digest=sha(source), passed=True, image="sha256:" + "1"*64,
                  regression=dict(exit_code=0, output_sha256=sha("ok")),
                  checks={f"{k}.{f}": True for k in ("FILL","INITIAL") for f in ("occurred","event_key")})
    request = dict(run=run, raw=raw, incident=incident, checks=checks)
    for bad in (dict(raw=raw+" "), dict(checks={**checks, "checks": {}}),
                dict(checks={**checks, "regression": {"exit_code": 1}})):
        with pytest.raises(ValueError, match="UNVERIFIED_RECOVERY"):
            reconcile({**request, **bad}, pinned_result_digest=sha(raw+" "))
    ref = reconcile(request)
    with pytest.raises(ValueError, match="NOT_RECOVERABLE"):
        reconcile(request)
    with jobs.connect() as db:
        assert wf.proof(db, ref)["incident"] == incident
        assert db.execute("SELECT count(*) FROM automation_usage").fetchone()[0] == 1
        assert db.execute("SELECT status FROM automation_releases").fetchone()[0] == "WAITING_FOR_APPROVAL"
        assert not wf.lock(db)["active_release"]


def test_recovery_resource_wake(queue):
    assert claim("EXECUTOR_UNAVAILABLE") is None
    assert claim()["owner"] == B


def test_recovery_process_interruption(queue):
    import os
    import subprocess
    import sys

    env = dict(os.environ, AFQ_DATA_DIR=str(jobs.ROOT), PYTHONUTF8="1")
    program = """from afq import jobs
from automation import workflow as w
import time
with jobs.connect() as db:
    t=w.claim(db,'AVAILABLE',dict(disk_free_mb=2048))
    w.pulse(db,t['execution_id'],dict(steps=4))
print(t['execution_id'],flush=True)
time.sleep(60)"""
    process = subprocess.Popen(
        [sys.executable, "-c", program], stdout=subprocess.PIPE, text=True, env=env
    )
    try:
        run = process.stdout.readline().strip()
        assert run.startswith("RUN-")
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=15)
    with jobs.connect() as db:
        original = db.execute(
            "SELECT task_id FROM automation_runs WHERE id=?", (run,)
        ).fetchone()[0]
        db.execute("UPDATE automation_tasks SET lease=0 WHERE id=?", (original,))
    scheduler.tick()
    with jobs.connect() as db:
        db.execute("UPDATE automation_tasks SET due=0")
        assert (
            db.execute(
                "SELECT status FROM automation_runs WHERE id=?", (run,)
            ).fetchone()[0]
            == "EXPIRED"
        )
    resumed = claim()
    assert resumed["task_id"] == original
    assert (
        resumed["generation"] == 2 and json.loads(resumed["checkpoint"])["steps"] == 4
    )


def test_budget_authenticated_limits_and_protection(queue):
    from automation.contracts import policy_hash

    with jobs.connect() as db:
        db.execute("UPDATE automation_tasks SET version='untrusted'")
    assert not claim()
    with jobs.connect() as db:
        assert not db.execute("SELECT 1 FROM automation_usage").fetchone()
        assert wf.lock(db)["policy_hash"] == policy_hash()


def test_recovery_rollback_drill_preserves_active_release(queue):
    from automation.continuity import rollback_drill

    for _ in range(3):
        finish(claim())
    with jobs.connect() as db:
        rollback_drill(db)
        rollback_drill(db)
        assert gate.current_rule(db) == RULE
        assert (
            db.execute(
                "SELECT COUNT(*) FROM automation_evidence WHERE kind='ROLLBACK_DRILL'"
            ).fetchone()[0]
            == 1
        )
        db.execute("UPDATE automation_releases SET artifact='0'")
    scheduler.tick()
    with jobs.connect() as db:
        assert gate.current_rule(db) == gate.ORIGINAL
        assert (
            db.execute("SELECT status FROM automation_releases").fetchone()[0]
            == "ROLLED_BACK"
        )


def test_handover_dynamic_regression_routing(queue):
    from automation import regression

    with jobs.connect() as db:
        report = {
            "current_level": "L0",
            "invalid_evidence": [],
            "observations": {"account_faults": []},
        }
        regression.schedule(db, queue, report, {})
        regression.schedule(db, queue, report, report)
        task = regression.take(db)
        assert task and not regression.take(db)
        result = dict(
            exit_code=1,
            passed=False,
            failures=["tests/test_market.py::test_sliced_asset_version_change"],
        )
        regression.record(db, task, result)
        assert db.execute("SELECT COUNT(*) FROM automation_tasks").fetchone()[0] == 2
        with pytest.raises(ValueError, match="LEASE_LOST"):
            regression.record(db, task, result)


def test_handover_report_and_health_sample(queue):
    with jobs.connect() as db:
        db.execute("UPDATE automation_state SET health_due=0")
    scheduler.tick()
    with jobs.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM automation_health").fetchone()[0] == 1
        uid = db.execute(
            "SELECT id FROM automation_evidence WHERE kind='REPORT'"
        ).fetchone()[0]
        assert "自主迭代运行报告" in wf.proof(db, uid)["content"]


def test_recovery_changed_image_blocks_previous_task(queue, monkeypatch):
    newer = sha("upgrade-" + queue)
    monkeypatch.setattr(gate, "version", lambda: newer)
    scheduler.tick()
    task = claim()
    assert task and task["baseline_version"] == newer
    with jobs.connect() as db:
        old = db.execute(
            "SELECT status,reason FROM automation_tasks WHERE version=?", (queue,)
        ).fetchone()
        assert tuple(old) == ("BLOCKED", "STALE_BASELINE")
        assert db.execute("SELECT count(*) FROM automation_usage").fetchone()[0] == 1


def test_agent_card_separates_stale_history_and_current_waits(queue):
    from afq.autonomous_api import snapshot

    t = claim()
    finish(t)
    with jobs.connect() as db:
        old = wf.enqueue(db, "BASELINE", gate.TRACE, sha("previous"))
        db.execute("UPDATE automation_tasks SET status='BLOCKED',reason='STALE_BASELINE' WHERE id=?", (old,))
    view = snapshot()
    agent = view["agents"][1]
    assert agent["task_id"] == t["task_id"] and agent["status"] == "IDLE"
    assert not agent["reason"]
    assert any(x["id"] == old and x["status"] == "BLOCKED" for x in view["tasks"])
    with jobs.connect() as db:
        new = wf.enqueue(db, "BASELINE", gate.TRACE, queue)
        db.execute("UPDATE automation_tasks SET status='BLOCKED',reason='PROBE_FAILED' WHERE id=?", (new,))
    current = snapshot()["agents"][1]
    assert current["task_id"] == new and current["status"] == "BLOCKED"
    assert current["reason"] == "PROBE_FAILED" and "session_id" not in current


def test_system_review_recomputes_evidence_without_publishing(queue):
    from automation import regression, review
    from automation.executor import verify

    for _ in range(3):
        finish(claim())
    scheduler.tick()
    with jobs.connect() as db:
        probe = regression.take(db)
        regression.record(
            db, probe, dict(exit_code=0, passed=True, failures=[], count=4)
        )
        db.execute("UPDATE automation_state SET health_due=0")
        release = wf.lock(db)["active_release"]
    scheduler.tick()
    task = claim()
    assert task["owner"] == B and task["kind"] == "SYSTEM_REVIEW"
    assert task["path"] == gate.REVIEW and task["path"] not in gate.RULES
    checks = verify(task, task["source"], None)
    bad = json.loads(task["source"])
    # Only the signed A -> B handover is demonstrated by these three completed runs.
    passed = [item for item in bad["items"] if item["status"] == "PASSED"]
    assert [(i["id"], i["evidence"]) for i in passed] == [("agents", "dual_agent")]
    assert checks["score"] == 3 and checks["evidence_coverage"] == 0.03
    bad["items"][0]["weight"] += 1
    with pytest.raises(ValueError, match="INVALID_REVIEW"):
        review.verify_snapshot(encode(bad))
    raw = {
        k: task[k]
        for k in ("task_id", "execution_id", "input_digest", "baseline_version")
    }
    raw.update(
        status="ACCEPT",
        finding="advisory",
        affected_file=gate.REVIEW,
        reproduction="snapshot",
        expected="coverage",
        actual="pending",
        risks=[],
        acceptance=["review again"],
        limitations=[],
    )
    meta = dict(
        pid=456,
        session_id=str(uuid4()),
        sandbox="read-only",
        workspace=task["workspace"],
        turn_completed=True,
        exit_code=0,
        artifact_digest=sha(task["source"]),
    )
    with jobs.connect() as db:
        wf.complete(db, task["execution_id"], meta, encode(raw), checks=checks)
        db.execute("UPDATE automation_state SET health_due=0")
    scheduler.tick()
    assert not claim()
    with jobs.connect() as db:
        state = wf.lock(db)
        result = json.loads(state["evaluation"])
        assert state["active_release"] == release and result["goal_achieved"] is False
        assert "advisory" in review.review_notes(db, result)
        assert (
            db.execute(
                "SELECT count(*) FROM automation_tasks WHERE kind='SYSTEM_REVIEW'"
            ).fetchone()[0]
            == 1
        )
