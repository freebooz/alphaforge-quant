import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from afq import data, forward, jobs, sim_runtime, sim_store, strategy_api
from afq.jobs import sql
from afq.policy import FORWARD_MIN
from afq.sim_engine import millis, new_book
from afq.strategy_rotation import compare, enroll
from afq.strategy_rules import encode

BASE = "a" * 32
CHILD = "b" * 32
UID = "c" * 32
DATE = "2025-01-02"
START = millis(DATE + "T20:10Z")
AXIS = ["AAPL", "SPY"]


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("AFQ_VALIDATION_MIN_EXCESS_BP","25")
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    jobs.migrate()
    with jobs.connect() as db:
        e = new_book(
            UID,
            "isolated",
            "auto",
            10000000,
            START,
            model=BASE,
            version=3,
            strategy="ensemble",
            watch=AXIS,
        )
        e.restrict("NORMAL", "")
        for run in (BASE, CHILD):
            sql(
                db,
                "insert into model_registry values(?,?,?,?)",
                (run, "paper", 3, "test"),
            )
            body = dict(axis=AXIS, ledger=dict(frozen_reason=""), max_drawdown=0.01)
            sql(db, "insert into paper_accounts values(?,?,?)", (run, 1, encode(body)))
            from .validation_fixture import sealed_approval
            sealed_approval(db, run, 3, AXIS)
            sql(
                db,
                "insert into profit_watch values(?,?,?,?,?)",
                (run, DATE, "NORMAL", "{}", DATE),
            )
        sim_store.save(db, e)
        yield db, e, forward.stop_status(db)


def row(db):
    return sql(db, "select * from sim_accounts where id=?", (UID,)).fetchone()


def history(db, stop, problem=""):
    dates = [str(x.date()) for x in data.sessions(DATE, "2026-03-01").index][
        1 : FORWARD_MIN + 1
    ]
    for j, day in enumerate(dates):
        for run in (BASE, CHILD):
            rec = dict(
                day=day,
                model_state="paper",
                model_version=3,
                stop_version=stop["version"],
                prospective=True,
                timely=True,
                archive=False,
                reconciled=True,
                max_drawdown=0.01,
                daily_return=0.001 if run == CHILD else 0.0001,
                events=[dict(quantity=1)] if j % 7 == 0 else [],
            )
            sid = "snapshot-" + day
            if j == 5:
                if problem == "gap" and run == BASE:
                    continue
                if run == CHILD:
                    if problem == "calendar":
                        sid = "different"
                    elif problem and problem != "gap":
                        rec[problem] = dict(
                            archive=True,
                            model_version=4,
                            stop_version=88,
                            reconciled=False,
                            timely=False,
                        )[problem]
            sql(
                db,
                "insert into paper_days values(?,?,?,?)",
                (run, day, sid, encode(rec)),
            )
    return millis(dates[-1] + "T21:30Z")


def start(db, e, stop):
    enroll(db, e, stop, BASE, CHILD, 3)
    sim_store.save(db, e, 1)


@pytest.mark.parametrize(
    "problem",
    [
        "archive",
        "model_version",
        "stop_version",
        "reconciled",
        "timely",
        "calendar",
        "gap",
    ],
)
def test_rotation_requires_exact_pairs(ledger, problem):
    db, e, stop = ledger
    start(db, e, stop)
    at = history(db, stop, problem)
    checked = sim_store.cycle(db, row(db), stop, at)
    assert checked.b["model"] == BASE
    assert checked.b["rotation"]["state"] == (
        "observing" if problem == "gap" else "rejected"
    )


@pytest.mark.parametrize("safe", [True, False])
def test_upgrade_then_rollback_or_suspend_without_replaying(ledger, safe):
    db, e, stop = ledger
    e.b["awaiting"] = {"historical-id": "AAPL"}
    start(db, e, stop)
    at = history(db, stop)
    promoted = sim_store.cycle(db, row(db), stop, at, audit=True)
    b = promoted.b
    assert b["rotation"]["state"] == "promoted" and b["model"] == CHILD
    assert b["old_predictions"]["historical-id"] == BASE
    assert not b["orders"] and not b["signals"]
    sim_store.save(db, promoted, 2)
    sql(db, "update model_registry set state='quarantined' where run_id=?", (CHILD,))
    if not safe:
        sql(db, "insert into profit_watch values(?,?,?,?,?)", (BASE, "2025-01-03", "SUSPENDED", "{}", DATE))
    engine = sim_store.cycle(db, row(db), stop, at + 5, audit=True)
    book = engine.b
    assert book["model"] == (BASE if safe else CHILD)
    assert book["status"] == ("NORMAL" if safe else "RESTRICTED")
    assert book["rotation"]["state"] == ("rolled_back" if safe else "suspended")
    assert book["old_predictions"]["historical-id"] == BASE
    sim_runtime.plan(db, engine, ["AAPL"], stop)
    assert not book["orders"] and not book["signals"] and book["cash"] == 10000000
    sim_store.save(db, engine, 3)
    assert sim_store.reconcile(db, book)["verified"]
    assert (
        sql(
            db, "select count(*) as n from profit_feedback where center='交易策略中心'"
        ).fetchone()["n"]
        == 1
    )


