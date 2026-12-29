"""Isolated clocks and deterministic prices only. No paper or broker accounts."""

import json
import os
import sqlite3

import numpy as np
from afq.strategy_portfolio import estimate

import pytest
from fastapi.testclient import TestClient

from afq import data, feeds, jobs, strategy_continuous as c, strategy_jobs as queue
from afq import strategy_evolution as ev, strategy_managed as managed
from afq.api import app
from afq.policy import CAPITAL, FORWARD_MIN
from afq.strategy_rules import Plan, Rule
from .test_pipeline import TOKEN, fixture, local_env
from .test_automation import batch, move_clock

URL = "/api/v1/strategies/continuous"


@pytest.mark.parametrize(
    "method",
    [
        "cvar",
        "hrp",
        "max_diversification",
        "black_litterman",
        "market_cap",
        "factor_score",
        "ai_return",
    ],
)
def test_conditional_optimization(method):
    rng = np.random.default_rng(19)
    raw = rng.normal(0, 0.01, (60, 5))
    raw[:, 1] = raw[:, 0]
    raw[2, 2] = -0.35
    market = estimate(raw, [0.4, 0.3, 0.1, 0.9])
    assert Rule(legs=["ma"], allocation=method).allocation == method
    args = (
        [True, True, True, False],
        [0.03, 0.02, 0.04, 0.08],
        [0.0] * 4,
        0.08,
        20,
        0.0005,
    )
    result = market.allocate(method, *args, scores=[0.1, 0.2, 0.3, 1.0])
    assert (
        set(result) == {0, 1, 2}
        and 0 < max(result.values()) <= 0.08
        and min(result.values()) >= 0
    )
    if method in ("hrp", "cvar", "max_diversification"):
        assert result[2] < max(result[0], result[1])
    if method in ("market_cap", "factor_score", "ai_return"):
        assert result[0] < result[1] < result[2]
    if method == "market_cap":
        with pytest.raises(ValueError):
            market.allocate(method, *args, scores=[1, 2, None, None])
    if method == "ai_return":
        assert not market.allocate(method, *args, scores=[-0.1, -0.2, -0.3, 1])


def study(tmp_path, monkeypatch, *, days=1215, device="auto"):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    src = tmp_path / "synthetic.parquet"
    bars = fixture(days).assign(member=True)
    cal = data.sessions(bars.date.min(), bars.date.max())
    bars[bars.date < cal.index[1210]].to_parquet(src, index=False)
    _, meta = data.snapshot(tmp_path, src)
    with jobs.connect() as db:
        jid = queue.submit(
            db,
            Plan(snapshot=meta["snapshot"], population=2, generations=1, device=device),
        )
    assert queue.process()
    return jid, meta, cal, bars


