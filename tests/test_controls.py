"""Thresholds, recovery, and historical availability are executable contracts."""

from concurrent.futures import ThreadPoolExecutor
import os

import duckdb
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from afq import jobs, registry
from afq.api import app
from afq.data import features, validate, save
from afq.history import normalize_bars, vendor_panel
from afq.research import diagnostic, gate, weights
from afq.policy import VERSION
from .test_pipeline import local_env, fixture, TOKEN


def test_full_source_tail_factor_and_member_interval():
    dates = pd.to_datetime(["2019-12-31", "2020-01-02", "2020-08-31"])
    raw = pd.DataFrame(
        dict(
            date=dates,
            ticker="AAPL",
            close=[73.4125, 75.0, 130.0],
            open=70.0,
            low=69.0,
            high=140.0,
            volume=4000,
            stock_splits=[0.0, 0.0, 4.0],
            dividends=0.0,
            source="yahoo",
            actual_price=True,
            valid_bar=True,
        )
    )
    with duckdb.connect() as db:
        db.register("bars", raw)
        db.register("observations", raw.iloc[:2])
        db.register(
            "membership",
            pd.DataFrame([dict(ticker="AAPL", start=dates[0], end=dates[1])]),
        )
        sliced = vendor_panel(db, dates[:2], ["AAPL"])
        assert sliced.member.tolist() == [True, False]
        result = normalize_bars(sliced)
    assert len(result) == 2 and result.iloc[0].close == 293.65
    assert result.iloc[0].volume == 1000
    assert result.close.tolist() == normalize_bars(raw).close.iloc[:2].tolist()
    assert result.split.tolist() == [1.0, 1.0]


def test_membership_and_current_decision():
    symbols = ["A", "B", "C", "D", "SPY"]
    assert weights("ensemble", [4, 1, 2, 3], symbols, [False, True, True, True])[0] == 0
    assert weights("equal", None, symbols, [False, True, False, True]) is None
    data = fixture(203)
    data["member"] = True
    base = features(validate(data))[2]
    data.loc[(data.symbol == "FIXA") & (data.date > data.date.iloc[200]), "member"] = (
        False
    )
    np.testing.assert_equal(features(validate(data))[2][:201], base[:201])


def test_direction_must_beat_majority():
    y = np.array([[1.0, -1.0, 1.0], [-1.0, 1.0, 1.0]])
    pred = {k: y for k in ["ensemble", "tcn", "lightgbm", "expected_return", "q10"]}
    stats = diagnostic(dict(pred, probability=np.full(y.shape, 0.59)), y)
    assert stats["balanced_accuracy"] == stats["auc"] == 0.5 and stats["mcc"] == 0
    assert stats["majority_accuracy"] == stats["hit_rate"] and not stats["direction_ok"]
    assert gate(0.2, 0.1, 0.1, 300, True, stats["direction_ok"])["status"] == "rejected"
    assert diagnostic(dict(pred, probability=(y + 1) / 2), y)["direction_ok"]


