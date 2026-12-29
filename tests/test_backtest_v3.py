"""Synthetic invariants only. No fixture contributes to the acceptance returns."""

from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest

from afq import backtest_jobs as queue, jobs
from afq.backtest_data import Config, forecast, universe
from afq.backtest_engine import Account, lag, match, trigger
from afq.backtest_analysis import period_metrics, bootstrap, review, summarize
from afq.execution import Ledger, Order, execute
from afq.data import sessions


def tape(n=8):
    calendar = sessions("2024-05-20", "2026-12-01").iloc[:n]
    shape = (n, 3)

    def full(v):
        return np.full(shape, v)

    p = SimpleNamespace(
        symbols=["A", "B", "SPY"],
        opening=full(100.0),
        close=full(100.0),
        high=full(101.0),
        low=full(99.0),
        split=full(1.0),
        dividend=full(0.0),
        volume=full(100000.0),
        member=full(True),
        halted=full(False),
    )
    return SimpleNamespace(
        p=p,
        days=calendar.index.strftime("%Y-%m-%d").tolist(),
        opens=calendar.open.astype(str).tolist(),
        closes=(calendar.close + pd.Timedelta(minutes=5)).astype(str).tolist(),
        opening=full(True),
        valid=full(True),
        adv=full(100000.0),
        x=np.zeros((*shape, 8)),
        eligible=full(True),
        y=full(0.01),
    )


def run(t, c=None, case="base", targets=None):
    return Account(t, c or Config(), "ma", case).run(
        0,
        len(t.days),
        {i: ({"ma": goal}, {}, "") for i, goal in (targets or {0: {0: 0.1}}).items()},
        lambda: None,
    )


def fills(acc):
    return [
        e
        for row in acc.log
        for e in row["events"]
        if e["status"] in {"FILLED", "PARTIALLY_FILLED"}
    ]


def test_open_only_and_paper_parity():
    t = tape()
    t.p.opening[1, 0] = 104
    baseline = run(t)
    t.p.high[1, 0] = 1000
    t.p.close[1, 0] = 150
    t.p.volume[1, 0] = 1
    result = run(t)
    first = fills(result)[0]
    assert fills(baseline)[0] == first
    assert (
        first["time"] == t.opens[1] and first["decision"] == t.closes[0] < first["time"]
    )
    book = Ledger(10_000_000, 1)
    receipt = execute(book, Order([100]), [10400], [100], ["A"], t.days[1], t.days[0])[
        0
    ]
    assert first["price"] == receipt["price_cents"] and book.cash == first["cash"]
    assert sum(result.cost.values()) == first["execution_cost"] + first["commission"]
    assert baseline.daily[-1][0] == 10_000_000 - 40000 - sum(baseline.cost.values())
    assert run(t, case="delay").book.seen.keys() == {"ma-1-2"}


@pytest.mark.parametrize(
    "day,days",
    [("1995-06-06", 5), ("1995-06-07", 3), ("2017-09-05", 2), ("2024-05-28", 1)],
)
def test_historical_transitions(day, days):
    assert lag(day, "historical") == days


def test_shared_capacity_limits_stop_and_fok():
    assert match(3000, 5000, 0, 10000, 5) == (3000, 10005)
    assert match(4000, 5000, 3000, 10000, 5) == (2000, 10005)
    assert match(4000, 5000, 3000, 10000, 5, 0, True) == (0, 0)
    assert (
        match(10, 100, 0, 9800, 1, 9800) == match(-10, 100, 0, 9800, 1, 9800) == (0, 0)
    )
    assert (
        trigger(100, 110, 90, 95, 108) == -2
        and trigger(100, 110, 90, 95, 108, True) == 2
    )
    t = tape()
    t.p.opening[1, 0] = 110
    acc = run(t, Config(execution="stop_limit"))
    assert not fills(acc) and acc.reserved == 0
    t.p.opening[1, 0] = 100
    t.p.opening[2, 0] = 85
    t.p.opening[3, 0] = 80
    t.p.low[2:4, 0] = [85, 80]
    exit_fill = fills(run(t, Config(stop=500)))[1]
    assert exit_fill["price"] < 8000
    assert exit_fill["decision"] < t.opens[2] < exit_fill["time"] == t.opens[3]
    with pytest.raises(ValueError):
        Config(execution="stop", tif="IOC")
    with pytest.raises(ValueError):
        Config(frame="1Min")


def test_conflict_and_trailing_use_prior_high():
    t = tape()
    t.p.high[2, 0] = 110
    t.p.low[2, 0] = 90
    a = run(t, Config(stop=500, take=800))
    assert a.stats["ambiguous"] == 1
    assert fills(a)[1]["time"] == t.opens[3]
    assert "止损" in fills(a)[1]["signal"]
    t.p.low[2, 0] = 99
    t.p.high[2, 0] = 180
    assert len(fills(run(t, Config(trail=500)))) == 1


