"""Failure injection with temporary ledgers only, never the runtime accounts."""

from concurrent.futures import ThreadPoolExecutor
import sqlite3
import pytest
from afq import jobs, sim_actions, sim_ledger, sim_runtime, sim_store
from afq.sim_engine import Engine, new_book, millis
from afq.sim_decision import target_delta
from afq.sim_store import read, save, reconcile, sql
from afq.strategy_rules import encode

T = millis("2026-06-01T15:00Z")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.delenv("AFQ_PAPER_COMPARE_ACCOUNT", raising=False)
    jobs.migrate()


def tick(e, i, price=10000, volume=100000, **kw):
    at = T + i
    e.advance(max(at, e.b["clock"]))
    e.tick(
        dict(
            at=at,
            received=at,
            price=price,
            volume=volume,
            key=str(i),
            symbol="AAPL",
            feed="iex",
            **kw,
        )
    )


def account(capital=10_000_000, **kw):
    e = new_book("a", "隔离账户", "manual", capital, T, watch=["AAPL"], **kw)
    e.restrict("NORMAL", "")
    tick(e, 0)
    return e


def persisted(e):
    with jobs.connect() as db:
        save(db, e)
    with jobs.connect() as db:
        b = read(sql(db, "SELECT * FROM sim_accounts WHERE id='a'").fetchone())
        return Engine(b), reconcile(db, b)


def test_cent_example_and_actual_reserve():
    # Arithmetic below the risk gate: USD 20,005 exceeds the production 10% single-name limit on USD 100k.
    cash = 10000000
    reserve = sim_ledger.reserve_cost(100, 20000, 500)
    after = sim_ledger.settle(cash, 0, 100, 19950, 300)
    assert (reserve, cash - reserve, after, reserve - (cash - after)) == (
        2000500,
        7999500,
        8004700,
        5200,
    )
    assert after + 100 * 19950 == 9999700
    # Execute the same trade on adequate capital with every hard limit in force.
    e = account(capital=30000000, fee=300, fee_buffer=500, slip=0)
    tick(e, 1, 20000)
    e.place("AAPL", True, 100, kind="limit", limit=20000)
    assert e.b["frozen"] == 2000500
    tick(e, 2, 19950, volatility=0)
    _, check = persisted(e)
    assert check["ledger"]["securities"] == 1995000
    assert check["ledger"]["fees"] == 300
    assert check["available"] == 28004700 and check["pnl"] == -300


def test_partial_then_cancel_and_100_duplicate_reports():
    e = account(20000000)
    oid = e.place("AAPL", True, 100)["id"]
    for _ in range(100):
        tick(e, 1, volume=30000)
    assert e.b["fills"] == 1 and e.b["fees"] == 100
    assert e.b["frozen"] == 70 * 10200
    tick(e, 2, volume=40000)
    before = e.b["cash"]
    assert e.b["frozen"] == 30 * 10200
    e.cancel(e.b["orders"][oid], "取消剩余")
    assert e.b["cash"] == before and not e.b["frozen"]
    assert e.b["positions"]["AAPL"]["qty"] == 70
    _, check = persisted(e)
    assert check["fills"] == 2 and check["ledger"]["reserved"] == 0


def test_restart_restores_300_shares_and_700_waiting():
    e = account(200000000)
    oid = e.place("AAPL", True, 1000, tif="GTC")["id"]
    tick(e, 1, volume=300000)
    restored, r = persisted(e)
    tick(restored, 1, volume=300000)
    assert r["verified"] and restored.b["fills"] == 1
    p = restored.b["positions"]["AAPL"]
    assert p["qty"] == 300 and p["floor"] > 0
    assert (
        restored.b["orders"][oid]["left"] == 700 and restored.b["frozen"] == 700 * 10200
    )
    tick(restored, 2, volume=700000)
    assert restored.b["positions"]["AAPL"]["qty"] == 1000


def test_net_target_ignores_protective_legs():
    b = dict(
        positions={"AAPL": dict(qty=600, locked=600)},
        orders={
            "one": dict(symbol="AAPL", buy=True, left=200, protective=False),
            "oco": dict(symbol="AAPL", buy=False, left=600, protective=True),
        },
    )
    assert target_delta(b, "AAPL", 1000)["net"] == 200


def test_stop_after_partial_take_and_gap():
    e = account()
    e.place("AAPL", True, 20, kind="bracket", stop=9600, take=10800)
    tick(e, 1)
    tick(e, 2, 10900)
    tick(e, 3, 10900, volume=8000)
    assert e.b["positions"]["AAPL"]["locked"] == 12
    tick(e, 4, 9500)
    tick(e, 5, 8500)
    fills = [v for v in e.events if v["kind"] == "FILL"]
    assert [v["quantity"] for v in fills] == [20, -8, -12]
    assert fills[-1]["price"] <= 8500
    assert not e.b["positions"] and not e.b["orders"]
    _, r = persisted(e)
    assert r["unsettled"] > 0 and r["verified"]


