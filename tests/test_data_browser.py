from datetime import date
import pandas as pd
import pytest
from fastapi import HTTPException
from afq import data_browser as browser, jobs, lake, data


def test_history_window_and_integrity(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    jobs.migrate()
    path = tmp_path / "raw/history/test/prices.parquet"
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        [
            dict(
                date=pd.Timestamp(day),
                ticker=ticker,
                open=1,
                high=3,
                low=1,
                close=2,
                volume=None,
                adj_close=2,
                dividends=0,
                stock_splits=0,
                source="test",
            )
            for ticker in ["A", "B"]
            for day in ["2024-01-05", "2024-01-02", "2024-01-03"]
        ]
    ).to_parquet(path)
    meta = dict(
        id="checked",
        archive="test",
        first="2024-01-02",
        last="2024-01-05",
        source_files={"prices.parquet": lake.checksum(path)},
    )
    data.save(tmp_path / "history/latest.json", dict(snapshot="test", raw_cache="test"))
    monkeypatch.setattr(lake, "latest", lambda *_: meta)
    d = date(2024, 1, 3)
    assert browser.series("A", start=d, end=d)["items"][0]["volume"] is None
    assert len(browser.series("a", end=d)["items"]) == 2
    assert len(browser.series("A", start=d)["items"]) == 2
    assert not browser.series("X")["items"]
    assert not browser.series("B", end=date(2023, 1, 1))["items"]
    with pytest.raises(HTTPException) as bad:
        browser.series("A", start=d, end=date(2023, 1, 1))
    assert bad.value.status_code == 422
    path.write_bytes(b"changed")
    with pytest.raises(HTTPException) as changed:
        browser.series("A")
    assert changed.value.status_code == 409


def test_explicit_snapshot_never_substituted(monkeypatch):
    frame = pd.DataFrame([dict(symbol="A", date=pd.Timestamp("2020-03-03"), close=2)])
    sid = "a" * 20
    monkeypatch.setattr(data, "reopen", lambda root, key: (frame, dict(symbols=["A"])))
    assert browser.series("A", snapshot=sid)["version"] == sid
    with pytest.raises(HTTPException) as missing:
        browser.series("B", snapshot=sid)
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException):
        browser.series("A", snapshot="../")
