"""Deterministic execution, cancellation races and shared accounting checks."""

from copy import deepcopy

import pytest

from afq import sim_engine, sim_ledger
from afq.backtest_data import Config
from afq.backtest_engine import Account, match
from tests.test_backtest_v3 import tape, run, fills


def submit(engine, when, price, volume=100_000, **kwargs):
    at = sim_engine.millis(when) if isinstance(when, str) else when
    engine.advance(at)
    engine.tick(
        dict(
            key=str(at),
            symbol="A",
            feed="replay",
            price=price,
            at=at,
            received=at,
            volume=volume,
            volatility=0.0,
            **kwargs,
        )
    )


def account(when):
    at = sim_engine.millis(when)
    e = sim_engine.new_book(
        "v5",
        "隔离回放",
        "replay",
        10_000_000,
        at,
        lag=0,
        fee=100,
        slip=0,
        take=0,
    )
    submit(e, at, 5000)
    return e


def test_partial_fills_share_order_fee_and_synchronized_cash():
    # The normal single-stock limit remains in force on the USD 100k account.
    t = tape(5)
    t.p.opening[:], t.p.close[:], t.p.high[:], t.p.low[:] = 50, 50, 50, 50
    t.p.opening[3:], t.p.close[3:], t.p.high[3:], t.p.low[3:] = 55, 55, 55, 55
    t.adv[0, 0] = t.p.volume[1, 0] = 40_000
    t.adv[1, 0] = t.p.volume[2, 0] = 60_000
    cfg = Config(tif="GTC", fee=100, settlement="0", impact=0, slippage=0, spread=0)
    history = run(t, cfg, targets={0: {0: 0.05}, 2: {}})
    assert history.log[1]["reserved"] == 60 * 5000
    e = account(t.closes[0])
    assert e.place("A", True, 100, plan=True, tif="GTC")["state"] == "ACCEPTED"
    submit(e, t.opens[1], 5000, 40_000)
    submit(e, t.opens[2], 5000, 60_000)
    submit(e, t.closes[2], 5000, mark_only=True)
    assert e.place("A", False, 100, plan=True, tif="GTC")["state"] == "ACCEPTED"
    submit(e, t.opens[3], 5500)
    paper = [event for event in e.events if event["kind"] == "FILL"]
    assert (
        [(r["quantity"], r["price"], r["fee"]) for r in paper]
        == [(r["qty"], r["price"], r["commission"]) for r in fills(history)]
        == [(40, 5000, 100), (60, 5000, 0), (-100, 5500, 100)]
    )
    assert history.book.cash == e.b["cash"] == 10_049_800
    assert not e.b["positions"] and not history.mark
    assert not e.b["frozen"] and not history.reserved
    audit = sim_ledger.Audit()
    for event in e.events:
        audit.apply(event)
    assert audit.check(e.b, sim_engine.verify(e.b))["fees"] == 200


def test_volume_reconciliation_cannot_retroactively_change_open():
    t = tape()
    base = run(t)
    t.p.volume[1, 0] = 12
    changed = run(t)
    assert fills(base) == fills(changed)
    breach = [e for e in changed.log[1]["events"] if e["status"] == "VOLUME_BREACH"]
    assert len(breach) == changed.stats["volume_breaches"] == 1
    assert breach[0]["time"] == t.closes[1] and breach[0]["capacity"] == 0
    assert breach[0]["filled"] == 100
    t.p.halted[1, 0] = True
    assert not fills(run(t))


@pytest.mark.parametrize("gap", [True, False])
def test_stop_activation_needs_another_market_observation(gap):
    t = tape()
    t.p.opening[1, 0] = 101 if gap else 100
    t.p.opening[2, 0] = 103
    cfg = Config(execution="stop", tif="GTC")
    a = run(t, cfg)
    hit = next(e for e in a.log[1]["events"] if e["status"] == "TRIGGERED")
    assert hit["time"] == (t.opens[1] if gap else t.closes[1])
    assert hit["time"] < fills(a)[0]["time"] == t.opens[2]
    assert fills(a)[0]["price"] > 10300
    day = run(t, Config(execution="stop", tif="DAY"))
    assert not fills(day) and not day.reserved


