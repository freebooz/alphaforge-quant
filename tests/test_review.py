"""Regression cases from the 2026-12-25 review."""

import numpy as np
import pandas as pd
import pytest

from afq import jobs
from afq.data import features, validate, snapshot, save
from afq.execution import Ledger, intent, execute
from afq.__main__ import verify
from .test_pipeline import fixture, local_env


def test_symbol_axis_with_reversed_dictionary():
    frame = fixture(201)
    _, _, x, y = features(validate(frame))
    frame["symbol"] = pd.Categorical(
        frame.symbol, categories=["FIXC", "FIXB", "FIXA", "SPY"], ordered=True
    )
    panel, _, other, labels = features(validate(frame))
    assert list(panel["close"]) == ["FIXA", "FIXB", "FIXC", "SPY"]
    np.testing.assert_equal(x, other)
    np.testing.assert_equal(y, labels)


def test_late_and_revised_bars():
    df = validate(fixture(200))
    late = df.iloc[[0]].copy()
    late["available_at"] = pd.Timestamp("2030-01-02T20:01Z")
    late["volume"] = 1
    with pytest.raises(ValueError):
        validate(pd.concat([late, df.iloc[1:]], ignore_index=True))
    kept = validate(pd.concat([df, late], ignore_index=True))
    assert kept.iloc[0].volume == df.iloc[0].volume
    df["published_at"] = df.available_at
    df.loc[0, "published_at"] += pd.Timedelta(days=1)
    with pytest.raises(ValueError):
        validate(df)


def test_frozen_input(monkeypatch, tmp_path):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    df = fixture(200)
    src = tmp_path / "bars.csv"
    df.to_csv(src, index=False)
    job = jobs.submit("input", 1, True, str(src))
    df.loc[0, "volume"] = 121
    df.to_csv(src, index=False)
    with pytest.raises(ValueError):
        jobs.submit("input", 1, True, str(src))
    bars, _ = snapshot(tmp_path, jobs.claim(job)[2]["local"], True)
    assert bars.volume.iloc[0] != 121


def test_empty_manifest(tmp_path):
    rid = "f" * 32
    out = tmp_path / "runs" / rid
    save(out / "report.json", dict(reconciled=True, live_enabled=False))
    save(out / "checksums.json", {})
    with pytest.raises(ValueError):
        verify(tmp_path, rid)


def test_actions_restore_and_settle():
    b = Ledger(100000, 1)
    b.fill("initial", 0, 10, 10000, 0)
    b.actions([2], [50], day="2025-01-02", pay_dates=["2025-01-08"])
    b = Ledger.restore(b.dump())
    b.actions([2], [50], day="2025-01-02", pay_dates=["2025-01-08"])
    assert (
        b.qty == [20]
        and b.cash == 0
        and b.receivable == 1000
        and b.nav([4950]) == 100000
    )
    with pytest.raises(ValueError):
        b.actions([2], [51], day="2025-01-02")
    b.settle("2025-01-07")
    assert b.cash == 0
    b.settle("2025-01-08")
    b.settle("2025-01-08")
    assert (
        b.cash == 1000
        and b.receivable == 0
        and b.nav([4950]) == 100000
        and b.dividends == 1000
    )


def test_freeze_mixed_orders_and_gap():
    b = Ledger(10000000, 3)
    prices = [10400] * 3
    o = intent([0.95 / 3] * 3, b.qty, [10000] * 3, b.cash, 0.4)
    events = execute(b, o, prices, [5000] * 3, ["A", "B", "C"], "D1", "D0")
    assert sum(np.multiply(b.qty, prices)) <= 0.95 * b.nav(prices)
    assert any(e.get("reason") for e in events)
    b.freeze("回撤")
    b = Ledger.restore(b.dump())
    assert b.frozen_reason == "回撤"
    order = intent([0, 0, 0.2], b.qty, prices, b.nav(prices), 0.4, True)
    assert min(order.quantity) < 0 and max(order.quantity) <= 0
    before = sum(b.qty)
    execute(b, order, prices, [5000] * 3, ["A", "B", "C"], "D2", "D1")
    assert sum(b.qty) < before


def test_multi_fill_cancel_with_restart():
    b = Ledger(1000000, 1)
    o = intent([0.1], b.qty, [10000], b.cash, 0.4)

    def part(book, key, n):
        return execute(
            book, o, [10000], [n], ["A"], "D1", "D0", execution_id=key, final=False
        )[0]

    e = part(b, "first", 4)
    assert e["status"] == "partial" and b.reserved > 0
    b = Ledger.restore(b.dump())
    assert part(b, "first", 4)["status"] == "duplicate"
    assert part(b, "second", 3)["quantity"] == 3
    assert b.cancel(e["order_id"]) == 3 and b.reserved == 0
    assert b.qty == [7] and b.cancel(e["order_id"]) == 0
    assert part(b, "third", 2)["status"] == "rejected"
