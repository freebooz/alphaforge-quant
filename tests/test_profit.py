"""Isolated synthetic cases. Never used to produce acceptance P&L."""

from datetime import date
import json
import numpy as np
import pandas as pd
import pytest
from afq import (
    profit_jobs as q,
    profit_metrics as metrics,
    profit_review as review,
    profit_watch as watch,
)
from afq import profit_policy as policy, profit_intake, jobs
from afq.execution import twr, xirr
from afq.backtest_analysis import summarize
from afq.profit_api import dashboard, export_record
from .test_backtest_v3 import tape, run


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    jobs.migrate()
    return tmp_path


def test_expectation_and_clustering():
    rows = [
        dict(
            date=str(date(2020, 1, i % 10 + 1)),
            symbol="A",
            net=290 if i < 550 else -210,
            cost=10,
        )
        for i in range(1000)
    ]
    r = metrics.trade_stats(rows)
    assert r["expectation"] == 65 and r["dates"] == 10 and r["effective"] <= 10
    assert r["break_even"] == pytest.approx(0.42) and r["margin"] == pytest.approx(0.13)
    assert r["contribution"]["stock"] == 1 and r["removed"]["stock"] == 0
    assert metrics.trade_stats(rows[:5])["break_even"] is None
    for i, row in enumerate(rows):
        row["net"] = 1 if i % 10 else -1000
    r = metrics.trade_stats(rows)
    assert r["net_win"] == 0.9 and r["expectation"] < 0


def test_returns_frequency_recovery_and_flows():
    days = pd.bdate_range("2020-01-01", periods=253).strftime("%Y-%m-%d").tolist()
    nav = [100, 50, 80, 100] + [110] * 249
    out = metrics.series_stats(days, nav, 100, [100] * 253, 32, [50] * 253, [])
    assert out["cumulative_excess"] == pytest.approx(0.1)
    assert out["annual_excess"] == pytest.approx(1.1 ** (365.2425 / 352) - 1)
    assert out["risk"]["max_recovery"] == 2 and out["risk"]["required_gain"] == 1
    assert out["risk"]["beta"] is None
    assert (
        out["rolling"]["30d"]["count"] == 224
        and out["distribution"]["month"]["count"] == 12
    )
    assert twr([(100, 110), (210, 231)]) == pytest.approx(0.21)
    assert xirr([(0, -100), (365, 110)]) == pytest.approx(0.10)
    with pytest.raises(ValueError):
        metrics.series_stats(days, nav, 100, [100] * 2, 1, [], [])


def test_rust_path_parity_and_short_sample():
    a = np.array([-0.1, 0.02, 0.03, -0.02, 0.12] * 10)
    ix = np.random.default_rng(1).integers(len(a), size=(10, 13), dtype=np.uint32)
    assert np.allclose(
        metrics._paths(a, ix, 252, 20), metrics._paths(a, ix, 252, 20, False)
    )
    assert metrics.simulate(a[:10], 100, 2, 0.1, 1000) is None
    # The final computation batch can be shorter than the five displayed paths.
    assert (
        metrics.simulate(a, 513, 2, 0.1, 1000)["examples"]
        == metrics.simulate(a, 512, 2, 0.1, 1000)["examples"]
    )
    r = metrics.simulate(a, 100, 1, 0.1, 1000)
    assert r == metrics.simulate(a, 100, 1, 0.1, 1000)
    assert r["loss_above"]["50"] <= r["loss_above"]["10"] <= r["loss"]
    assert r["paths"] == 100 and len(r["examples"]) == 5


def test_hac_and_data_mining():
    v = np.random.default_rng(4).normal(size=200)
    r = metrics.hac(np.repeat(v, 4), 128)
    assert r["effective"] < 400 and r["p_adjusted"] >= r["p"]
    assert r["adjusted"][0] < r["ci"][0]
    assert not metrics.hac(np.ones(100))["ci"]


def test_ledger_authenticity_and_no_double_fee(isolated):
    t = tape()
    t.p.dividend[2, 0] = 1.0
    a = run(t, targets={0: {0: 0.1}, 2: {}})
    row = summarize(a, t.days, [])
    row["ledger"] = [q.history.put(a.log)]
    problems, trips, *_ = review.audit_ledger(t.days, row, a.c.model_dump())
    assert not problems and trips[0]["net"] == a.closed[0] / 100
    assert trips[0]["cost"] == row["metrics"]["cost_usd"]
    fill = next(e for e in a.log[1]["events"] if e["status"] == "FILLED")
    fill["decision"] = fill["time"]
    fill["execution_cost"] += 10
    a.log[1]["reserved"] += 1
    row["ledger"] = [q.history.put(a.log)]
    assert len(review.audit_ledger(t.days, row, a.c.model_dump())[0]) >= 4