@pytest.mark.parametrize("method", ["average", "fifo"])
def test_lot_accounting_split_dividend_and_settlement(method):
    e = account(costing=method)
    e.place("AAPL", True, 10)
    tick(e, 1)
    e.place("AAPL", True, 10)
    tick(e, 2, 10100)
    p = e.b["positions"]["AAPL"]
    old = p["floor"]
    sim_actions.split(e, "AAPL", 4, "split")
    assert p["qty"] == 80 and p["floor"] == round(old / 4)
    for _ in range(2):
        sim_actions.dividend(e, "AAPL", "0.225", "div", "2026-06-02")
    assert e.b["credit"] == 1800
    tick(e, 3, 2525)
    e.place("AAPL", False, 40)
    tick(e, 4, 2525)
    prices = [v["price"] for v in e.events if v["kind"] == "FILL" and v["quantity"] > 0]
    # 6 bp adverse price movement, rounded away from the investor to whole cents.
    assert prices == [10006, 10107]
    assert p["principal"] == (prices[-1] * 10 if method == "fifo" else sum(prices) * 5)
    e.advance(millis("2026-06-02T14:01Z"))
    sim_actions.pay(e)
    sim_actions.pay(e)
    _, r = persisted(e)
    assert not r["ledger"]["receivable"] and not r["unsettled"]
    assert r["ledger"]["dividends"] == -1800


def test_minute_midbar_is_not_available_for_execution():
    e = account(precision="L2")
    e.place("AAPL", True, 10)
    e.advance(T + 60000)
    sim_runtime.consume(
        e,
        dict(
            symbol="AAPL",
            feed="iex",
            at=T + 60000,
            received=T + 60000,
            price=10000,
            volume=20000,
            key="a",
            bar_start=T,
            mark_only=False,
        ),
    )
    assert not e.b["fills"]
    e.advance(T + 120000)
    sim_runtime.consume(
        e,
        dict(
            symbol="AAPL",
            feed="iex",
            at=T + 120000,
            received=T + 120000,
            price=10000,
            volume=20000,
            key="b",
            bar_start=T + 60000,
            mark_only=False,
        ),
    )
    assert next(v for v in e.events if v["kind"] == "FILL")["precision"] == "L2"


def test_failed_write_rolls_back_order_freeze_and_inbox(monkeypatch):
    e = account()
    persisted(e)
    monkeypatch.setattr("time.time", lambda: T / 1000 + 1)

    def place(db, e, stop, now):
        return e, e.place("AAPL", True, 15)

    with jobs.connect() as db:
        db.execute(
            "CREATE TRIGGER fail_save BEFORE INSERT ON sim_events BEGIN SELECT RAISE(ABORT,'fault'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        sim_store.transact("a", "retry", {}, place)
    with jobs.connect() as db:
        assert not read(sql(db, "SELECT * FROM sim_accounts").fetchone())["frozen"]
        db.execute("DROP TRIGGER fail_save")
    assert sim_store.transact("a", "retry", {}, place)["state"] == "ACCEPTED"


def test_concurrent_cash_requests_are_serialized(monkeypatch):
    e = account()
    persisted(e)
    monkeypatch.setattr("time.time", lambda: T / 1000 + 1)

    def request(n):
        def attempt(db, e, stop, now):
            return e, e.place("AAPL", True, n, kind="limit", limit=10000)

        return sim_store.transact("a", str(n), dict(n=n), attempt)["state"]

    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(request, [600, 500, 300])) == ["RISK_REJECTED"] * 3
        results = list(pool.map(request, [60, 50, 30]))
    assert 1 <= results.count("ACCEPTED") <= 2
    with jobs.connect() as db:
        b = read(sql(db, "SELECT * FROM sim_accounts").fetchone())
        assert reconcile(db, b)["available"] >= 0 and b["frozen"] <= 1000000


def test_isolate_and_retry_after_inference_timeout(monkeypatch):
    e = account()
    persisted(e)
    payload = encode(
        [
            dict(
                symbol="AAPL",
                feed="iex",
                at=T + 5,
                received=T + 5,
                price=10000,
                volume=5000,
                mark_only=False,
                key="ok",
            )
        ]
    )
    with jobs.connect() as db:
        sql(db, "INSERT INTO sim_inbox VALUES(?,?,?)", ("part", "now", payload))
    monkeypatch.setattr("time.time", lambda: T / 1000 + 1)

    def fail(*args):
        raise TimeoutError("inference")

    with monkeypatch.context() as ctx:
        ctx.setattr(sim_runtime, "plan", fail)
        sim_runtime.run_once(True)
    with jobs.connect() as db:
        assert sql(db, "SELECT count(*) n FROM sim_recovery").fetchone()["n"] == 1
    sim_runtime.run_once(True)
    with jobs.connect() as db:
        b = read(sql(db, "SELECT * FROM sim_accounts").fetchone())
        assert b["status"] == "RESTRICTED" and b["watermark"] == "ok"
        assert not sql(db, "SELECT * FROM sim_recovery").fetchone()
        assert not sql(db, "SELECT * FROM sim_faults").fetchone()
