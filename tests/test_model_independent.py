"""Independent V5 checks. All market observations and grants are test fixtures."""

import json
import sqlite3

import numpy as np
import pandas as pd
import pytest
import torch

from afq import (
    automation,
    center_rights,
    data,
    feeds,
    forward,
    jobs,
    learning,
    outcomes,
)
from afq.models import Forecast, split
from .test_automation import attach, batch, move_clock, seed
from .test_pipeline import fixture, local_env


def test_batch_cannot_wrap_short_history_into_future_windows():
    # The first row has only 59 observations. A negative window index would
    # select the final window of the later prediction in the same batch.
    net = Forecast(["price"], np.zeros(1), np.ones(1))
    x = np.linspace(0, 1, 180).reshape(-1, 1, 1)
    with pytest.raises(ValueError):
        net.neural(x, np.array([58, 179]))


@pytest.mark.parametrize(
    "table, row",
    [
        ("paper_days", ("r", "2025-01-06", "s")),
        ("paper_forecasts", ("p", "r", "2025-01-06", "A", "fold-4")),
        ("paper_actuals", ("p", "r")),
        ("path_pending", ("r", "p", 5, 25)),
        ("path_actuals", ("r", "p", 5)),
    ],
)
def test_prediction_and_outcome_history_is_append_only(
    tmp_path, monkeypatch, table, row
):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    columns = ",".join("?" for _ in range(len(row) + 1))
    original = '{"observed_return":-0.12}'
    with jobs.connect() as db:
        if table == "path_actuals":
            db.execute("INSERT INTO path_pending VALUES('r','p',5,25,'{}')")
        db.execute(f"INSERT INTO {table} VALUES({columns})", (*row, original))
    jobs.migrate()
    with jobs.connect() as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(f"UPDATE {table} SET body='{{}}'")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(f"DELETE FROM {table}")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                f"INSERT OR REPLACE INTO {table} VALUES({columns})", (*row, "{}")
            )
        if table == "paper_forecasts":
            # SQLite REPLACE can also collide on the secondary unique key.
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(
                    f"INSERT OR REPLACE INTO paper_forecasts VALUES({columns})",
                    ("different-id", *row[1:], "{}"),
                )
        assert db.execute(f"SELECT body FROM {table}").fetchone()[0] == original


def test_unreceipted_snapshot_does_not_count_as_forward(tmp_path, monkeypatch):
    meta, cal, bars = seed(tmp_path, monkeypatch)
    run, _ = attach(tmp_path, monkeypatch, meta, "shadow")
    move_clock(monkeypatch, cal)
    path = tmp_path / "unregistered.parquet"
    bars[bars.date <= cal.index[0]].to_parquet(path, index=False)
    _, snapshot = data.snapshot(tmp_path, path, True)
    status = forward.advance(run, snapshot["snapshot"])
    assert status["forward_days"] == status["qualified_days"] == 0
    with jobs.connect() as db:
        row = db.execute(
            "SELECT body FROM paper_days WHERE run_id=?", (run,)
        ).fetchone()
        assert not json.loads(row[0])["prospective"]


def test_prediction_at_open_is_already_expired(tmp_path, monkeypatch):
    meta, cal, bars = seed(tmp_path, monkeypatch)
    run, _ = attach(tmp_path, monkeypatch, meta, "shadow")
    cfg = automation.start(meta["snapshot"], "fixture", 1, 20)
    move_clock(monkeypatch, cal)
    day, payload = batch(cal, bars)
    feeds.publish(payload, day, "fixture")
    snapshot = feeds.next_batch(cfg)
    close, opened = cal.close.iloc[0], cal.open.iloc[1]
    assert feeds.timely(
        snapshot, meta["snapshot"], opened - pd.Timedelta("1ns"), close, opened
    )
    monkeypatch.setattr(forward, "utc", lambda: opened.isoformat())
    status = forward.advance(run, snapshot["snapshot"])
    assert status["forward_days"] == status["qualified_days"] == 0
    with jobs.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_forecasts").fetchone()[0] == 0


