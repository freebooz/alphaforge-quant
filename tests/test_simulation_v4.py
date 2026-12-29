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
    from .runtime_fixture import paper_grant
    with jobs.connect() as db:
        paper_grant(db, "a", monkeypatch)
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
    from .runtime_fixture import paper_grant
    with jobs.connect() as db:
        paper_grant(db, "a", monkeypatch)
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


def test_stop_preempts_pending_add_and_trace_preserves_origin():
    from afq.sim_api import trace

    e = account()
    e.log("DECISION", "AAPL", signal="prediction-1", target=25)
    e.place("AAPL", True, 25, signal="prediction-1")
    tick(e, 1)
    add = e.place("AAPL", True, 10)["id"]
    assert add in e.b["orders"]
    tick(e, 2, 9300)
    assert add not in e.b["orders"]
    assert e.b["fills"] == 1 and e.b["positions"]["AAPL"]["locked"] == 25
    tick(e, 3, 9200)
    assert not e.b["positions"] and e.b["fills"] == 2
    persisted(e)
    result = trace("a", "AAPL", 10000)
    sale = result["fills"][0]
    assert result["decisions"][sale["origin_signal"]]["target"] == 25
    assert result["orders"][sale["order_id"]][-1]["kind"] == "REVIEW"
    assert result["audit"]["verified"]
    assert all(
        sum(v["debit"] - v["credit"] for v in j["entries"]) == 0
        for j in result["journals"]
    )


def test_watchlist_halves_size_and_invalid_factors_or_stale_quotes_veto():
    from afq.sim_decision import assess, confirm
    from afq.policy import VERSION
    from afq.data import HORIZON

    e = account()
    e.b.update(mode="shadow", model="r", version=2, rotation={"weight": 0.5})
    v = dict(
        id="r-a",
        run_id="r",
        symbol="AAPL",
        model_version=2,
        eligible=True,
        executable=False,
        quantity=0,
        horizon=HORIZON,
        close_cents=10000,
        factor_set_version=VERSION,
        factor_values={"momentum": 0.04},
        probability=0.66,
        expected_return=0.04,
        target_weight=0.08,
        as_of="2026-06-01T14:50Z",
        recorded_at="2026-06-01T14:55Z",
        expires_at="2026-06-01T16:00Z",
    )

    def decide(**overrides):
        return assess(e, dict(v, **overrides), {"monthly": True}, "sid", ["AAPL"], "")

    valid = decide()
    assert valid["approved"] and valid["delta"] == 40
    for invalid in [
        dict(factor_set_version="stale"),
        dict(factor_complete=False),
        dict(factor_values={}),
        dict(model_version=1),
        dict(horizon=1),
        dict(expected_return=0.00001),
        dict(probability=None),
    ]:
        assert not decide(**invalid)["approved"]
    e.b["rotation"]["weight"] = 1
    with pytest.raises(ValueError, match="已失效"):
        confirm(e, valid)
    assert decide()["delta"] == 80
    e.advance(T + 16000)
    assert not decide()["approved"]
    assert not e.b["orders"] and not e.b["frozen"]


def test_failed_feedback_write_does_not_block_account_and_retry_is_unique(monkeypatch):
    e = account()
    e.log("HALT", "AAPL", reason="暂停交易")
    persisted(e)
    monkeypatch.setattr("time.time", lambda: T / 1000 + 1)
    with jobs.connect() as db:
        db.execute(
            "CREATE TRIGGER fail_outbox BEFORE INSERT ON profit_feedback BEGIN SELECT RAISE(ABORT,'fault'); END"
        )
    sim_runtime.run_once(True)
    with jobs.connect() as db:
        b = read(sql(db, "SELECT * FROM sim_accounts").fetchone())
        assert b["checked"] == T + 1000
        assert (
            sql(db, "SELECT published FROM sim_outbox").fetchone()["published"] is None
        )
        db.execute("DROP TRIGGER fail_outbox")
    sim_runtime.run_once()
    sim_runtime.run_once()
    with jobs.connect() as db:
        assert sql(db, "SELECT count(*) n FROM profit_feedback").fetchone()["n"] == 1
        assert (
            sql(
                db, "SELECT count(*) n FROM sim_outbox WHERE published IS NULL"
            ).fetchone()["n"]
            == 0
        )


