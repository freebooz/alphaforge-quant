from pathlib import Path
import numpy as np
import pandas as pd
import pytest
import torch
from fastapi.testclient import TestClient
from afq.api import app
from afq import jobs
from afq.data import validate, features, snapshot, reopen, sessions
from afq.models import Tiny, Forecast, losses, valid_dates, split
from afq.research import replay, bootstrap
from afq.history import index_series, equities

TOKEN = "test-only-access-for-research-123"


def fixture(n=720):
    dates = sessions("2015-01-02", "2023-01-03").index[:n]
    t = np.arange(n)
    frames = []
    for j, s in enumerate(("FIXA", "FIXB", "FIXC", "SPY")):
        close = 100 + np.sin(t / (8 + j)) + t * (j + 1) * 0.003
        frames.append(
            pd.DataFrame(
                dict(
                    date=dates,
                    symbol=s,
                    open=close,
                    high=close + 0.5,
                    low=close - 0.5,
                    close=close,
                    volume=1000000 + t,
                    dividend=0.0,
                    split=1.0,
                )
            )
        )
    return pd.concat(frames, ignore_index=True)


def local_env(monkeypatch, tmp_path):
    import json
    monkeypatch.setenv("AFQ_DATA_GRANTS",json.dumps({"local":dict(evidence="local CSV test fixture",
        expires="2099-01-01T00:00:00Z",uses=["local","retention","factor","training","validation","backtest"])}))
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.setenv("AFQ_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.setenv("AFQ_TOKEN", TOKEN)
    monkeypatch.setenv("AFQ_MODE", "paper")
    monkeypatch.setenv("AFQ_DEV_MODE", "0")


def test_data_guards(tmp_path):
    raw = fixture(200)
    invalid = raw.copy()
    invalid.loc[0, "high"] = 1.0
    for df in (invalid, raw.drop(8), pd.concat([raw, raw.iloc[:1]])):
        with pytest.raises(ValueError):
            validate(df)
    src = tmp_path / "records.csv"
    raw.to_csv(src, index=False)
    a, meta = snapshot(tmp_path, src)
    assert meta == snapshot(tmp_path, src)[1]
    pd.testing.assert_frame_equal(a, reopen(tmp_path, meta["snapshot"])[0])
    (tmp_path / "snapshots" / meta["snapshot"] / "bars.parquet").write_bytes(
        b"incorrect"
    )
    with pytest.raises(ValueError):
        reopen(tmp_path, meta["snapshot"])


def test_causality():
    raw = fixture(245)
    _, names, x, y = features(validate(raw))
    assert len(names) == 26
    assert valid_dates(x[:179]).size == 0 and valid_dates(x[:180]).tolist() == [179]
    _, _, short, _ = features(validate(fixture(90)))
    assert short[:, :2].shape[:2] == (90, 2)
    assert valid_dates(short[:, :2]).size == 0
    broken = x.copy()
    broken[150, 0, 0] = np.nan
    assert valid_dates(broken)[0] == 210
    assert np.isnan(y[-20:]).all() and np.isfinite(y[-21]).all()
    raw.loc[raw.date > raw.date[199], ["open", "high", "low", "close"]] *= 1.1
    _, _, x2, y2 = features(validate(raw))
    np.testing.assert_array_equal(x[:200], x2[:200])
    assert np.all(y[190] != y2[190])
    train, val, cal = split(700)
    assert train[-1] + 20 < val[0] and val[-1] + 20 < cal[0] and cal[-1] + 20 < 700


def test_dividend_cutoff():
    df = fixture(235)
    df[["open", "high", "low", "close"]] = 100.0
    df.loc[201, "dividend"] = 1.0
    *_, y = features(validate(df))
    assert y[200, 0] == pytest.approx(0) and y[199, 0] == pytest.approx(0.01)


def test_neural():
    torch.set_num_threads(2)
    torch.manual_seed(42)
    net = Tiny().eval()
    assert sum(p.numel() for p in net.parameters()) == 55876
    x = torch.rand(6, 60, 32)
    z = x.clone()
    z[:, 40:] += 12
    torch.testing.assert_close(
        net.body(x.transpose(1, 2))[:, :, :40], net.body(z.transpose(1, 2))[:, :, :40]
    )
    pred = net(x)
    assert pred.shape == (6, 4)
    before = net.head.weight.detach().clone()
    step = torch.optim.AdamW(net.parameters(), lr=0.001)
    loss = losses(pred.reshape(2, 3, 4), torch.rand(2, 3))
    assert loss.shape == (4,) and torch.isfinite(loss).all()
    for head, task in enumerate(loss):
        grad = torch.autograd.grad(task, net.head.bias, retain_graph=True)[0]
        assert torch.isfinite(grad).all()
        if head != 2:
            assert grad[head] != 0
        else:
            weights = torch.autograd.grad(task, net.head.weight, retain_graph=True)[0]
            assert weights[head].abs().sum() > 0
    loss.mean().backward()
    step.step()
    assert not torch.equal(before, net.head.weight)


def test_model_roundtrip(tmp_path):
    _, names, x, y = features(validate(fixture()))
    train, val, cal = split(700)
    data = x[train].reshape(-1, len(names))
    model = Forecast(names, data.mean(axis=0), np.maximum(data.std(axis=0), 1e-9))
    model.fit(x, y, train, val, cal, 1, 42)
    model.save(tmp_path, {"tag": "test"})
    ids = np.arange(700, 705)
    restored = Forecast.reload(tmp_path, names)
    expected = model.predict(x, ids, names)
    future = x.copy()
    future[ids[-1] + 1 :] = np.random.default_rng(42).normal(
        size=future[ids[-1] + 1 :].shape
    )
    for key, value in model.predict(future, ids, names).items():
        np.testing.assert_array_equal(value, expected[key])
    for key, value in restored.predict(x, ids, names).items():
        np.testing.assert_allclose(value, expected[key], rtol=1e-5, atol=1e-6)
    with pytest.raises(ValueError):
        Forecast.reload(tmp_path, names[::-1])
    (tmp_path / "ranker.txt").write_bytes(b"wrong")
    with pytest.raises(ValueError):
        Forecast.reload(tmp_path, names)


def test_backtest():
    panel, *_ = features(validate(fixture(320)))
    args = (panel, {}, 180, 319, "equal")
    result = replay(*args)
    assert result == replay(*args, restart=True)
    assert result["events"] and all(
        row["day"] > row["decision"] for row in result["events"]
    )
    assert (
        replay(*args, cost_bp=15, fee=300)["metrics"]["net_return"]
        < result["metrics"]["net_return"]
    )
    interval = bootstrap(result["nav"], result["nav"])
    assert interval["low"] == interval["high"] == 0


def test_api(monkeypatch, tmp_path):
    local_env(monkeypatch, tmp_path)
    with TestClient(app) as client:
        assert client.get("/health/ready").status_code == 503
        jobs.migrate()
        jobs.migrate()
        assert client.get("/health/ready").json()["live_trading"] is False
        path = "/api/v1/training-runs"
        assert client.get("/api/v1/jobs").status_code == 401
        client.headers.update(
            {"Authorization": "Bearer " + TOKEN, "Idempotency-Key": "sample"}
        )
        assert client.post(path, json={"mode": "live"}).status_code == 422
        r = client.post(path, json={})
        assert r.status_code == 202 and r.headers["location"] == r.json()["url"]
        assert client.post(path, json={}).json() == r.json()
        assert client.post(path, json={"epochs": 3}).status_code == 409
        assert client.post(r.json()["url"] + "/cancel").status_code == 200
        assert jobs.claim() is None
        monkeypatch.setenv("AFQ_MODE", "live")
        assert client.get("/health/ready").status_code == 503
        with pytest.raises(ValueError):
            jobs.submit("no", 1)


def test_leases(monkeypatch, tmp_path):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    jid = jobs.submit("queued", 1)
    first = jobs.claim(jid)
    assert first[0] == jid and jobs.claim(jid) is None
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE jobs SET lease=0 WHERE id=?", (jid,))
    assert jobs.claim(jid)[1] != first[1]
    assert jobs.cancel(jid)
    assert jobs.claim() is None


def test_index_days():
    days = pd.to_datetime(["1999-12-30", "1999-12-31", "2000-01-03"])
    secondary = pd.Series([10, 12, 11], index=days)
    primary = secondary.drop(days[1])
    primary[pd.Timestamp("2000-01-01")] = 88.0
    result, info = index_series(primary, secondary, days)
    assert result.close.tolist() == [10, 12, 11]
    assert info["non_sessions"] == ["2000-01-01"] and info["secondary"] == [
        "1999-12-31"
    ]
    with pytest.raises(ValueError):
        index_series(primary, secondary.drop(days[1]), days)


def test_membership_halt_and_early_close_only(tmp_path: Path):
    days = pd.to_datetime(["2026-12-22", "2026-12-23", "2026-12-24"])
    syms = ["IBM"] + [f"T{i}" for i in range(499)]
    rows = pd.MultiIndex.from_product([syms, days], names=["ticker", "date"]).to_frame(
        index=False
    )
    rows = rows.assign(
        open=10.0, high=11.0, low=9.0, close=10.5, volume=1000, source="sample"
    )
    rows.loc[3, ["open", "high", "low", "volume"]] = np.nan
    rows.to_parquet(tmp_path / "prices.parquet", index=False)
    membership = pd.DataFrame(dict(ticker=syms, start=days[0], end=pd.NaT))
    membership.loc[0, "end"] = days[-1]
    membership.to_parquet(tmp_path / "membership_intervals.parquet", index=False)
    (tmp_path / "no_trade_days.csv").write_text(
        "ticker,date,kind\nIBM,2026-12-22,halt\n"
    )
    summary = equities(tmp_path, tmp_path, days)
    assert summary["rows"] == 1499 and summary["excluded"] == 1
    assert summary["full_ohlcv"] == 1497 and summary["missing"] == 0


def test_split_reconstruction():
    from afq.history import normalize_bars

    bars = pd.DataFrame(
        dict(
            ticker="AAPL",
            date=pd.to_datetime(["2014-06-06", "2014-06-09", "2020-08-31"]),
            open=[10.0, 11.0, 12.0],
            high=[11.0, 12.0, 13.0],
            low=[9.0, 10.0, 11.0],
            close=[10.0, 11.0, 12.0],
            source="yahoo",
            volume=[2800, 4000, 2000],
            stock_splits=[0.0, 7.0, 4.0],
            dividends=[0.01, 0.02, 0.0],
            actual_price=True,
            valid_bar=True,
        )
    )
    result = normalize_bars(bars)
    assert result.close.tolist() == [280, 44, 12]
    assert result.dividend.tolist() == [0.28, 0.08, 0.0]
    assert result.volume.tolist() == [100, 1000, 2000]
    assert result.split.tolist() == [1, 7, 4]
    bars.loc[2, "stock_splits"] = 1.046
    with pytest.raises(ValueError):
        normalize_bars(bars)
    bars.loc[2, "stock_splits"] = 4.0
    bars.loc[2, "actual_price"] = False
    with pytest.raises(ValueError):
        normalize_bars(bars)


def test_development_access(monkeypatch, tmp_path):
    local_env(monkeypatch, tmp_path)
    monkeypatch.setenv("AFQ_DEV_MODE", "1")
    monkeypatch.delenv("AFQ_TOKEN")
    jobs.migrate()
    with TestClient(app, base_url="http://127.0.0.1:8888") as c:
        assert c.get("/health/ready").json()["login_required"] is False
        assert c.get("/api/v1/jobs").status_code == 200
        headers = {"Idempotency-Key": "dev", "Origin": "http://127.0.0.1:8888"}
        assert (
            c.post(
                "/api/v1/training-runs", json={"epochs": 1}, headers=headers
            ).status_code
            == 202
        )
        assert (
            c.post(
                "/api/v1/training-runs", json={"mode": "live"}, headers=headers
            ).status_code
            == 422
        )
        assert (
            c.get("/api/v1/jobs", headers={"Host": "foreign.invalid"}).status_code
            == 403
        )
        assert (
            c.post(
                "/api/v1/training-runs",
                json={},
                headers={**headers, "Origin": "https://external.invalid"},
            ).status_code
            == 403
        )
        monkeypatch.setenv("AFQ_DEV_MODE", "0")
        assert c.get("/api/v1/jobs").status_code == 401
        assert c.get("/health/ready").status_code == 503


def test_import_and_selection(monkeypatch, tmp_path):
    local_env(monkeypatch, tmp_path)
    monkeypatch.setenv("AFQ_DEV_MODE", "1")
    jobs.migrate()
    with TestClient(app, base_url="http://127.0.0.1:8888") as c:
        body = fixture(1450).to_csv(index=False).encode()
        headers = {"Content-Type": "text/csv"}
        url = "/api/v1/imports?source=fixture"
        assert c.post(url, content=body, headers=headers).status_code == 422
        url += "&declared=true"
        assert (
            c.post(url, content=body, headers={"Content-Type": "image/png"}).status_code
            == 415
        )
        assert c.post(url, content=b"wrong\na", headers=headers).status_code == 422
        assert c.get("/api/v1/quality-issues").json()
        assert not c.get("/api/v1/snapshots").json()
        a = c.post(url, content=body, headers=headers).raise_for_status().json()
        assert a["source"] == "用户登记 · fixture"
        b = c.post(url, content=body, headers=headers).raise_for_status().json()
        snapshots = c.get("/api/v1/snapshots").raise_for_status().json()
        assert a == b and len(snapshots) == 1
        assert snapshots[0]["created"] == a["created"] == b["created"]
        s = a["snapshot"]
        assert c.get("/api/v1/snapshots/" + s).json() == a
        bars = f"/api/v1/snapshots/{s}/bars"
        rows = c.get(bars, params={"symbol": "SPY", "limit": 3}).raise_for_status().json()
        assert len(rows) == 3 and rows[-1]["date"][:10] == a["end"]
        assert all(r["symbol"] == "SPY" for r in rows)
        assert c.get(bars, params={"symbol": "UNKNOWN"}).status_code == 404
        assert c.get(bars, params={"symbol": "SPY", "limit": 253}).status_code == 422
        status = c.get("/api/v1/workbench").raise_for_status().json()
        assert status["role"] == "dev" and status["storage"] == "SQLite"
        assert not status["registry"] and not status["active_lease"]
        res = c.post(
            "/api/v1/training-runs",
            json={"snapshot_id": s},
            headers={"Idempotency-Key": "select"},
        )
        assert res.status_code == 202
        local = jobs.claim(res.json()["id"])[2]["local"]
        events = c.get("/api/v1/workbench/audit").raise_for_status().json()
        assert events and set(events[0]) == {"action", "at_utc", "job_id"}
        _, meta = snapshot(tmp_path, local, True)
        assert meta == a
