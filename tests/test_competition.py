"""V1.2 controlled research. All fixtures are in-memory and never prospective."""

import numpy as np
import pytest

from afq import data
from afq.outcomes import horizon_targets, fit_targets, predict_targets
from afq.competition import evaluate, diagnose, series_ic
from afq.models import guarded_calibration
from afq.robustness import overfit, extended
from .test_pipeline import fixture


def test_no_first_day_dividend_and_delayed_maturity():
    bars = fixture(320)
    panel, _, x, y = data.features(data.validate(bars))
    use = np.ones_like(y, bool)
    use[230, 0] = False
    labels = horizon_targets(panel, use)
    np.testing.assert_allclose(labels[20]["return"], y, atol=1e-7)
    for h, values in labels.items():
        assert np.isnan(values["return"][-h:]).all()
        assert not np.isnan(values["return"][:-h]).any()
        assert np.isnan(values["rank"][230, 0])
    before = labels[5]["return"][210, 0]
    panel["dividend"].iloc[211, 0] += 10
    assert horizon_targets(panel, use)[5]["return"][210, 0] == pytest.approx(before)
    panel["dividend"].iloc[212, 0] += 10
    assert horizon_targets(panel, use)[5]["return"][210, 0] > before


def test_horizon_fit_uses_training_and_calibration_only():
    panel, names, x, y = data.features(data.validate(fixture(730)))
    active = np.ones_like(y, bool)
    targets = horizon_targets(panel, active)
    card = fit_targets(x, targets, active, names, 700)
    changed = x.copy()
    changed[700:] = 999
    for h, arrays in targets.items():
        for values in arrays.values():
            values[700 - h :] = 999
    assert card == fit_targets(changed, targets, active, names, 700)
    out = predict_targets(x[700:], card)
    assert out["h60_drawdown"].shape == (30, 3)
    assert np.isfinite(out["h1_uncertainty"]).all()


def test_reject_flat_calibrator_without_altering_signs():
    z = np.linspace(-1.0, 1.0, 100)
    cal, audit = guarded_calibration(z, -z)
    assert cal == [1.0, 0.0, False] and audit["rejected"]
    assert diagnose(np.array([0.500001, 0.499999]), np.array([1.0, -1.0]), True)
    assert diagnose(np.array([0.8, 0.95]), np.array([1.0, -1.0]), True)
    assert diagnose(np.array([0.95, 0.05]), np.array([-1.0, 1.0]), True)
    assert diagnose(np.array([0.1, 0.9]), np.array([-1.0, 1.0]), False)


def test_ties_nonmembers_no_signal_and_perfect_auc():
    y = np.array([[-1.0, 0.1, 0.2, 3.0], [-1.0, 0.1, 0.1, -3.0]])
    mask = np.ones_like(y, bool)
    mask[:, -1] = False
    p = np.where(y > 0, 0.9, 0.1)
    metrics = evaluate(p, y, y, y, mask)
    assert metrics["auc"] == metrics["pr_auc"] == metrics["mcc"] == 1.0
    assert metrics["rank_ic"] == pytest.approx(1.0)
    assert sum(g["count"] for g in metrics["calibration"]) == 6
    assert not metrics["degenerate"]
    assert evaluate(p, y, np.ones_like(y), y, mask)["degenerate"]
    assert np.isnan(series_ic(y, 0 * y, mask)).all()
    flat = evaluate(np.full_like(y, 0.6), y, y, y, mask)
    assert flat["pr_auc"] == pytest.approx(4 / 6)
    assert flat["auc"] == 0.5 and flat["degenerate"]


def test_overfit_does_not_impute_zero_volatility():
    assert overfit({"ensemble": {"nav": [10] * 200}})["dsr"] is None
    assert extended([100, 90, 80, 105, 102], [100] * 5)["longest_loss"] == 2
    assert extended([100, 90, 80, 105, 102], [100] * 5)["recovery_days"] == 3
    with pytest.raises(ValueError):
        extended([100, 0], [100, 100])


def test_conditional_direction_does_not_force_a_quota():
    from afq.conditional import predict

    rng = np.random.default_rng(42)
    x = rng.normal(size=(730, 3, 3))
    y = np.ones((730, 3))
    active = np.ones_like(y, dtype=bool)
    active[:, 2] = False
    keep = np.arange(700, 720)
    out, card = predict(x, y, -y, active, keep)
    assert (out[..., 0] > 0.5).all() and (out[..., 1] < 0.5).all()
    assert card["last_label"] < 700 and np.all(np.diff(card["days"]) == -20)
    y[card["days"][0] + 1 :] = -1
    x[:, 2] = 999.0
    again, _ = predict(x, y, -y, active, keep)
    np.testing.assert_array_equal(out[:, :2], again[:, :2])