def test_real_worker_process_exit_during_second_fill(tmp_path):
    import os
    import sys
    import subprocess

    code = """
import os, runpy
from afq import jobs
from afq.sim_store import save,read,sql
from afq.sim_engine import Engine
f=runpy.run_path('tests/test_simulation_v4.py')
e=f['account'](200000000)
e.place('AAPL',True,1000,tif='GTC')
f['tick'](e,1,volume=300000)
with jobs.connect() as db:
    save(db,e)
with jobs.connect() as db:
    row=sql(db,'SELECT * FROM sim_accounts').fetchone()
    engine=Engine(read(row))
    f['tick'](engine,2,volume=700000)
    save(db,engine,row['revision'])
    os._exit(17)
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "AFQ_DATA_DIR": str(tmp_path)},
        timeout=45,
    )
    assert result.returncode == 17
    with jobs.connect() as db:
        row = sql(db, "SELECT * FROM sim_accounts").fetchone()
        e = Engine(read(row))
        assert reconcile(db, e.b)["fills"] == 1
        assert e.b["positions"]["AAPL"]["qty"] == 300
        assert next(iter(e.b["orders"].values()))["left"] == 700
        tick(e, 1, volume=300000)
        tick(e, 2, volume=700000)
        save(db, e, row["revision"])
        assert reconcile(db, e.b)["fills"] == 2 and e.b["fees"] == 100
        assert not e.b["orders"] and not e.b["frozen"]


@pytest.mark.parametrize("kind", ["delisting", "name_changes", "forward_splits"])
def test_effective_actions_identity_and_quarantine(kind):
    e = account()
    e.place("AAPL", True, 20)
    tick(e, 1)
    before = e.b["positions"]["AAPL"]["basis"]
    e.b["identities"] = {"AAPL": "old"}
    with jobs.connect() as db:
        row = dict(
            symbol="AAPL",
            effective_date="2026-06-02",
            id="v1",
            action_type=kind,
            old_rate=1,
            new_rate=2,
            new_symbol="NEW",
            cusip="other" if kind == "forward_splits" else "old",
        )
        sim_actions.index(db, [row, row], "2026-06-01T14:00:00Z")
        sim_actions.apply(db, e)
        assert e.b["positions"]["AAPL"]["qty"] == 20 and not e.b.get("suspended")
        e.advance(millis("2026-06-02T13:05Z"))
        sim_actions.apply(db, e)
        sim_actions.apply(db, e)
        assert "AAPL" in e.b["suspended"]
        if kind == "name_changes":
            assert e.b["positions"]["NEW"]["basis"] == before
            assert "AAPL" not in e.b["positions"]
        else:
            assert e.b["status"] == "RESTRICTED"
            assert e.b["positions"]["AAPL"]["basis"] == before
        save(db, e)
        assert reconcile(db, e.b)["verified"]


def test_shadow_session_rejected_model_never_enters_formal_and_outcome_is_delayed(
    monkeypatch,
):
    from afq import forward
    from afq.data import HORIZON
    from afq.policy import VERSION
    from afq.sim_api import trace

    run = "f" * 32
    pid = run + "-2026-05-29-AAPL-forward"
    now = millis("2026-05-29T20:15Z")
    monkeypatch.setattr("time.time", lambda: now / 1000)
    monkeypatch.setenv("AFQ_PUSH", "1")
    monkeypatch.setattr(sim_runtime.vendors, "allowed", lambda: {"alpaca"})
    monkeypatch.setattr(
        sim_runtime.center, "config", lambda db: dict(enabled=True, watch=[])
    )
    e = new_book(
        "a",
        "隔离影子",
        "shadow",
        10000000,
        now,
        model=run,
        version=1,
        strategy="ensemble",
        watch=["AAPL"],
    )
    signal = dict(
        id=pid,
        run_id=run,
        model_version=1,
        decision="2026-05-29",
        symbol="AAPL",
        expected_return=0.04,
        target_weight=0.05,
        quantity=0,
        executable=False,
        eligible=True,
        close_cents=10000,
        factor_set_version=VERSION,
        factor_values={"momentum": 0.04},
        probability=0.62,
        horizon=HORIZON,
        as_of="2026-05-29T20:05Z",
        recorded_at="2026-05-29T20:10Z",
        expires_at="2026-06-01T13:30Z",
    )
    with jobs.connect() as db:
        sql(
            db,
            "INSERT INTO model_registry VALUES(?,?,?,?)",
            (run, "rejected", 1, "isolated"),
        )
        assert sim_store.admission(db, dict(e.b, mode="auto"))
        assert sim_store.admission(db, e.b)
        from afq import trials
        from afq.validation_protocol import specification
        from afq.data import digest
        sha = digest(run.encode())
        sql(db, "UPDATE model_registry SET state='shadow',version=2 WHERE run_id=?", (run,))
        sql(db, "INSERT INTO run_seals VALUES(?,?,?)", (run,sha,"2026-05-28"))
        trials.reserve(db,run,"2026-05-28","2026-05-28T21:00Z",
                       binding=dict(run=run,version=2,seal=sha,specification=digest(encode(specification()).encode())))
        e.b["version"] = signal["model_version"] = 2
        day = dict(
            model_version=2,
            qualified=True,
            timely=True,
            prospective=True,
            monthly=True,
            stop_version=0,
            signals=[signal],
        )
        sql(
            db,
            "INSERT INTO paper_days VALUES(?,?,?,?)",
            (run, "2026-05-29", "snapshot", encode(day)),
        )
        stop = forward.stop_status(db)
        sim_runtime.plan(db, e, ["AAPL"], stop)
        assert not e.b["orders"]
        e.restrict("NORMAL", "")
        sim_runtime.plan(db, e, ["AAPL"], stop)
        sim_runtime.plan(db, e, ["AAPL"], stop)
        assert len(e.b["orders"]) == 1 and e.b["frozen"] > 0 and not e.b["fills"]
        save(db, e)
        feed = [
            dict(
                T="q",
                S="AAPL",
                t="2026-06-01T13:30:01Z",
                bp=99.98,
                ap=100.02,
                bs=20,
                **{"as": 20},
            ),
            dict(T="t", S="AAPL", t="2026-06-01T13:30:02Z", p=100, s=50000, x="V", i=1),
        ]
        sim_runtime.ingest(db, feed, "q1", "2026-06-01T13:30:03Z", "iex")
        outcome = dict(
            observed_return=0.012,
            entry="2026-06-01",
            exit="2026-06-29",
            ready_at="2026-06-29T20:15Z",
        )
        sql(db, "INSERT INTO paper_actuals VALUES(?,?,?)", (pid, run, encode(outcome)))
    now = millis("2026-06-01T13:30:04Z")
    sim_runtime.run_once(True)
    t = trace("a", "AAPL", 1000)
    assert t["fills"][0]["quantity"] == 50 and t["audit"]["verified"]
    assert t["decisions"][pid]["signal"]["context"]["snapshot"] == "snapshot"
    assert not any(x["kind"] == "OUTCOME" for x in t["events"])
    now = millis("2026-06-29T20:16Z")
    sim_runtime.run_once(True)
    sim_runtime.run_once(True)
    t = trace("a", "AAPL", 1000)
    assert len(t["related"][pid]) == 1 and t["related"][pid][0]["actual"] == 0.012
    with jobs.connect() as db:
        assert (
            sql(db, "SELECT state FROM model_registry").fetchone()["state"]
            == "shadow"
        )
        assert (
            sql(
                db,
                "SELECT count(*) n FROM sim_feedback WHERE destination='AI模型训练中心'",
            ).fetchone()["n"]
            == 1
        )


def test_corrupt_feed_quarantined_without_starving_protective_exits(monkeypatch):
    e = account()
    e.place("AAPL", True, 10)
    tick(e, 1)
    e.place("AAPL", True, 2)
    persisted(e)
    from .runtime_fixture import paper_grant
    with jobs.connect() as db:
        paper_grant(db, "a", monkeypatch)
    monkeypatch.setattr("time.time", lambda: T / 1000 + 4)
    items = [
        dict(
            T="q",
            S="AAPL",
            t="2026-06-01T15:00:01Z",
            bp=89.98,
            ap=90.02,
            bs=10,
            **{"as": 10},
        ),
        dict(T="t", S="AAPL", t="2026-06-01T15:00:02Z", p=90, s=50000, x="V", i=99),
    ]
    with jobs.connect() as db:
        sql(
            db,
            "INSERT INTO sim_inbox VALUES(?,?,?)",
            ("broken", "2026-06-01T15:00:00Z", "["),
        )
        sim_runtime.ingest(db, items, "good", "2026-06-01T15:00:03Z", "iex")
    sim_runtime.run_once(True)
    with jobs.connect() as db:
        b = read(sql(db, "SELECT * FROM sim_accounts").fetchone())
        assert b["status"] == "RESTRICTED" and not b["frozen"]
        assert b["positions"]["AAPL"]["locked"] == 10
        assert (
            sql(db, "SELECT payload FROM sim_invalid_batches").fetchone()["payload"]
            == "["
        )
        assert not sql(db, "SELECT * FROM sim_inbox").fetchone()
        # Both valid events arrived in the same processed batch. The stop was only
        # submitted at the processing clock, so the second print cannot fill it.
        assert reconcile(db, b)["fills"] == 1
        sim_runtime.ingest(
            db,
            [
                dict(items[0], t="2026-06-01T15:00:05Z"),
                dict(items[1], i=100, t="2026-06-01T15:00:06Z"),
            ],
            "next",
            "2026-06-01T15:00:07Z",
            "iex",
        )
    monkeypatch.setattr("time.time", lambda: T / 1000 + 8)
    sim_runtime.run_once()
    with jobs.connect() as db:
        b = read(sql(db, "SELECT * FROM sim_accounts").fetchone())
        assert reconcile(db, b)["fills"] == 2 and not b["positions"] and not b["orders"]
