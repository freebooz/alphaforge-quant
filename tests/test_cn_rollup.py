import numpy as np
import pandas as pd
import pytest
from afq import jobs, cn_snapshot, space_engine, data_browser


def test_pinned_close_and_valuation(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    root = cn_snapshot.root()
    root.mkdir(parents=True)
    for name in cn_snapshot.FILES:
        (root / name).write_bytes(name.encode())
    old = cn_snapshot.publish()
    (root / "research-current.parquet").write_bytes(b"bars")
    (root / "valuation-current.parquet").write_bytes(b"valuation")
    rev = cn_snapshot.publish()
    assert rev != old
    assert (
        cn_snapshot.Frozen(rev) / "research-current.parquet"
    ).read_bytes() == b"bars"
    assert (cn_snapshot.Frozen(rev) / cn_snapshot.FILES[0]).read_bytes() == b"valuation"
    assert (
        cn_snapshot.Frozen(old) / cn_snapshot.FILES[0]
    ).read_bytes() == cn_snapshot.FILES[0].encode()


def test_sina_close_is_not_a_trade_grant(tmp_path, monkeypatch):
    monkeypatch.delenv("AFQ_DATA_GRANTS", raising=False)
    items = [dict(date="2026-12-31", source="sina_cn@0123456789ab", close=12.3)]
    with pytest.raises(ValueError, match="sina_cn"):
        space_engine.check_uses(items, "training")
    root = tmp_path / "shared" / "CN"
    root.mkdir(parents=True)
    pd.DataFrame(
        [
            dict(
                day=items[0]["date"],
                symbol="600000",
                open=12.0,
                high=12.4,
                low=11.9,
                close=12.3,
                volume=8.5,
                turnover=10.4,
            )
        ]
    ).to_parquet(root / "sina-0123456789ab.parquet")
    data_browser.enrich_cn_bars(tmp_path, "600000", items)
    assert items[0]["volume"] == 850 and items[0]["turnover"] == 10400


def test_daily_amount_matching(tmp_path, monkeypatch):
    import duckdb
    from afq.cn_amount_match import attach_amount

    folder = tmp_path / "amount-days"
    folder.mkdir()
    rows = [
        dict(symbol="600000", day="2026-12-30", lots=12.0, amount=12000.0, close=10.0)
    ]
    pd.DataFrame(rows).to_parquet(folder / "history.parquet")
    with duckdb.connect() as db:
        db.execute("""create view recent as select '600000' as symbol,'2026-12-30' as day,9.8 as low,10.1 as high,
            10.0 as close,v as volume,null::double as turnover from (values (12),(20)) as d(v)""")
        attach_amount(db, tmp_path)
        assert db.sql("select turnover from matched order by volume").fetchall() == [
            (12.0,),
            (None,),
        ]


def test_simulation_fees_and_causal_selection():
    from afq.cn_isolated_study import replay

    active = np.ones((2, 6), bool)
    active[0, 5] = False
    scores = np.tile(np.arange(6), (2, 1))
    returns = np.zeros((2, 6))
    returns[0, 5] = 1
    stats = replay([0, 1], scores, returns, active)
    assert stats["net"] == pytest.approx(0.999 * 0.9996 * 0.999 - 1)


def test_mainland_calendar_rollover():
    from afq.cn_calendar import get_calendar

    for exchange in ("XSHG", "XSHE", "XBSE"):
        cal = get_calendar(exchange)
        assert cal.is_session("2026-12-31")
        assert not cal.is_session("2027-01-01")
        assert cal.is_session("2027-01-04")
        assert not cal.is_session("2027-02-12")
        assert cal.is_session("2027-02-15")
        assert not cal.is_session("2027-10-07")
        assert cal.is_session("2027-10-08")
