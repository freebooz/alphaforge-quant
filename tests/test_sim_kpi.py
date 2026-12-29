"""Simulation KPIs must be computed from the same local, isolated journal as the account."""

import asyncio
import json
import pytest
from fastapi.testclient import TestClient

from afq import jobs, sim_api, sim_kpi, sim_store
from afq.api import app
from afq.sim_engine import millis
from afq.sim_kpi_events import quality
from .test_simulation_v4 import T, account, tick


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.delenv("AFQ_PAPER_COMPARE_ACCOUNT", raising=False)
    monkeypatch.setenv("AFQ_DEV_MODE", "1")
    jobs.migrate()


def commit(e, revision=None):
    with jobs.connect() as db:
        sim_store.save(db, e, revision)


def test_kpi_live_account_no_mutation_and_cashflow():
    e = account()
    commit(e)
    first = sim_kpi.live("a")
    assert not first["metrics"]["pnl"] and not first["today_rate"]
    assert first["comparison"] is None and first["win_rate"] is None
    assert first["payoff"] is None and first["permission"] == "OFF"
    assert first["checks"] == dict(cash=0, positions=0, fees=0)
    assert first["execution"]["fill_rate"] is None
    e.transfer(123456)
    commit(e, 1)
    again = sim_kpi.live("a")
    assert again["metrics"]["nav"] == 10123456
    assert again["today_rate"] == 0 and again["daily_use"] == 0
    assert sim_kpi.live("a")["seq"] == again["seq"] == first["seq"] + 1


def test_kpi_partial_execution_and_day_rollover():
    e = account(20_000_000)
    oid = e.place("AAPL", True, 100)["id"]
    tick(e, 1, volume=30000)
    commit(e)
    k = sim_kpi.live("a")
    assert k["partial"] == 1 and k["execution"]["qty_rate"] is None
    assert k["active"] == 1 and k["metrics"]["market"] == 30 * 10000
    assert k["execution"]["counts"]["buy"] > 0
    assert k["execution"]["counts"]["cost"] == k["metrics"]["cost"]
    assert k["execution"]["weighted_slip_bp"] == pytest.approx(5)
    e.cancel(e.b["orders"][oid], "测试剩余撤单")
    commit(e, 1)
    k = sim_kpi.live("a")
    assert k["execution"]["qty_rate"] == 0.3 and k["execution"]["fill_rate"] == 0
    assert k["closed"] == 0 and k["checks"]["positions"] == 0
    e.advance(millis("2026-06-02T15:00Z"))
    commit(e, 2)
    k = sim_kpi.live("a")
    assert k["today_rate"] == pytest.approx(0) and k["execution"]["counts"]["buy"] == 0
    assert len(sim_kpi.history("a", "20")["curve"]) == 1
    assert not sim_kpi.history("a", "today")["curve"]


def test_kpi_full_history_beyond_500_and_rebuild():
    e = account()
    for i in range(600):
        e.log("REVIEW", "AAPL", realized=100 if i < 100 else -50)
    commit(e)
    for _ in range(2):
        k = sim_kpi.live("a")
        assert k["closed"] == 600 and k["win_rate"] == pytest.approx(1 / 6)
        assert k["payoff"] == 2 and k["profit_factor"] == 0.4
        sim_kpi.cached.cache_clear()


def test_kpi_uses_aligned_benchmark_or_null():
    a = dict(day="2026-06-01", net_return=0.1, benchmark=100)
    b = dict(day="2026-06-02", net_return=0.21, benchmark=103)
    assert sim_kpi.comparison([a, b])["excess"] == pytest.approx(0.07)
    assert sim_kpi.comparison([a, dict(b, benchmark=None)]) is None
    assert sim_kpi.comparison([a, dict(b, day="2026-06-03")]) is None


def test_kpi_quality_no_unsettled_labels():
    assert quality([])["accuracy"] is None
    q = quality(
        [
            (0.9, 0.1, 0.04, True, "2026-06-01", "m"),
            (0.4, -0.02, 0, False, "2026-06-01", "m"),
            (0.5, 0.01, 0.03, False, "2026-06-01", "m"),
        ]
    )
    assert q["accuracy"] == pytest.approx(2 / 3) and q["rank_ic"] == pytest.approx(1)
    assert q["confidence_n"] == 1 and q["brier"] == pytest.approx(
        (0.01 + 0.16 + 0.25) / 3
    )


