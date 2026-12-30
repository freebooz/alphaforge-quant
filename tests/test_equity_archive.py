"""A small isolated legacy fixture. No production volume or network is mounted."""
import json

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from afq import center_api, data, equity_archive, jobs


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    blocks = tmp_path / "blocks"
    sid = "e" * 20

    def put(raw):
        sha = data.digest(raw)
        dest = equity_archive.block(blocks, sha)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        return sha

    parts = []
    days = pd.bdate_range("2021-01-01", periods=53)
    for i, dates in enumerate((days[:40], days[40:])):
        frame = pd.DataFrame(dict(
            date=dates, open=None, high=5., low=2., close=4., adj_close=3.,
            volume=None, vendor="fixture", adjustment_type="split_adjusted",
        ))
        if i:
            frame["repair_vendor"] = "review"
        raw = frame.to_parquet(index=False)
        parts.append(dict(first=str(dates[0].date()), last=str(dates[-1].date()),
                          rows=len(frame), sha256=put(raw), bytes=len(raw)))
    idx = {"AAA": dict(parts=parts, info=dict(complete_bars=0, gap_count=2))}
    catalog = tmp_path / "catalog.csv"
    catalog.write_text(
        "证券代码,快照,入库日线,完整量价行,待核实交易日数,行情起点,行情终点,名称,交易所,证券类别,退市标签,已核实上市日,日期冲突\n"
        f"AAA,{sid},53,0,2,{parts[0]['first']},{parts[1]['last']},测试企业,TEST,equity,1,,1\n",
        encoding="utf-8-sig",
    )
    kw = dict(root=tmp_path, blocks=blocks, catalog=catalog, snapshot=sid,
              directory_sha=put(json.dumps(idx).encode()), catalog_sha=data.digest(catalog.read_bytes()))
    app = FastAPI()
    app.include_router(center_api.router)
    return kw, parts, TestClient(app)


def test_browser_isolated_checked_pagination_and_nulls(archive):
    kw, parts, client = archive
    url = "/center/equities"
    assert client.get(url).json() == dict(summary=None, items=[], total=0)
    result = equity_archive.import_catalog(**kw)
    assert result["rows"] == 53 and not result["training_eligible"] and not result["historical_evidence"]
    assert not (jobs.ROOT / "snapshots").exists()
    assert not (jobs.ROOT / "history").exists()
    with pytest.raises(FileExistsError):
        equity_archive.import_catalog(**kw)
    for q in ("测试", "aaa"):
        item = client.get(url, params={"q": q}).json()["items"][0]
        assert item["code"] == "AAA" and "parts" not in item and item["delisted"]
    assert client.get(url, params=dict(page=1)).json()["items"] == []
    assert client.get(url, params=dict(size=500)).status_code == 422
    params = dict(snapshot=kw["snapshot"], symbol="AAA")
    path = url + "/bars"
    first = client.get(path, params=params).json()
    assert len(first["items"]) == 50 and first["items"][0]["volume"] is None
    assert first["items"][0]["repair_vendor"] == "review"
    latest = first["items"][0]["date"][:10]
    day = client.get(path, params=dict(params, start=latest, end=latest)).json()
    assert day == dict(items=first["items"][:1], earlier=None)
    assert client.get(path, params=dict(params, start=latest, end="2020-01-01")).status_code == 422
    second = client.get(path, params=dict(params, end=first["earlier"])).json()
    dates = [r["date"] for r in first["items"] + second["items"]]
    assert dates == sorted(set(dates), reverse=True) and len(dates) == 53
    assert second["earlier"] is None
    assert client.get(path, params=dict(params, symbol="../../")).status_code == 404
    assert client.get(path, params=dict(params, snapshot="f"*20)).status_code == 409
    assert client.get(path, params=dict(params, end="2020-01-01")).json()["items"] == []
    base = jobs.ROOT / "browse-us"
    equity_archive.block(base, parts[0]["sha256"]).write_bytes(b"tampered")
    assert client.get(path, params=params).status_code == 409
    (base / "index.json").write_bytes(b"{}")
    assert client.get(url).status_code == 409


def test_incomplete_migration_never_publishes(archive):
    kw, parts, _ = archive
    equity_archive.block(kw["blocks"], parts[1]["sha256"]).write_bytes(b"wrong")
    with pytest.raises(ValueError, match="摘要"):
        equity_archive.import_catalog(**kw)
    assert not (jobs.ROOT / "browse-us").exists()


def test_training_notice_does_not_override_rights(monkeypatch):
    from afq.api import training_restriction
    from afq.center_rights import archive as check

    monkeypatch.delenv("AFQ_DATA_GRANTS", raising=False)
    assert training_restriction({"source": "SP500-data 历史归档"})
    assert training_restriction()
    with pytest.raises(ValueError):
        check("training")


def test_sample_series_are_separate_and_paged(archive):
    _, _, client = archive
    base = jobs.ROOT / "browse-samples"
    url = "/center/review-series"
    assert client.get(url).json() == {"series": [], "items": []}
    rows = [[str(i), 1, 2, 1, 2, 0] for i in range(51)]
    data.save(base / "series.json", dict(version="fixture", series=[
        dict(symbol="AAA", freq="1d", bars=rows), dict(symbol="AAA", freq="1m", bars=rows[:1]),
    ]))
    sha = data.digest((base / "series.json").read_bytes())
    data.save(base / "receipt.json", dict(version="fixture", sha256=sha))
    assert client.get(url).json()["items"] == rows[:50]
    assert client.get(url, params={"page": 1}).json()["items"] == rows[50:]
    result = client.get(url, params={"series": 1}).json()
    assert result["items"] == rows[:1] and "bars" not in result["series"][0]
    assert client.get(url, params={"series": 2}).status_code == 404
    assert client.get(url, params={"series": -1}).status_code == 422
    (base / "series.json").write_text("{}")
    assert client.get(url).status_code == 409
