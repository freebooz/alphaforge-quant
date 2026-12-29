"""Strategy V5 safety, causality and isolated research integration tests."""

from copy import deepcopy
import json
import numpy as np
import pytest
import torch
from .test_pipeline import fixture, local_env
from .test_strategy_center import panel
from .test_simulation_v4 import account
from afq import data, jobs, strategy_jobs, strategy_data, strategy_review
from afq import strategy_forecast as forecasts
from afq.strategy_portfolio import estimate, variance_room
from afq.strategy_engine import Account, replay
from afq.strategy_rules import Rule, preset, Plan
from afq.strategy_audit import verify, verify_simulation, opportunities
from afq.strategy_study import evolve
from afq.strategy_risk import Budget, LIMITS
from afq.sim_decision import sizing, confirm, economics
from afq.strategy_simulation import route


def test_cuda_strict_and_real_fit(monkeypatch):
    backend = forecasts.device("auto")
    t = np.linspace(-1, 1, 110)
    x = np.column_stack([np.ones_like(t), t])
    y = np.column_stack([t, 0.1 * t])
    logit, beta, prob, r, res = forecasts.fit(x, y, x, backend)
    assert len(logit) == 2 and np.array(beta).shape == (2, 2)
    assert prob[0] < 0.5 < prob[-1] and r[-1, 0] > 0 > r[0, 0] and res > 0
    if backend == "cuda":
        cpu = forecasts.fit(x, y, x, "cpu")
        assert np.allclose(cpu[2], prob, atol=1e-8) and np.allclose(
            cpu[3], r, atol=1e-8
        )
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    with pytest.raises(ValueError, match="CUDA"):
        forecasts.device("cuda")


def test_cost_rechecked_and_protection_cannot_be_bypassed():
    e = account()
    b = e.b
    v = dict(
        symbol="AAPL",
        target_weight=0.05,
        close_cents=10000,
        expected_return=0.003,
        approved=True,
        expires_at="2026-06-01T16:00Z",
        accepted=False,
    )
    intent, delta, _, _ = sizing(e, v)
    assert delta == 50
    v.update(
        delta=delta,
        context=dict(model=b["model"], version=b["version"], position=intent),
    )
    assert economics(b, v, delta)[1] > 0
    b["quotes"]["AAPL"].update(bid=9985, ask=10013)
    with pytest.raises(ValueError, match="成本"):
        confirm(e, v)
    assert not b["orders"]
    with pytest.raises(ValueError, match="历史策略"):
        route(e, {})


def test_risk_estimate_and_budget_caps():
    assert variance_room(0.01, 0.02, 0.04, 0.0225) == pytest.approx(0.25)
    assert variance_room(0.01, 0.3, 0.04, 0.0225) == 0
    assert variance_room(0.01, float("nan"), 0.04, 0.0225) == 0
    assert estimate(np.zeros((60, 3)), [0.5, 0.5]) is None
    seq = np.sin(np.arange(60) / 5.0) * 0.02
    m = estimate(np.column_stack([seq * 7, seq * 6, seq]), [1.0, 0.9])
    assert m.measure([0.08, 0.08])["beta"] > LIMITS.beta
    budget = Budget(
        10_000_000, 9_000_000, [800000, 0], [0, 0], ["A", "B"], np.eye(2), 1, m
    )
    allowed, _ = budget.request(1, 10000, 100, 10000, 1000000, 100)
    assert 0 < allowed < 80
    exposure = m.measure(np.asarray(budget.values) / budget.nav)
    assert (
        exposure["beta"] <= LIMITS.beta and exposure["volatility"] <= LIMITS.volatility
    )
    assert budget.request(1, 10000, 100, 10000, 1000000, 100)[0] == 0
    assert m.reduction([0.08, 0.08], 1) < 1
    assert (
        m.allocate("min_variance", [False, False], [0, 0], [0, 0], 0.1, 20, 0.001) == {}
    )


@pytest.mark.parametrize(
    "method", ["risk_parity", "mean_variance", "min_variance", "target_vol"]
)
def test_optimizer_keeps_exclusions(method):
    t = np.arange(60)
    m = estimate(
        0.01 * np.column_stack([np.sin(t), np.cos(t), np.cos(t / 10), np.sin(t / 5)]),
        [0.3, 0.6, 0.8],
    )
    result = m.allocate(
        method, [True, True, False], [0.01, 0.02, -0.1], [0, 0, 0], 0.085, 20, 0.0005
    )
    assert set(result) == {0, 1} and 0 < max(result.values()) <= 0.085
    d = panel()
    d.market = [None] * len(d.days)
    s = Account(1)
    s.mark(d, 0)
    row = s.decide(d, 0, Rule(legs=["ai"], allocation=method), 0)[0]
    assert row["quantity"] == 0 and "协方差" in row["reason"]