def test_prediction_to_fill_and_settled_outcomes():
    e = account()
    v = dict(
        id="one",
        approved=True,
        delta=10,
        probability=0.7,
        expected_return=0.05,
        reason="通过",
        context=dict(market_regime="震荡"),
    )
    e.log("DECISION", "AAPL", signal=v)
    e.log("DECISION", "AAPL", signal=v)
    e.log("DECISION", "AAPL", signal=dict(v, id="two", approved=False, delta=-3))
    e.place("AAPL", True, 10, signal="one")
    tick(e, 1)
    commit(e)
    k = sim_kpi.live("a")
    f = k["funnel"]
    assert [
        f[x] for x in ("predicted", "opportunities", "approved", "submitted", "filled")
    ] == [2, 2, 1, 1, 1]
    assert f["buy"] == f["sell"] == f["blocked"] == 1
    assert k["recent"][0]["regime"] == "震荡"
    assert sim_kpi.history("a", "today")["quality"]["20"]["samples"] == 0
    e.log(
        "OUTCOME",
        "AAPL",
        actual=0.03,
        prediction_id="one",
        model="m",
        context=dict(
            probability=0.7, expected=0.05, selected=True, decision="2026-06-01"
        ),
    )
    commit(e, 1)
    q = sim_kpi.history("a", "all")["quality"]["60"]
    assert q["samples"] == 1 and q["selected"] == 0.03 and q["skipped"] is None
    assert q["mae"] == pytest.approx(0.02)


def test_market_stale_delayed_and_clock(monkeypatch):
    e = account()
    e.place("AAPL", True, 10)
    tick(e, 1)
    commit(e)
    monkeypatch.setattr(sim_kpi.time, "time", lambda: (T + 500) / 1000)
    now = sim_kpi.live("a")
    assert now["day"] == now["asof_day"] and now["market"] == "交易中"
    assert not now["stale"] and now["covered"] == 1
    assert not sim_kpi.valid(
        e.b, dict(e.b["quotes"]["AAPL"], feed="delayed_sip"), T + 500
    )
    monkeypatch.setattr(sim_kpi.time, "time", lambda: (T + 90000) / 1000)
    stale = sim_kpi.live("a")
    assert stale["stale"] == ["AAPL"] and stale["covered"] == 0
    assert stale["level"] == "行情降级" and stale["comparison"] is None
    assert stale["metrics"]["nav"] == now["metrics"]["nav"]


def test_interval_rebased_drawdown_and_custom():
    e = account()
    for day, r, price in (
        ("2026-06-01", 0.1, 100),
        ("2026-06-02", 0.21, 110),
        ("2026-06-03", 0.089, 105),
    ):
        e.log(
            "DAY",
            day=day,
            nav=round(10000000 * (1 + r)),
            today=0,
            net_return=r,
            benchmark=price,
        )
    commit(e)
    data = sim_kpi.history("a", "custom", "2026-06-02", "2026-06-03")
    assert data["benchmark"] and not data["performance"]
    first, last = data["curve"]
    assert first["gain"] == first["excess"] == 0
    assert last["drawdown"] == pytest.approx(0.1)
    assert last["excess"] == pytest.approx(-0.1 - (105 / 110 - 1))


def test_kpi_auth_window_and_corrupt_evidence(monkeypatch):
    e = account()
    commit(e)
    c = TestClient(app, base_url="http://localhost")
    path = "/api/v1/simulation/accounts/a/kpi"
    assert c.get(path).json()["seq"] == e.b["seq"]
    assert (
        c.get(
            path + "/history?window=custom&start=2026-06-01&end=2026-05-01"
        ).status_code
        == 409
    )
    assert c.get(path + "/history?window=20").status_code == 200
    assert c.get(path + "/history?window=999").status_code == 422
    assert c.get(path.replace("/a/", "/bad/")).status_code == 404
    with jobs.connect() as db:
        db.execute("UPDATE sim_accounts SET checksum='bad'")
    assert c.get(path).status_code == 409
    monkeypatch.setenv("AFQ_DEV_MODE", "0")
    assert c.get(path).status_code == 401 and c.get(path + "/stream").status_code == 401


def test_incremental_stream_uses_revision_not_stale_session(monkeypatch):
    e = account()
    commit(e)

    class Request:
        async def is_disconnected(self):
            return False

    async def check():
        stream = sim_api.kpi_events("a", Request(), sim_kpi.live("a"))
        first = json.loads((await stream.__anext__()).split("data: ")[1])
        assert first["full"] and first["revision"] == 1
        e.transfer(5000)
        commit(e, 1)
        delta = json.loads((await stream.__anext__()).split("data: ")[1])
        assert not delta["full"] and delta["revision"] == 2 and "closed" not in delta
        assert delta["metrics"]["nav"] == 10005000
        await stream.aclose()

    asyncio.run(check())
