"""Paper-only controls. Every clock shift and temporary database is an isolated fixture."""

import json
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
from fastapi.testclient import TestClient

from afq import (
    automation,
    feeds,
    forward,
    jobs,
    monitor,
    portfolio,
    signals,
    trials,
    supervision,
)
from afq.api import app
from afq.policy import CAPITAL, SINGLE, TARGET
from .test_automation import attach, batch, move_clock, seed
from .test_pipeline import TOKEN


def test_trigger_watermark_and_holdout():
    cfg = dict(
        snapshot="x",
        submitted_snapshot="previous",
        count=6,
        submitted=1,
        every=5,
        axis=["A", "B", "C", "SPY"],
        day="2025-12-31",
        monitor=dict(matured=11),
        base_regime="上涨",
    )
    monitor.update_monitor(
        cfg,
        dict(
            feedback=dict(new_labels=1, drift=1.3, regime="下跌", blockers=["退化"]),
            loss_streak=3,
        ),
    )
    assert cfg["monitor"]["matured"] == 12
    assert len(monitor.triggers(cfg, "2026-01-02")) == 7
    assert not monitor.triggers(dict(cfg, snapshot="previous"), "2026-01-02")
    assert not monitor.triggers(dict(cfg, count=5), "2026-01-02")
    cfg["monitor"]["protected"] = True
    assert not monitor.triggers(cfg, "2026-01-02")


@pytest.mark.parametrize("method", portfolio.METHODS)
def test_portfolio_no_live_path_or_inactive_positions(method):
    daily = np.random.default_rng(7).normal(0, 0.009, (60, 6))
    info = portfolio.optimize(
        daily,
        [True] * 5 + [False],
        np.zeros(6),
        method,
        sectors=["x", "x", "y", "z", "z", "x"],
        budgets=[2, 1, 2, 1, 2, 1],
        forecasts=[0.005] * 6,
        uncertainty=[0.01] * 6,
        nav=CAPITAL,
    )
    w = np.array(info["weights"])
    assert info["research_only"] and not info["executable"]
    assert info["annual_volatility"] <= portfolio.VOLATILITY + 1e-7
    assert w[-1] == 0 and max(w) <= SINGLE + 1e-8
    assert max(w[:2].sum(), w[3:5].sum()) <= portfolio.SECTOR_CAP + 1e-7
    assert w.sum() <= TARGET + 1e-8
    if method == "cost":
        assert not any(w)
    else:
        assert sum(info["risk_contribution"]) == pytest.approx(1)
    with pytest.raises(ValueError):
        portfolio.optimize(daily, [True, False, False], np.zeros(6), method)


def test_controls_fail_closed():
    assert monitor.forecast_risk(
        [dict(probability=p, ensemble=i / 3) for i, p in enumerate((0.501, 0.61, 0.57))]
    )
    assert monitor.forecast_risk(
        [dict(probability=p, ensemble=0.5) for p in (0.2, 0.7, 0.8)]
    )
    assert monitor.forecast_risk(
        [
            dict(probability=p, ensemble=i / 3)
            for i, p in enumerate((0.499999, 0.5, 0.500001))
        ]
    )
    assert signals.economic_veto([100, -100, 0], [1000, 1000, 1000], [0.0121, 0.012])
    assert not signals.economic_veto([0, -100, 0], [1000, 1000, 1000], [0.0121, 0.012])
    state = dict(nav=CAPITAL, peak=CAPITAL)
    for j in range(1, 5):
        assert not monitor.mark_to_market(state, CAPITAL - j)
    assert "连续亏损" in monitor.mark_to_market(state, CAPITAL - 5)
    assert "单日损失" in monitor.mark_to_market(state, int(CAPITAL * 0.94))
    assert "最大回撤" in monitor.mark_to_market(state, int(CAPITAL * 0.75))
    assert state["max_drawdown"] == 0.25


def test_emergency_stop_recovery_conflicts(tmp_path, monkeypatch):
    meta, cal, bars = seed(tmp_path, monkeypatch, True)
    rid, _ = attach(tmp_path, monkeypatch, meta, "paper")
    cfg = automation.start(meta["snapshot"], "fixture", 1, 20)
    move_clock(monkeypatch, cal)
    day, raw = batch(cal, bars)
    feeds.publish(raw, day, "fixture")
    sid = feeds.next_batch(cfg)["snapshot"]
    assert forward.advance(rid, sid)["outstanding"]
    current = signals.latest(rid)
    assert current["executable"] and all(
        r["executable"]
        and r["expected_cost_cents"] > 0
        and r["market"] == "XNYS"
        and r["model_version"] == 3
        and r["suggested_action"] == "买入"
        and r["recorded_at"]
        and r["expires_at"]
        for r in current["signals"]
    )
    assert portfolio.preview(rid, "equal")["research_only"]
    monkeypatch.setenv("AFQ_RISK_TOKEN", "risk-" + TOKEN)
    monkeypatch.setenv("AFQ_MODE", "research")  # no automatic background ticks
    stop = "/api/v1/risk/global"
    with TestClient(app, headers={"Authorization": "Bearer " + TOKEN}) as c:
        old = c.get(stop).raise_for_status().json()
        body = dict(version=0, reason="人工暂停")
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(
                pool.map(
                    lambda _: c.post(stop + "/freeze", json=body).status_code, range(2)
                )
            )
        assert sorted(codes) == [200, 409]
        jobs.migrate()
        assert c.get(stop).json()["frozen"]
        assert not signals.latest(rid)["executable"]
        assert all(not p["executable"] for p in signals.latest(rid)["signals"])
        state = forward.status(rid)
        assert state["frozen_reason"] and not state["outstanding"]
        assert state["cash_cents"] == CAPITAL and state["daily_return"] == 0
        with pytest.raises(ValueError, match="全局紧急停止"):
            forward.control(rid, state["version"], "resume", "reviewed", "risk")
        body["version"] = 1
        assert c.post(stop + "/resume", json=body).status_code == 403
        c.headers.update({"Authorization": "Bearer risk-" + TOKEN})
        assert (
            not c.post(stop + "/resume", json=body).raise_for_status().json()["frozen"]
        )
        assert forward.status(rid)["frozen_reason"]
        with pytest.raises(ValueError, match="全局风控"):
            with jobs.connect() as db:
                forward.lock_stop(db, old)
        after = forward.control(rid, state["version"], "resume", "人工核定", "risk")
        assert not after["frozen_reason"] and not after["outstanding"]