def test_replay_restart_and_rights(tmp_path, monkeypatch):
    jid, meta, _, _ = study(tmp_path, monkeypatch)
    api = TestClient(app, headers={"Authorization": "Bearer " + TOKEN})
    assert TestClient(app).get(URL).status_code == 401
    context_url = "/api/v1/strategies/portfolio-context"
    assert TestClient(app).get(context_url).status_code == 401
    assert api.get(context_url + "?study=invalid").status_code == 422
    ctx = api.get(context_url).raise_for_status().json()
    assert ctx["selected"] == jid and ctx["rules"]["forward_days"] == FORWARD_MIN
    assert ctx["modes"]["rehearsal"]["ready"]
    assert not ctx["modes"]["observe"]["ready"]
    assert any("paper" in i["message"] for i in ctx["modes"]["observe"]["issues"])
    assert api.get(URL).json() == []
    assert api.post(URL, json=dict(study=jid, mode="live")).status_code == 422
    refused = api.post(URL, json=dict(study=jid, mode="observe"))
    assert refused.status_code == 422 and "paper" in refused.text
    payload = dict(study=jid, mode="rehearsal")
    uid = api.post(URL, json=payload).raise_for_status().json()["id"]
    view = api.get(context_url + "?study=" + jid).json()["modes"]["rehearsal"]
    assert view["existing"] == uid and not view["ready"]
    assert uid == api.post(URL, json=payload).json()["id"]
    url = URL + "/" + uid
    assert c.run(uid, 17) == 17
    assert api.post(url, json=dict(revision=1, enabled=False)).status_code == 200
    assert c.run(uid) == 0
    assert api.post(url, json=dict(revision=1, enabled=True)).status_code == 422
    assert api.post(url, json=dict(revision=2, enabled=True)).status_code == 200
    assert c.run(uid, 300) == 165 and c.run(uid) == 0
    m = api.get(URL).json()[0]
    assert m["sessions"] == 182 and m["day"] == meta["end"]
    assert "rejected" in [x["event"] for x in m["events"]] and not m["backup"]
    first = api.get(url + "?seq=1").raise_for_status().json()
    assert (
        first["record"]["managed"]["nav"] == CAPITAL
        and not first["record"]["prospective"]
    )
    assert api.get(url + "?seq=0").status_code == 422
    last = api.get(url).raise_for_status().json()
    assert len(last["curve"]) == 182 and set(last["record"]["windows"]) == {
        "20",
        "60",
        "120",
    }
    assert first["head"] == last["head"]
    with jobs.connect() as db:
        assert not jobs.sql(db, "SELECT 1 FROM sim_accounts").fetchone()
        fills = 0
        for r in jobs.sql(db, "SELECT * FROM strategy_sessions ORDER BY seq"):
            day = c.verified(r)
            b = day["managed"]
            assert sum(day["budgets"].values()) == 10000 and b["available"] >= 0
            assert b["nav"] == b["cash"] + b["receivable"] + sum(
                t["reference"] * t["held"] for t in b["rows"]
            )
            assert len(b["rows"]) == len({t["symbol"] for t in b["rows"]})
            assert all(
                t.get("intents", {}).keys() == day["budgets"].keys() for t in b["rows"]
            )
            assert all(f["decision"] < day["day"] for f in b["fills"])
            fills += sum(bool(f.get("quantity")) for f in b["fills"])
        assert fills > 0
        with pytest.raises(sqlite3.IntegrityError):
            jobs.sql(db, "UPDATE strategy_sessions SET day='bogus'")
        jobs.sql(db, "UPDATE strategy_books SET state='{}'")
    with pytest.raises(ValueError, match="检查点"):
        c.run(uid)


def observation(tmp_path, monkeypatch, **options):
    jid, meta, cal, bars = study(tmp_path, monkeypatch, **options)
    grants = json.loads(os.environ["AFQ_DATA_GRANTS"])
    grants["local"]["uses"] += ["paper", "risk"]
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps(grants))
    cfg = dict(snapshot=meta["snapshot"], day=meta["end"], source="local")
    move_clock(monkeypatch, cal, 1209)
    with jobs.connect() as db:
        jobs.sql(
            db,
            "INSERT INTO automation VALUES(1,1,0,NULL,0,?,'','')",
            (json.dumps(cfg),),
        )
        uid = c.register(db, jid, "observe")
        source = queue.read_report(db, jid)
        baseline = c.spec(source, "blend", jid)
        c.verify_switch(db, baseline)
        with pytest.raises(ValueError, match="切换目标"):
            c.verify_switch(db, dict(baseline, id="0" * 20))
        with pytest.raises(ValueError, match="切换目标"):
            c.verify_switch(db, c.spec(source, "challenger", jid))
    assert c.run(uid) == 0
    return uid, cal, bars, cfg


def deliver(monkeypatch, cal, bars, cfg, i):
    move_clock(monkeypatch, cal, i)
    day, raw = batch(cal, bars, i)
    feeds.publish(raw, day, "local")
    feed = feeds.next_batch(cfg)
    cfg.update(snapshot=feed["snapshot"], day=day)
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE automation SET body=?", (json.dumps(cfg),))
    return day


