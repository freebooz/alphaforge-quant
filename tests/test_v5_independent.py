"""Independent account controls. Synthetic sessions are never market evidence."""

from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from afq.backtest_analysis import summarize
from afq.backtest_data import Config
from afq.backtest_engine import Account
from afq.data import sessions
from afq.independent_ledger import verify_history
from afq.sim_engine import millis, new_book, verify
from afq.sim_ledger import Audit, settle


def tape():
    cal = sessions("2025-03-06", "2025-03-14")
    n = len(cal)

    def column(v):
        return np.full((n, 1), v)

    p = SimpleNamespace(
        symbols=["SPY"],
        opening=column(50.0),
        high=column(50.0),
        low=column(50.0),
        close=column(50.0),
        volume=column(200000.0),
        split=column(1.0),
        dividend=column(0.0),
        halted=column(False),
        member=column(True),
    )
    return SimpleNamespace(
        p=p,
        days=cal.index.strftime("%Y-%m-%d").tolist(),
        opens=cal.open.astype(str).tolist(),
        closes=(cal.close + pd.Timedelta(minutes=5)).astype(str).tolist(),
        x=np.zeros((n, 1, 8)),
        adv=column(200000.0),
        valid=column(True),
        opening=column(True),
    )


def replay(t, goals, name="ma", **params):
    options = dict(
        capital=10000, fee=100, settlement="1", slippage=0, spread=0, impact=0.0
    )
    c = Config(**(options | params))
    signals = {i: ({name: w}, {}, "") for i, w in goals.items()}
    a = Account(t, c, name, "base").run(0, len(t.days), signals, lambda: None)
    item = summarize(a, t.days, [])
    return t.days, c.model_dump(), item, a.log


def fills(rows):
    return [e for day in rows for e in day["events"] if "commission" in e]


def test_fixed_cash_case_against_benchmark_and_paper_settlement():
    # The frozen benchmark may hold 50%. A regular paper order of that size
    # is separately tested for rejection, without overriding risk settings.
    t = tape()
    t.p.high[2:] = t.p.close[2:] = 55
    t.p.opening[3:] = t.p.low[3:] = 55
    inputs = replay(t, {0: {0: 0.5}}, name="spy", take=800)
    _, _, item, rows = inputs
    result = verify_history(*inputs)
    assert not result["invalid_reasons"]
    assert result["fills"] == 2
    assert result["fees_cents"] == 200
    assert result["execution_cost_cents"] == 0
    assert result["max_drawdown"] == pytest.approx(0.0001)
    assert [(e["qty"], e["price"]) for e in fills(rows)] == [(100, 5000), (-100, 5500)]
    after_buy = settle(1_000_000, 0, 100, 5000, 100)
    assert after_buy == rows[1]["cash"] == 499900
    assert rows[1]["holdings"]["SPY"] == [100, 5000, 500100, False]
    assert rows[1]["exposure"] == 500000
    assert rows[1]["nav"] == 999900
    after_sale = settle(after_buy, 100, -100, 5500, 100)
    assert after_sale == result["final_nav_cents"] == rows[-1]["nav"] == 1049800
    assert rows[3]["unsettled"] == 549900
    assert rows[3]["available"] == after_buy
    assert rows[4]["available"] == after_sale
    assert rows[-1]["realized"] == 49800
    assert item["metrics"]["net_return"] == pytest.approx(0.0498)


