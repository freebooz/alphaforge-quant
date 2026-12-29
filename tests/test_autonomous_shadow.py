"""Read-only shadow ledger checks on disposable accounts only."""

import json
import pytest
from afq import jobs, sim_store
from afq.data import utc
from automation import gate, workflow as wf
from automation.contracts import encode, sha, policy_hash
from tests.test_autonomous import queue  # noqa: F401
from tests.test_simulation import book, tick


def pending(db, version):
    source = gate.material(gate.TRACE)
    marker = 'or e["symbol"] != row["symbol"]'
    edits = [
        dict(
            path=gate.TRACE,
            before=marker,
            after=marker + '\n            or row["occurred"] != str(e["at"])',
        )
    ]
    code = gate.candidate(gate.TRACE, source, edits)
    digest = sha(code)
    tid = wf.enqueue(db, "VERIFY", gate.TRACE, version, artifact=code)
    dev = wf.evidence(
        db,
        "RESULT",
        dict(
            result=dict(input_digest=sha(source), edits=edits),
            meta=dict(artifact_digest=digest),
        ),
    )
    review = wf.evidence(
        db,
        "RESULT",
        dict(
            result=dict(status="ACCEPT", input_digest=digest, affected_file=gate.TRACE)
        ),
    )
    proof = wf.evidence(
        db,
        "GATE",
        dict(
            policy=policy_hash(),
            approved=True,
            development=dev,
            review=review,
            artifact_digest=digest,
            version=version,
            tests=dict(passed=True, artifact_digest=digest),
        ),
    )
    db.execute(
        "INSERT INTO automation_releases VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            "rel",
            tid,
            "WAITING_FOR_APPROVAL",
            digest,
            code,
            version,
            proof,
            None,
            utc(),
            "pending",
        ),
    )
    return code


def test_shadow_waits_verifies_and_never_releases(queue):  # noqa: F811
    from automation import ledger_shadow as shadow

    with jobs.connect() as db:
        code = pending(db, queue)
        result = shadow.inspect(db)
        assert result["status"] == "WAITING_FOR_DATA" and result["accounts"] == 0
        shadow.schedule(db, queue, result)
        shadow.schedule(db, queue, result)
        assert not shadow.take(db)
        assert (
            db.execute(
                "SELECT count(*) FROM automation_evidence WHERE kind='LEDGER_SHADOW'"
            ).fetchone()[0]
            == 1
        )
        engine = book()
        engine.place("AAPL", True, 10)
        tick(engine, 2, volume=10000)
        sim_store.save(db, engine)
        result = shadow.inspect(db)
        assert result["status"] == "READY" and result["fills"] == 1
        shadow.schedule(db, queue, result)
        task = shadow.take(db)
        assert task["source"] == code and not shadow.take(db)
        a = shadow.replay(task["snapshot"])
        assert a["verified"] and a["fills"] == 1
        invalid = json.loads(encode(task["snapshot"]))
        invalid["events"][0]["body"] = "{}"
        assert not shadow.replay(invalid)["verified"]
        outcome = dict(stable=a, candidate=a, image="sha256:" + "1" * 64)
        shadow.record(db, task, outcome)
        with pytest.raises(ValueError, match="LEASE_LOST"):
            shadow.record(db, task, outcome)
        assert shadow.schedule(db, queue, result)["status"] == "MATCH"
        assert not shadow.take(db)
        assert (
            db.execute("SELECT status FROM automation_releases").fetchone()[0]
            == "WAITING_FOR_APPROVAL"
        )
        assert db.execute("SELECT count(*) FROM automation_usage").fetchone()[0] == 0
        db.execute("UPDATE automation_releases SET artifact='bad'")
        assert shadow.inspect(db)["status"] == "INVALID_CANDIDATE"


def test_shadow_mismatch_cannot_be_reported_as_match(queue):  # noqa: F811
    from automation import ledger_shadow as shadow

    with jobs.connect() as db:
        pending(db, queue)
        sim_store.save(db, book())
        snap = shadow.inspect(db)
        shadow.schedule(db, queue, snap)
        task = shadow.take(db)
        good = shadow.replay(task["snapshot"])
        assert good["verified"]
        shadow.record(
            db,
            task,
            dict(
                stable=good,
                candidate=dict(good, digest=sha("altered")),
                image="sha256:" + "2" * 64,
            ),
        )
        assert shadow.schedule(db, queue, snap)["status"] == "DIVERGED"
        assert not shadow.take(db)
        assert wf.lock(db)["active_release"] is None


def test_shadow_health_reports_pending_once(queue):  # noqa: F811
    from automation import scheduler

    with jobs.connect() as db:
        pending(db, queue)
    for _ in range(2):
        with jobs.connect() as db:
            db.execute("UPDATE automation_state SET health_due=0")
        scheduler.tick()
    with jobs.connect() as db:
        evaluation = json.loads(wf.lock(db)["evaluation"])
        assert (
            evaluation["observations"]["ledger_shadow"]["status"] == "WAITING_FOR_DATA"
        )
        assert (
            db.execute(
                "SELECT count(*) FROM automation_evidence WHERE kind='LEDGER_SHADOW'"
            ).fetchone()[0]
            == 1
        )
        assert wf.lock(db)["active_release"] is None


def test_recovery_dispatch_stop_also_blocks_background_probes(queue):  # noqa: F811
    from automation import bridge, regression

    with jobs.connect() as db:
        regression.schedule(
            db,
            queue,
            {
                "current_level": "L0",
                "invalid_evidence": [],
                "observations": {"account_faults": []},
            },
            {},
        )
        db.execute("UPDATE runtime_system SET state='STOPPED'")
    msg = dict(
        op="claim",
        auth="AVAILABLE",
        resources=dict(memory_free_mb=4096, disk_free_mb=4096),
        probe=True,
        ledger_shadow=True,
    )
    assert bridge.dispatch(msg) is None
    with jobs.connect() as db:
        assert (
            db.execute("SELECT generation FROM automation_regressions").fetchone()[0]
            == 0
        )
        assert db.execute("SELECT count(*) FROM automation_usage").fetchone()[0] == 0


def test_shadow_transport_skips_agent_and_never_sends_account_snapshot(
    queue,  # noqa: F811
    monkeypatch,
):
    from automation import executor

    calls = []
    monkeypatch.setattr(executor, "RUNTIME", jobs.ROOT)

    def rpc(msg):
        calls.append(msg)
        if msg["op"] == "claim":
            return dict(
                kind="LEDGER_SHADOW",
                signature="sig",
                generation=2,
                source="SECRET",
                snapshot={"id": "PRIVATE"},
            )

    runner = executor.AgentExecutor(rpc)
    monkeypatch.setattr(runner, "check_capabilities", lambda: "EXECUTOR_UNAVAILABLE")
    monkeypatch.setattr(
        runner, "start", lambda task: pytest.fail("Agent must not see a ledger")
    )
    monkeypatch.setattr(
        executor, "compare_ledger", lambda task: dict(image="verified"), raising=False
    )
    assert runner.run_once()
    assert calls[-1] == dict(
        op="ledger_shadow",
        task=dict(signature="sig", generation=2),
        outcome=dict(image="verified"),
    )
