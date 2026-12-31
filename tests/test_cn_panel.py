import pandas as pd
import numpy as np
import pytest
from afq import cn_cross, cn_matrix as cm, cn_accounts as ca, learning, rooms


def panels():
    rng = np.random.default_rng(71)
    dates = pd.bdate_range("2017-01-01", periods=1450)
    close = pd.DataFrame(
        20 * np.exp(rng.normal(0, 0.012, (len(dates), 5)).cumsum(0)), index=dates
    )
    volume = close * 100 + 100
    p = dict(
        close=close,
        open=close * 0.999,
        high=close * 1.01,
        low=close * 0.99,
        volume=volume,
        turnover=close * volume,
        turn=volume / 50000,
        mv=close * 1000,
        circ_mv=close * 900,
        cash=close / 500,
        pe_ttm=close,
        pb_mrq=close,
        ps_ttm=close,
    )
    for s in ["000300", "000001"]:
        p["index_" + s] = close[0]
        p["volume_" + s] = volume[0]
    return p


def test_cn_panel_contract():
    p = panels()
    dates = pd.date_range("2013-03-31", periods=42, freq="QE")
    f = pd.DataFrame(
        dict(
            symbol=0,
            stat=dates,
            pub=dates + pd.Timedelta(days=15),
            TOTAL_ASSETS=20,
            TOTAL_LIABILITIES=5,
        )
    )
    values = ca.derive(f)
    assert len(cm.ALL) == 202
    for key in sorted(cm.ALL):
        if key in ca.ACCOUNT:
            p[key] = ca.panel(key, values, p["close"], p["mv"])
        a = cm.compute(key, p)
        assert a.shape == p["close"].shape, key
    assert p["debt_asset_ratio"].iloc[-1, 0] == 0.25


def test_cn_config_and_causality():
    p = panels()
    chosen = ["alpha101_12", "return_5d", "log_price"]
    assert learning.recipe(cn_factors=chosen)["cn_factors"] == chosen
    with pytest.raises(ValueError):
        learning.recipe(cn_factors=["not_allowed"])
    active = np.ones((1450, 4), dtype=bool)
    active[25, 1] = False
    x = cm.tensor(p, chosen, active)
    assert np.isnan(x[25, 1]).all()
    p["close"].iloc[-10:] *= 2
    np.testing.assert_allclose(
        x[:-10], cm.tensor(p, chosen, active)[:-10], equal_nan=True
    )
    assert rooms.current.get().market == "US"


def test_cn_daily_correlations():
    a = pd.DataFrame([np.arange(60)] * 5, index=pd.date_range("2026-01-01", periods=5))
    s = cn_cross.stats(a, a * 0.001)
    assert s["sessions"] == 5 and s["rankIC"] == pytest.approx(1)
    assert s["spread"] > 0
    assert "ic" not in cn_cross.stats(a.iloc[:, :10], a.iloc[:, :10])


def test_profile_isolation(tmp_path, monkeypatch):
    from afq import jobs, cn_lab

    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    jobs.migrate()
    with rooms.activate(rooms.Room("owner", "CN")):
        cn_lab.profile(cn_lab.Binding(names=["return_5d"]))
        plan = learning.recipe(network="gru", cn_factors=cn_lab.profile())
        cn_lab.profile(cn_lab.Binding(names=[]))
        assert plan["cn_factors"] == ["return_5d"]
    with rooms.activate(rooms.Room("a" * 32, "CN")):
        assert cn_lab.profile() == []
    assert cn_lab.profile() == []


def test_issuer_disclosure_visibility():
    t = pd.date_range("2025-01-01", periods=5)
    data = pd.DataFrame(
        dict(
            symbol=["A", "B", "A"],
            visible=[t[0], t[1], t[3]],
            period=["Q1", "Q1", "Q2"],
            roe_ttm=[1.0, 2.0, 3.0],
        )
    )
    result = ca.panel("roe_ttm", data, pd.DataFrame(1.0, index=t, columns=["A", "B"]))
    assert result.iloc[0].isna().all()
    assert result.iloc[3].tolist() == [1.0, 2.0]
    assert result.iloc[4].tolist() == [3.0, 2.0]


def test_bundle_pinning_and_room_access(tmp_path, monkeypatch):
    from afq import jobs, cn_snapshot as s, cn_lab

    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    jobs.migrate()
    s.root().mkdir(parents=True, exist_ok=True)
    for fname in s.FILES:
        (s.root() / fname).write_bytes(fname.encode())
    rev = s.publish()
    with rooms.activate(rooms.Room("owner", "CN")):
        cn_lab.profile(cn_lab.Binding(names=sorted(cm.ALL), mode="both"))
        plan = learning.recipe(network="gru", **s.settings())
        assert len(plan["cn_factors"]) == 202
        bundle = plan["cn_bundle"]
        assert bundle == dict(workspace="room_owner_cn", mode="both", revision=rev)
    for room in (rooms.Room("a" * 32, "CN"), rooms.Room("owner", "HK")):
        with rooms.activate(room):
            assert s.settings() == {}
            with pytest.raises(ValueError):
                s.tensor({}, [], None, bundle)
    tmp = tmp_path / "new"
    tmp.write_bytes(b"new")
    tmp.replace(s.root() / s.FILES[0])
    assert s.publish() != rev
    old = s.Frozen(rev) / s.FILES[0]
    assert old.read_bytes() == s.FILES[0].encode()
    old.write_bytes(b"changed")
    with pytest.raises(ValueError):
        s.Frozen(rev) / s.FILES[0]


def test_sector_visibility_and_neutrality(tmp_path):
    from afq import cn_snapshot as s

    cols = list("abcdefg")
    pd.DataFrame(
        dict(symbol=cols, pub=["2024-01-02"] * 7, industry=list("aaabbbc"))
    ).to_parquet(tmp_path / "industry-current.parquet")
    x = pd.DataFrame(
        [[1, 6, 8, 9, 3, 2, 1]] * 3,
        columns=cols,
        index=pd.to_datetime(["2024-01-02", "2024-01-03", "2026-01-01"]),
    )
    g = s.industry(tmp_path, x)
    assert g.notna().sum(axis=1).tolist() == [0, 7, 0]
    cap = pd.DataFrame([np.arange(1, 8)] * 3, index=x.index, columns=x.columns)
    y = s.residual(x, g, cap).iloc[1]
    assert np.isnan(y.iloc[-1])
    np.testing.assert_allclose(
        [y.iloc[:3].sum(), y.iloc[3:6].sum(), (y * np.log(cap.iloc[1])).sum()],
        0,
        atol=1e-10,
    )
    assert y.std() > 0