def test_same_orders_both_engines_and_independent_journals():
    t = tape()
    t.p.high[2:] = t.p.low[2:] = t.p.opening[2:] = t.p.close[2:] = 55
    goals = {0: {0: 0.05}, 1: {}}
    inputs = replay(t, goals)
    result = verify_history(*inputs)
    assert replay(t, goals) == inputs
    rows = inputs[-1]
    engine = new_book(
        "isolated",
        "test",
        "replay",
        1_000_000,
        millis(t.closes[0]),
        fee=100,
        slip=0,
        lag=1,
    )

    def tick(i, close=False):
        stamp = millis(t.closes[i] if close else t.opens[i])
        price = t.p.close[i, 0] if close else t.p.opening[i, 0]
        engine.advance(stamp)
        e = dict(
            key=str(stamp),
            symbol="SPY",
            at=stamp,
            received=stamp,
            feed="replay",
            price=int(price * 100),
            volume=int(t.p.volume[i, 0]),
            volatility=0.0,
            mark_only=close,
        )
        engine.tick(e)
        engine.tick(e)  # repeated delivery cannot consume the print again

    tick(0, close=True)
    assert engine.place("SPY", True, 100, plan=True)["state"] == "RISK_REJECTED"
    assert engine.place("SPY", True, 10, plan=True)["state"] == "ACCEPTED"
    tick(1)
    assert verify(engine.b)["nav"] == rows[1]["nav"]
    assert engine.b["positions"]["SPY"]["qty"] == rows[1]["holdings"]["SPY"][0]
    tick(1, close=True)
    assert engine.place("SPY", False, 10, plan=True)["state"] == "ACCEPTED"
    tick(2)
    assert verify(engine.b)["unsettled"] == rows[2]["unsettled"]
    tick(3)
    audit = Audit()
    for e in engine.events:
        audit.apply(e)
    audit.check(engine.b, verify(engine.b))
    paper = [e for e in engine.events if e["kind"] == "FILL"]
    assert [
        (v["quantity"], v["price"], v["fee"], v["market_at"], v["held"]) for v in paper
    ] == [
        (e["qty"], e["price"], e["commission"], millis(e["time"]), e["shares"])
        for e in fills(rows)
    ]
    assert not engine.b["positions"] and not engine.b["orders"]
    assert engine.b["cash"] == result["final_nav_cents"] == 1004800
    assert engine.b["fees"] == result["fees_cents"] == 200
    assert not result["invalid_reasons"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("price", 4999),
        ("commission", 0),
        ("cash", 1),
        ("shares", 11),
        ("decision", "2025-03-07 14:30:00+00:00"),
        ("remaining", 1),
        ("consumed", 10),
        ("capacity", 9),
        ("seq", 1),
        ("execution_cost", 1),
    ],
)
def test_event_divergences_pinpoint_the_first_bad_fill(field, value):
    inputs = replay(tape(), {0: {0: 0.05}, 1: {}})
    fills(inputs[-1])[0][field] = value
    with pytest.raises(ValueError, match=r"2025-03-07 事件 1 ma-1 FILLED"):
        verify_history(*inputs)


def test_tampering_balanced_snapshot_and_incomplete_evidence():
    inputs = replay(tape(), {0: {0: 0.05}, 1: {}})
    days, c, item, rows = inputs
    forged = deepcopy(rows)
    # Every daily balance identity still holds, but no purchase funds the extra share.
    forged[1]["holdings"]["SPY"][0] += 1
    forged[1]["holdings"]["SPY"][2] += 5000
    forged[1]["exposure"] += 5000
    forged[1]["cash"] -= 5000
    forged[1]["available"] -= 5000
    with pytest.raises(ValueError, match="2025-03-07 日终"):
        verify_history(days, c, item, forged)
    for incomplete in [rows[:-1], rows + rows[-1:], rows[1:]]:
        with pytest.raises(ValueError):
            verify_history(days, c, item, incomplete)
    duplicate = deepcopy(rows)
    duplicate[1]["events"] *= 2
    with pytest.raises(ValueError, match="2025-03-07 事件"):
        verify_history(days, c, item, duplicate)
    with pytest.raises(ValueError, match="日收益曲线"):
        verify_history(days, c, item | {"nav": [1] + item["nav"][1:]}, rows)


def test_volume_overrun_invalidates_without_rewriting_the_open():
    t = tape()
    future = deepcopy(t)
    future.p.volume[1, 0] = 9000
    original = replay(t, {0: {0: 0.05}})
    changed = replay(future, {0: {0: 0.05}})
    assert original[-1][0] == changed[-1][0]
    assert fills(original[-1]) == fills(changed[-1])
    result = verify_history(*changed)
    assert result["invalid_reasons"] and result["volume_breaches"] == 1
    assert result["first_volume_breach"] == dict(
        day="2025-03-07",
        symbol="SPY",
        order="ma-1",
        filled=10,
        cap=9,
    )


def test_gtc_aggregates_commission_releases_reserve_and_settles_once():
    t = tape()
    t.adv[:] = 4000
    inputs = replay(t, {0: {0: 0.05}, 3: {}}, tif="GTC", slippage=2)
    records = fills(inputs[-1])
    assert [e["qty"] for e in records] == [4, 4, 2, -4, -4, -2]
    assert [e["commission"] for e in records] == [100, 0, 0, 100, 0, 0]
    assert verify_history(*inputs)["final_nav_cents"] == 999780
    records[1]["commission"] = 100
    with pytest.raises(ValueError, match="commission"):
        verify_history(*inputs)


def test_split_fraction_dividend_and_gap_order_replay():
    t = tape()
    t.p.split[2, 0] = 0.5
    t.p.dividend[2, 0] = 0.005
    t.p.opening[2:] = t.p.close[2:] = t.p.high[2:] = t.p.low[2:] = 100
    t.p.opening[3:] = t.p.close[3:] = t.p.high[3:] = t.p.low[3:] = 90
    inputs = replay(t, {0: {0: 0.055}}, stop=500)
    assert inputs[-1][2]["receivable"] == 5003
    assert inputs[-1][2]["holdings"]["SPY"][0] == 5
    result = verify_history(*inputs)
    assert result["fills"] == 2
    assert result["final_nav_cents"] == 994803
    assert fills(inputs[-1])[1]["time"] == t.opens[4]
