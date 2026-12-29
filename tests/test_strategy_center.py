"""Synthetic fault injection only. Historical evidence is stored outside these fixtures."""

import json
from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from afq import data, jobs, strategy_jobs as queue
from afq.api import app
from afq.strategy_rules import NAMES, Plan, Rule, preset, regime
from afq.strategy_risk import Budget, brake, lot, protect
from afq.strategy_engine import (
    Account,
    Position,
    assess,
    exit_signal,
    protection,
    replay,
)
from afq.strategy_study import evolve
from .test_pipeline import TOKEN, fixture, local_env


def panel(n=12):
    dates = pd.date_range("2020-06-01", periods=n, freq="B")
    x = dict(
        ma_20=0.01,
        return_20=0.03,
        return_1=0.01,
        return_60=0.01,
        return_5=0.01,
        factor=0.75,
        prob=0.8,
        mu=0.08,
        tail=0.045,
        uncertainty=0.04,
        vol_20=0.015,
        ma_5=0.01,
        ma_60=0.025,
        slope=0.02,
        macd_relative=0.01,
        channel=0.7,
        market_return=0.012,
        acceleration=0.01,
        rsi14=0.6,
        volume_ratio=1.1,
        gap_reversal=0.0,
        atr14=0.02,
    )
    return SimpleNamespace(
        symbols=["ABC"],
        days=dates.strftime("%Y-%m-%d").tolist(),
        dates=dates,
        arrays=dict(
            open=[[10000] for _ in dates],
            close=[[10000] for _ in dates],
            dividend=np.zeros((n, 1)),
            split=np.ones((n, 1)),
        ),
        capacity=[[1000000]] * n,
        rows=[[x.copy()] for _ in dates],
        sectors=["A"],
        edges=[dict.fromkeys(NAMES, 0.035)] * n,
        regimes=[["上涨"]] * n,
        eligible=[[True]] * n,
        amount=[[50000000]] * n,
        corr=[[[1.0]]] * n,
        model=["fold1"] * n,
        clock=dates,
        expiry=dates,
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"legs": ["ma", "ma"]},
        {"legs": ["ma", "revert"], "mode": "all"},
        {"legs": ["hold", "multi"]},
        {"legs": ["unknown()"]},
        {"legs": ["multi"], "stop": 0},
        {"legs": ["ai"], "threshold": 101},
        {"legs": ["ai"], "allow_leverage": True},
        {"legs": ["ai"], "regimes": ["未知"]},
        {"legs": ["ma"], "weight": 1001},
        {"legs": ["ma"], "profit": 300, "stop": 500},
    ],
)
def test_closed_grammar(bad):
    with pytest.raises(ValueError):
        Rule(**bad)


def test_presets_equivalence_and_regimes():
    assert len({preset(k).key() for k in NAMES}) == len(NAMES)
    assert Rule(legs=["ma", "ai"]).key() == Rule(legs=["ai", "ma"]).key()
    assert regime(float("nan"), 0.01, 0.5, 1.0, 0.1) == ["未知"]
    assert {"强势下跌", "极端恐慌", "高波动", "流动性紧张"} <= set(
        regime(-0.095, 0.04, 0.1, 0.1, 0.0)
    )
    assert "转换期" in regime(0.02, 0.01, 0.4, 1.0, -0.01)


def test_capital_competition_and_cash_floor():
    n = 15
    shares = [0] * n
    b = Budget(1000000, 430000, shares, shares, list(range(n)), np.eye(n), 1.0)
    for i in range(n):
        b.request(i, 1000, 10, 10000, 1000000, 100)
    assert 220000 <= sum(b.values) <= 230000 and b.cash >= 0
    assert max(b.values) <= 100000 and sum(b.risks) <= 30000
    for sectors, correlations in [
        (["?"] * n, np.eye(n)),
        (list(range(n)), np.ones((n, n))),
    ]:
        b = Budget(1000000, 1000000, shares, shares, sectors, correlations, 1.0)
        for i in range(n):
            b.request(i, 1000, 10, 10000, 1000000, 100)
        assert 245000 <= sum(b.values) <= 250000


def test_cost_and_uncertainty_veto():
    d = panel()
    for change in [
        dict(prob=float("nan")),
        dict(mu=0.0001),
        dict(factor=np.nan),
        dict(vol_20=0.3),
        dict(uncertainty=-1),
    ]:
        assert assess(
            preset("ai"),
            dict(d.rows[0][0], **change),
            {},
            ["上涨"],
            True,
            10000,
            1e8,
            100,
            5,
            1e7,
        )[-1]
    assert assess(
        preset("ai"), d.rows[0][0], {}, ["极端恐慌"], True, 10000, 1e8, 100, 5, 1e7
    )[-1]