def test_barrier_conflict_receipt_recovery_and_independent_audit():
    d = panel()
    d.arrays.update(high=[[10100] for _ in d.days], low=[[9900] for _ in d.days])
    d.arrays["high"][1] = [12000]
    d.arrays["low"][1] = [9000]
    d.clock = [v + "T21:05Z" for v in d.days]
    d.expiry = [v + "T13:30Z" for v in d.days]
    records = []
    normal = replay(d, preset("ai"), (0, 7), trace=records.append)
    assert normal == replay(d, preset("ai"), (0, 7), restart=True)
    buy, sale = records[1]["fills"]
    assert (
        sale["barrier"]
        and sale["ambiguous"]
        and sale["reference_cents"] == sale["floor"]
    )
    assert sale["price_cents"] < sale["floor"] and sale["quantity"] == -buy["quantity"]
    (trip,) = strategy_review.round_trips(records[:2])
    assert trip["net"] == sale["pnl"] / 100
    assert (
        trip["cost"]
        == sum(e["impact_cents"] + e["fee_cents"] for e in (buy, sale)) / 100
    )
    assert (
        records[1]["unsettled"] > 0
        and records[2]["unsettled"] > 0
        and records[3]["unsettled"] == 0
    )
    cards = [dict(id="fold1", mature="2020-05-20", decisions=[d.days[0], d.days[-1]])]
    assert verify(records, 10000000, 100, 5, cards, "")["final"] == normal["nav"][-1]
    with pytest.raises(ValueError, match="时间"):
        verify([records[0], *records], 10000000, 100, 5, cards, "")
    with pytest.raises(ValueError, match="重复"):
        verify(records, 10000000, 100, 5, cards * 2, "")
    opportunities(records, 3)
    assert records[-1]["review"]["ABC"]["mature"] is None
    assert records[0]["review"]["ABC"]["status"] == "保护退出"
    with pytest.raises(ValueError, match="保护价格"):
        bad = deepcopy(records)
        bad[1]["fills"][1]["ambiguous"] = False
        verify(bad, 10000000, 100, 5, cards, "")
    for change in ("fee_cents", "quantity", "reference_cents"):
        bad = deepcopy(records)
        bad[1]["fills"][1][change] += 1
        with pytest.raises(ValueError):
            verify(bad, 10000000, 100, 5, cards, "")
    with pytest.raises(ValueError, match="时间"):
        verify(records, 10000000, 100, 5, [dict(cards[0], mature=d.days[0])], "")


def test_separate_split_and_dividend_counterfactual():
    d = panel()
    d.arrays["split"][2, 0] = 2
    d.arrays["dividend"][2, 0] = 0.5
    for i in range(2, len(d.days)):
        d.arrays["open"][i] = d.arrays["close"][i] = [5000]
    t = []
    replay(d, preset("ai"), (0, 6), trace=t.append)
    opportunities(t, 3)
    assert t[0]["review"]["ABC"]["hypothetical"] == pytest.approx(0.01)
    assert t[0]["review"]["ABC"]["delayed"] == 0
    assert t[2]["rows"][0]["held"] == 2 * t[1]["rows"][0]["held"]
    d.arrays["split"][2, 0] = 1.5
    with pytest.raises(ValueError, match="整股"):
        replay(d, preset("ai"), (0, 6))


@pytest.mark.parametrize("method", ["grid", "random", "bayesian", "evolution"])
def test_search_repeatable_and_bounded(method):
    plan = Plan(snapshot="b" * 20, method=method, generations=2, population=3)

    def result(rule):
        return replay(panel(40), rule, (0, 40))

    a, b = [
        evolve(plan, [preset("multi"), preset("adaptive")], result, lambda _: None)
        for _ in range(2)
    ]
    assert a == b and len(a[0]) <= 8
    assert len({r["id"] for r in a[0]}) == len(a[0])
    assert a[1]["generation"] and a[1]["hypothesis"]


def test_budget_rights_and_submit_dedup(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    src = tmp_path / "fixture.csv"
    fixture(1055).assign(member=True).to_csv(src, index=False)
    _, meta = data.snapshot(tmp_path, src)
    plan = Plan(snapshot=meta["snapshot"], population=16, generations=3)
    with jobs.connect() as db:
        uid = strategy_jobs.submit(db, plan)
        strategy_jobs.control(db, uid, "cancel")
        with pytest.raises(ValueError, match="48"):
            strategy_jobs.submit(db, plan)
    rights = json.loads(__import__("os").environ["AFQ_DATA_GRANTS"])
    rights["local"]["uses"].remove("training")
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps(rights))
    with pytest.raises(ValueError, match="training"):
        strategy_data.prepare(tmp_path, plan, lambda _: None)


