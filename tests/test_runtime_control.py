"""Isolated dispatch policy, role boundaries and end-to-end paper grants."""

from concurrent.futures import ThreadPoolExecutor
import json
import time

import pytest
from fastapi.testclient import TestClient

from afq import forward, jobs, runtime_control, sim_runtime, sim_store, trading_control
from afq.api import app
from afq.jobs import sql
from .test_pipeline import TOKEN, local_env
from .test_simulation import T, book, tick


@pytest.fixture
def api(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    for role in ("viewer", "risk", "trader", "validator"):
        monkeypatch.setenv("AFQ_" + role.upper() + "_TOKEN", role + TOKEN)
    monkeypatch.delenv("AFQ_PAPER_COMPARE_ACCOUNT", raising=False)
    jobs.migrate()

    def client(role=""):
        return TestClient(
            app,
            base_url="http://localhost/api/v1/",
            headers={"Authorization": "Bearer " + role + TOKEN},
        )

    return client


def test_configuration_and_claims(api):
    c = api()
    initial = c.get("runtime").raise_for_status().json()
    assert len(initial["centers"]) == 8 and initial["trading"]["mode"] == "OFF"
    paused = jobs.submit("hand-paused", 1)
    jobs.training_control(paused, "pause")
    other = jobs.submit("runnable", 1)
    assert jobs.claim(other)
    result = (
        c.post("runtime/centers/factor/disable", json=dict(version=0))
        .raise_for_status()
        .json()
    )
    assert result["preset"] == "custom"
    assert c.post("runtime/pause", json=dict(version=0)).status_code == 409
    c.post("runtime/pause", json=dict(version=1)).raise_for_status()
    assert jobs.claim(other) is None
    jobs.migrate()
    restored = c.post("runtime/resume", json=dict(version=2)).raise_for_status().json()
    assert not next(x for x in restored["centers"] if x["key"] == "factor")["enabled"]
    assert jobs.claim(other)
    assert jobs.jobs(paused)[0]["state"] == "paused"
    draining = c.post("runtime/drain", json=dict(version=3)).raise_for_status().json()
    assert draining["state"] == "DRAINING"
    jobs.cancel(other)
    with jobs.connect() as db:
        runtime_control.finish_drain(db)
    assert c.get("runtime").json()["state"] == "STOPPED"
    assert c.post("runtime/start", json=dict(version=5)).json()["state"] == "RUNNING"


def test_roles_and_version_race(api):
    for role in ("trader", "viewer", "risk", "validator"):
        assert api(role).post("runtime/pause", json=dict(version=0)).status_code == 403
    for role in ("", "viewer", "risk", "validator"):
        assert api(role).post("trading/enable", json=dict(version=0)).status_code == 403
        assert (
            api(role).post("simulation/accounts/a/orders", json={}).status_code == 403
        )
    for role in ("viewer", "validator"):
        assert api(role).post("trading/emergency").status_code == 403
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda k: api()
                .post(f"runtime/centers/{k}/disable", json=dict(version=0))
                .status_code,
                ["factor", "training"],
            )
        )
    assert sorted(results) == [200, 409]


def test_hours_and_presets(api):
    c = api()
    url = "runtime/centers/strategy/configure"
    c.post(
        url, json=dict(version=0, settings=dict(start=22, end=4, priority=1))
    ).raise_for_status()
    with jobs.connect() as db:
        cfg = runtime_control.read(db)
        assert [
            runtime_control.permits(cfg, "strategy", h) for h in (21, 22, 0, 4)
        ] == [False, True, True, False]
    r = (
        c.post("runtime/preset", json=dict(version=1, preset="monitor"))
        .raise_for_status()
        .json()
    )
    assert {x["key"] for x in r["centers"] if x["enabled"]} == {"data", "simulation"}
    assert r["trading"]["mode"] == "OFF"
    assert (
        c.post(
            "runtime/centers/simulation/configure",
            json=dict(version=2, settings=dict(start=2, end=4, priority=1)),
        ).status_code
        == 409
    )


@pytest.fixture
def trader(api, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: T / 1000 + 1)
    monkeypatch.setenv(
        "AFQ_DATA_GRANTS",
        json.dumps(
            {
                "alpaca": dict(
                    evidence="simulated test fixture",
                    expires="2099-01-01T00:00:00Z",
                    uses=["local", "retention", "paper", "risk"],
                )
            }
        ),
    )
    monkeypatch.setattr(
        sim_runtime, "coverage", lambda db, cfg: dict(selected=["AAPL"])
    )
    from afq import sim_api

    monkeypatch.setattr(sim_api, "coverage", sim_runtime.coverage)
    e = book()
    e.place("AAPL", True, 10)
    tick(e, 1)
    with jobs.connect() as db:
        sim_store.save(db, e)
    return api("trader")