def test_budget_protection_and_atr():
    assert protect(0, 10000, 12000, 450, 500) == 11400
    assert protect(11400, 10000, 12000, 600, 1000) == 11400
    assert lot(100000, 100000, 1000, 100, 10, 1000) > lot(
        100000, 100000, 1000, 100, 20, 1000
    )
    assert protection(preset("adaptive"), dict(atr14=0.01))[0] == 200
    assert brake(9000, 10000, 9000, 9000, 9000, 0)[1] == 0
    assert brake(9200, 10000, 9200, 9200, 9200, 0)[1] == 0.5
    assert brake(9800, 10000, 10000, 10000, 10000, 0)[1] == 0
    assert brake(10000, 10000, 10000, 10000, 10000, 5)[1] == 0
    assert brake(10000, 10000, 10000, 10000, 10000, 0, True)[1] == 0


def test_restart_gap_and_partial_exit():
    d = panel()
    d.arrays["open"][2] = [8000]
    d.arrays["close"][2] = [8100]
    d.capacity[1] = [3000]
    records = []
    rule = Rule(legs=["ma", "ai"], interval=1)
    normal = replay(d, rule, (0, 5), trace=records.append)
    assert normal == replay(d, rule, (0, 5), restart=True)
    assert records[0]["fills"] == []
    buy = records[1]["fills"][0]
    assert len(records[1]["fills"]) == 1 and len(buy["allocations"]) == 2
    assert sum(v["shares"] for v in buy["allocations"].values()) == buy["quantity"]
    gap = records[2]["fills"][0]
    assert gap["trigger"] == "跳空保护" and gap["price_cents"] < 8000
    assert gap["quantity"] == -3 and gap["status"] == "partial_cancelled"
    assert records[3]["fills"][0]["quantity"] == 3 - buy["quantity"]
    assert records[3]["rows"][0]["held"] == 0


def test_stop_precedes_buy_and_account_precedes_profit():
    v = panel().rows[0][0]
    s = Position(floor=9900)

    def signal(price, account=""):
        return exit_signal(
            s, 100, 10000, price, 2, preset("adaptive"), v, ["上涨"], account, True, 0
        )

    assert signal(9700) == (100, "止损")
    assert signal(11000, "紧急停止") == (100, "紧急停止")
    assert signal(10600) == (50, "分批止盈")
    assert signal(11000) == (100, "止盈")


@pytest.mark.parametrize(
    "cause", ["expired", "halted", "duplicate", "gap", "emergency", "missing"]
)
def test_open_risks(cause):
    d = panel()
    s = Account(1)
    s.mark(d, 0)
    r = s.decide(d, 0, preset("ai"), 0)[0]
    assert r["quantity"] > 0
    order = dict(
        r,
        due=d.days[2 if cause == "expired" else 1],
        decision=d.days[0],
        version="v",
        model="m",
    )
    s.pending = [order] * (2 if cause == "duplicate" else 1)
    with pytest.raises(ValueError):
        s.decide(d, 0, preset("ai"), 0)
    if cause == "gap":
        d.arrays["open"][1] = [10300]
    if cause == "missing":
        d.arrays["open"][1] = [0]
        with pytest.raises(ValueError):
            s.open(d, 1)
        assert not s.book.seen
        return
    events = s.open(
        d,
        1,
        emergency=cause == "emergency",
        halted=["ABC"] if cause == "halted" else [],
    )
    assert len(s.book.seen) == int(cause == "duplicate")
    assert events[-1]["status"] == "rejected"
    with pytest.raises(ValueError):
        s.open(d, 1)


def test_no_averaging_down_and_staged_add():
    d = panel()
    d.arrays["close"][2] = [9800]
    d.arrays["close"][3] = [10200]
    d.arrays["open"][4] = [10200]
    d.rows[2][0]["mu"] = 0.12
    d.rows[3][0]["mu"] = 0.12
    daily = []
    replay(d, Rule(legs=["ai"], staged=True, interval=1), (0, 6), trace=daily.append)
    assert daily[2]["rows"][0]["quantity"] == 0
    assert daily[3]["rows"][0]["action"] == "加仓"
    assert daily[4]["fills"][0]["quantity"] > 0


def test_controlled_search_early_stop():
    plan = Plan(snapshot="1" * 20, population=2, generations=4, patience=1)

    def run(rule):
        return dict(
            nav=[100] * 10,
            frozen=False,
            metrics=dict(closed=0, turnover=0),
            triggers={},
        )

    log, _ = evolve(plan, [preset("multi"), preset("adaptive")], run, lambda _: None)
    assert len(log) == 4 and len(set(x["id"] for x in log)) == 4


