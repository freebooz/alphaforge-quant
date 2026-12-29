"""Synthetic failure cases use fixed clocks and temporary ledgers only."""

import time
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from afq import jobs, forward, sim_runtime, sim_api
from afq.sim_store import guard, save, read, reconcile, sql
from afq.sim_engine import new_book, verify, millis, calendar, is_open, totals

T = millis("2026-06-01T15:00:00Z")


def book():
    e = new_book("a", "测试", "manual", 10_000_000, T, watch=["AAPL", "MSFT"])
    e.restrict("NORMAL", "")
    tick(e, 0)
    return e


def tick(e, ms, price=10000, volume=100000, **kw):
    now = T + ms
    e.advance(max(e.b["clock"], now))
    e.tick(
        dict(
            symbol="AAPL",
            key=str(ms),
            feed="iex",
            at=now,
            received=now,
            price=price,
            volume=volume,
            **kw,
        )
    )


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    jobs.migrate()
    return tmp_path


@pytest.mark.parametrize(
    "name,value",
    [
        ("TRADING_MODE", "live"),
        ("LIVE_TRADING_ENABLED", "true"),
        ("TRADING_ALLOW_SHORT", "true"),
        ("TRADING_REQUIRE_RISK_CHECK", "false"),
        ("ALPACA_TRADING_BASE_URL", "https://api.alpaca.markets"),
        ("ALPACA_TRADING_BASE_URL", "https://paper-api.alpaca.markets.evil.example"),
    ],
)
def test_unsafe_config(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        guard()


def test_clock_and_same_event_capacity():
    e = book()
    for i in range(2):
        assert e.place("AAPL", True, 10)["state"] == "ACCEPTED"
    tick(e, 0)
    assert not e.b["fills"]
    tick(e, 2, volume=15000)
    assert e.b["positions"]["AAPL"]["qty"] == 15
    assert e.b["frozen"] == 5 * 10200
    tick(e, 2, volume=15000)
    tick(e, 1)
    assert e.b["fills"] == 2
    e.cancel(next(iter(e.b["orders"].values())), "撤销")
    assert not e.b["frozen"]
    assert verify(e.b)["pnl"] == -totals(e.b)["cost"]
    e.advance(T + 16000)
    assert e.place("AAPL", True, 1)["state"] == "RISK_REJECTED"
    assert is_open(T) and not is_open(millis("2026-07-03T15:00Z"))
    assert not is_open(millis("2026-11-27T18:00Z"))
    assert calendar("2026-12-25")[0][0] == "2026-12-28"


def test_limit_fok_ioc_and_order_transitions():
    e = book()
    for tif in ("IOC", "FOK"):
        e.place("AAPL", True, 10, tif=tif, kind="limit", limit=10020)
    tick(e, 1, volume=5000)
    assert not e.b["orders"] and e.b["positions"]["AAPL"]["qty"] == 5
    e.place("AAPL", True, 2, kind="limit", limit=9990)
    tick(e, 2, 9990)
    assert not e.b["fills"] > 1
    tick(e, 3, 9970)
    assert [r for r in e.events if r["kind"] == "FILL"][-1]["price"] <= 9990
    e.place("AAPL", False, 2, kind="limit", limit=10500)
    tick(e, 4, 10500)
    assert e.b["positions"]["AAPL"]["locked"] == 2
    assert e.place("AAPL", False, 6)["state"] == "RISK_REJECTED"
    e.advance(millis("2026-06-01T20:01Z"))
    assert not e.b["orders"] and verify(e.b)["available"] == e.b["cash"]
    assert e.place("AAPL", True, 1)["state"] == "RISK_REJECTED"
    with pytest.raises(ValueError):
        e.transition({"state": "FILLED"}, "ACCEPTED")


def test_gap_protection_and_settlement():
    e = book()
    e.place("AAPL", True, 20)
    tick(e, 1)
    cost = e.b["positions"]["AAPL"]["basis"]
    tick(e, 2, 9300)
    assert e.b["fills"] == 1 and next(iter(e.b["orders"].values()))["protective"]
    tick(e, 3, 9000, 10000)
    assert verify(e.b)["unsettled"] > 0 and e.b["positions"]["AAPL"]["qty"] == 10
    tick(e, 4, 8950)
    assert not e.b["positions"]
    check = verify(e.b)
    assert check["pnl"] == check["unsettled"] - cost == e.b["realized"]
    assert [r for r in e.events if r["kind"] == "FILL"][-1]["price"] < 8950
    e.advance(millis("2026-06-02T14:00Z"))
    assert verify(e.b)["available"] == e.b["cash"] and not e.b["due"]
    assert e.b["closed"] == 1


def test_linked_partial_and_stop_limit():
    e = book()
    e.place("AAPL", True, 20, kind="bracket", stop=9600, take=10800)
    tick(e, 1, volume=8000)
    assert e.b["positions"]["AAPL"]["locked"] == 8
    tick(e, 2)
    assert e.b["positions"]["AAPL"]["locked"] == 20
    tick(e, 3, 10900)
    tick(e, 4, 10900, 9000)
    assert e.b["positions"]["AAPL"]["qty"] == 11
    tick(e, 5, 10900)
    assert not e.b["positions"] and not e.b["orders"]
    verify(e.b)
    e = book()
    e.place("AAPL", True, 10)
    tick(e, 1)
    e.place("AAPL", False, 10, kind="stop_limit", stop=9700, limit=9650)
    tick(e, 2, 9500)
    tick(e, 3, 9400)
    assert e.b["positions"]["AAPL"]["qty"] == 10 and any(
        r["kind"] == "WAIT" for r in e.events
    )
    tick(e, 4, 9800)
    assert not e.b["positions"]


def test_stale_halt_limits_and_no_overspend():
    e = book()
    assert e.place("AAPL", True, 100000)["state"] == "RISK_REJECTED"
    assert e.place("AAPL", True, 80)["state"] == "ACCEPTED"
    assert e.place("AAPL", True, 25)["state"] == "RISK_REJECTED"
    tick(e, 1)
    tick(e, 2, 10600)
    floor = e.b["positions"]["AAPL"]["floor"]
    tick(e, 3, 10200)
    assert e.b["positions"]["AAPL"]["floor"] >= floor
    tick(e, 4, halted=True)
    tick(e, 5, 1000)
    assert e.b["positions"]["AAPL"]["mark"] == 10200
    assert e.place("AAPL", True, 1)["state"] == "RISK_REJECTED"
    e.b["peak"] = 12000000
    e.risk()
    assert e.b["status"] == "REDUCE_ONLY"


def test_persistence_and_global_kill(database):
    e = book()
    e.place("AAPL", True, 20)
    tick(e, 1, volume=6000)
    with jobs.connect() as db:
        save(db, e)
    jobs.migrate()
    forward.emergency(0, "freeze", "故障验证", "risk")
    with jobs.connect() as db:
        b = read(sql(db, "select * from sim_accounts").fetchone())
        assert reconcile(db, b)["verified"] and b["status"] == "EMERGENCY_STOP"
        assert b["positions"]["AAPL"]["qty"] == 6 and not b["frozen"]
        sql(db, "update sim_events set body='{}' where seq=1")
    forward.emergency(1, "resume", "检查完毕", "risk")
    with jobs.connect() as db:
        assert (
            read(sql(db, "select * from sim_accounts").fetchone())["status"]
            == "EMERGENCY_STOP"
        )
        with pytest.raises((KeyError, ValueError)):
            reconcile(db, b)


def test_api_idempotency_and_account_isolation(database):
    app = FastAPI()
    app.include_router(sim_api.router)
    client = TestClient(app)

    def send(path, data, key):
        return client.post(
            "/simulation/accounts" + path, json=data, headers={"Idempotency-Key": key}
        )

    body = {"name": "A", "capital": 1000}
    assert send("", dict(body, live=True), "bad").status_code == 422
    assert (
        send("", dict(body, mode="auto", model="f" * 32), "unknown").status_code == 409
    )
    a = send("", body, "a").json()["id"]
    b = send("", body, "b").json()["id"]
    assert send("", body, "a").json()["id"] == a
    assert send("", dict(body, capital=2000), "a").status_code == 409
    path = "/" + a + "/action"
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(
            pool.map(
                lambda _: send(path, dict(action="deposit", amount=20), "credit"),
                range(4),
            )
        )
    assert all(r.status_code == 200 for r in responses)

    def balance(uid):
        return client.get("/simulation/accounts/" + uid).json()["metrics"]["nav"]

    assert balance(a) == 102000 and balance(b) == 100000
    assert send(path, dict(action="withdraw", amount=2000), "draw").status_code == 409
    assert (
        send("/" + a + "/orders", dict(symbol="AAPL", buy=True, qty=1), "ord").json()[
            "state"
        ]
        == "RISK_REJECTED"
    )


def test_real_ingest_path_in_isolation(database, monkeypatch):
    e = book()
    e.place("AAPL", True, 10)
    with jobs.connect() as db:
        save(db, e)
        from .runtime_fixture import paper_grant
        paper_grant(db, "a", monkeypatch)
        items = [
            dict(
                T="q",
                S="AAPL",
                t="2026-06-01T15:00:01Z",
                bp=99.98,
                ap=100.02,
                bs=10,
                **{"as": 10},
            ),
            dict(T="t", S="AAPL", t="2026-06-01T15:00:02Z", p=100, s=5000, x="V", i=1),
        ]
        for key in ["first", "second"]:
            sim_runtime.ingest(db, items, key, "2026-06-01T15:00:03Z", "iex")
        sim_runtime.ingest(db, items, "third", "2026-06-01T15:00:03Z", "delayed_sip")
    monkeypatch.setattr(time, "time", lambda: T / 1000 + 4)
    monkeypatch.setenv("AFQ_PUSH", "1")
    monkeypatch.setattr(sim_runtime.vendors, "allowed", lambda: {"alpaca"})
    monkeypatch.setattr(
        sim_runtime.center, "config", lambda db: dict(enabled=True, watch=[])
    )
    sim_runtime.run_once(True)
    sim_runtime.run_once()
    with jobs.connect() as db:
        b = read(sql(db, "select * from sim_accounts").fetchone())
        assert b["positions"]["AAPL"]["qty"] == 5
        assert (
            b["quotes"]["AAPL"]["sip_size"] == 5000
            and b["quotes"]["AAPL"]["feed"] == "iex"
        )
        assert reconcile(db, b)["fills"] == 1
        monkeypatch.setenv("AFQ_PUSH_LIMIT", "1")
        monkeypatch.setenv("AFQ_PUSH", "1")
        monkeypatch.setattr(sim_runtime.vendors, "allowed", lambda: {"alpaca"})
        assert sim_runtime.coverage(db, dict(enabled=True, watch=["META"]))[
            "selected"
        ] == ["AAPL"]


def test_broker_timeout_is_query_only_and_never_posts_twice(database, monkeypatch):
    from afq import sim_broker

    account = "22783c81-4837-4241-a11b-cf8e42620cb2"
    monkeypatch.setenv("AFQ_PAPER_COMPARE_ACCOUNT", "a")
    monkeypatch.setenv("ALPACA_PAPER_ACCOUNT_ID", account)
    monkeypatch.setenv("ALPACA_PAPER_KEY", "dummy")
    monkeypatch.setenv("ALPACA_PAPER_SECRET", "dummy")
    monkeypatch.setattr(time, "time", lambda: T / 1000)
    calls = []

    def fake(method, path, **args):
        calls.append((method, path))
        if path == "account":
            return dict(
                id=account,
                status="ACTIVE",
                currency="USD",
                multiplier="1",
                account_blocked=False,
                trading_blocked=False,
                shorting_enabled=False,
                cash="100000",
            )
        if method == "POST":
            raise TimeoutError()
        if path == "orders:by_client_order_id":
            return dict(
                client_order_id="a-1",
                symbol="AAPL",
                side="buy",
                qty="2",
                filled_qty="2",
                filled_avg_price="99.00",
                status="filled",
                id=account,
            )
        return []

    monkeypatch.setattr(sim_broker, "api", fake)
    e = book()
    e.place("AAPL", True, 2, kind="limit", limit=9999)
    with jobs.connect() as db:
        save(db, e)
        from .runtime_fixture import paper_grant
        paper_grant(db, "a", monkeypatch)
    with pytest.raises(TimeoutError):
        sim_broker.run_once()
    sim_broker.run_once()
    sim_broker.run_once()
    assert (
        calls.count(("POST", "orders")) == 1
        and ("GET", "orders:by_client_order_id") in calls
    )
    with jobs.connect() as db:
        assert sql(db, "select status from sim_broker").fetchone()["status"] == "filled"
        assert read(sql(db, "select * from sim_accounts").fetchone())["fills"] == 0


def test_isolate_corrupt_account(database, monkeypatch):
    with jobs.connect() as db:
        save(db, book())
        save(db, new_book("b", "B", "manual", 100000, T))
        sql(db, "update sim_accounts set checksum='bad' where id='a'")
    monkeypatch.setattr(time, "time", lambda: T / 1000 + 2)
    sim_runtime.run_once(True)
    with jobs.connect() as db:
        assert sql(db, "select account from sim_faults").fetchone()["account"] == "a"
        assert (
            read(sql(db, "select * from sim_accounts where id='b'").fetchone())[
                "checked"
            ]
            == T + 2000
        )


def test_auto_admission_downgrade_and_signal_expiry(database,monkeypatch):
    monkeypatch.setenv("AFQ_VALIDATION_MIN_EXCESS_BP","25")
    from afq import sim_store
    from afq.policy import VERSION
    from afq.data import HORIZON
    from afq.strategy_rules import encode

    run = "a" * 32
    now = millis("2026-06-01T20:15Z")
    e = new_book(
        "a", "A", "auto", 10000000, now, model=run, version=1, strategy="ensemble"
    )
    e.restrict("NORMAL", "")
    with jobs.connect() as db:
        sql(
            db,
            "insert into model_registry values(?,?,?,?)",
            (run, "rejected", 1, "test"),
        )
        assert sim_store.admission(db, e.b)
        sql(db, "update model_registry set state='paper'")
        from .validation_fixture import sealed_approval
        assert sim_store.admission(db, e.b)
        e.b["watch"] = ["AAPL", "SPY"]
        sealed_approval(db, run, 1, e.b["watch"])
        sql(
            db,
            "insert into paper_accounts values(?,?,?)",
            (run, 1, encode(dict(ledger=dict(frozen_reason="")))),
        )
        day = dict(
            prospective=True,
            timely=True,
            model_version=1,
            stop_version=0,
            monthly=True,
            reason="测试",
            signals=[
                dict(
                    id="p",
                    run_id=run,
                    model_version=1,
                    horizon=HORIZON,
                    factor_set_version=VERSION,
                    factor_values={"momentum":0.08},
                    probability=0.65,
                    symbol="AAPL",
                    quantity=100,
                    executable=True,
                    eligible=True,
                    target_weight=0.05,
                    expected_return=0.05,
                    close_cents=10000,
                    as_of="2026-06-01T20:05Z",
                    recorded_at="2026-06-01T20:10Z",
                    expires_at="2026-06-02T13:30Z",
                )
            ],
        )
        sql(
            db,
            "insert into paper_days values(?,?,?,?)",
            (run, "2026-06-01", "sid", encode(day)),
        )
        stop = forward.stop_status(db)
        for _ in range(2):
            sim_runtime.plan(db, e, ["AAPL"], stop)
        assert len(e.b["orders"]) == 1
        save(db, e)
        sql(
            db,
            "insert into profit_watch values(?,?,?,?,?)",
            (run, "2026-06-01", "SUSPENDED", "{}", "now"),
        )
        row = sql(db, "select * from sim_accounts").fetchone()
        current = sim_store.cycle(db, row, stop, now + 1000, audit=True)
        assert not current.b["orders"] and current.b["status"] == "RESTRICTED"
        current.b["last_decision"] = ""
        current.advance(millis("2026-06-02T13:31Z"))
        sim_runtime.plan(db, current, ["AAPL"], stop)
        assert current.events[-1]["kind"] == "WAIT"
