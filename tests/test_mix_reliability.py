import numpy as np
import pytest
from types import SimpleNamespace
from scipy.stats import rankdata

from afq.model_temporal import blend, calibrate_mix
from afq.outcomes import return_weight, direction_weights, logistic


def test_direction_balance_uses_only_supplied_labels():
    y = np.array([-1.0, 1.0, 1.0, 1.0])
    assert direction_weights(y) == pytest.approx((2.0, 2 / 3))
    assert direction_weights(y[1:]) == (1.0, 1.0)
    x = np.ones((4, 1))
    assert logistic(x, y, balanced=True)[0] == pytest.approx(0.0)
    assert logistic(x, y)[0] > 0


def test_overlapping_labels_do_not_reset_base_rate():
    p = np.tile([0.35, 0.51, 0.60], 13)
    y = np.tile([-1, 1, 1], 13)
    fit, audit = calibrate_mix(p, y, 13)
    assert fit == [1.0, 0.0, False]
    assert audit["reason"] == "short_window"
    assert audit["distinct_sessions"] == 13


def test_calibration_that_erases_one_direction_is_rejected(monkeypatch):
    monkeypatch.setattr("afq.models.guarded_calibration",
                        lambda x, y: ([0.3, 0.75, True], {}))
    p = np.linspace(0.25, 0.75, 100)
    fit, audit = calibrate_mix(p, p - 0.5, 100)
    assert audit["reason"] == "collapsed"
    assert fit == [1.0, 0.0, False]


def test_return_weight_uses_training_mean_and_shrinks_noisy_models():
    x = np.array([-0.1, 0.1, 0.3])
    useful = (x, x, 0.1)
    adverse = (x, 0.2 - x, 0.1)
    assert return_weight([useful, useful]) == pytest.approx(1)
    assert return_weight([adverse, adverse]) == pytest.approx(1 / 3)
    assert return_weight([useful, adverse]) == pytest.approx(2 / 3)
    assert return_weight([useful]) == 1


def test_rank_uses_active_expected_returns_without_overriding_risk():
    names = ["linear", "lightgbm", "tcn", "sequence"]
    mix = dict(experts=names, regions=[dict(weights=[0.25] * 4)] * 3)
    model = SimpleNamespace(names=["market_vol", "market_return"],
                            mixture=mix, blend=[1, 0, False])
    active = np.array([[True, True, True, False]])
    x = np.zeros((1, 4, 2))

    def ranks(values):
        return np.nan_to_num(rankdata(np.where(active, values, np.nan),
                                      axis=1, nan_policy="omit"))

    def run():
        out = {k: np.array([[3., 2., 1., 4.]]) for k in names}
        for key in ("linear_probability", "lightgbm_probability",
                    "raw_probability", "sequence_probability"):
            out[key] = np.full(active.shape, 0.6)
        for k in names[1:]:
            out[k + "_return"] = np.array([[0., 0.5, 1., 2.]])
        out["h20_state"] = np.array([[0, 0, 4, 0]])
        out["h20_drawdown"] = np.zeros(active.shape)
        blend(model, x, out, ranks, active)
        return out

    assert run()["ensemble"].argmax() == 0
    mix["ranking"] = "net_return_rank_v1"
    out = run()
    assert out["ensemble"].argmax() == 2
    assert out["ensemble"][0, 3] == 0
    assert out["h20_state"][0, 2] == 4
