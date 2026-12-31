import asyncio
import json
from types import SimpleNamespace

from afq import jobs, runtime_events as feed, center
from fastapi.testclient import TestClient
from afq.api import app
from .test_pipeline import local_env


def test_readonly_feed_tracks_queue_and_archive(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    assert (
        TestClient(app)
        .get("/api/v1/runtime/events", headers={"Authorization": "bad"})
        .status_code
        == 401
    )
    initial = feed.snapshot()
    assert len(initial["centers"]) == 8
    task = jobs.submit("stream-fixture", 1)
    data = feed.snapshot()
    row = next(c for c in data["centers"] if c["key"] == "training")
    assert row["waiting"] == 1 and row["task"] == task
    assert any(
        e["key"] == "training" and e["state"] == "queued" for e in data["activity"]
    )
    assert jobs.cancel(task)
    assert (
        next(c for c in feed.snapshot()["centers"] if c["key"] == "training")["waiting"]
        == 0
    )
    monkeypatch.setattr(center.center_rights, "archive_download", lambda: False)
    center.configure(True)
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE center_tasks SET due=9999999999 WHERE key_id<>'archive'")
    assert center.claim() is None
    locked = feed.snapshot()
    assert locked["collection"]["locked"] >= 1
    assert any(
        e["name"] == "archive" and "授权" in e["note"] for e in locked["activity"]
    )
    assert (
        locked["version"] == initial["version"] and locked["trading"]["mode"] == "OFF"
    )


def test_stream_shared_and_revoked(monkeypatch):
    calls = []

    def projection():
        calls.append(1)
        return {"state": "RUNNING", "activity": []}

    monkeypatch.setattr(feed, "snapshot", projection)

    async def run():
        async def connected():
            return False

        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace()),
            headers={},
            is_disconnected=connected,
        )
        response = await feed.events(request)
        assert response.headers["cache-control"] == "no-store"
        frame = await anext(response.body_iterator)
        assert (
            frame.startswith("event: runtime")
            and json.loads(frame.split("data: ")[1])["state"] == "RUNNING"
        )
        await response.body_iterator.aclose()
        shared = request.app.state.room_feeds[feed.rooms.current.get()]
        await asyncio.gather(shared.read(), shared.read())
        assert len(calls) == 1
        request.headers["authorization"] = "Bearer local.revoked"
        expired = await feed.events(request)
        assert (await anext(expired.body_iterator)).startswith("event: expired")
        await expired.body_iterator.aclose()
        monkeypatch.setattr(feed, "snapshot", lambda: 1 / 0)
        shared.due = 0
        request.headers.clear()
        unavailable = await feed.events(request)
        assert (await anext(unavailable.body_iterator)).startswith("event: unavailable")
        await unavailable.body_iterator.aclose()

    asyncio.run(run())


def test_validation_message_revision_changes_with_research_task(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    before = feed.snapshot()
    with jobs.connect() as db:
        jobs.sql(db, """INSERT INTO strategy_runs
            (id,created,changed,sid,cfg,state,note,attempts)
            VALUES(?,?,?,?,?,?,?,?)""",
            ("a" * 32, "2026-01-01", "2026-01-01", "snapshot", "{}",
             "queued", "等待资源", 0))
    after = feed.snapshot()
    assert after["validation_revision"]["tasks"] == "2026-01-01"
    assert before["kpi_revisions"]["strategy"] != after["kpi_revisions"]["strategy"]
