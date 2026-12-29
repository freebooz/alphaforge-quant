"""Disposable books only. Reseal mutations so a checksum cannot hide a missing invariant."""

import json
import time

import pytest

from afq import sim_actions, sim_runtime, sim_store, trading_control
from afq.data import digest
from afq.sim_engine import millis, new_book
from tests.test_autonomous_evaluation import _account, _tick, assess, db  # noqa: F401


def _sale(method):
    e = _account()
    e.b["costing"] = method
    assert e.place("AAPL", False, 7)["state"] == "ACCEPTED"
    _tick(e, 3, 10020)
    return e


def _reseal(db, b):
    body = json.dumps(b)
    db.execute("UPDATE sim_accounts SET body=?,checksum=? WHERE id=?", (body, digest(body.encode()), b["id"]))


def _offset(db, b):
    p = b["positions"]["AAPL"]
    p["lots"][0]["fees"] += 1
    p["basis"] += 1
    b["realized"] += 1
    _reseal(db, b)


@pytest.mark.parametrize("method,basis,realized", [("average", 130143, -86), ("fifo", 130078, -151)])
def test_partial_sale_with_settlement(db, method, basis, realized):
    sim_store.save(db, _sale(method))
    a = assess(db)["observations"]["accounts"][0]
    r = a["reconciliation"]
    assert r["costing"] == method
    assert r["principal_cents"] == 130078 and r["basis_cents"] == basis
    assert r["market_cents"] == 130260 and r["unrealized_cents"] == 130260 - basis
    assert r["realized_cents"] == realized and a["pnl_cents"] == 31
    assert r["nav_cents"] == 10000031
    assert r["settled_cents"] == r["available_cents"] == 9799780
    assert r["unsettled_cents"] == 69991 and r["frozen_cents"] == 0
    assert r["fees_cents"] == 200 and r["execution_cost_cents"] == 369


@pytest.mark.parametrize("change", ["offset", "lots", "mark", "spread", "pnl"])
def test_rejects_balanced_snapshot_corruption(db, change):
    e = _account()
    sim_store.save(db, e)
    p = e.b["positions"]["AAPL"]
    if change == "offset":
        _offset(db, e.b)
    elif change == "lots":
        p["lots"][0]["fees"] -= 1
        p["lots"][1]["fees"] += 1
    elif change == "spread":
        e.b["spread"] += 10
    else:
        p[change] += 1
    _reseal(db, e.b)
    result = assess(db)
    assert result["observations"]["account_errors"] == ["a"]
    assert result["veto_issues"] and result["recommended_action"] == "FAILED"


@pytest.mark.parametrize("kind,field", [
    ("FILL", "realized"), ("FILL", "basis"), ("FILL", "principal_released"),
    ("FILL", "lots"), ("FILL", "cost"), ("SELL", "quantity"), ("FEE", "order_id"),
])
def test_rejects_resealed_event_mismatch(db, kind, field):
    e = _sale("fifo")
    event = next(item for item in reversed(e.events) if item["kind"] == kind)
    if field == "lots":
        event[field][0]["id"] = "wrong"
    elif field == "order_id":
        event[field] = "a-1"
    else:
        event[field] += 1
    sim_store.save(db, e)
    assert assess(db)["observations"]["account_errors"] == ["a"]


def test_paid_dividend_split_close_and_reopen(db):
    e = _account()
    sim_actions.split(e, "AAPL", 2, "split")
    sim_actions.dividend(e, "AAPL", "0.025", "dividend", "2026-06-02")
    _tick(e, 3, 5000)
    assert e.place("AAPL", False, 40)["state"] == "ACCEPTED"
    _tick(e, 4, 5000)
    assert e.place("AAPL", True, 3)["state"] == "ACCEPTED"
    _tick(e, 5, 5000)
    e.advance(millis("2026-06-02T14:01Z"))
    sim_actions.pay(e)
    sim_store.save(db, e)
    r = assess(db)["observations"]["accounts"][0]["reconciliation"]
    assert r["realized_cents"] == e.b["realized"]
    assert r["unsettled_cents"] == 0 and r["market_cents"] == 15000
    assert r["basis_cents"] == 3 * 5003 + 100


def test_corrupt_account_isolated_without_repairing_balance(db, monkeypatch):
    now = millis("2026-06-01T15:00:02Z")
    e = _account()
    sim_store.save(db, e)
    _offset(db, e.b)
    sim_store.save(db, new_book("b", "B", "manual", 100000, now))
    original = tuple(db.execute("SELECT * FROM sim_accounts WHERE id='a'").fetchone())
    db.commit()
    monkeypatch.setattr(time, "time", lambda: now / 1000)
    sim_runtime.run_once(True)
    assert [r["account"] for r in db.execute("SELECT account FROM sim_faults")] == ["a"]
    assert tuple(db.execute("SELECT * FROM sim_accounts WHERE id='a'").fetchone()) == original
    assert sim_store.read(db.execute("SELECT * FROM sim_accounts WHERE id='b'").fetchone())["checked"] == now