def order(c, key, buy):
    return (
        c.post(
            "simulation/accounts/a/orders",
            headers={"Idempotency-Key": key},
            json=dict(symbol="AAPL", buy=buy, qty=1, kind="limit", limit=10000),
        )
        .raise_for_status()
        .json()
    )


def checked(c):
    body = dict(account="a", version=c.get("trading/status").json()["version"])
    result = c.post("trading/precheck", json=body).raise_for_status().json()
    assert result["passed"], result
    return dict(**body, token=result["token"], confirm="开启模拟交易")


def enable(c):
    result = c.post("trading/enable", json=checked(c)).raise_for_status().json()
    assert result["mode"] == "PAPER_ENABLED"
    return result["version"]


def test_disarm_cancel_and_reduce_only(trader, api):
    assert order(trader, "locked", False)["state"] == "RISK_REJECTED"
    body = checked(trader)
    assert trader.post("trading/enable", json=dict(body, confirm="")).status_code == 409
    assert (
        trader.post("trading/enable", json=dict(body, token="bad")).status_code == 409
    )
    v = enable(trader)
    assert trader.post("trading/enable", json=body).status_code == 409
    purchase = order(trader, "buy", True)
    assert purchase["state"] == "ACCEPTED", purchase
    assert order(trader, "sell", False)["state"] == "ACCEPTED"
    state = (
        trader.post("trading/reduce-only", json=dict(account="a", version=v))
        .raise_for_status()
        .json()
    )
    assert state["mode"] == "REDUCE_ONLY" and state["accounts"][0]["orders"] == 1
    assert order(trader, "blocked", True)["state"] == "RISK_REJECTED"
    assert order(trader, "sell2", False)["state"] == "ACCEPTED"
    off = trader.post("trading/disable", json=dict(version=v)).raise_for_status().json()
    assert off["mode"] == "OFF" and off["accounts"][0]["orders"] == 0
    plan = trader.post(
        "trading/flatten-plan", json=dict(account="a", version=off["version"])
    ).json()
    assert plan == [dict(symbol="AAPL", held=10, locked=0, available=10)]
    assert api().get("trading/status").json() == off


def test_stale_precheck_pause_restart_and_emergency(trader, api):
    c = api()
    old = checked(trader)
    c.post(
        "runtime/centers/simulation/disable", json=dict(version=0)
    ).raise_for_status()
    c.post("runtime/centers/simulation/enable", json=dict(version=1)).raise_for_status()
    assert trader.post("trading/enable", json=old).status_code == 409
    enable(trader)
    c.post("runtime/pause", json=dict(version=2)).raise_for_status()
    c.post("runtime/resume", json=dict(version=3)).raise_for_status()
    assert c.get("trading/status").json()["mode"] == "OFF"
    enable(trader)
    trading_control.startup()
    assert order(trader, "restart", True)["state"] == "RISK_REJECTED"
    enable(trader)
    assert order(trader, "sell", False)["state"] == "ACCEPTED"
    stop = trader.post("trading/emergency").raise_for_status().json()
    assert stop["frozen"] and c.post("trading/emergency").json() == stop
    frozen = c.get("trading/status").json()
    assert frozen["mode"] == "FROZEN" and frozen["accounts"][0]["orders"] == 0
    thaw = dict(version=stop["version"], reason="independent review")
    assert trader.post("risk/global/resume", json=thaw).status_code == 403
    api("risk").post("risk/global/resume", json=thaw).raise_for_status()
    assert c.get("trading/status").json()["mode"] == "OFF"
    with jobs.connect() as db:
        b = sim_store.read(
            sql(db, "SELECT * FROM sim_accounts WHERE id='a'").fetchone()
        )
        assert b["status"] == "EMERGENCY_STOP" and not forward.stop_status(db)["frozen"]
        assert sim_store.reconcile(db, b)["verified"]


def test_account_controls_cannot_rearm_or_bypass_reduction(trader):
    def action(name):
        trader.post(
            "simulation/accounts/a/action",
            headers={"Idempotency-Key": "account-" + name},
            json=dict(action=name),
        ).raise_for_status()

    enable(trader)
    assert order(trader, "new", True)["state"] == "ACCEPTED"
    assert order(trader, "protect", False)["state"] == "ACCEPTED"
    action("reduce")
    state = trader.get("trading/status").json()
    assert state["mode"] == "REDUCE_ONLY" and state["accounts"][0]["orders"] == 1
    action("start")
    assert order(trader, "again", True)["state"] == "RISK_REJECTED"
    action("pause")
    state = trader.get("trading/status").json()
    assert state["mode"] == "OFF" and state["accounts"][0]["orders"] == 0


