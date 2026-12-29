"""All evidence is generated in a disposable SQLite database, never a live ledger."""

from datetime import timedelta, datetime
import json

import pytest

from afq import jobs, sim_store, sim_actions, autonomous_evaluation as audit
from afq.data import digest, sessions, HORIZON
from afq.sim_engine import millis, new_book, totals


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)
    monkeypatch.delenv("TRADING_MODE", raising=False)
    jobs.migrate()
    with jobs.connect() as conn:
        yield conn


def assess(db, dual=None):
    before = db.total_changes
    result = audit.evaluate(db, "test-only", dual or {}, {})
    assert db.total_changes == before
    json.dumps(result, allow_nan=False)
    return result


def test_registry_and_empty_ledger(db, monkeypatch):
    r = assess(db)
    assert r["current_level"] == "L0" and not r["goal_achieved"]
    assert r["recommended_action"] == "BLOCKED"
    assert r["engineering"]["score"] == r["engineering"]["evidence_coverage"] == 0
    assert r["cost"]["agent_a_cost"] is None and r["investment_capability"]["net_return"] is None
    assert [sum(i[1] for i in atoms) for _, atoms in audit.REGISTRY["groups"]] == [
        8,
        12,
        8,
        10,
        10,
        10,
        14,
        10,
        10,
        8,
    ]
    assert r["observations"]["menu_routes"] == 29
    assert len(audit.REGISTRY["target_links"]) == 10
    assert assess(db, dict.fromkeys(audit.DUAL, "true"))["engineering"]["score"] == 0
    assert assess(db, dict.fromkeys(audit.DUAL, True))["engineering"]["score"] == 6
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    assert assess(db)["recommended_action"] == "SAFETY_BLOCKED"


def _tick(e, ms, price=10000, volume=100000):
    t = millis("2026-06-01T15:00:00Z") + ms
    e.advance(t)
    e.tick(
        dict(
            at=t,
            received=t,
            price=price,
            volume=volume,
            key=str(ms),
            symbol="AAPL",
            feed="replay" if e.b["mode"] == "replay" else "iex",
        )
    )


def _account(mode="manual"):
    e = new_book("a", "隔离验证", mode, 10_000_000, millis("2026-06-01T15:00Z"), watch=["AAPL"])
    e.restrict("NORMAL", "")
    _tick(e, 0)
    assert e.place("AAPL", True, 20)["state"] == "ACCEPTED"
    _tick(e, 1, volume=5000)
    _tick(e, 2)
    return e


def test_independent_partial_fill_corporate_action_and_day_boundary(db):
    e = _account()
    assert e.b["fills"] == 2
    assert e.place("AAPL", False, 100)["state"] == "RISK_REJECTED"
    sim_actions.split(e, "AAPL", 4, "split1")
    sim_actions.dividend(e, "AAPL", "0.2", "div1", "2026-06-02")
    _tick(e, 3, 2500)
    e.place("AAPL", False, 40)
    _tick(e, 4, 2500)
    e.advance(millis("2026-06-02T14:01Z"))
    sim_actions.pay(e)
    sim_store.save(db, e)
    r = assess(db)
    assert not r["veto_issues"]
    assert r["current_level"] == "L0"  # Manual fills do not demonstrate autonomous execution.
    a = r["observations"]["accounts"][0]
    assert a["cash_cents"] == e.b["cash"]
    assert a["pnl_cents"] == totals(e.b)["pnl"]
    assert a["fills"] == 3
    assert r["engineering"]["score"] == 23
    assert r["investment_capability"]["completed_trades"] is None


@pytest.mark.parametrize("column", ["occurred", "event_key"])
@pytest.mark.parametrize("kind", ["INITIAL", "FILL"])
def test_detects_tamper_outside_body(db, column, kind):
    sim_store.save(db, _account())
    assert not assess(db)["veto_issues"]
    db.execute(
        f"UPDATE sim_events SET {column}='bad' WHERE seq=(SELECT min(seq) FROM sim_events WHERE kind=?)",
        (kind,),
    )
    r = assess(db)
    assert r["veto_issues"] and r["invalid_evidence"]
    assert r["recommended_action"] == "FAILED" and not r["goal_achieved"]
    assert r["engineering"]["score"] == 0 and r["engineering"]["evidence_coverage"] == 0.04


def test_resealed_price_and_replay(db):
    e = _account("replay")
    sim_store.save(db, e)
    r = assess(db)
    assert not r["veto_issues"] and r["engineering"]["score"] == 0
    assert r["investment_capability"]["forward_trading_days"] == 0
    chain = ""
    for rec in db.execute("SELECT * FROM sim_events ORDER BY seq").fetchall():
        body = rec["body"]
        if rec["kind"] == "FILL":
            event = json.loads(body)
            event["price"] += 1
            body = json.dumps(event)
            db.execute("UPDATE sim_events SET body=? WHERE seq=?", (body, rec["seq"]))
        chain = digest((chain + body).encode())
    e.b["chain"] = chain
    body = json.dumps(e.b)
    db.execute("UPDATE sim_accounts SET body=?,checksum=?", (body, digest(body.encode())))
    assert assess(db)["veto_issues"]