def test_local_grant_excludes_archive_and_is_rechecked_by_worker(tmp_path, monkeypatch):
    from afq import center_rights

    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    src = tmp_path / "fixture.csv"
    fixture(1055).assign(member=True).to_csv(src, index=False)
    _, meta = data.snapshot(tmp_path, src)
    with pytest.raises(ValueError, match="yahoo"):
        center_rights.snapshot(dict(meta, source="SP500-data"), "training", "backtest")
    with jobs.connect() as db:
        uid = strategy_jobs.submit(db, Plan(snapshot=meta["snapshot"]))
    monkeypatch.setenv("AFQ_DATA_GRANTS", "{}")
    assert strategy_jobs.process()
    with jobs.connect() as db:
        result = jobs.sql(
            db, "SELECT state,note FROM strategy_runs WHERE id=?", (uid,)
        ).fetchone()
        assert result["state"] == "failed" and "local" in result["note"]
        assert not jobs.sql(db, "SELECT 1 FROM strategy_evidence").fetchone()


def test_v5_job_sealed_and_only_replay(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    src = tmp_path / "fixture.csv"
    fixture(1100).assign(member=True).to_csv(src, index=False)
    _, meta = data.snapshot(tmp_path, src)
    plan = Plan(snapshot=meta["snapshot"], population=2, generations=1)
    with jobs.connect() as db:
        uid = strategy_jobs.submit(db, plan)
    assert strategy_jobs.process()
    with jobs.connect() as db:
        r = strategy_jobs.read_report(db, uid)
        assert strategy_jobs.submit(db, plan) == uid
        assert (
            jobs.sql(db, "SELECT attempts FROM strategy_runs").fetchone()["attempts"]
            == r["attempts"]
        )
        assert jobs.sql(db, "SELECT count(*) n FROM sim_accounts").fetchone()["n"] == 0
    assert r["qualified"] == 0 and r["generated"] == 2
    assert all(c["mature"] < c["decisions"][0] for c in r["models"])
    assert r["results"]["adaptive"]["shadow"]["simulation"]["forward_days"] == 0
    key = max(
        r["results"], key=lambda k: r["results"][k]["shadow"]["simulation"]["fills"]
    )
    report = deepcopy(r["results"][key]["shadow"]["simulation"])
    records = strategy_review.trace(strategy_jobs.folder(uid), r, key, "shadow")
    assert len(report["executions"]) == report["fills"] > 0
    report["executions"][0]["price"] += 1
    with pytest.raises(ValueError, match="模拟成交"):
        verify_simulation(records, report, r["capital"])
    assert r["results"]["event"]["shadow"]["audit"]["fills"] == 0
    assert strategy_review.review(strategy_jobs.folder(uid), r, "challenger")[
        "decision"
    ]


def test_fundamental_evidence_quarters_and_staleness():
    from datetime import date
    from afq.strategy_fundamentals import ratios
    from afq.strategy_rules import matched

    dates = ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31", "2025-03-31"]
    reports = {
        date.fromisoformat(d): dict(
            period="Q" + str(1 + i % 4),
            reportedCurrency="USD",
            revenue=100 + 5 * i,
            netIncome=15 + i,
            operatingIncome=26,
            eps=2,
        )
        for i, d in enumerate(dates)
    }
    v = ratios(reports, date(2025, 5, 1), 100)
    assert v["earnings_yield"] == pytest.approx(0.08)
    sample = panel().rows[0][0]
    flags = matched(sample | v, 54)
    assert all(
        flags[k] and not matched(sample, 54)[k] for k in ("value", "growth", "quality")
    )
    assert ratios(reports, date(2025, 12, 1), 100) == {}
    assert ratios(reports, date(2025, 3, 1), 100) == {}
    reports[max(reports)]["reportedCurrency"] = "EUR"
    assert ratios(reports, date(2025, 5, 1), 100) == {}


def test_event_needs_prior_analysis_and_expires(monkeypatch):
    from contextlib import nullcontext
    from afq import model_events

    row = dict(
        id="id",
        symbol="ABC",
        event_id="event",
        provider="fmp",
        published="2020-06-01T13:00Z",
        started="2020-06-01T14:00Z",
        finished="2020-06-02T14:00Z",
    )
    a = dict(
        analysis_id="id",
        instrument_id="ABC",
        event_id="event",
        analysis_time=row["finished"],
        insufficient_evidence=False,
        supporting_evidence=[{}],
        contradictions=[],
        confidence=0.9,
        impact_horizon_days=2,
        risk_change=0.0,
        expected_direction="POSITIVE",
    )
    monkeypatch.setattr(model_events, "_allowed", lambda *_: True)
    monkeypatch.setattr(jobs, "connect", lambda: nullcontext(None))
    monkeypatch.setattr(jobs, "sql", lambda *_: [row])
    clocks = [f"2020-06-0{n}T20:05Z" for n in (1, 2, 3)]
    for confidence in (0.9, 0.2):
        row["body"] = json.dumps(dict(a, confidence=confidence))
        row["sha"] = data.digest(row["body"].encode())
        assert set(forecasts.events(["ABC"], clocks)) == (
            {(1, 0)} if confidence == 0.9 else set()
        )
    row["sha"] = "invalid"
    with pytest.raises(ValueError, match="摘要"):
        forecasts.events(["ABC"], clocks)