@pytest.mark.parametrize("valid", [True, False])
def test_pre_order_rejection_requires_intent(db, valid):
    e = _account()
    e.log("RISK_REJECTED", "AAPL", intent="locked" if valid else "", reason="未授权该方向")
    sim_store.save(db, e)
    obs = assess(db)["observations"]
    if valid:
        assert obs["accounts"][0]["rejected"] == 1 and not obs["account_errors"]
    else:
        assert obs["account_errors"] == ["a"]


def test_bad_fill_rolls_back_only_the_new_batch(db, monkeypatch):
    now = millis("2026-06-01T15:00:00Z") + 3
    e = _account()
    assert e.place("AAPL", False, 7)["state"] == "ACCEPTED"
    e.b["checked"] = now - 1
    sim_store.save(db, e)
    before = db.execute("SELECT count(*) FROM sim_events").fetchone()[0]
    db.commit()

    def corrupt_fill(engine, tick):
        _tick(engine, 3, 10020)
        assert engine.b["fills"] == 3
        next(x for x in engine.events if x["kind"] == "FILL")["realized"] += 1

    monkeypatch.setattr(time, "time", lambda: now / 1000)
    monkeypatch.setattr(sim_runtime, "messages", lambda db, parts: ([{}], []))
    monkeypatch.setattr(trading_control, "effective", lambda *args: "REDUCE_ONLY")
    monkeypatch.setattr(sim_runtime, "consume", corrupt_fill)
    sim_runtime.run_once(False)
    assert db.execute("SELECT account FROM sim_faults").fetchone()[0] == "a"
    assert db.execute("SELECT count(*) FROM sim_events").fetchone()[0] == before
    assert sim_store.read(db.execute("SELECT * FROM sim_accounts").fetchone())["fills"] == 2
    assert "事件 #" in db.execute("SELECT * FROM audit").fetchall()[-1][-1]


def test_quarantine_triggers_one_read_only_p0_review(db):
    from afq.data import utc
    from automation import gate, review, scheduler, workflow

    version = gate.version()
    e = _account()
    sim_store.save(db, e)
    # A rolled back bad fill leaves a clean saved book and an active fault.
    db.execute("INSERT INTO sim_faults VALUES(?,?,?)", ("a", "CostMismatch", utc()))
    result = scheduler.evaluate_now(db, version)
    assert not result["observations"]["account_errors"]
    assert result["observations"]["account_faults"] == ["a"]
    state = dict(workflow.lock(db), version=version)
    review.schedule_review(db, dict(state, paused=1), result)
    assert db.execute("SELECT count(*) FROM automation_tasks").fetchone()[0] == 0
    for _ in range(2):
        review.schedule_review(db, state, result)
    tasks = db.execute("SELECT * FROM automation_tasks").fetchall()
    assert len(tasks) == 1
    task = tasks[0]
    assert task["owner"] == "AGENT_B" and task["priority"] == "P0"
    assert task["kind"] == "SYSTEM_REVIEW" and task["status"] == "PENDING"
    contract = json.loads(task["contract"])
    assert contract["path"] == gate.REVIEW and contract["original_evidence"]
    assert json.loads(contract["source"])["ledger_incident"]["isolated"] == 1
    assert review.verify_snapshot(contract["source"])["score"] == result["engineering"]["score"]
    assert not db.execute("SELECT * FROM automation_runs").fetchall()
    assert not db.execute("SELECT * FROM automation_releases").fetchall()
    assert db.execute("SELECT count(*) FROM sim_faults").fetchone()[0] == 1


@pytest.mark.parametrize("method", ["fifo", "average"])
def test_multiple_lots_rounding_split_and_retained_valuation(db, method):
    e = _account()
    e.b["costing"] = method
    assert e.place("AAPL", True, 9)["state"] == "ACCEPTED"
    _tick(e, 3, 10032)
    for idx, quantity in enumerate([2, 4, 3], start=4):
        assert e.place("AAPL", False, quantity)["state"] == "ACCEPTED"
        _tick(e, idx, 10043)
    sim_actions.split(e, "AAPL", 2, "split-after-sale")
    sim_store.save(db, e)
    r = assess(db)["observations"]["accounts"][0]["reconciliation"]
    assert r["retained_marks"] == 1 and r["positions"] == {"AAPL": 40}
    assert r["basis_cents"] == e.b["positions"]["AAPL"]["basis"]
    assert r["realized_cents"] == e.b["realized"]


def test_opening_at_ask_then_next_mark(db):
    from tests.test_simulation import book, tick

    e = book()
    assert e.place("AAPL", True, 3)["state"] == "ACCEPTED"
    tick(e, 1, ask=10003, bid=9998)
    sim_store.save(db, e)
    r = assess(db)["observations"]["accounts"][0]["reconciliation"]
    assert r["market_cents"] == 30009 and r["spread_cents"] == 9
    tick(e, 2, 10008)
    sim_store.save(db, e, 1)
    r = assess(db)["observations"]["accounts"][0]["reconciliation"]
    assert r["market_cents"] == 30024 and r["spread_cents"] == 9
