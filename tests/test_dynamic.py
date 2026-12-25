"""Synthetic guards only. All study returns are computed separately from the archive."""

import numpy as np
import pandas as pd
import pytest

from afq import dynamic
from afq.data import save, sessions
from afq.dynamic_data import Panel, samples, write_masks
from afq.dynamic_ledger import replay


def panel():
    dates = sessions("2022-05-02", "2024-02-15").index
    rng = np.random.default_rng(42)
    shape = (len(dates), 5)
    close = 50 * np.exp(rng.normal(0, 0.007, size=shape).cumsum(axis=0))
    opening = close * (1 + rng.normal(0, 0.002, size=shape))
    return Panel(
        dates,
        list("ABCDE"),
        np.ones(shape, bool),
        np.ones(shape, bool),
        np.zeros(shape, bool),
        opening,
        close,
        np.maximum(opening, close),
        np.minimum(opening, close),
        np.full(shape, 5e6),
        np.ones(shape),
        np.zeros(shape),
    )


def test_flat_paths_have_a_stable_direction_without_changing_quotes():
    p = panel()
    p.opening[101] = p.close[120] / (1 + np.array([0, 1e-14, -1e-14, 1e-8, -1e-8]))
    p.high[101] = np.maximum(p.opening[101], p.close[101])
    p.low[101] = np.minimum(p.opening[101], p.close[101])
    quotes = p.opening.copy()
    actual = samples(p).y[100]
    np.testing.assert_array_equal(np.sign(actual), [0, 0, 0, 1, -1])
    np.testing.assert_array_equal(quotes, p.opening)


def test_dynamic_version_is_published_only_when_sealed(tmp_path):
    old = tmp_path / "dynamic"
    new = tmp_path / dynamic.VERSION
    for folder, version in [(old, "dynamic-us-v2"), (new, dynamic.VERSION)]:
        save(
            folder / "summary.json",
            dict(
                protocol=version,
                market="XNYS",
                historical_independent=False,
                forward_eligible=False,
                pools=[dict(size=str(k or "all")) for k in dynamic.SIZES],
            ),
        )
        if folder == new:
            assert dynamic.summary(tmp_path)["protocol"] == "dynamic-us-v2"
        (folder / "summary.sha256").write_text(dynamic.checksum(folder / "summary.json"))
        assert dynamic.summary(tmp_path)["protocol"] == version
    (new / "summary.json").write_text("{}")
    with pytest.raises(ValueError, match="校验"):
        dynamic.summary(tmp_path)


def test_dynamic_mid_series_membership_halt_and_exit(tmp_path):
    p = panel()
    p.member[:100, 1] = False
    p.member[170:, 2] = False
    p.observed[:30, 0] = False
    p.halted[95, 0] = True
    p.split[110, 3] = 1.046
    m = samples(p)
    assert not m.pool()[:90, 0].any() and m.pool()[90, 0]
    assert not m.pool()[95:156, 0].any() and m.pool()[156, 0]
    assert not m.pool()[:100, 1].any() and m.pool()[100, 1]
    assert not m.pool()[170:, 2].any() and m.valid[171, 2]
    assert np.isfinite(m.y[165, 2]) and np.isnan(m.y[94, 0])
    assert not m.valid[110, 3] and not m.openable[110, 3]
    assert m.pool(3).sum(axis=1).max() == 3
    write_masks(tmp_path / "daily.parquet", p, m)
    data = pd.read_parquet(tmp_path / "daily.parquet")
    assert len(data) == p.member.size
    assert data.loc[data.symbol == "E", "ready_day"].iloc[-20:].isna().all()
    assert not data.loc[data.ready_day.isna(), "train"].any()


def test_dynamic_prefix_invariant_and_strict_maturity():
    p = panel()
    original = samples(p)
    p.member[300:] = False
    p.opening[300:] *= 2
    p.volume[300:] *= 2
    altered = samples(p)
    np.testing.assert_array_equal(original.x[:300], altered.x[:300])
    np.testing.assert_array_equal(original.rank[:300], altered.rank[:300])
    old = dynamic.fit(original, original.pool(), 300)
    assert old["last"] + 20 < 300
    altered.y[280:] = 999
    assert dynamic.fit(altered, altered.pool(), 300) == old


def test_dynamic_label_split_and_d1_dividend():
    p = panel()
    p.dividend[101, 2] = 10
    p.dividend[102, 2] = 1
    p.split[120, 2] = 2
    p.close[120, 2] /= 2
    p.low[120, 2] = p.close[120, 2]
    m = samples(p)
    expected = 2 * p.close[120, 2] / p.opening[101, 2] * (1 + 1 / p.close[102, 2]) - 1
    assert m.y[100, 2] == pytest.approx(expected)
    assert np.isnan(m.y[-20:, 2]).all()