@pytest.mark.parametrize("gap", [True, False])
def test_protection_supersedes_resting_gtc_limit(gap):
    t = tape()
    t.p.opening[1, 0] = t.p.low[1, 0] = 99
    t.p.low[2, 0] = 89
    if gap:
        t.p.opening[2, 0] = 90
        t.p.opening[3, 0] = t.p.low[3, 0] = 82
    cfg = Config(execution="limit", tif="GTC", stop=500)
    acc = run(t, cfg, targets={0: {0: 0.1}, 1: {}})
    assert [e["qty"] for e in fills(acc)] == [100, -100]
    assert fills(acc)[1]["time"] == t.opens[3]
    if gap:
        assert fills(acc)[1]["price"] < 8200
    assert "止损" in fills(acc)[1]["signal"]
    assert not acc.pending and not acc.book.qty[0]


def test_freeze_replaces_limit_and_reissues_exit_after_split():
    t = tape()
    t.p.opening[1, 0] = t.p.low[1, 0] = 99
    t.p.close[2, 0] = t.p.low[2, 0] = 80
    t.p.split[3, 0] = 2
    t.p.opening[3:, 0] = t.p.close[3:, 0] = 40
    t.p.low[3:, 0], t.p.high[3:, 0] = 39, 41
    cfg = Config(execution="limit", tif="GTC", drawdown=0.01)
    acc = run(t, cfg, targets={0: {0: 0.1}, 1: {}})
    assert acc.frozen and not acc.pending and not acc.book.qty[0]
    assert [e["qty"] for e in fills(acc)] == [100, -100, -100]
    assert all(e["signal"] == "回撤退出" for e in fills(acc)[1:])
    assert fills(acc)[1]["time"] == t.opens[4]


def test_gtc_partial_expiry_and_quarantine():
    t = tape()
    t.adv[:] = 10000
    a = run(t, Config(tif="GTC"))
    assert a.book.qty[0] == 70 and a.reserved > 0
    a.cancel(0, "operator")
    assert a.reserved == 0
    assert run(t, Config(tif="DAY")).book.qty[0] == 10
    assert not fills(run(t, Config(tif="FOK")))
    t.p.member[1, 0] = False
    assert not fills(run(t))
    t.p.member[1, 0] = True
    t.p.split[2, 0] = np.nan
    t.p.close[3:, 0] = 10000.0
    b = run(t)
    assert b.stale == {0} and b.mark[0] == 10000
    assert b.daily[-1][2] == 100000


def test_no_double_cash_split_and_settlement():
    t = tape()
    t.p.dividend[2, 0] = 1.0
    t.p.split[2, 0] = 1.5
    t.p.opening[2:, 0] = t.p.close[2:, 0] = 66.67
    # At 0.1% participation the original ADV permits only 100 of 150 shares.
    partial = run(t, Config(settlement="2"), targets={0: {0: 0.1}, 2: {}})
    assert partial.book.qty[0] == 50 and not partial.closed
    # Give the full exit and subsequent 101-share reverse split enough capacity.
    t.adv[:] = 200000
    b = run(t, Config(settlement="2"), targets={0: {0: 0.1}, 2: {}})
    assert b.log[2]["holdings"]["A"][0] == 150
    assert (
        b.log[2]["receivable"] == 15000
        and b.log[2]["available"] == b.log[1]["available"]
    )
    assert b.log[3]["unsettled"] == b.log[4]["unsettled"] > 0
    assert b.log[5]["unsettled"] == 0 and b.log[5]["available"] == b.book.cash
    assert len(b.closed) == 1
    for day in b.log:
        assert day["cash"] == day["available"] + day["unsettled"] + day["reserved"]
        assert day["nav"] == day["cash"] + day["exposure"] + day["receivable"]
    t.p.split[2, 0] = 0.5
    t.p.dividend[2, 0] = 0
    r = run(t, targets={0: {0: 0.101}})
    assert r.fractional == 10000 and r.book.qty[0] == 50
    assert summarize(r, t.days, [])["metrics"]["unresolved"] == 100


