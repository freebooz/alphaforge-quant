import json
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from afq import api, jobs, model_quality, model_runtime, trials
from .test_pipeline import local_env


def test_training_message_topics_ignore_unrelated_heartbeats(tmp_path, monkeypatch):
    from afq import runtime_events

    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    view = runtime_events.snapshot()
    view["resources"] = {"time": 601, "gpu_available": True}
    with jobs.connect() as db:
        def read(now=605):
            return {k: v for k, v in runtime_events.kpi_messages(db, view, now).items()
                    if k.startswith("model_")}

        initial = read()
        assert set(initial) == {"model_quality", "model_summary", "model_readiness"}
        view["resources"].update(time=602, gpu_utilization=.94, memory_mb=4096)
        view["observed"] = "next sample"
        assert read(606) == initial
        assert read(660)["model_summary"] != initial["model_summary"]
        assert read(660)["model_quality"] == initial["model_quality"]
        view["resources"].update(time=400)
        expired = read()
        assert {k for k in initial if initial[k] != expired[k]} == {"model_readiness"}
        view["validation_revision"]["registry"] = "private-id"
        change = read()
        assert "private-id" not in json.dumps(change)
        assert {k for k in change if change[k] != expired[k]} == {"model_summary", "model_quality"}
        jobs.sql(db, "INSERT INTO factor_versions VALUES('example',1,'{}','now')")
        assert {k for k, v in read().items() if change[k] != v} == {"model_readiness"}
        assert read(910)["model_quality"] != change["model_quality"]


def test_lease_scoped_metrics_and_empty_queue(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    jobs.migrate()
    empty = model_runtime.live()
    assert empty["task"] is empty["last_result"] is empty["queued_since"] is None
    assert empty["recent"] == {"done": 0, "failed": 0}
    with jobs.connect() as db:
        db.execute(
            """INSERT INTO jobs VALUES('one','queued-1','2026-01-01','t2',?,
                    'private-owner','running','第 2 轮','{}',NULL)""",
            (time.time() + 180,),
        )
        for owner, stamp in (("previous", "t1"), ("private-owner", "t2")):
            db.execute(
                "INSERT INTO model_training_epochs VALUES(?,?,?,?,?)",
                (
                    "one",
                    owner,
                    1,
                    stamp,
                    json.dumps({"epoch": 1 if stamp == "t1" else 2}),
                ),
            )
    live = api.training_live()
    assert live["task"]["training"]
    assert live["running"] == 1 and live["task"]["pace"] is None
    assert "private-owner" not in json.dumps(live)
    assert live["task"]["epochs"] == [{"epoch": 2, "at": "t2", "step": 1}]
    assert api.training_metrics("one")["epochs"] == live["task"]["epochs"]
    with jobs.connect() as db:
        db.execute("UPDATE jobs SET lease=0,updated_at='t3'")
    live = api.training_live()
    assert live["alerts"] and not live["task"]["training"] and live["task"]["expired"]
    assert live["running"] == 0 and live["task"]["pace"] is None
    jobs.cancel("one")
    assert api.training_live()["task"] is None


def test_live_queue_window_terminal_states_and_attempt_clock(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    now = datetime.now(timezone.utc)
    stamp = lambda h: (now - timedelta(hours=h)).isoformat()
    with jobs.connect() as db:
        for i, (state, age) in enumerate([
            ("done", 25), ("done", 23), ("failed", 1), ("cancelled", 0),
            ("queued", 4), ("queued", 2), ("paused", 6), ("running", 1),
        ]):
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,? ,?,'','{}',NULL)",
                       (str(i), "key-"+str(i), stamp(40), stamp(age), time.time()+120,
                        "attempt-"+str(i), state))
        for owner, age in [("other", 0), ("attempt-7", 1)]:
            db.execute("INSERT INTO trial_attempts VALUES(?,?,?,'{}')", (owner, "7", stamp(age)))
    live = api.training_live()
    assert live["recent"] == {"done": 1, "failed": 1}
    assert live["queued_since"] == stamp(4)
    assert live["last_result"] == dict(id="2", state="failed", at=stamp(1))
    assert live["task"]["started"] == stamp(1) and live["task"]["retries"] == 1
    assert "attempt-7" not in json.dumps(live)


