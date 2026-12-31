"""Archive integrity, scope and admission tests. No vendor requests or seeded quotes."""

import json
import pytest
from fastapi import HTTPException
from afq import (
    center_rights,
    daily_archive,
    daily_study,
    data,
    jobs,
    rooms,
    space_engine,
)


def test_edition_cannot_enable_live_feeds(monkeypatch):
    monkeypatch.delenv("AFQ_DATA_GRANTS", raising=False)
    for market, provider in daily_archive.PROVIDERS.items():
        daily_archive.require(market, "training", "factor", "backtest", "validation")
        for purpose in ("redistribution", "paper"):
            with pytest.raises(ValueError):
                daily_archive.require(market, purpose)
        assert center_rights.rights(provider)["collect"]
    for provider in ("tdx_cn", "tencent_hk", "yahoo"):
        assert not center_rights.rights(provider)["collect"]
    with pytest.raises(ValueError):
        space_engine.check_uses([{"source": "hk_daily_v1@id"}], "paper", "risk")


def test_revocation_and_market_binding(monkeypatch):
    monkeypatch.setenv(
        "AFQ_DATA_GRANTS",
        json.dumps(
            {
                "hk_daily_v1": {
                    "uses": [],
                    "evidence": "expired",
                    "expires": "2020-01-01T00:00:00Z",
                }
            }
        ),
    )
    with pytest.raises(ValueError):
        daily_archive.require("HK", "backtest")
    with pytest.raises(HTTPException):
        daily_study.status()
    token = rooms.bound.set(True)
    try:
        with rooms.activate(rooms.Room("a" * 32, "US")):
            assert not daily_study.status()["archive"]
            with pytest.raises(HTTPException):
                daily_study.room_context()
    finally:
        rooms.bound.reset(token)


def test_register_hash_binding(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.delenv("AFQ_DATA_GRANTS", raising=False)
    jobs.migrate()
    with jobs.connect() as db:
        assert daily_archive.latest(db, "CN") is None
        meta = dict(provider="ellendan_cn", market="CN")
        raw = daily_archive.encode(meta)
        rev = data.digest(raw)
        path = tmp_path / daily_archive.ROOT / "CN" / (rev + ".json")
        data.atomic(path, raw)
        assert daily_archive.latest(db, "CN") is None
        jobs.sql(
            db,
            "INSERT INTO ws_imports VALUES (?,?)",
            (daily_archive.key("CN") + rev, data.utc()),
        )
        assert daily_archive.latest(db, "CN")["revision"] == rev
        with pytest.raises(ValueError):
            daily_archive.latest(db, "HK", rev)
        with pytest.raises(ValueError):
            daily_archive.latest(db, "CN", "../outside")
        data.atomic(path, b"{}")
        with pytest.raises(ValueError, match="摘要"):
            daily_archive.latest(db, "CN")


def test_study_rejects_empty():
    with pytest.raises(ValueError, match="真实日线"):
        daily_study.evaluate([], "US", 1)


def test_sorted_keys_across_batches(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from afq.daily_import import verify_order

    path = tmp_path / "keys.parquet"
    days = [str(n) for n in range(100000, 165536)]
    for last in ("165536", "165535", "100000"):
        pq.write_table(
            pa.table({"symbol": ["AAPL"] * 65537, "day": days + [last]}), path
        )
        if last == "165536":
            verify_order(path)
        else:
            with pytest.raises(ValueError, match="重复"):
                verify_order(path)
