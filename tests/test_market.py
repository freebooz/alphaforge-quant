import io
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from afq import market, feeds, automation, forward, jobs
from .test_automation import seed, batch, move_clock, attach


def test_incremental_groups_and_price_basis():
    day = "2026-12-23"
    axis = ["AAPL", "AIG", "BAC", "WM", "SPY"]
    future = "2026-12-24"
    prices = pd.DataFrame(
        [
            dict(
                ticker=t,
                date=pd.Timestamp(d),
                source="yahoo",
                open=100,
                low=98,
                high=101,
                close=99,
                volume=50000,
                dividends=0.25,
                stock_splits=2 if d == future else 0,
            )
            for t in axis
            for d in (day, future)
        ]
    )
    stream = io.BytesIO()
    pq.write_table(pa.Table.from_pandas(prices), stream, row_group_size=2)
    src = pq.ParquetFile(stream)
    ids, last = market.groups(src, axis, pd.Timestamp(day))
    assert last == future and len(ids) == 5
    assert not market.groups(src, axis, pd.Timestamp("2026-12-28"))[0]
    intervals = pd.DataFrame(
        dict(ticker=axis[:3], start=["1994-05-10"] * 3, end=[None] * 3)
    )
    halted = pd.DataFrame(columns=["ticker", "date"])
    out = pd.read_csv(io.BytesIO(market.select(prices, intervals, halted, day, axis)))
    assert (
        np.all(out.close == 198)
        and np.all(out.volume == 25000)
        and np.all(out.dividend == 0.5)
    )
    assert out.member.sum() == 4
    assert market.select(prices.iloc[2:], intervals, halted, day, axis) is None
    with pytest.raises(ValueError, match="停牌"):
        market.select(
            prices, intervals, pd.DataFrame([dict(date=day, ticker="AIG")]), day, axis
        )
    prices.loc[0, "source"] = "carried-patch"
    with pytest.raises(ValueError):
        market.select(prices, intervals, halted, day, axis)


def test_nightly_backfill_never_enters_order_queue(tmp_path, monkeypatch):
    import json
    meta, cal, bars = seed(tmp_path, monkeypatch, True)
    grant = dict(evidence="isolated nightly fixture",expires="2099-01-01T00:00:00Z",
                 uses=["free","automated","local","retention","training","factor","validation"])
    monkeypatch.setenv("AFQ_CENTER_ARCHIVE_DOWNLOAD","1")
    monkeypatch.setenv("AFQ_DATA_GRANTS",json.dumps(dict(local=grant,yahoo=grant)))
    rid, _ = attach(tmp_path, monkeypatch, meta, "paper")
    cfg = automation.start(meta["snapshot"], "AFQ-LocalDaily", 1, 20)
    move_clock(monkeypatch, cal)
    d, raw = batch(cal, bars)
    monkeypatch.setenv("AFQ_ARCHIVE_POLL", "1")
    monkeypatch.setattr(
        market, "load", lambda _: {"files": {"fixture": {"archive": "test"}}}
    )
    monkeypatch.setattr(market, "utc", feeds.utc)
    monkeypatch.setattr(
        market, "collect", lambda day, axis: (raw, {"latest": d, "assets": {}})
    )
    market.poll()
    market.poll()
    assert feeds.next_batch(cfg) is None  # Wait through the timely delivery window.
    move_clock(monkeypatch, cal, 1)
    target = feeds.next_batch(cfg)
    assert target["feed"]["archive"]["latest"] == d
    move_clock(monkeypatch, cal, 1)
    state = forward.advance(rid, target["snapshot"])
    assert state["forward_days"] == state["qualified_days"] == 0
    assert not state["outstanding"]
    with jobs.connect() as db:
        import json

        observed = jobs.sql(
            db, "SELECT body FROM paper_forecasts WHERE run_id=?", (rid,)
        ).fetchone()
        assert json.loads(observed["body"])["environment"] == "archive-replay"
        assert (
            jobs.sql(
                db, "SELECT COUNT(*) AS n FROM feed_candidates WHERE lane='archive'"
            ).fetchone()["n"]
            == 1
        )


def test_sliced_asset_version_change(monkeypatch):
    class Response:
        url = "https://release-assets.githubusercontent.com/test"
        status_code = 206

        def __init__(self, span, version):
            self.headers = {"Content-Range": span, "ETag": version}
            self.raw = io.BytesIO(b"x" * 1024)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    responses = iter(
        [Response("bytes 0-511/1024", "v1"), Response("bytes 0-1023/1024", "v2")]
    )
    monkeypatch.setattr(
        market.requests.Session, "get", lambda *a, **kw: next(responses)
    )
    with (
        market.Asset(market.PRICE, float("inf")) as asset,
        pytest.raises(ValueError, match="已变更"),
    ):
        asset.read(2)