def test_slice_and_daily_extension_keep_parent_purpose_and_expiry(
    tmp_path, monkeypatch
):
    parent, subset = "a" * 20, "b" * 20
    directory = tmp_path / "snapshots"
    data.save(
        directory / parent / "manifest.json",
        dict(snapshot=parent, dataset=dict(center_sources=["alpaca"]), sha256="abc"),
    )
    data.save(
        directory / subset / "manifest.json",
        dict(snapshot=subset, dataset=dict(parent=parent, sha256="abc")),
    )
    meta = dict(feed=dict(parent=subset, source="local"))
    grant = dict(
        uses=["local", "retention", "training", "validation"],
        expires="2099-01-01T00:00:00Z",
        evidence="isolated fixture",
    )
    grants = dict(local=grant, alpaca=grant.copy())
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps(grants))
    center_rights.snapshot(meta, "training", "validation", root=tmp_path)
    with pytest.raises(ValueError):
        center_rights.snapshot(meta, "external_ai", root=tmp_path)
    grants["alpaca"]["expires"] = "2000-01-01T00:00:00Z"
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps(grants))
    with pytest.raises(ValueError):
        center_rights.snapshot(meta, "training", root=tmp_path)


def test_v5_future_prices_volumes_and_membership_cannot_change_prior_inputs():
    plan = learning.recipe(20, 25, "auto")
    raw = data.validate(fixture(405).assign(member=True))
    cutoff = raw.date.unique()[354]
    _, names, x, y = learning.inputs(raw, plan)
    later = raw.date > cutoff
    raw.loc[later, ["open", "high", "low", "close"]] *= 1.7
    raw.loc[later, "volume"] *= 10
    raw.loc[later & (raw.symbol == "FIXA"), "member"] = False
    restored = json.loads(json.dumps(plan, sort_keys=True))
    _, columns, changed, changed_y = learning.inputs(raw, restored)
    assert columns == names
    np.testing.assert_array_equal(changed[:355], x[:355])
    assert not np.array_equal(x[355:], changed[355:], equal_nan=True)
    # Decision 353 enters at open 354, before the one-off price jump.
    assert not np.allclose(y[353], changed_y[353])
    # Keep the same tensor width while changing the recorded factor version.
    restored["version"] = "outdated"
    with pytest.raises(ValueError):
        learning.inputs(raw, restored)


def test_v5_long_horizon_calibration_never_reads_unmatured_labels():
    plan = learning.recipe(20, 25, "auto")
    panel, names, x, y = learning.inputs(data.validate(fixture(1280)), plan)
    active = np.ones_like(y, dtype=bool)
    active[300:360, 1] = False
    targets = outcomes.horizon_targets(panel, active, plan=plan)
    decision = 1220
    paths = {h: targets[h] for h in (120, 250)}
    before = outcomes.fit_targets(x, paths, active, names, decision, plan=plan)
    predictions = outcomes.predict_targets(x[decision : decision + 1], before)
    for h, series in paths.items():
        info = before[str(h)]
        assert info["train_last"] + h < info["calibration_first"]
        assert info["calibration_last"] + h < decision
        q05, q50, q95 = (predictions[f"h{h}_q{q}"] for q in ("05", "50", "95"))
        assert np.all(q05 <= q50) and np.all(q50 <= q95)
        for risk in ("extreme", "stop", "illiquid"):
            values = predictions[f"h{h}_{risk}"]
            assert np.all((0 <= values) & (values <= 1))
        # These labels would need a bar at or beyond the first test decision.
        for values in series.values():
            values[decision - h :] = np.nan
    x[decision:] = np.nan
    assert outcomes.fit_targets(x, paths, active, names, decision, plan=plan) == before


