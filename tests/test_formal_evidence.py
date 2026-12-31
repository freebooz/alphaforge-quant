"""Negative cases only: these tests publish no market data, training jobs or grants."""

import pytest
from afq import center_rights, formal_cn, formal_evidence, rooms


def test_historical_scopes(monkeypatch):
    monkeypatch.delenv("AFQ_DATA_GRANTS", raising=False)
    center_rights.require(
        formal_cn.SOURCES, "automated", "factor", "training", "validation", "backtest"
    )
    for source in formal_cn.SOURCES + list(formal_evidence.PROVIDER.values()):
        for purpose in ("risk", "paper", "commercial", "redistribution"):
            with pytest.raises(ValueError):
                center_rights.require([source], purpose)
    with pytest.raises(ValueError):
        center_rights.require(["sp500_components"], "training")
    with pytest.raises(ValueError):
        center_rights.check_manifest(
            {"dataset": {"center_sources": formal_cn.SOURCES, "historical_only": True}},
            "paper",
        )


def test_missing_or_altered_evidence(tmp_path):
    with pytest.raises(ValueError, match="成分版本"):
        formal_cn.memberships(b"", [])
    with pytest.raises(ValueError, match="历史成分版本"):
        formal_evidence.components({"LICENSE": b""}, tmp_path)
    with pytest.raises(ValueError, match="缺少可交叉"):
        formal_cn.actions("510300", [], {}, [], [], [])
    with rooms.activate(rooms.DEFAULT), pytest.raises(ValueError, match="市场不匹配"):
        formal_cn.ingest({})


def test_no_promotion_by_provider_name(tmp_path, monkeypatch):
    monkeypatch.delenv("AFQ_DATA_GRANTS", raising=False)
    meta = {
        "dataset": {
            "center_sources": formal_cn.SOURCES,
            "historical_only": True,
            "receipts": {"csi300.txt": formal_cn.INDEX_SHA},
        },
        "symbols": ["510300"],
        "forward_eligible": False,
    }
    with pytest.raises(ValueError, match="缺少原始"):
        center_rights.snapshot(meta, "training", root=tmp_path)
    meta["forward_eligible"] = True
    with pytest.raises(ValueError, match="用途不符"):
        center_rights.snapshot(meta, "training", root=tmp_path)


def test_worker_freeze_never_overrides_execution(monkeypatch):
    from afq import validation_protocol as protocol

    runtime = {"packages": {"torch": "2.11.0+cpu", "numpy": "2.4.4"}}
    monkeypatch.setattr(protocol, "environment", lambda: runtime)
    monkeypatch.setenv("AFQ_EXPECTED_WORKER_TORCH", "2.11.0+cu130")
    assert protocol.specification()["runtime"]["packages"]["torch"] == "2.11.0+cu130"
    assert protocol.specification(executing=True)["runtime"] == runtime
    assert runtime["packages"]["torch"] == "2.11.0+cpu"
    monkeypatch.setenv("AFQ_EXPECTED_WORKER_TORCH", "2.12.0+cu130")
    with pytest.raises(ValueError, match="不兼容"):
        protocol.specification()


def test_incompatible_frozen_job_does_not_block_queue(tmp_path, monkeypatch):
    from afq import jobs, validation_protocol as protocol

    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    jobs.migrate()
    jid = jobs.submit("incompatible-version", 1)
    original = protocol.specification
    monkeypatch.setattr(protocol, "specification", lambda **kwargs: {**original(), "code": "changed"})
    assert jobs.claim(jid) is None
    assert jobs.jobs(jid)[0]["state"] == "failed"
    with jobs.connect() as db:
        assert not jobs.sql(db, "SELECT 1 FROM trial_attempts WHERE job_id=?", (jid,)).fetchone()


def test_unverified_months_not_accepted():
    from afq import research_crosscheck

    with pytest.raises(ValueError, match="月度成分摘要"):
        research_crosscheck.monthly("HK", {})