def test_global_stop_and_approval_veto(ledger):
    db, e, stop = ledger
    with pytest.raises(ValueError):
        enroll(db, e, dict(stop, frozen=1), BASE, CHILD, 3)
    with pytest.raises(ValueError):
        enroll(db, e, stop, BASE, CHILD, 4)
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        sql(db, "update forward_verdicts set evidence=? where run_id=?",
            (json.dumps({"passed": False}), CHILD))
    sql(db, "update model_registry set state='rejected' where run_id=?", (CHILD,))
    with pytest.raises(ValueError):
        enroll(db, e, stop, BASE, CHILD, 3)


def test_registration_idempotent_and_no_backtest_promotion(ledger):
    db, e, stop = ledger
    db.commit()
    app = FastAPI()
    app.include_router(strategy_api.router)
    client = TestClient(app)
    url = "/strategies/rotation"
    assert client.get(url).json()["accounts"][0]["candidates"] == [
        {"run": CHILD, "version": 3}
    ]
    headers = {"Idempotency-Key": "pair-1"}
    body = {"incumbent": BASE, "candidate": CHILD, "version": 3}
    assert (
        client.post(
            url + "/" + UID, json=dict(body, passed=True), headers=headers
        ).status_code
        == 422
    )
    a = client.post(url + "/" + UID, json=body, headers=headers)
    assert a.status_code == 200, a.text
    b = client.post(url + "/" + UID, json=body, headers=headers)
    assert a.json() == b.json() and a.json()["state"] == "observing"
    assert sim_store.read(row(db))["model"] == BASE


def test_nonpositive_increment_and_insufficient_fills():
    base = [dict(daily_return=0.0002, events=[dict(quantity=3)])] * FORWARD_MIN
    assert not compare(base, base, 1)["passed"]
    with pytest.raises(ValueError):
        compare(base, [dict(daily_return=0.01, events=[])] * FORWARD_MIN, 1)


def test_watchlist_reduces_allocations_and_eliminates_candidate(ledger):
    db, e, stop = ledger
    start(db, e, stop)
    sql(db, "insert into profit_watch values(?,?,?,?,?)", (BASE, "2025-01-03", "WATCHLIST", "{}", DATE))
    current = sim_store.cycle(db, row(db), stop, START + 500, audit=True)
    assert current.b["rotation"]["weight"] == 0.5
    assert current.b["rotation"]["state"] == "rejected"
    assert current.b["model"] == BASE
    sim_store.save(db, current, 2)
    assert sim_store.reconcile(db, current.b)["verified"]


@pytest.mark.parametrize("protect", [False, True])
def test_rollback_keeps_positions_and_only_protective_orders(ledger, protect, monkeypatch):
    db, e, stop = ledger
    start(db, e, stop)
    promoted = sim_store.cycle(db, row(db), stop, history(db, stop), audit=True)
    from afq.sim_engine import calendar
    from .runtime_fixture import paper_grant
    # Promotion invalidates the old binding. Issue a fresh, account-scoped grant.
    sim_store.save(db, promoted, 2)
    paper_grant(db, UID, monkeypatch)
    promoted = sim_store.cycle(db, row(db), stop, promoted.b["clock"], audit=True)

    at = calendar(promoted.b["day"])[1][1] + 5000
    for n, price in enumerate([10000, 10000, 9300 if protect else 10000]):
        promoted.advance(at + n)
        promoted.tick(
            dict(
                symbol="AAPL",
                key=str(n),
                feed="iex",
                at=at + n,
                received=at + n,
                price=price,
                volume=100000,
            )
        )
        if not n:
            assert promoted.place("AAPL", True, 10)["state"] == "ACCEPTED"
    if not protect:
        assert promoted.place("AAPL", True, 2)["state"] == "ACCEPTED"
    assert len(promoted.b["orders"]) == 1
    original_cash = promoted.b["cash"]
    sim_store.save(db, promoted, 3)
    sql(db, "update model_registry set state='quarantined' where run_id=?", (CHILD,))
    engine = sim_store.cycle(db, row(db), stop, at + 5, audit=True)
    book = engine.b
    assert book["model"] == BASE and book["positions"]["AAPL"]["qty"] == 10
    assert book["cash"] == original_cash and book["fills"] == 1
    assert len(book["orders"]) == int(protect)
    assert all(o["protective"] for o in book["orders"].values())
    sim_runtime.plan(db, engine, ["AAPL"], stop)
    sim_store.save(db, engine, 4)
    assert sim_store.reconcile(db, book)["verified"]
    assert book["fills"] == 1 and not book["frozen"]