def test_timely_daily_input_and_stale_feed(tmp_path, monkeypatch):
    uid, cal, bars, cfg = observation(tmp_path, monkeypatch)
    for i in range(1210, 1213):
        day = deliver(monkeypatch, cal, bars, cfg, i)
        if i == 1212:
            move_clock(monkeypatch, cal, i + 1)
            with pytest.raises(ValueError, match="禁止补记"):
                c.run(uid)
            break
        assert c.run(uid) == 1 and c.run(uid) == 0
        with jobs.connect() as db:
            rec = c.detail(db, uid)["record"]
            assert (
                rec["prospective"]
                and rec["day"] == day
                and rec["model_card"]["mature"] < day
            )
            assert rec["due"] == str(cal.index[i + 1].date())
            if i == 1210:
                c.control(db, uid, 1, False)
            else:
                assert rec["health"] == "suspended" and not rec["managed"]["orders"]


def test_automatic_hypothesis_registered_and_result_reviewed(tmp_path, monkeypatch):
    jid, meta, _, _ = study(tmp_path, monkeypatch)
    with jobs.connect() as db:
        report = queue.read_report(db, jid)
        m = dict(mode="observe", enabled=1, study=jid)
        state = c.initial(m, report)
        state.update(sessions=126, windows={"60": {"cost": 0}})
        day = dict(actions=[])
        c.auto_research(db, m, state, report, day)
        child = state["request"]
        assert day["actions"][0]["event"] == "research" and child != jid
        cfg = json.loads(
            jobs.sql(
                db, "SELECT cfg FROM strategy_runs WHERE id=?", (child,)
            ).fetchone()["cfg"]
        )
        assert cfg["registration"]["hypothesis"] == cfg["evolution"]["hypothesis"]
        assert cfg["manual"]["incumbent"]["id"] == state["active"]["id"]
        assert cfg["automatic"] and not cfg["plan"]["retry_once"]
    assert queue.process()
    state["day"] = feeds.clock(meta["end"])[2]
    grants = json.loads(os.environ["AFQ_DATA_GRANTS"])
    grants["local"]["uses"] += ["paper", "risk"]
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps(grants))
    with jobs.connect() as db:
        result = queue.read_report(db, child)
        assert result["comparator"] == "incumbent"
        c.auto_research(db, m, state, report, day)
        assert day["actions"][-1]["event"] == "rejected"
        assert state["excluded"] == [result["selected"]] and not state["request"]
        assert (
            not state.get("switch")
            and state["active"]["id"] == report["results"]["blend"]["id"]
        )


def make_spec(leg):
    rule = Rule(legs=[leg])
    return dict(id=rule.key(), rule=rule.model_dump(), blend=False)


def pair():
    dates = [str(d.date()) for d in data.sessions("2023-01-03", "2023-12-29").index]
    base, child = make_spec("ma"), make_spec("momentum")

    def curve(version, step):
        nav = CAPITAL
        points = []
        for i, day in enumerate(dates[1 : 1 + FORWARD_MIN]):
            prior = nav
            nav += step
            points.append(
                dict(
                    day=day,
                    snapshot=str(i),
                    regime="上涨" if i % 2 else "震荡",
                    risk=dict(beta=0.16, volatility=0.05, stress=0.08),
                    version=version["id"],
                    prospective=True,
                    daily_return=nav / prior - 1,
                    nav=nav,
                    exposure=0.15,
                    frozen=False,
                    events=[dict(quantity=1)],
                )
            )
        return points

    return dict(
        admitted=True,
        base_verified=True,
        registered=dates[0],
        attempts=2,
        base=base,
        candidate=child,
        left=curve(base, 100),
        right=curve(child, 1000),
    )


COST = dict(complete=True, incremental_cents=50)