def test_checkpoint_cancel_and_time_budget(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    jid = jobs.submit("stale", 1)
    _, owner, _ = jobs.claim(jid)
    budget = jobs.Budget(jid, owner)
    jobs.cancel(jid)
    with pytest.raises(InterruptedError):
        budget.check()
    monkeypatch.setenv("AFQ_MAX_SECONDS", "0")
    other = jobs.submit("timeout", 1)
    with pytest.raises(TimeoutError):
        jobs.run_one(other)
    assert jobs.jobs(other)[0]["state"] == "failed"
    monkeypatch.setenv("AFQ_MAX_SECONDS", "100")
    monkeypatch.setenv("AFQ_MIN_FREE_MB", str(10**12))
    disk = jobs.submit("disk", 1)
    with pytest.raises(RuntimeError, match="磁盘"):
        jobs.run_one(disk)
    assert not (tmp_path / "runs").exists()


def test_review_capabilities_and_concurrent_updates(tmp_path, monkeypatch):
    import json

    from .test_opex import costs_fixture

    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    costs_fixture(tmp_path)
    jid = jobs.submit("review-capabilities", 1, True, annual_cost_usd=36)
    _, run, params = jobs.claim(jid)
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE jobs SET run_id=?,state='done' WHERE id=?", (run, jid))
        jobs.sql(db, "INSERT INTO run_seals VALUES(?,?,?)", (run,"b"*64,"2020-01-01"))
        jobs.sql(
            db,
            "INSERT INTO model_registry VALUES(?,?,?,?)",
            (run, "candidate", 0, "test"),
        )
    report = {
        "protocol": {
            "version": VERSION,
            "trial": params["trial"],
            "axis": ["FIXA","FIXB","FIXC","SPY"],
            "annual_cost_usd": 36,
        },
        "snapshot": {"snapshot":"synthetic","end": "2020-01-01", "point_in_time": True, "source": "本地导入 pytest"},
        "validation": {
            "annual_cost_usd": 36,
            "operational_costs_included": True,
            "passed": True,
            "blockers": [],
            "costs": {k: {"passed": True} for k in ("1", "2", "3")},
        },
        "diagnostics": {"direction_ok": True},
        "gate": {"status": "candidate"},
        "interval": {"low": 0.03},
        "backtest": {
            "strategies": {
                "ensemble": {"metrics": {"max_drawdown": 0.04}, "frozen": False}
            }
        },
        "paper": {
            "strategies": {
                k: {"metrics": {"net_return": v, "max_drawdown": 0.03}, "frozen": False}
                for k, v in [("ensemble", 0.03), ("equal", 0.04)]
            }
        },
    }
    monkeypatch.setattr(jobs, "sealed_report", lambda _: report)
    path = f"/api/v1/models/{run}/review"
    with TestClient(app) as c:
        payload = {"version": 0, "reason": "test-only", "target": "validated"}
        monkeypatch.setenv("AFQ_DEV_MODE", "1")
        assert (
            c.post(path, json=payload, headers={"Host": "localhost"}).status_code == 403
        )
        monkeypatch.setenv("AFQ_DEV_MODE", "0")
        monkeypatch.setenv("AFQ_VALIDATOR_TOKEN", TOKEN)
        c.headers.update({"Authorization": "Bearer " + TOKEN})
        assert c.post(path, json=payload).status_code == 401
        monkeypatch.setenv("AFQ_TOKEN", "research-" + TOKEN)
        assert c.post(path, json=payload).status_code == 409
        report["paper"]["strategies"]["ensemble"]["metrics"]["net_return"] = 0.05
        # Validation alone does not grant permission to use the fixture for paper trading.
        assert c.post(path, json=payload).status_code == 409
        grants = json.loads(os.environ["AFQ_DATA_GRANTS"])
        grants["local"]["uses"].append("paper")
        monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps(grants))
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = sorted(
                pool.map(lambda _: c.post(path, json=payload).status_code, range(2))
            )
        assert codes == [200, 409]
        assert (
            c.post(path, json=dict(payload, version=1, target="shadow")).status_code
            == 200
        )
        assert (
            c.post(path, json=dict(payload, version=2, target="paper")).status_code
            == 409
        )
        assert (
            c.post(path, json=dict(payload, version=2, target="champion")).status_code
            == 422
        )
        assert registry.get(run)["state"] == "shadow"


def test_raw_refresh_does_not_replace_prior_cache(monkeypatch, tmp_path):
    from afq import history

    def pull(base, name, url):
        body = os.urandom(12)
        (base / name).write_bytes(body)
        save(base / (name + ".json"), {"sha256": history.digest(body), "url": url})

    monkeypatch.setattr(history, "pull", pull)
    prior, first = history.acquire(tmp_path, "2026-12-24", False)
    other, second = history.acquire(tmp_path, "2026-12-24", False, ["prices.parquet"])
    assert prior != other
    assert first["prices.parquet"] != second["prices.parquet"]
    assert first["SPX.csv"] == second["SPX.csv"] and (prior / "prices.parquet").exists()
    with pytest.raises(ValueError):
        history.acquire(tmp_path, "2026-12-24", True, ["prices.parquet"])