def test_authorization_expiry_and_scope(trader, monkeypatch):
    old = checked(trader)
    with monkeypatch.context() as clock:
        clock.setattr(time, "time", lambda: T / 1000 + 47)
        assert trader.post("trading/enable", json=old).status_code == 409
    with jobs.connect() as db:
        other = book()
        other.b["id"] = "b"
        assert trading_control.effective(db, other.b, forward.stop_status(db)) == "OFF"
    enable(trader)
    with jobs.connect() as db:
        assert trading_control.effective(db, other.b, forward.stop_status(db)) == "OFF"
    monkeypatch.setenv("AFQ_DATA_GRANTS", "{}")
    result = (
        trader.post("trading/precheck", json=dict(account="a", version=1))
        .raise_for_status()
        .json()
    )
    assert not result["passed"] and not result["token"]
    assert trader.get("trading/status").json()["mode"] == "OFF"
    assert order(trader, "expired-rights", True)["state"] == "RISK_REJECTED"


def test_queue_gates_and_lease_handover(api):
    from afq import center, factor_jobs, strategy_jobs, backtest_jobs, profit_jobs
    from afq.data import utc

    c = api()
    now = utc()
    with jobs.connect() as db:
        sql(db, "INSERT INTO center_config VALUES(1,1,'{}',?)", (now,))
        sql(
            db,
            """INSERT INTO center_tasks(key_id,provider,payload,priority,due,interval_s,state)
                  VALUES('unit','local','{}',3,0,0,'queued')""",
        )
        sql(
            db,
            """INSERT INTO factor_studies(id,created,changed,state,sid,config,note)
                  VALUES('unit',?,?,'queued','fixture','{}','')""",
            (now, now),
        )
        sql(
            db,
            """INSERT INTO strategy_runs(id,created,changed,sid,cfg,state,note,attempts)
                  VALUES('unit',?,?,'fixture','{}','queued','',0)""",
            (now, now),
        )
        for key, state in [("unit", "queued"), ("upstream", "done")]:
            sql(
                db,
                """INSERT INTO historical_runs(id,fingerprint,config,plan,created,changed,state,note,priority)
                   VALUES(?,?,'{}','{}',?,?,?,'',5)""",
                (key, key, now, now, state),
            )
        sql(
            db,
            """INSERT INTO profit_queue(id,backtest_id,fingerprint,rule_version,config,
                  created,changed,state,note,attempts,source)
                  VALUES('unit','upstream','fixture','1','{}',?,?,'waiting','',0,'unit')""",
            (now, now),
        )

    version = 0
    for key, claim in [
        ("data", center.claim),
        ("factor", factor_jobs.claim),
        ("strategy", strategy_jobs.claim),
        ("backtest", backtest_jobs.claim),
        ("profit", profit_jobs.claim),
    ]:
        first = claim()
        assert first, key
        for action in ("disable", "enable"):
            result = (
                c.post(f"runtime/centers/{key}/{action}", json=dict(version=version))
                .raise_for_status()
                .json()
            )
            version = result["version"]
            if action == "disable":
                assert claim() is None, key
                assert (
                    next(x for x in result["centers"] if x["key"] == key)["state"]
                    == "已关闭"
                )
        second = claim()
        assert second and first != second, key
    c.post("runtime/pause", json=dict(version=version)).raise_for_status()
    assert all(
        f() is None
        for f in (
            center.claim,
            factor_jobs.claim,
            strategy_jobs.claim,
            backtest_jobs.claim,
            profit_jobs.claim,
        )
    )


def test_pause_keeps_position_coverage_only(api, monkeypatch):
    monkeypatch.setenv("AFQ_PUSH", "1")
    monkeypatch.setattr(sim_runtime.vendors, "allowed", lambda: {"alpaca"})
    e = book()
    e.place("AAPL", True, 10)
    tick(e, 1)
    with jobs.connect() as db:
        sim_store.save(db, e)
    api().post("runtime/pause", json=dict(version=0)).raise_for_status()
    with jobs.connect() as db:
        names = sim_runtime.coverage(db, dict(enabled=True, watch=["META"]))
    assert names["selected"] == ["AAPL"]


def test_strategy_poll_respects_switch(api, monkeypatch):
    from afq import strategy_jobs

    calls = []
    monkeypatch.setattr(strategy_jobs.idle, "next_check", 0, raising=False)
    monkeypatch.setattr(strategy_jobs, "schedule", lambda db: calls.append("schedule"))
    monkeypatch.setattr(strategy_jobs, "process", lambda: calls.append("process"))
    api().post("runtime/centers/strategy/disable", json={"version": 0}).raise_for_status()
    strategy_jobs.idle()
    assert calls == []
    api().post("runtime/centers/strategy/enable", json={"version": 1}).raise_for_status()
    strategy_jobs.idle()
    assert calls == ["schedule", "process"]