def test_v5_actual_training_blend_isolation_and_reload(tmp_path, monkeypatch):
    from afq.model_temporal import train_expert, train_mix

    monkeypatch.setenv("AFQ_TRAIN_DEVICE", "cpu")
    torch.set_num_threads(2)
    torch.manual_seed(41)
    plan = learning.recipe(15, 25, "auto")
    panel, names, x, y = learning.inputs(data.validate(fixture(740)), plan)
    active = np.ones_like(y, dtype=bool)
    active[490:690, 0] = False
    train, val, calibration = split(700)
    sample = x[train][active[train]]
    model = Forecast(names, sample.mean(0), sample.std(0).clip(1e-9))
    model.window = plan["window"]
    model.fit(x, y, train, val, calibration, 1, 41, active=active)
    train_expert(
        model, x, y, train, val, 1, 41, lambda: None, active, plan, None, False
    )
    train_mix(model, x, y, calibration, active, plan)
    mix = model.mixture
    assert mix["weight_end"] + 20 < mix["calibration_start"]
    assert mix["calibration_end"] + 20 < 700
    # Destroy labels in the gap, calibrator and test set. None can inform weights.
    changed = y.copy()
    changed[mix["weight_end"] + 1 :] = -0.9
    train_mix(model, x, changed, calibration, active, plan)
    assert model.mixture["regions"] == mix["regions"]
    assert model.mixture["base"] == mix["base"]
    train_mix(model, x, y, calibration, active, plan)
    axis = panel["close"].columns.tolist()
    model.save(tmp_path, dict(axis=axis))
    restored = Forecast.reload(tmp_path, names, axis)
    ids = np.arange(700, 707)
    expected = model.predict(x, ids, names, active=active)
    assert np.ptp(expected["sequence_probability"]) > 0
    assert np.ptp(expected["probability"]) > 0
    np.testing.assert_allclose(sum(expected["weight_" + k] for k in plan["experts"]), 1)
    prefix = restored.predict(x[:707], ids, names, active=active[:707])
    for key, values in expected.items():
        np.testing.assert_allclose(prefix[key], values, atol=1e-6, rtol=1e-5)
    with pytest.raises(ValueError):
        restored.predict(x, ids, names[::-1], active=active)
    with pytest.raises(ValueError):
        Forecast.reload(tmp_path, names, [axis[1], axis[0], *axis[2:]])
    (tmp_path / "sequence.pt").write_bytes(b"changed")
    with pytest.raises(ValueError):
        Forecast.reload(tmp_path, names, axis)


def test_per_symbol_metrics_keep_abstentions_and_exclude_late_outcomes(
    tmp_path, monkeypatch
):
    from afq.model_center import diagnostics

    local_env(monkeypatch, tmp_path)
    run = "c" * 32
    folder = tmp_path / "runs" / run
    folder.mkdir(parents=True)
    report = {
        "run_id": run,
        "snapshot": {"source": "本地导入 · isolated test"},
        "protocol": {"learning": learning.recipe(15, 25, "auto")},
        "backtest": {"dates": ["2025-01-03", "2025-01-06"]},
        "competition": {"horizons": {"1": {"count": 1}}},
    }
    predictions = pd.DataFrame(
        dict(
            id=["p1", "p2"],
            decision=["2025-01-03", "2025-01-06"],
            symbol="TEST",
            eligible=True,
            model="fold-1",
            environment="historical",
            h1_return=0.01,
            h1_rank=0.5,
            h1_up=0.8,
            h1_three=1,
            h1_flat=0.1,
            h1_down=0.1,
            h1_state=1,
            h1_raw_up=0.9,
            h1_extreme=0.1,
            h1_illiquid=0.05,
            h1_stop=0.2,
        )
    )
    labels = pd.DataFrame(
        dict(
            id=["p1", "p2"],
            horizon=1,
            exit=["2025-01-06", "2025-01-07"],
            direction=[-1, 1],
            observed_return=[-0.03, 0.01],
            error=[-0.04, 0.0],
            correct=[False, True],
            covered=True,
            extreme=0,
            illiquid=0,
            stop=0,
            cause=["方向偏差", "命中"],
        )
    )
    predictions.to_parquet(folder / "predictions.parquet", index=False)
    labels.to_parquet(folder / "path-outcomes.parquet", index=False)
    result = diagnostics(report, 1, "historical", symbol="TEST")
    json.dumps(result, allow_nan=False)
    assert result["count"] == 1 and result["valid_count"] == 0
    assert result["up_brier"] == pytest.approx(0.64)
    assert result["accuracy"] == 0 and result["valid_accuracy"] is None
    assert result["rolling"]["series"]["ic"] == [None]
    assert result["rolling"]["series"]["actual"] == [-0.03]