def test_fold_maturity_and_dropped_dates():
    days = ["2020-03-01", "2020-03-02"]
    fold = dict(
        training=["2019-01-01", "2019-11-01"],
        maturity="2019-12-01",
        validation=["2019-12-02", "2020-01-30"],
        validation_maturity="2020-02-28",
        test=days,
        published=days[0],
    )
    assert not review.fold_issues(days, [fold])
    assert review.fold_issues(days, [dict(fold, validation_maturity=days[0])])
    assert review.fold_issues(days, [dict(fold, test=[days[1]] * 2)])


def evidence(**overrides):
    return dict(
        dict(
            strategy="ai",
            invalid=[],
            missing=[],
            independent=True,
            limit=0.1,
            metrics=dict(
                net_return=0.4,
                cagr=0.14,
                sharpe=1.4,
                calmar=1.5,
                profit_factor=1.8,
                max_drawdown=0.07,
                frozen=False,
            ),
            trades=dict(count=200, expectation=3, ci=[1, 5]),
            days=3000,
            effective=80,
            statistics=dict(
                excess=dict(mean=0.002, p_adjusted=0.01, adjusted=[0.001, 0.003])
            ),
            oos_days=800,
            positive_years=0.7,
            concentrated=False,
            stress_ready=True,
            costs_complete=True,
            capacity=[10000],
        ),
        **overrides,
    )


@pytest.mark.parametrize(
    "case,level",
    [
        (dict(invalid=["未来数据泄漏"]), 1),
        (dict(invalid=["部分市场冒充完整股票池"]), 1),
        (dict(invalid=["虚假成交"]), 1),
        (dict(overfit=True), 4),
        (dict(contaminated=True), 4),
        (dict(cost_failure=True), 7),
        (dict(after_operations=-0.01), 7),
        (dict(stress_breach=True), 6),
        (dict(trades=dict(count=500, expectation=-1, ci=[-2, 0])), 3),
    ],
)
def test_veto_cannot_be_offset_by_score(case, level):
    out = policy.assess(evidence(**case))
    assert out["admission_status"] == "REJECTED" and not out["paper_allowed"]
    assert out["layers"][level - 1]["status"] == policy.FAIL


def test_insufficient_and_concentrated():
    base = evidence()
    assert policy.assess(base)["admission_status"] == "HISTORICAL_PASSED"
    assert policy.score(base)["grade"] is None
    for case in [
        dict(trades=dict(count=5, expectation=1, ci=None)),
        dict(independent=False),
        dict(missing=["退市对价"]),
    ]:
        assert (
            policy.assess(evidence(**case))["admission_status"]
            == "INSUFFICIENT_EVIDENCE"
        )
    for key in ("concentrated", "bear_loss"):
        assert policy.assess(evidence(**{key: True}))["admission_status"] == "WATCHLIST"
    base["metrics"]["max_drawdown"] = 0.11
    assert policy.assess(base)["admission_status"] == "REJECTED"
    old = evidence()["metrics"]
    newer = dict(old, max_drawdown=0.09, net_return=0.6, sharpe=1.8)
    assert not profit_intake.compare_versions(newer, old)["improved"]


def test_no_return_from_retired_and_no_archive_credit(isolated):
    assert policy.drift([], True) == "SUSPENDED"
    for n, state in [
        (5, "INSUFFICIENT_EVIDENCE"),
        (30, "WATCHLIST"),
        (60, "DEGRADED"),
        (120, "SUSPENDED"),
        (180, "RETIRED"),
    ]:
        assert policy.drift([-0.001] * n) == state
    assert policy.drift([0.02] * 250, False, "RETIRED") == "RETIRED"
    with jobs.connect() as db:
        jobs.sql(
            db,
            "INSERT INTO paper_days VALUES(?,?,?,?)",
            ("r", "2026-01-01", "s", json.dumps(dict(archive=True))),
        )
        assert (
            watch.observe(db, "r", 1, dict(day="2026-01-02", daily_return=0))["days"]
            == 1
        )
        watch.publish(db, "r", dict(day="2026-01-02", state="RETIRED"))
        with pytest.raises(ValueError):
            watch.require_promotion(db, "r", {}, "paper")
        assert watch.current(db, "r") in watch.BLOCK
        assert watch.tasks(db)[0]["center"] == "交易策略中心"