def test_gap_cancels_before_fill_and_prevents_reentry(tmp_path, monkeypatch):
    meta, cal, bars = seed(tmp_path, monkeypatch, True)
    rid, _ = attach(tmp_path, monkeypatch, meta, "paper")
    cfg = automation.start(meta["snapshot"], "fixture", 1, 20)
    for i in range(2):
        move_clock(monkeypatch, cal, i)
        if i:
            bars.loc[
                (bars.date == cal.index[i]) & (bars.symbol == "FIXA"), ["open", "low"]
            ] *= 0.5
        d, raw = batch(cal, bars, i)
        feeds.publish(raw, d, "fixture")
        meta = feeds.next_batch(cfg)
        cfg.update(snapshot=meta["snapshot"], day=d)
        st = forward.advance(rid, meta["snapshot"])
        if not i:
            assert st["outstanding"]
    assert (
        st["frozen_reason"]
        and st["daily_pnl_cents"] == 0
        and st["cash_cents"] == CAPITAL
    )
    assert not st["outstanding"] and not any(st["positions"].values())
    assert signals.latest(rid)["events"][0]["status"] == "cancelled"
    jobs.migrate()
    assert st == forward.advance(rid, meta["snapshot"])


def test_holdout_excluded_from_feedback(tmp_path, monkeypatch):
    meta, cal, bars = seed(tmp_path, monkeypatch, True)
    rid, report = attach(tmp_path, monkeypatch, meta, "shadow")
    cfg = automation.start(meta["snapshot"], "fixture", 1, 20)
    with jobs.connect() as db:
        trials.reserve(db, rid, meta["end"], meta["end"] + "T18:00:00Z")
    move_clock(monkeypatch, cal)
    d, raw = batch(cal, bars)
    feeds.publish(raw, d, "fixture")
    snapshot = feeds.next_batch(cfg)["snapshot"]
    st = forward.advance(rid, snapshot)
    assert st["model_health"] == dict(protected=True, new_labels=0, blockers=[])
    with jobs.connect() as db:
        record = json.loads(
            jobs.sql(
                db, "SELECT body FROM paper_days WHERE run_id=?", (rid,)
            ).fetchone()["body"]
        )
    assert record["model_health"] == st["model_health"]
    assert not st["outstanding"] and st["qualified_days"] == 1
    cfg.update(snapshot=snapshot, day=d)
    assert "暂停重训" in automation.schedule(cfg, "not-an-owner", ["人工发起训练"])
    assert not jobs.jobs()


def test_manual_trigger_only_once_on_fresh_watermark(tmp_path, monkeypatch):
    meta, cal, bars = seed(tmp_path, monkeypatch)
    rid, report = attach(tmp_path, monkeypatch, meta, "rejected")
    report.update(
        gate=dict(status="rejected", reason="fixture"), validation=dict(evolution={})
    )
    automation.start(meta["snapshot"], "fixture", 1, 20)
    automation.tick()
    st = automation.status()
    with jobs.connect() as db:
        jobs.sql(
            db, "UPDATE jobs SET run_id=?,state='done' WHERE id=?", (rid, st["job"])
        )
    automation.tick()
    with pytest.raises(ValueError, match="新行情"):
        automation.control(0, "train")
    move_clock(monkeypatch, cal)
    day, raw = batch(cal, bars)
    feeds.publish(raw, day, "fixture")
    automation.tick()
    assert automation.control(0, "train")["requested"]
    automation.tick()
    automation.tick()
    next_job = automation.status()
    assert next_job["trigger"] == ["人工发起训练"]
    assert next_job["run"] == rid and not next_job["last_evolution"]["auto_promoted"]
    assert len(jobs.jobs()) == 2
    with pytest.raises(ValueError, match="新行情"):
        automation.control(1, "train")


def test_shadow_must_match_daily_account_protections():
    from afq import data, research
    from .test_pipeline import fixture

    panel, _, x, _ = data.features(data.validate(fixture(360)))
    scores = np.tile([1.0, 2.0, 3.0], (len(x), 1))
    candidate = research.replay(
        panel, {"ensemble": scores}, 199, len(x) - 1, "ensemble", target=TARGET
    )
    p = dict(
        ensemble=scores[199:],
        expected_return=np.full_like(scores[199:], 0.01),
        probability=np.tile([0.4, 0.5, 0.6], (len(x) - 199, 1)),
    )
    active = np.ones_like(scores, dtype=bool)
    # A candidate may already be vetoed by the five-day loss limit. The first
    # replayed decision must also pass an independent signal check.
    p["probability"][:] = 0.6
    assert "常数" in supervision.paper_vetoes(panel, candidate, active, p, 199)[0]
    p["probability"][:] = [0.4, 0.5, 0.6]
    candidate["nav"][1] += 1
    assert "不符" in supervision.paper_vetoes(panel, candidate, active, p, 199)[0]
