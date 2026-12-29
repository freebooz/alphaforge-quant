"""Synthetic invariants only; production results come from the two sealed studies."""

import numpy as np
import pandas as pd
import pytest

from afq import direction, industry
from afq.data import save
from afq.dynamic_data import samples
from .test_dynamic import panel


def test_rolling_sector_does_not_see_future_or_incomplete_history():
    p = panel()
    valid = samples(p).valid
    fund = pd.DataFrame(
        dict(SPY=np.full(len(p.dates), 100), A=p.close[:, 0], B=p.close[:, 1]),
        index=p.dates,
    )
    old = direction.proxy_groups(p, valid, fund)
    assert np.all(old[:126] == -1)
    assert (old[126:, :2] == [0, 1]).all()
    p.close[231:] *= 100
    fund.loc[p.dates[231] :, "A"] = 5
    new = direction.proxy_groups(p, valid, fund)
    np.testing.assert_array_equal(old[:231], new[:231])
    valid[195, 1] = False
    assert direction.proxy_groups(p, valid, fund)[230, 1] == -1


def test_group_censors_outcomes_only_and_matches_control():
    p = panel()
    m = samples(p)
    spec = dict(
        dates=["2022-01-01"],
        sic=[[s, "3711" if s in "AB" else "7372", "2014-03-06", ""] for s in p.symbols],
    )
    m.y[220, 0] = np.nan
    pair = industry.cohort(spec, p, m)
    _, control, use = pair["absolute"]
    x, y, active = pair["neutral"]
    np.testing.assert_array_equal(active, use)
    np.testing.assert_array_equal(np.isfinite(y), np.isfinite(control))
    assert active[220].all() and np.isfinite(x[220]).all()
    assert np.isnan(y[220, :2]).all() and np.isfinite(y[220, 2:]).all()
    assert abs(y[222, :2].sum()) < 1e-10
    spec["sic"][0][2] = "2023-01-01"
    with pytest.raises(ValueError, match="基期"):
        industry.cohort(spec, p, m)


def test_class_balance_is_fold_local_with_equal_date_weight():
    y = np.array([1, -1, -1, -1, 1])
    sizes = np.array([1, 0, 4])
    w = direction.class_weights(y, sizes) / np.repeat(sizes, sizes)
    assert w[y > 0].sum() == pytest.approx(w[y <= 0].sum())
    with pytest.raises(ValueError, match="单一"):
        direction.class_weights(abs(y), sizes)
    dates = direction.train_dates(1500)
    assert dates[-1] + 20 == 1494 and (np.diff(dates) == 20).all()


def test_sparse_axis_preserves_row_identity():
    x = np.arange(3 * 5 * 8, dtype=float).reshape(3, 5, 8)
    use = np.array(
        [
            [True, True, False, False, True],
            [False] * 5,
            [False, True, True, False, False],
        ]
    )
    a, i, j = direction.encode(x, np.arange(3), use)
    assert i.tolist() == [0, 0, 0, 2, 2] and j.tolist() == [0, 1, 4, 1, 2]
    np.testing.assert_array_equal(a, x[use])
    permutation = [4, 1, 3, 0, 2]
    b, ii, jj = direction.encode(x[:, permutation], np.arange(3), use[:, permutation])
    np.testing.assert_array_equal(b, x[ii, np.asarray(permutation)[jj]])


def test_protocol_and_inventory_cannot_silently_drop_artifacts(tmp_path):
    source = tmp_path / "source"
    source.write_text("{}")
    with pytest.raises(ValueError, match="预登记"):
        direction.register(tmp_path / "run", source)
    out = tmp_path / "results"
    save(out / "summary.json", {})
    save(tmp_path / "checksums.json", direction.inventory(out))
    direction.verify_files(out)
    save(out / "fit.json", {})
    with pytest.raises(ValueError, match="研究证据"):
        direction.verify_files(out)