def test_bounds_and_security(isolated):
    with pytest.raises(ValueError):
        q.Request(drawdown=0.25)
    with pytest.raises(ValueError):
        q.Request(paper_allowed=True)
    with pytest.raises(ValueError):
        q.Request(max_experiments=1).configuration()
    c, n = q.Request().configuration()
    assert n <= 360 and c.drawdown == policy.LIMIT and len(c.strategies) == 10
    assert dashboard()["runs"] == []
    assert not dashboard()["live_trading"]


def test_queue_lease_recovery_and_failure(isolated, monkeypatch):
    with jobs.connect() as db:
        jobs.sql(
            db,
            """INSERT INTO historical_runs(id,fingerprint,config,plan,created,changed,state,note,priority)
                    VALUES('h','f','{}','{}','a','a','done','',1)""",
        )
    monkeypatch.setattr(q.history, "submit", lambda c: "h")
    uid = q.register(q.Request())
    assert q.register(q.Request()) == uid
    assert q.claim()[0]["id"] == uid and q.claim() is None
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE profit_queue SET lease=0 WHERE id=?", (uid,))
    assert q.process()
    assert dashboard()["runs"][0]["state"] == "failed"
    with jobs.connect() as db:
        with pytest.raises(ValueError):
            q.read(db, uid)
    assert q.register(q.Request()) != uid


def test_export_preserves_sealed_bytes_and_signed_zeros(isolated):
    import gzip
    import sqlite3

    payload = dict(validation_id="s", metric=-0.0, name="趋势", samples=[0.125, 1e-10])
    seal = q.history.put(payload)
    with jobs.connect() as db:
        jobs.sql(
            db,
            """INSERT INTO historical_runs(id,fingerprint,config,plan,created,changed,state,note,priority)
               VALUES('h','f','{}','{}','a','a','done','',1)""",
        )
        jobs.sql(
            db,
            """INSERT INTO profit_queue(id,backtest_id,fingerprint,rule_version,config,created,changed,
                  state,note,attempts,source) VALUES('s','h','f','v','{}','a','a','done','',1,'test')""",
        )
        jobs.sql(
            db,
            "INSERT INTO profit_evidence VALUES(?,?,?,?,?)",
            ("s", seal, "a", "b", "{}"),
        )
    file = jobs.ROOT / "historical" / seal[:2] / (seal + ".gz")
    assert export_record("s")["document"].encode() == gzip.decompress(file.read_bytes())
    jobs.migrate()
    with jobs.connect() as db:
        for statement in (
            "UPDATE profit_evidence SET seal='fake' WHERE validation_id='s'",
            "DELETE FROM profit_evidence WHERE validation_id='s'",
            "INSERT OR REPLACE INTO profit_evidence VALUES('s','fake','a','b','{}')",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                db.execute(statement)
        assert q.read(db, "s") == payload


def test_watch_paper_gap_requires_same_run_and_past_windows(isolated):
    hist = dict(nav=[100.0] * 31 + [105.0], frozen=False)
    report = dict(
        run_id="a",
        backtest=dict(
            dates=pd.bdate_range("2023-01-02", periods=32)
            .strftime("%Y-%m-%d")
            .tolist(),
            strategies=dict(ensemble=hist),
        ),
    )
    assert not watch.comparison("b", "2024-01-01", report, 30, 0)
    assert not watch.comparison("a", "2023-01-03", report, 30, 0)
    assert not watch.comparison("a", "2024-01-01", report, 60, 0)
    with jobs.connect() as db:
        for i in range(1, 30):
            d = dict(
                day=f"2024-01-{i:02d}",
                daily_return=0,
                timely=True,
                prospective=True,
                archive=False,
                model_version=1,
                model_state="paper",
            )
            jobs.sql(
                db,
                "INSERT INTO paper_days VALUES(?,?,?,?)",
                ("a", d["day"], "s", json.dumps(d)),
            )
        today = dict(day="2024-01-30", daily_return=0.01)
        windows = watch.observe(db, "a", 1, today, report=report)["windows"]
        assert windows["30"]["comparison"]["delta"] == pytest.approx(-0.015)
        assert not watch.observe(db, "a", 2, today, report=report)["windows"]
    hist["frozen"] = True
    assert not watch.comparison("a", "2024-01-01", report, 30, 0)