def test_cost_risk_and_timing():
    p = pair()
    assert ev.verdict(p, COST)[0] == "approved"
    assert ev.verdict(p, dict(complete=False))[0] == "awaiting_cost"
    assert (
        ev.verdict(p, dict(complete=True, incremental_cents=CAPITAL))[0] == "rejected"
    )
    for change in (
        dict(exposure=0.4),
        dict(frozen=True),
        dict(prospective=False),
        dict(day="2023-01-01"),
        dict(nav=CAPITAL * 2),
        dict(version="bad"),
        dict(snapshot="1"),
        dict(daily_return=float("nan")),
    ):
        p = pair()
        p["right"][0].update(change)
        assert ev.verdict(p, COST)[0] == "rejected"
    assert ev.verdict(dict(pair(), left=[]), COST)[0] == "observing"
    p = pair()
    for point in p["left"] + p["right"]:
        point["regime"] = "上涨"
    assert ev.verdict(p, COST)[0] == "rejected"
    p = pair()
    p["right"][0]["risk"]["beta"] = 0.6
    assert ev.verdict(p, COST)[0] == "rejected"


def test_retire_flat_then_rollback_and_keep_account():
    p = pair()
    account = dict(
        pending=[dict(symbol="A", quantity=1), dict(symbol="B", quantity=-1)],
        guards={"A": {}},
        book=dict(qty=[1]),
        unsettled=0,
    )
    state = dict(
        history=[],
        books=dict(managed=account),
        mode="observe",
        active=p["base"],
        pair=p,
        weak=0,
        health="normal",
        sessions=126,
        excluded=[],
        failures=0,
    )
    b = dict(
        fills=[],
        fees=0,
        daily_return=0,
        exposure=0,
        frozen=False,
        drawdown=0,
        risk={"beta": 0},
        rows=[],
        receivable=0,
        scale=1.0,
    )
    day = dict(managed=b, daily_market=0.0)

    def tick():
        ev.transition(state, day, lambda *_: COST)

    tick()
    assert (
        state["health"] == "retiring"
        and len(account["pending"]) == 1
        and account["guards"]
    )
    account.update(pending=[], guards={}, book=dict(qty=[0]), unsettled=123)
    tick()
    assert state["active"] == p["base"]
    account["unsettled"] = 0
    b["receivable"] = 10
    tick()
    assert state["active"] == p["base"]
    b["receivable"] = 0
    tick()
    assert state["active"] == p["candidate"] and state["backup"] == p["base"]
    b.update(drawdown=0.5, frozen=True)
    tick()
    assert (
        state["active"] == p["base"]
        and not state["backup"]
        and state["health"] == "suspended"
    )
    assert (
        state["books"]["managed"] is account
        and p["candidate"]["id"] in state["excluded"]
    )


def test_drift_budgets_and_cooldown():
    weights = {"a": 3500, "b": 6500}
    updated = managed.budgets(
        weights,
        {
            "a": [10000 + i * i for i in range(61)],
            "b": [10000 - i * i for i in range(61)],
        },
    )
    assert sum(updated.values()) == 10000 and 0 < updated["a"] - weights["a"] <= 500
    b = dict(
        fills=[dict(pnl=-10)],
        exposure=0.1,
        daily_return=-0.002,
        fees=10,
        frozen=False,
        drawdown=0,
        risk={"beta": 0},
    )
    h = [ev.sample(b, 0)] * 60
    health, _, windows = ev.diagnose(h, b)
    assert health == "suspended"
    state = dict(
        sessions=60,
        windows=windows,
        last_research=0,
        next_research=60,
        active=make_spec("ma"),
        mode="observe",
        auto=True,
        weak=5,
        failures=0,
        excluded=[],
        day="2023-06-01",
        books={},
    )
    assert ev.proposal(state)["objective"] == "defensive"
    for i in range(3):
        ev.reject(state, str(i))
        assert not ev.proposal(state)
        state["sessions"] = state["next_research"]
    assert not ev.proposal(state)