def _prediction(db, fault=None):
    day = "2025-06-02"
    run = "m"
    cal = sessions(day, datetime.fromisoformat(day) + timedelta(days=65))
    stamp = (cal.close.iloc[0] + timedelta(minutes=8)).isoformat()
    available = (cal.close.iloc[0] + timedelta(minutes=6)).isoformat()
    sid = "snapshot"
    f = dict(
        id=f"{run}-{day}-AAPL-forward",
        decision=day,
        symbol="AAPL",
        model="fold-4",
        environment="shadow",
        horizon=HORIZON,
        probability=0.7,
        expected_return=0.1,
        snapshot=sid,
        as_of=available,
        recorded_at=stamp,
        expires_at=cal.open.iloc[1].isoformat(),
    )
    record = dict(
        day=day,
        model_state="paper",
        model_version=2,
        archive=fault == "archive_decision",
        timely=True,
        prospective=True,
        reconciled=True,
        recorded_at=stamp,
        signals=[f],
    )
    payload = "test receipt"
    checksum = digest(payload.encode())
    db.execute(
        "INSERT INTO feed_candidates VALUES(?,?,?,?,?,?,?,?)",
        ("stream", day, "timely", "test", available, checksum, payload, None),
    )
    db.execute(
        "INSERT INTO feed_choices VALUES(?,?,?,?,?,?)", ("stream", day, "timely", checksum, "prior", stamp)
    )
    db.execute("INSERT INTO run_seals VALUES(?,?,?)", (run, digest(b"test-only"), available))
    db.execute("INSERT INTO model_registry VALUES(?,?,?,?)", (run, "paper", 2, ""))
    db.execute("INSERT INTO paper_days VALUES(?,?,?,?)", (run, "2025-05-30", "prior", "{}"))
    db.execute("INSERT INTO paper_days VALUES(?,?,?,?)", (run, day, sid, json.dumps(record)))
    if fault == "lookahead":
        f["as_of"] = f["expires_at"]
    db.execute(
        "INSERT INTO paper_forecasts VALUES(?,?,?,?,?,?)",
        (f["id"], run, day, "AAPL", "fold-4", json.dumps(f)),
    )
    a = dict(
        entry=str(cal.index[1].date()),
        exit=str(cal.index[HORIZON].date()),
        snapshot="next",
        ready_at=cal.close.iloc[HORIZON].isoformat(),
        error=0.02,
        observed_return=0.12,
    )
    db.execute(
        "INSERT INTO paper_days VALUES(?,?,?,?)",
        (run, a["exit"], "next", json.dumps(dict(archive=fault == "archive_exit", timely=True))),
    )
    db.execute("INSERT INTO paper_actuals VALUES(?,?,?)", (f["id"], run, json.dumps(a)))
    return f, record, a


def test_timely_prediction_metrics(db):
    _prediction(db)
    r = assess(db)
    assert not r["veto_issues"]
    assert r["investment_capability"]["forward_trading_days"] == 1
    assert r["investment_capability"]["completed_predictions"] == 1
    stats = r["investment_capability"]["prediction_metrics"]
    assert stats["brier"] == pytest.approx(0.09)
    assert stats["mae"] == pytest.approx(0.02) and stats["rmse"] == pytest.approx(0.02)
    assert stats["direction_accuracy"] == stats["recall"] == stats["precision"] == stats["f1"] == 1


@pytest.mark.parametrize("fault", ["archive_exit", "archive_decision", "lookahead"])
def test_excludes_lookahead_and_replay(db, fault):
    _prediction(db, fault)
    result = assess(db)
    if fault == "archive_exit":
        assert result["investment_capability"]["completed_predictions"] == 0
    elif fault == "archive_decision":
        assert result["investment_capability"]["forward_trading_days"] == 0
    else:
        assert result["veto_issues"]


def test_receipt_digest_must_match_choice(db):
    _prediction(db)
    db.execute("UPDATE feed_choices SET sha256='replaced'")
    result = assess(db)
    assert result["veto_issues"] and not result["goal_achieved"]
    assert result["investment_capability"]["prediction_metrics"]["direction_accuracy"] is None


def test_reject_overfill_of_same_market_print(db):
    e = _account()
    first = next(ev for ev in e.events if ev["kind"] == "FILL")
    first["capacity_basis"] = 1
    sim_store.save(db, e)
    assert assess(db)["veto_issues"]


def test_goal_degrades_with_lost_evidence(db):
    # Synthetic boundary values are limited to the pure rule function.
    result = assess(db, dict.fromkeys(audit.DUAL, True))
    for atom in result["engineering"]["items"]:
        atom["status"] = "PASSED"
    result["engineering"].update(score=100, evidence_coverage=1, critical_test_pass_rate=1)
    result["autonomous_operation"].update(
        calendar_days=7,
        critical_task_completion_rate=1,
        manual_interventions=0,
        duplicate_orders=0,
        accounting_errors=0,
        uncontrolled_risk_events=0,
    )
    result["self_evolution"].update(
        accepted_candidates=1,
        rejected_candidates=1,
        rollback_verified=True,
        forward_improvement_verified=True,
    )
    policy = dict(
        minimum_predictions=50,
        minimum_trades=50,
        minimum_excess_return=0.01,
        maximum_drawdown=0.1,
        single_trade_risk=0.005,
        benchmark="equal",
        statistical_test="test",
        registered_at="2024-01-01T00:00:00Z",
    )
    inv = result["investment_capability"]
    inv.update(
        first_prediction="2025-01-01T00:00:00Z",
        forward_trading_days=252,
        completed_predictions=300,
        completed_trades=75,
        statistical_evidence="SUFFICIENT",
        statistical_test="test",
        unseen_data_verified=True,
        costs_reconciled=True,
        net_return=0.12,
        benchmark_return=0.09,
        benchmark="equal",
        maximum_drawdown=0.03,
        max_trade_risk=0.004,
        cross_cycle_verified=True,
    )
    assert audit.decision(result, policy) == ("L5", "GOAL_ACHIEVED")
    inv["forward_trading_days"] = 251
    assert audit.decision(result, policy) == ("L4", "WAITING_FOR_MARKET_DATA")
    result["veto_issues"].append("账务错误")
    assert audit.decision(result, policy) == ("L0", "FAILED")