def test_network_pace_ignores_old_folds_and_resets():
    def epoch(step, n, seconds, rate, **fields):
        return dict(step=step, epoch=n, epochs=10, seconds=seconds,
                    samples_per_second=rate, patience=5, wait=0,
                    fold="fold-2", network="gru", device="cuda") | fields

    current = [epoch(4, 1, 1, 120), epoch(5, 2, 3, 40), epoch(6, 3, 2, 60)]
    history = [epoch(1, 1, 90, 3, fold="fold-1"), epoch(2, 1, 50, 2, network="cnn"),
               epoch(3, 2, 9, 10)] + current
    assert model_runtime.network_tail(history) == current
    for changed in (dict(fold="fold-3"), dict(network="cnn"), dict(device="cpu"), dict(step=10)):
        next_epoch = epoch(7, 4, 1, 99) | changed
        assert model_runtime.network_tail(history+[next_epoch]) == [next_epoch]
    assert model_runtime.network_pace(current) == dict(
        window=3, samples_per_second=60, seconds=2, remaining=14, early_stop=False)
    window = [epoch(i, i, 20 if i == 1 else 2, 10) for i in range(1, 7)]
    assert model_runtime.network_pace(window)["window"] == 5
    assert model_runtime.network_pace(window+[epoch(7, 7, 2, 10, wait=5)])["remaining"] == 0
    assert model_runtime.network_pace([epoch(1, 1, 0, 0)]) is None
    assert model_runtime.network_pace([epoch(1, 1, 2, None)])["samples_per_second"] is None


def test_filters_apply_before_window_and_keep_complete_dates():
    frame = pd.DataFrame(
        dict(
            decision=["a", "b", "a", "c"],
            symbol=["B", "B", "A", "A"],
            regime_id=[1, 2, 1, 2],
        )
    )
    assert list(model_quality.select(frame, 1, 1).symbol) == ["A", "B"]
    assert list(model_quality.select(frame, 1, -1).decision) == ["c"]
    assert model_quality.select(frame, 0, 0).empty


def test_training_stream_requires_access_and_closes_on_idle(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    client = TestClient(api.app, base_url="http://localhost")
    path = "/api/v1/model-center/training/events"
    assert client.get(path).status_code == 401
    monkeypatch.setenv("AFQ_DEV_MODE", "1")
    result = client.get(path)
    assert result.headers["content-type"].startswith("text/event-stream")
    assert result.text.startswith("event: training\n")
    assert json.loads(result.text.split("data: ", 1)[1])["task"] is None


def test_comparison_refuses_unpaired_observations_and_protocol_changes(monkeypatch):
    report = dict(
        run_id="one",
        snapshot=dict(snapshot="a"),
        protocol=dict(version="v", learning=dict(periods=[20])),
    )

    def evaluate(r, *args):
        return {20: {"count": 2}}, {20: r["run_id"]}

    monkeypatch.setattr(model_quality, "evaluate", evaluate)
    for snapshot in ("a", "b"):
        other = dict(report, run_id="two", snapshot=dict(snapshot=snapshot))
        result = model_quality.quality(report, 20, "historical", 60, -1, other)
        assert result["mismatch"] and "comparison" not in result


@pytest.mark.parametrize("scope", ["forward", "shadow"])
def test_open_holdout_never_enters_dashboard(tmp_path, monkeypatch, scope):
    local_env(monkeypatch, tmp_path)
    monkeypatch.setattr(trials, "protected", lambda *_: True)
    monkeypatch.setattr(model_quality.center_rights, "snapshot", lambda *_: None)
    report = dict(
        run_id="private",
        finished="t",
        snapshot=dict(end="2026-01-01"),
        protocol=dict(learning=dict(network="auto", periods=[20])),
    )
    with pytest.raises(ValueError, match="独立终检"):
        model_quality.quality(report, 20, scope, 60, -1)
