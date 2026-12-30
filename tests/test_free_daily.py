"""Offline recovery fixtures. No third-party requests, real grants or account replacement."""
import json
import os
import time

import pytest

from afq import automation, center_rights, data, free_daily, gpu_research, jobs
from .test_model_v5 import synthetic
from .test_pipeline import local_env

DAYS = ["2026-12-28", "2026-12-29"]


@pytest.fixture
def local(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    monkeypatch.setenv("AFQ_FREE_DAILY", "1")
    monkeypatch.setenv("AFQ_ARCHIVE_POLL", "1")
    monkeypatch.delenv("MARKET_HISTORY_KEY", raising=False)
    jobs.migrate()
    return dict(day="2026-12-24", source="AFQ-LocalDaily", seed="a"*20,
                snapshot="a"*20, axis=["TESTA", "TESTB", "TESTC", "TESTD", "SPY"],
                epochs=1, every=20)


def response(symbol, days=DAYS, **kwargs):
    return b"\n".join(json.dumps(dict(dict(symbol=symbol, symbol_id=1,
        timestamp=d+"T05:00:00Z", open=10, high=11, low=9, close=10, volume=500,
        is_gap=False, gap_fill_method=0), **kwargs)).encode() for d in days)


@pytest.mark.parametrize("fields", [dict(is_gap=True), dict(gap_fill_method=4), dict(high=8),
                                    dict(timestamp="2026-12-28T00:00:00Z"), dict(close=float("nan"))])
def test_reject_bad_prices(fields):
    with pytest.raises(ValueError):
        free_daily.parse(response("SPY", **fields), "SPY")


def test_recovery_is_idempotent_and_never_forges_a_batch(local, monkeypatch):
    calls = []
    def read(path):
        calls.append(path)
        return response(path.split("/")[-2])
    monkeypatch.setattr(free_daily, "get", read)
    monkeypatch.setattr(data, "utc", lambda: "2026-12-30T03:00:00Z")
    monkeypatch.setattr(automation, "utc", data.utc)
    with jobs.connect() as db:
        jobs.sql(db, "INSERT INTO automation VALUES(1,1,0,NULL,0,?,?,?)", (json.dumps(local), data.utc(), ""))
    free_daily.poll()
    free_daily.poll()
    assert len(calls) == 5
    with jobs.connect() as db:
        assert not jobs.sql(db, "SELECT 1 FROM feed_candidates").fetchone()
        assert free_daily.status(db, local)["rows"] == 10
        jobs.sql(db, "UPDATE free_daily_checks SET next_try=0")
    free_daily.poll()
    assert len(calls) == 5
    backlog = automation.market_backlog(local)
    assert backlog["free_daily"]["complete_days"] == 2 and backlog["missing_days"] == 2
    assert backlog["missing"] and backlog["state"] == "量价已齐，待补证据"
    assert not center_rights.rights("market_history")["uses"]["paper"]
    assert not center_rights.rights("yahoo")["collect"]


def test_free_only_and_no_secret_leak(local, monkeypatch):
    monkeypatch.setenv("MARKET_HISTORY_KEY", "test-private-key")
    def read(path, key=None):
        if key:
            assert path == "/query/v1/balance"
            return b'{"paid_bars": 3,"free_bars": 10000,"free_timeframes":["1h"]}'
        return response(path.split("/")[-2], DAYS[:1])
    monkeypatch.setattr(free_daily, "get", read)
    free_daily.collect(local, DAYS)
    with jobs.connect() as db:
        status = free_daily.status(db, local)
        assert status["rows"] == 5 and status["complete_days"] == 1
        assert "test-private-key" not in str(status) and "免费额度" in status["note"]


def test_gpu_dispatch_requires_current_approved_snapshot_and_cuda(local, tmp_path, monkeypatch):
    path = tmp_path / "test.parquet"
    synthetic().assign(member=True).to_parquet(path, index=False)
    _, meta = data.snapshot(tmp_path, path)
    through = meta["end"]
    monkeypatch.setattr(automation, "market_backlog", lambda cfg: dict(through=through, state="未收到"))
    device = dict(time=time.time(), train_device="cuda", gpu_available=False, free_bytes=2**32)
    monkeypatch.setattr(gpu_research.resources, "status", lambda root: device)
    with jobs.connect() as db:
        jobs.sql(db, "INSERT INTO automation VALUES(1,1,0,'owner',?,?,?,?)",
                 (time.time()+180, json.dumps(local), data.utc(), ""))
    assert "CUDA" in gpu_research.advance(local, "owner")
    device["gpu_available"] = True
    assert "automated" in gpu_research.advance(local, "owner")
    assert not jobs.jobs()
    grants = json.loads(os.environ["AFQ_DATA_GRANTS"])
    grants["local"]["uses"].append("automated")
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps(grants))
    assert gpu_research.eligible(local, "2026-12-29")[0] is None
    assert "已登记" in gpu_research.advance(local, "owner")
    assert local["snapshot"] == local["seed"]
    assert local["gpu_research"]["snapshot"] == meta["snapshot"]
    assert "等待运行" in gpu_research.advance(local, "owner")
    monkeypatch.setenv("AFQ_TRAIN_DEVICE", "cpu")
    assert len(jobs.jobs()) == 1 and jobs.claim() is None