def test_api_versions_queue_and_tamper(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    client = TestClient(app, headers={"Authorization": "Bearer " + TOKEN})
    url = "/api/v1/strategies"
    assert client.get(url).status_code == 200
    a = dict(name="long" * 15, rule=dict(legs=["ai", "momentum"]))
    original = client.post(url + "/versions", json=a).json()
    assert original["revision"] == 1
    assert client.post(url + "/versions", json=a).status_code == 422
    changes = dict(a, revision=1, code=original["code"], enabled=False)
    assert client.post(url + "/versions", json=changes).json()["revision"] == 2
    assert client.post(url + "/versions", json=changes).status_code == 422
    assert client.post(
        url + "/versions", json=dict(changes, revision=2, restore=1)
    ).json()["enabled"]
    src = tmp_path / "bars.csv"
    fixture(1055).assign(member=True).to_csv(src, index=False)
    raw, m = data.snapshot(tmp_path, src)
    plan = dict(snapshot=m["snapshot"], champions=[original["code"]])
    response = client.post(url + "/runs", json=plan)
    assert response.status_code == 202, response.text
    jid = response.json()["id"]
    assert client.post(url + "/runs", json=plan).status_code == 422
    assert client.post(url + "/runs/" + jid + "/pause").status_code == 200
    assert not queue.claim()
    assert client.post(url + "/runs/" + jid + "/continue").status_code == 200
    run, owner = queue.claim()
    assert json.loads(run["cfg"])["manual"][original["code"]]["revision"] == 3
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE strategy_runs SET lease=0 WHERE id=?", (jid,))
    assert queue.claim()[1] != owner
    assert client.post(url + "/runs/" + jid + "/cancel").status_code == 200
    with jobs.connect() as db:
        jobs.sql(
            db,
            "INSERT INTO strategy_evidence VALUES(?,?,?)",
            (jid, "a" * 64, data.utc()),
        )
    data.atomic(queue.folder(jid) / ("a" * 64 + ".json"), b"{}")
    assert client.get(url + "/runs/" + jid).status_code == 422


def test_review_round_trips():
    from afq.strategy_review import round_trips

    def day(held, size, net):
        return dict(
            day="2020-01-01",
            rows=[dict(symbol="A", held=held)],
            fills=[
                dict(symbol="A", quantity=size, pnl=net, fee_cents=100, impact_cents=25)
            ],
        )

    records = [day(10, 10, None), day(4, -6, -202), day(0, -4, 401)]
    assert not round_trips(records[:2])
    (trade,) = round_trips(records)
    assert trade["net"] == 1.99 and trade["cost"] == 3.75
    with pytest.raises(ValueError):
        round_trips(records[1:])


def test_continuation_is_bounded_and_uses_search_only(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    src = tmp_path / "bars.csv"
    fixture(1055).assign(member=True).to_csv(src, index=False)
    raw, m = data.snapshot(tmp_path, src)
    sid = m["snapshot"]
    with pytest.raises(ValueError):
        Plan(snapshot=sid, population=9, generations=3, retry_once=True)
    plan = Plan(snapshot=sid, population=6, generations=3, retry_once=True)
    r = Rule(legs=["ma"], days=25)
    with jobs.connect() as db:
        jid = queue.submit(db, plan)
        cfg = json.loads(
            jobs.sql(db, "SELECT cfg FROM strategy_runs").fetchone()["cfg"]
        )
        jobs.sql(db, "UPDATE strategy_runs SET state='done'")
        report = dict(
            config=cfg,
            qualified=0,
            selected=r.key(),
            search=[dict(generation=1, score=1.0, id=r.key(), rule=r.model_dump())],
        )
        payload = json.dumps(report).encode()
        seal = data.digest(payload)
        data.atomic(queue.folder(jid) / (seal + ".json"), payload)
        jobs.sql(
            db, "INSERT INTO strategy_evidence VALUES(?,?,?)", (jid, seal, data.utc())
        )
    client = TestClient(app, headers={"Authorization": "Bearer " + TOKEN})
    url = f"/api/v1/strategies/runs/{jid}/extend"
    child = client.post(url)
    assert child.status_code == 202, child.text
    child_id = child.json()["id"]
    with jobs.connect() as db:
        rec = jobs.sql(
            db, "SELECT cfg FROM strategy_runs WHERE id=?", (child_id,)
        ).fetchone()
        cfg = json.loads(rec["cfg"])
        assert cfg["lineage"]["run"] == jid and cfg["lineage"]["exclude"] == [r.key()]
        assert cfg["manual"]["previous"]["id"] == r.key()
        assert cfg["prior"] == 29 and cfg["plan"]["seed"] == plan.seed + 1
        assert not cfg["plan"]["retry_once"]
        queue.control(db, child_id, "cancel")
    assert client.post(url).status_code == 422