def test_sequence_clock_and_zero_cost_limit_guards():
    t = tape()
    a = Account(t, Config(), "ma", "base")
    a.opening(0)
    with pytest.raises(ValueError, match="时钟"):
        a.opening(0)
    a.close(0, ({"ma": {0: 0.1}}, {}, ""))
    with pytest.raises(ValueError, match="收盘"):
        a.close(0, None)
    with pytest.raises(ValueError, match="时钟"):
        a.opening(2)
    a.run(1, 3, {}, lambda: None)
    events = [e for row in a.log for e in row["events"]]
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert all(e["version"] == 5 and e["time"] == e["available_at"] for e in events)
    assert match(1, 1, 0, 123, 0, 123) == match(-1, 1, 0, 123, 0, 123) == (0, 0)
    assert match(2**64 + 1, 10, 0, 100, 0) == (0, 0)
    assert match(1, 10, 0, 2**63 - 1, 1) == (0, 0)


def test_dividend_rounding_after_split():
    t = tape()
    t.p.split[2, 0] = 3
    t.p.dividend[2, 0] = 0.005
    t.p.opening[2:, 0] = t.p.close[2:, 0] = 33.33
    a = run(t, targets={0: {0: 0.001}})
    assert a.book.qty[0] == 3
    assert a.credit == sim_ledger.dividend_cents(3, "0.005") == 2
    assert a.log[2]["available"] == a.log[1]["available"]


@pytest.mark.parametrize("shares", [0, 4, 10])
def test_cancel_in_flight_holds_and_releases_only_remaining_cash(shares):
    t = "2026-06-01T15:00:00Z"
    e = account(t)
    at = e.b["clock"]
    oid = e.place("A", True, 10)["id"]
    order = e.b["orders"][oid]
    e.cancel(order, "撤销", latency_ms=100)
    assert order["state"] == "PENDING_CANCEL"
    assert e.b["frozen"] == 10 * 5100 + 100
    # A restored account keeps both the confirmation clock and the funds.
    e = sim_engine.Engine(deepcopy(e.b))
    submit(e, at + 90, 5000, shares * 1000)
    if shares < 10:
        assert e.b["orders"][oid]["state"] == "PENDING_CANCEL"
        assert e.b["frozen"] == (10 - shares) * 5100 + (100 if not shares else 0)
    submit(e, at + 100, 5000)
    assert oid not in e.b["orders"] and e.b["frozen"] == 0
    assert e.b["positions"].get("A", {}).get("qty", 0) == shares
    assert sim_engine.verify(e.b)["pnl"] == (-100 if shares else 0)
    assert any(x["kind"] == "CANCELLED" for x in e.events) == (shares < 10)


def test_gtd_uses_exchange_early_close_and_rejects_holiday():
    e = account("2026-11-25T15:00Z")
    with pytest.raises(ValueError, match="交易日"):
        e.place("A", True, 1, tif="GTD", expire_date="2026-11-26")
    x = e.place("A", True, 1, tif="GTD", expire_date="2026-11-27")
    end = sim_engine.millis("2026-11-27T18:00Z")
    e.advance(end)
    assert x["id"] in e.b["orders"] and e.b["frozen"] > 0
    e.advance(end + 1)
    assert not e.b["frozen"] and not e.b["orders"]
    assert e.events[-1]["kind"] == "EXPIRED"


def test_audit_rejects_reused_volume_even_when_cash_balances():
    e = account("2026-06-01T15:00Z")
    e.place("A", True, 5)
    e.place("A", True, 5)
    submit(e, e.b["clock"] + 1, 5000, 10_000)
    audit = sim_ledger.Audit()
    for event in e.events:
        if event["kind"] == "FILL" and event["consumed"]:
            with pytest.raises(ValueError, match="成交量"):
                audit.apply(dict(event, consumed=0))
            break
        audit.apply(event)
    else:
        pytest.fail("缺少共享容量的第二笔成交")
