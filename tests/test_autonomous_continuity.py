"""Isolated supervisor and ledger recovery tests. No external accounts or real data."""

import time
from types import SimpleNamespace

from afq import jobs
from afq.data import utc
from automation import executor, scheduler, workflow as wf
from tests.test_autonomous import queue  # noqa: F401


def test_recovery_offline_engine_retries_then_rejoins(monkeypatch, tmp_path):
    events = []
    ticks = iter([0, 10, 299, 361, 365])
    outcomes = iter([1, 1, 1, 1, 1, 1, 0])

    def process(cmd, **opts):
        assert 0 < opts["timeout"] <= 210
        events.append(cmd[:3])
        return SimpleNamespace(returncode=next(outcomes))

    monkeypatch.setattr(executor.subprocess, "run", process)
    assert hasattr(executor, "DockerRecovery")
    guard = executor.DockerRecovery(tmp_path)
    assert not guard.ready(next(ticks))  # installation not yet enabled
    (tmp_path / "enabled").touch()
    assert not guard.ready(next(ticks))
    assert not guard.ready(15)
    assert not guard.ready(70)
    assert not guard.ready(next(ticks))
    assert guard.ready(next(ticks))
    assert sum(row[1] == "desktop" for row in events) == 2
    (tmp_path / "stop").touch()
    assert not guard.ready(next(ticks))
    assert len(events) == 7


def test_recovery_heartbeat_gap_recorded_once(queue):  # noqa: F811
    with jobs.connect() as db:
        db.execute(
            "UPDATE automation_state SET heartbeat=?, bridge=?, health_due=?",
            (wf.stamp(time.time() - 420), utc(), time.time() + 60),
        )
    scheduler.tick()
    scheduler.tick()
    with jobs.connect() as db:
        rows = db.execute(
            "SELECT id FROM automation_evidence WHERE kind='RECOVERY'"
        ).fetchall()
        assert len(rows) == 1
        info = wf.proof(db, rows[0][0])
        assert info["reason"] == "HEARTBEAT_GAP" and info["gap_seconds"] >= 420
        assert info["running_tasks"] == 0 and info["active_release"] is None
        assert db.execute("SELECT count(*) FROM automation_usage").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM automation_health").fetchone()[0] == 1


def test_recovery_manual_pause_is_not_an_outage(queue):  # noqa: F811
    with jobs.connect() as db:
        now = time.time()
        db.execute(
            "INSERT INTO automation_health VALUES(?,?,?,?,?,?,?)",
            (int(now // 300) - 1, now - 300, now - 900, 1, 5, 0, utc()),
        )
        db.execute("UPDATE automation_state SET paused=1,health_due=0")
    scheduler.tick()
    with jobs.connect() as db:
        assert wf.lock(db)["paused"] == 1
        assert (
            db.execute(
                "SELECT healthy FROM automation_health ORDER BY observed DESC LIMIT 1"
            ).fetchone()[0]
            == 0
        )
        assert not db.execute(
            "SELECT 1 FROM automation_events WHERE kind='SYSTEM_ERROR'"
        ).fetchone()