def test_rolling_maturity_cache_and_no_future_labels(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    t = tape(550)
    rng = np.random.default_rng(7)
    t.x = rng.normal(size=t.x.shape)
    t.y = rng.normal(0, 0.01, t.y.shape)
    c = Config(train=126, test=63)
    active = universe(t, c)
    folds, p = forecast(t, c, active, 300, 550)
    for f in folds:
        assert (
            f["maturity"] < f["validation"][0] < f["validation_maturity"] < f["test"][0]
        )
    t.y[280:] *= -1
    assert forecast(t, c, active, 300, 550)[0][0] == folds[0]
    plan = {"dataset": "test", "code": "test", "calendar": "test"}
    a = queue.predict_cached(t, c, active, 300, 550, plan, lambda: None)
    monkeypatch.setattr(queue, "forecast", lambda *args: pytest.fail("cache miss"))
    b = queue.predict_cached(t, c, active, 300, 550, plan, lambda: None)
    assert a[2] == b[2] and np.array_equal(a[1][300][1], b[1][300][1])


def test_metrics_and_replay_guards():
    r = period_metrics(tape().days[:3], np.array([100, 150, 105]), 100)
    assert r["max_drawdown"] == pytest.approx(0.30)
    x = np.arange(-0.03, 0.03, 0.001)
    assert bootstrap(x, 1, 100, 0.25) == bootstrap(x, 1, 100, 0.25)
    assert not review({})["paper_allowed"]


@pytest.fixture
def licensed_archive(monkeypatch):
    import json
    from afq import center_governance
    # The queue tests replace pin() with an in-memory plan, without an on-disk partition.
    monkeypatch.setattr(center_governance,"require_archive",lambda sid,purposes: None)
    grant=dict(evidence="isolated fixture",expires="2099-01-01T00:00:00Z",
               uses=["local","retention","factor","backtest","validation","training"])
    monkeypatch.setenv("AFQ_DATA_GRANTS",json.dumps(dict(local=grant,yahoo=grant)))


def test_queue_resume_and_seal(tmp_path, monkeypatch,licensed_archive):
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    jobs.migrate()
    c = Config(period="1y", strategies=["cash"], stress=[])
    monkeypatch.setattr(
        queue, "pin", lambda c: dict(dataset="test", experiments=1, incomplete_days=0)
    )
    jid = queue.submit(c)
    assert queue.submit(c) == jid
    queue.control(jid, "pause")
    assert queue.claim() is None
    queue.control(jid, "continue")
    assert queue.claim()[0]["id"] == jid
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE historical_runs SET lease=0 WHERE id=?", (jid,))
    assert queue.claim()[0]["id"] == jid
    queue.control(jid, "cancel")
    assert queue.claim() is None
    seal = queue.put(dict(v=1))
    assert queue.get(seal) == {"v": 1}
    (tmp_path / "historical" / seal[:2] / (seal + ".gz")).write_bytes(b"broken")
    with pytest.raises(ValueError):
        queue.get(seal)


def test_review_requires_same_sealed_history_and_marks_stale(tmp_path, monkeypatch,licensed_archive):
    from fastapi import HTTPException
    from afq import backtest_api as api, profit_policy, profit_jobs
    from afq.data import save, utc
    from afq.strategy_rules import encode

    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    jobs.migrate()
    plan = dict(dataset="d1", code=queue.code_id(), experiments=1, incomplete_days=0)
    monkeypatch.setattr(queue, "pin", lambda c: plan)
    save(tmp_path / "history/latest.json", {"snapshot": "d1"})
    jid = queue.submit(Config(strategies=["ai"], stress=[]))
    now = utc()
    seal = queue.put({"backtest_id": jid})
    with jobs.connect() as db:
        jobs.sql(
            db,
            "INSERT INTO historical_evidence VALUES(?,?,?,?,?)",
            (jid, "fp", seal, now, "{}"),
        )
    assert api.review(jid) == dict(state="unreviewed", paper_allowed=False)
    review = dict(
        validation_id="v",
        backtest_ids=[jid],
        backtest_seal=seal,
        dataset_version="d1",
        completed_at=now,
        plan=plan,
        validation_rule_version=profit_policy.VERSION,
        config={"code": profit_jobs.version()},
        results={
            "ai": dict(
                admission_status="REJECTED",
                validation_status="验证失败",
                risk_level="高",
                evidence_confidence="低",
                feedback=[dict(center="因子库", task="复核因子衰减")],
            )
        },
    )
    with jobs.connect() as db:
        jobs.sql(
            db,
            """INSERT INTO profit_queue
                 (id,backtest_id,fingerprint,rule_version,config,created,changed,state,note,attempts,source)
                 VALUES(?,?,?,?,?,?,?,'done','',1,'manual')""",
            ("v", jid, "f", profit_policy.VERSION, encode(review["config"]), now, now),
        )
        jobs.sql(
            db,
            "INSERT INTO profit_evidence VALUES(?,?,?,?,?)",
            ("v", queue.put(review), now, now, "{}"),
        )
    data = api.review(jid)
    assert not data["paper_allowed"] and not data["stale"]
    assert data["results"] == review["results"]
    save(tmp_path / "history/latest.json", {"snapshot": "d2"})
    assert api.review(jid)["stale"]
    # A later review can refer to a mismatched backtest. Sealed evidence cannot
    # be edited in place, so keep the first review available for audit.
    invalid = review | {"validation_id": "v2", "backtest_seal": "wrong"}
    with jobs.connect() as db:
        jobs.sql(
            db,
            """INSERT INTO profit_queue
                 (id,backtest_id,fingerprint,rule_version,config,created,changed,state,note,attempts,source)
                 VALUES(?,?,?,?,?,?,?,'done','',1,'manual')""",
            ("v2", jid, "f2", profit_policy.VERSION, encode(invalid["config"]), now, now),
        )
        jobs.sql(
            db,
            "INSERT INTO profit_evidence VALUES(?,?,?,?,?)",
            ("v2", queue.put(invalid), now, now, "{}"),
        )
        assert profit_jobs.read(db, "v") == review
    with pytest.raises(HTTPException) as error:
        api.review(jid)
    assert error.value.status_code == 409
