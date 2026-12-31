import pytest
from afq import cn_pro, jobs, space_engine

DAY = "2026-03-03"
ROW = ["000001.SZ", "20260303", 10, 12, 9, 11, 50, 55]


def decode(items):
    return cn_pro.decode(
        {"code": 0, "data": {"fields": cn_pro.FIELDS.split(","), "items": items}}, DAY
    )


def test_cn_pro_input():
    assert decode([ROW]) == [("000001", DAY, "XSHE", 110000)]
    for bad in [
        [],
        [ROW, ROW],
        [["000001.SH", *ROW[1:]]],
        [ROW[:5] + [20, 50, 55]],
        [[ROW[0], "20260301", *ROW[2:]]],
        [ROW] * 6000,
    ]:
        with pytest.raises(ValueError):
            decode(bad)
    with pytest.raises(ValueError):
        cn_pro.decode({"code": 40101}, DAY)


def test_cn_pro_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.delenv("AFQ_DATA_GRANTS", raising=False)
    jobs.migrate()
    with jobs.connect() as db:
        for _ in range(2):
            cn_pro.publish(db, DAY, decode([ROW]))
        assert jobs.sql(db, "select count(*) n from ws_prices").fetchone()["n"] == 1
        with pytest.raises(ValueError):
            space_engine.check_uses([{"source": "tushare_cn"}], "training")
    with pytest.raises(ValueError), jobs.connect() as db:
        db.execute(
            "INSERT INTO ws_prices VALUES('CN','000001','2026-03-04','XSHE','股票',110000,100,'other')"
        )
        cn_pro.publish(db, "2026-03-04", [("000001", "2026-03-04", "XSHE", 110001)])
    with jobs.connect() as db:
        assert jobs.sql(db, "select count(*) n from ws_imports").fetchone()["n"] == 1


def test_cn_pro_off_by_default(monkeypatch):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.setattr(
        cn_pro.requests, "post", lambda *a, **kw: pytest.fail("network")
    )
    cn_pro.poll()


def test_shared_ohlcv(tmp_path):
    import pandas as pd
    from fastapi import HTTPException
    from afq.data_browser import enrich_cn_bars

    folder = tmp_path / "shared" / "CN"
    folder.mkdir(parents=True)
    pd.DataFrame(
        [
            dict(
                day=DAY,
                symbol="000001",
                open=10,
                high=12,
                low=9,
                close=11,
                volume=12.01,
                turnover=13.211,
            )
        ]
    ).to_parquet(folder / "ellendan-012345abcdef.parquet")
    row = dict(date=DAY, source="ellendan/a-share-prices@012345abcdef", close=11)
    enrich_cn_bars(tmp_path, "000001", [row])
    assert row["volume"] == 1201 and row["turnover"] == 13211
    with pytest.raises(HTTPException):
        enrich_cn_bars(tmp_path, "000001", [dict(row, close=10)])


def test_factor_list_contract(monkeypatch):
    row = ["sample", "STK", "Risk", "example"]

    def decode_rows(rows):
        return cn_pro.decode_factors(
            dict(code=0, data=dict(fields=cn_pro.FACTOR_FIELDS.split(","), items=rows))
        )

    assert decode_rows([row])["sample"]["factor_type"] == "Risk"
    for invalid in ([], [row, row], [["a", "ETF", "Risk", "example"]]):
        with pytest.raises(ValueError):
            decode_rows(invalid)
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.setattr(cn_pro.requests, "post", lambda *a, **k: pytest.fail("network"))
    cn_pro.poll_factors()
    from afq import data_browser
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        data_browser.factor_list()
    from afq import rooms

    token = rooms.bound.set(True)
    monkeypatch.delenv("AFQ_DATA_GRANTS", raising=False)
    try:
        with rooms.activate(rooms.Room("owner", "CN")):
            assert len(data_browser.factor_list()["items"]) == 202
            assert len(data_browser.factor_list(factor_type="Risk")["items"]) == 25
    finally:
        rooms.bound.reset(token)
    with pytest.raises(ValueError):
        space_engine.check_uses([{"source": "tdx_cn@012345abcdef"}], "training")
