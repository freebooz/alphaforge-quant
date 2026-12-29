"""The forward-only contract, including failure and abstention cases."""

import json

import numpy as np
import pytest
import torch

from afq import data, jobs, learning, outcomes
from afq.models import Forecast, split
from .test_pipeline import fixture, local_env


def test_paths_are_purged_and_unchanged_by_post_decision_data():
    raw = data.validate(fixture(720))
    plan = learning.recipe(30, 35)
    panel, names, x, y = learning.inputs(raw, plan)
    mask = np.ones_like(y, dtype=bool)
    mask[300:350, 0] = False
    labels = outcomes.horizon_targets(panel, mask, plan=plan)
    cutoff = 670
    fit = outcomes.fit_targets(x, labels, mask, names, cutoff, plan=plan)
    prefix = raw[raw.date <= panel["close"].index[cutoff]]
    partial, cols, short, _ = learning.inputs(
        prefix, json.loads(json.dumps(plan, sort_keys=True))
    )
    np.testing.assert_allclose(short, x[: cutoff + 1], equal_nan=True)
    past = outcomes.horizon_targets(partial, mask[: cutoff + 1], plan=plan)
    assert cols == names and len(names) == 32
    assert fit == outcomes.fit_targets(
        short, past, mask[: cutoff + 1], cols, cutoff, plan=plan
    )
    pred = outcomes.predict_targets(x[cutoff:], fit)
    for h in learning.PERIODS:
        info = fit[str(h)]
        assert len(info["cv_mae"]) == 6
        assert info["train_last"] + h < info["calibration_first"]
        assert info["last_label"] < cutoff
        assert np.isnan(labels[h]["duration"][-h:]).all()
        key = f"h{h}_"
        probs = np.stack([pred[key + k] for k in ("down", "flat", "up")])
        np.testing.assert_allclose(probs.sum(0), 1)
        assert (probs >= 0).all()
        assert (pred[key + "lower"] <= pred[key + "upper"]).all()
    plan["engine"] = "other"
    with pytest.raises(ValueError, match="因子版本"):
        learning.inputs(raw, plan)


def test_first_touch_conservative_ties_and_gap_precedence():
    panel, _, _, y = learning.inputs(data.validate(fixture(150)))
    use = np.ones_like(y, bool)
    p = panel["open"].iloc[6, 0]
    panel["high"].iloc[6, 0] = 1.10 * p
    panel["low"].iloc[6, 0] = 0.92 * p
    panel["open"].iloc[13, 0] = panel["high"].iloc[13, 0] = 1.2 * p
    panel["low"].iloc[13, 0] = 0.9 * p
    labels = outcomes.horizon_targets(panel, use, plan=learning.recipe())
    assert labels[1]["event"][5, 0] == -1
    assert labels[5]["event"][5, 0] == -1 and labels[5]["duration"][5, 0] == 1
    assert labels[3]["event"][11, 0] == 1 and labels[3]["duration"][11, 0] == 2
    assert labels[3]["event"][15, 0] == 0 and labels[3]["duration"][15, 0] == 3


def test_pause_resume_fences_lease_and_factor_revision(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    jid = jobs.submit("multi", 2, True, window=30, band_bp=32)
    _, owner, params = jobs.claim(jid)
    plan = params["trial"]["spec"]["learning"]
    assert plan == learning.recipe(30, 32)
    jobs.training_control(jid, "pause")
    with pytest.raises(InterruptedError):
        jobs.Budget(jid, owner).check()
    assert not jobs.claim(jid)
    jobs.training_control(jid, "continue")
    _, new, args = jobs.claim(jid)
    assert owner != new and args["trial"]["spec"] == params["trial"]["spec"]
    with jobs.connect() as db:
        factor = next(iter(plan["factors"].values()))
        jobs.sql(
            db,
            "INSERT INTO factor_versions VALUES(?,?,?,?)",
            (
                factor["id"],
                1,
                json.dumps(dict(factor, enabled=False, code=factor["id"])),
                data.utc(),
            ),
        )
    with pytest.raises(ValueError, match="停用"):
        jobs.submit("blocked", 1)
    assert len(jobs.jobs()) == 1


def test_no_cuda_falls_back_without_changing_window(monkeypatch):
    monkeypatch.setenv("AFQ_TRAIN_DEVICE", "cuda")
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    torch.set_num_threads(2)
    _, names, x, y = learning.inputs(data.validate(fixture()))
    train, val, _ = split(700)
    stats = x[train].reshape(-1, len(names))
    model = Forecast(names, stats.mean(0), stats.std(0).clip(1e-9))
    model.window = 15
    model.train_tcn(x, y, train, val, 1, 42, lambda: None, np.ones_like(y, bool))
    assert (
        model.resources["device"] == "cpu"
        and not model.resources["amp"]
        and model.resources["fallback"]
    )
    before = model.neural(x, np.array([700]))
    x[:686] = 0.0
    np.testing.assert_allclose(model.neural(x, np.array([700])), before)


def test_decline_needs_two_complete_windows_and_excludes_protected_data(
    tmp_path, monkeypatch
):
    import pandas as pd
    from afq import monitor, trials

    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    dates = pd.bdate_range("2022-01-03", periods=90)
    report = {
        "protocol": {"learning": {"periods": [5]}},
        "competition": {"horizons": {"5": {"brier": 0.4, "mae": 0.02}}},
    }

    def append(start, end):
        with jobs.connect() as db:
            for day in range(start, end):
                for symbol in range(5):
                    uid = f"r-{day}-{symbol}"
                    value = json.dumps(
                        dict(exit=str(dates[day].date()), brier=0.6, error=-0.04)
                    )
                    jobs.sql(
                        db,
                        "INSERT INTO path_pending VALUES(?,?,?,?,?)",
                        ("r", uid, 5, day, "{}"),
                    )
                    jobs.sql(
                        db,
                        "INSERT INTO path_actuals VALUES(?,?,?,?)",
                        ("r", uid, 5, value),
                    )

    append(50, 89)
    assert not monitor.path_monitor("r", report, dates)["5"]["declining"]
    append(89, 90)
    result = monitor.path_monitor("r", report, dates)
    assert result["5"]["declining"]
    cfg = dict(
        snapshot="new",
        count=5,
        submitted=0,
        monitor=dict(paths=result),
        day="2022-05-06",
        every=20,
        axis=["A", "SPY"],
    )
    assert monitor.triggers(cfg, "2022-05-09") == ["5 日预测连续两个窗口恶化"]
    monkeypatch.setattr(trials, "protected", lambda *_: True)
    assert not monitor.path_monitor("r", report, dates)


def test_external_transfer_checks_decisions_before_using_sealed_precision():
    import pandas as pd
    from afq.recheck import transfer_batch

    archived = pd.DataFrame(dict(probability=[0.50000001, 0.6], h5_rank=[0.1, 0.2]))
    batch = dict(
        probability=np.array([[0.50000002, 0.6]]), h5_rank=np.array([[0.1, 0.2]])
    )
    restored, delta = transfer_batch(batch, archived)
    assert delta > 0 and restored["probability"][0, 0] == archived.probability[0]
    batch["probability"][0, 0] = 0.49999999
    with pytest.raises(AssertionError):
        transfer_batch(batch, archived)
    batch["probability"][0, 0] = 0.7
    with pytest.raises(AssertionError):
        transfer_batch(batch, archived)
