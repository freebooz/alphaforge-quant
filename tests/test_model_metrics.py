import json
import time

import pandas as pd
import pytest

from afq import api, jobs, model_quality, model_runtime, trials
from .test_pipeline import local_env


def test_lease_scoped_metrics_and_empty_queue(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    jobs.migrate()
    assert model_runtime.live()["task"] is None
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
    assert "private-owner" not in json.dumps(live)
    assert live["task"]["epochs"] == [{"epoch": 2, "at": "t2", "step": 1}]
    assert api.training_metrics("one")["epochs"] == live["task"]["epochs"]
    with jobs.connect() as db:
        db.execute("UPDATE jobs SET lease=0,updated_at='t3'")
    live = api.training_live()
    assert live["alerts"] and not live["task"]["training"] and live["task"]["expired"]
    jobs.cancel("one")
    assert api.training_live()["task"] is None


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