def test_dynamic_departures_block_missing_holdings():
    p = panel()
    i = p.dates.get_loc("2022-12-30")
    p.member[i + 2 :, 0] = False
    m = samples(p)
    result = replay(p, m, i, i + 28, m.pool())
    assert result["held_outside_pool"][0]["symbol"] == "A"
    assert result["trades"] and "A" not in result["positions"]
    p.observed[i + 3 :, 0] = False
    m = samples(p)
    result = replay(p, m, i, i + 28, m.pool())
    assert not result["complete"] and result["net_return"] is None
    assert result["max_drawdown"] is None and result["positions"]["A"] > 0
    assert "持仓" in result["blocked"]


def test_dynamic_closed_session_rejects_only_affected_buys():
    p = panel()
    i = p.dates.get_loc("2022-12-30")
    p.halted[i + 1, 0] = True
    p.member[i + 1, 1] = False
    m = samples(p)
    result = replay(p, m, i, i + 10, m.pool())
    assert result["complete"] and set(result["positions"]) == set("CDE")
    assert len([e for e in result["events"] if e["status"] == "rejected"]) == 2


def test_dynamic_summary_fails_closed(tmp_path):
    assert not dynamic.summary(tmp_path)["available"]
    folder = tmp_path / "dynamic"
    save(
        folder / "summary.json",
        dict(
            protocol=dynamic.VERSION,
            market="XNYS",
            pools=[],
            historical_independent=False,
            forward_eligible=False,
        ),
    )
    with pytest.raises(ValueError, match="校验"):
        dynamic.summary(tmp_path)
    (folder / "summary.sha256").write_text(dynamic.checksum(folder / "summary.json"))
    with pytest.raises(ValueError, match="完整"):
        dynamic.summary(tmp_path)


def test_dynamic_near_constant_not_used_and_after_exit_cannot_buy():
    p = panel()
    p.member[200:, 0] = False
    m = samples(p)
    active = m.pool()
    pr = np.full_like(m.y, 0.6)
    pr[120, 1] = 0.4
    flags = dynamic.diagnostics(m.x[..., 0], pr, m.y, active)
    assert flags["near_single"] and flags["degenerate"] and not flags["direction_ok"]
    active[200, 0] = True
    with pytest.raises(ValueError, match="资格"):
        replay(p, m, 100, 230, active)


def test_dynamic_exit_rejection_keeps_held_exposure(monkeypatch):
    from afq import dynamic_ledger
    from afq.execution import Ledger, Order

    p = panel()
    i = 100
    p.member[i, 0] = False
    m = samples(p)
    book = Ledger(1_000_000, 5)
    book.qty[0] = 1000
    request = dynamic_ledger.Pending(
        "previous", np.array([0, 1]), Order([5, 5]), np.array([100, 100])
    )

    def observe(local, order, *args, **kwargs):
        assert local.qty == [1000, 0] and order.quantity == [0, 5]
        return []

    monkeypatch.setattr(dynamic_ledger, "execute", observe)
    fills = dynamic_ledger._fill(p, m, i, str(p.dates[i].date()), book, request)
    assert fills[0]["status"] == "rejected" and book.qty[0] == 1000


def test_dynamic_day_asof_hides_future_path_availability(tmp_path):
    p = panel()
    p.member[:150, 0] = False
    p.halted[112, 1] = True
    folder = tmp_path / "dynamic"
    folder.mkdir()
    write_masks(folder / "masks.parquet", p, samples(p))
    save(
        folder / "checksums.json",
        {"masks.parquet": dynamic.checksum(folder / "masks.parquet")},
    )
    save(
        folder / "summary.json",
        dict(
            protocol=dynamic.VERSION,
            market="XNYS",
            snapshot="example",
            available=True,
            pools=[dict(size=str(n or "all")) for n in dynamic.SIZES],
            historical_independent=False,
            forward_eligible=False,
            source_start=str(p.dates[0].date()),
            source_end=str(p.dates[-1].date()),
            artifacts_sha256=dynamic.checksum(folder / "checksums.json"),
        ),
    )
    (folder / "summary.sha256").write_text(dynamic.checksum(folder / "summary.json"))
    day = str(p.dates[100].date())
    early = dynamic.day_asof(tmp_path, day, day)
    assert early["members"] == early["eligible"] == 4 and early["trainable"] == 0
    assert all(
        row["ready_day"] is None and row["label_observed"] is None
        for row in early["rows"]
    )
    late = dynamic.day_asof(tmp_path, day, str(p.dates[120].date()))
    assert late["trainable"] == 3 and late["rows"][0]["label_observed"] is False
    (folder / "masks.parquet").write_bytes(b"changed")
    with pytest.raises(ValueError, match="完整性"):
        dynamic.day_asof(tmp_path, day, day)
