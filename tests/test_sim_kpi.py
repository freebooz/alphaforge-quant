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
    assert first["checks"] == dict(
        cash=0, positions=0, fees=0, fills=0, frozen=0, orders=0
    )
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
    assert data["benchmark"] and "sharpe" not in data["performance"]
    assert data["samples"] == 2 and data["baseline"] == "2026-06-01"
    first, last = data["curve"]
    assert first["gain"] == pytest.approx(0.1) and first["excess"] == pytest.approx(0)
    assert last["drawdown"] == pytest.approx(0.1)
    assert last["excess"] == pytest.approx(-0.01 - (105 / 100 - 1))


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
        assert {
            "health",
            "statistics",
            "account",
            "forecast",
            "risk",
            "execution",
            "holdings",
            "market",
            "curve",
        } <= set(first["topics"])
        e.transfer(5000)
        commit(e, 1)
        delta = json.loads((await stream.__anext__()).split("data: ")[1])
        assert not delta["full"] and delta["revision"] == 2 and "closed" not in delta
        assert delta["base_revision"] == 1 and delta["base_seq"] == first["seq"]
        assert delta["frame"] == first["frame"] + 1 and "curve" in delta["topics"]
        assert delta["metrics"]["nav"] == 10005000
        assert {"account", "curve"} <= set(delta["topics"])
        # No extra full snapshot or history fan-out on an ordinary money change.
        assert "statistics" not in delta["topics"]
        e.log(
            "OUTCOME",
            "AAPL",
            prediction_id="x",
            model="m",
            actual=0.04,
            context=dict(
                probability=0.65,
                expected=0.03,
                decision=e.b["day"],
                version=1,
                horizon=1,
            ),
        )
        commit(e, 2)
        result = json.loads((await stream.__anext__()).split("data: ")[1])
        assert result["frame"] == 2 and "forecast" in result["topics"]
        assert result["outcome_seq"] == result["seq"]
        await stream.aclose()

    asyncio.run(check())


def test_model_distribution_requires_prior_frozen_same_horizon(tmp_path):
    import pandas as pd
    from afq.sim_kpi_evidence import drift, _distribution
    from afq.data import digest

    model = "a" * 32
    folder = tmp_path / "runs" / model
    folder.mkdir(parents=True)
    rows = [
        dict(
            decision=f"2026-04-{i:02d}",
            probability=0.3,
            environment="paper-replay",
            model="fold-4",
            eligible=True,
            horizon=20,
        )
        for i in range(1, 21)
    ]
    rows += [dict(r, model="incremental", probability=0.8) for r in rows]
    path = folder / "predictions.parquet"
    pd.DataFrame(rows).to_parquet(path)
    manifest = json.dumps({path.name: digest(path.read_bytes())}).encode()
    (folder / "checksums.json").write_bytes(manifest)
    a = dict(mode="auto", model=model, version=5)
    p = dict(
        model=model,
        version=5,
        horizon=20,
        distribution=dict(
            days=20, first="2026-06-01", bins=_distribution([0.8] * 20).tolist()
        ),
    )
    with jobs.connect() as db:
        assert drift(db, a, p)["psi"] is None
        jobs.sql(
            db,
            "INSERT INTO run_seals VALUES(?,?,?)",
            (model, digest(manifest), "2026-05-01"),
        )
        result = drift(db, a, p)
        assert result["count"] == 20 and result["psi"] > 0
        assert drift(db, a, dict(p, horizon=5))["psi"] is None
        assert drift(db, a, dict(p, version=6))["psi"] is None
        assert (
            drift(
                db, a, dict(p, distribution=dict(p["distribution"], first="2026-04-20"))
            )["psi"]
            is None
        )
        path.write_bytes(b"bad")
        assert drift(db, a, p)["psi"] is None


def test_foreign_notifications_only_invalidate_matching_topics():
    from afq import sim_bus

    async def run():
        with sim_bus.Receiver("a") as r, sim_bus.Receiver("other") as other:
            for message in (
                "",
                "null",
                "{}",
                "[1, 2, 3]",
                '["sender","a",[{}]]',
                json.dumps([sim_bus._source, "a", ["risk"]]),
                json.dumps(["remote", "a", ["PAPER_ENABLED", "snapshot", "fake"]]),
            ):
                sim_bus._receive(message)
            assert not r.topics and not other.topics
            for _ in range(10):
                sim_bus._receive(
                    json.dumps(
                        [
                            "remote",
                            "a",
                            ["broker", "risk", "execution", "PAPER_ENABLED"],
                        ]
                    )
                )
            assert await r.next() == {"broker", "risk", "execution"}
            assert not other.topics
            sim_bus._receive(json.dumps(["remote", "", ["health"]]))
            assert r.topics == other.topics == {"health"}
        assert not sim_bus._readers

    asyncio.run(run())


def test_messages_after_commit_only_and_coalesced():
    from afq import sim_bus

    async def run():
        with sim_bus.Receiver("a") as receiver, sim_bus.Receiver("b") as unrelated:
            with pytest.raises(ValueError):
                with jobs.connect() as db:
                    sim_bus.publish(db, "a", "risk")
                    raise ValueError("rollback")
            assert not receiver.topics
            with jobs.connect() as db:
                sim_bus.publish(db, "a", "curve")
                sim_bus.publish(db, "a", "curve", "execution")
                assert not receiver.topics
            assert not unrelated.topics
            assert await receiver.next() == {"curve", "execution"}
            with jobs.connect() as db:
                sim_bus.publish(db, "", "risk")
            assert unrelated.topics == receiver.topics == {"risk"}
        assert not sim_bus._readers

    asyncio.run(run())


@pytest.mark.parametrize("method", ["fifo", "average"])
def test_kpi_attribution_settlement_and_payout(method):
    from afq import sim_actions

    e = account(costing=method)
    e.place("AAPL", True, 10)
    tick(e, 1)
    e.place("AAPL", True, 10)
    tick(e, 2, 10100)
    sim_actions.split(e, "AAPL", 4, "split")
    sim_actions.dividend(e, "AAPL", "0.225", "div", "2026-06-02")
    tick(e, 3, 2525)
    e.place("AAPL", False, 40)
    tick(e, 4, 2525)
    commit(e)
    k = sim_kpi.live("a")
    assert not any(k["checks"].values())
    a = k["attribution"]
    assert a["dividends"] == 1800 and a["total"] == k["metrics"]["pnl"]
    assert a["day_gap"] == a["unassigned"] == 0
    e.advance(millis("2026-06-02T14:01Z"))
    sim_actions.pay(e)
    sim_actions.pay(e)
    commit(e, 1)
    k = sim_kpi.live("a")
    assert k["attribution"]["total"] == a["total"] and k["attribution"]["today"] == 0
    assert k["attribution"]["day_gap"] == 0


def test_window_uses_prior_close_and_includes_twenty_samples():
    from afq.sim_engine import calendar

    e = account()
    for i, (day, *_) in enumerate(calendar("2026-06-01")[:25]):
        e.log(
            "DAY",
            day=day,
            nav=10_000_000 + i * 1000,
            today=1000,
            net_return=i / 10000,
            benchmark=200 + i,
        )
    commit(e)
    r = sim_kpi.history("a", "20")
    assert r["samples"] == len(r["curve"]) == 20
    assert r["performance"]["sharpe"] is not None
    assert r["curve"][0]["gain"] == pytest.approx(1.0005 / 1.0004 - 1)
    assert r["curve"][-1]["gain"] == pytest.approx(1.0024 / 1.0004 - 1)


def test_settled_forecasts_separate_versions_horizons_duplicates_and_future():
    e = account()
    for i, version, horizon in [
        (1, 1, 5),
        (1, 1, 5),
        (2, 2, 5),
        (3, 2, 20),
        (4, 2, 20),
    ]:
        e.log(
            "OUTCOME",
            "AAPL",
            prediction_id=str(i),
            model="one",
            actual=0.03,
            ready_at="2027-01-01T15:00Z" if i == 4 else "2026-06-01T15:00Z",
            context=dict(
                probability=0.7,
                expected=0.02,
                decision="2026-05-27",
                selected=False,
                version=version,
                horizon=horizon,
            ),
        )
    commit(e)
    for w in ("20", "all"):
        r = sim_kpi.history("a", "all", quality_window=w)
        assert len(r["profiles"]) == r["settled"] == 3
        assert r["invalid_outcomes"] == 1
        assert all(p["metrics"]["rmse"] == pytest.approx(0.01) for p in r["profiles"])
        assert r["quality"][w]["samples"] == 0


def test_hot_and_cold_ledger_and_streaks():
    from concurrent.futures import ThreadPoolExecutor

    e = account()
    for n in range(2050):
        e.log("REVIEW", "AAPL", realized=100 if n % 2 else -50)
    e.log("REVIEW", "AAPL", realized=0)
    commit(e)
    with ThreadPoolExecutor(max_workers=4) as pool:
        states = list(pool.map(sim_kpi.live, ["a"] * 4))
    assert all(k["closed"] == 2051 and k["streak"] == 0 for k in states)
    assert sim_kpi.history("a", "all")["trades"]["flat"] == 1
    sim_kpi.cached.cache_clear()
    assert sim_kpi.live("a")["win_rate"] == states[0]["win_rate"]


def test_rename_does_not_count_old_symbol_twice_and_window_excludes_baseline():
    from afq.sim_kpi_events import Journal
    from afq.sim_kpi_analytics import attribution, execution_metrics
    from collections import Counter

    h = Journal()
    h.closes["2026-06-01"] = {"OLD": 1234}
    h.new_day("2026-06-02")
    h.apply(
        dict(
            kind="RENAME",
            symbol="OLD",
            new_symbol="NEW",
            account_day=h.day,
            at=T,
            order_id="",
            seq=1,
        )
    )
    b = {"day": h.day, "positions": {"NEW": {"qty": 10, "mark": 1200, "basis": 10500}}}
    a = attribution(b, {"pnl": 1500, "today": 266}, h)
    assert [r["symbol"] for r in a["rows"]] == ["NEW"]
    assert a["today"] == 266 and a["day_gap"] == 0
    h.daily_execution = {
        "2026-06-01": Counter(cost=12345),
        "2026-06-02": Counter(
            cost=123,
            trades=2,
            reference=10000,
            slippage=5,
            amount=10000,
            closed=1,
            wins=1,
            timed=1,
            duration=172800000,
        ),
    }
    x = execution_metrics(
        h, [{"day": "2026-06-01"}, {"day": h.day, "nav": 20000, "exposure": 0.25}]
    )
    assert x["frequency"] == x["holding_days"] == 2
    assert x["cost_usd"] == 1.23 and x["slip_bp"] == 5 and x["turnover"] == 0.5
    assert x["utilization"] == 0.25 and x["win_rate"] == 1


def test_coverage_counts_distinct_current_watched_symbols(monkeypatch):
    e = account()
    monkeypatch.setattr(sim_kpi.time, "time", lambda: T / 1000)
    for i in range(3):
        v = dict(
            id=str(i),
            probability=0.65,
            delta=0,
            approved=False,
            expires_at="2026-06-01T20:00Z",
        )
        e.log("DECISION", "AAPL", signal=v)
        e.b["signals"]["AAPL"] = v
    e.b["signals"]["XYZ"] = v
    commit(e)
    k = sim_kpi.live("a")
    assert k["funnel"]["valid"] == 3
    assert k["prediction_coverage"] == 1 / k["watched"]
    assert k["signals"]["AAPL"]["seq"] == k["seq"]
    monkeypatch.setattr(sim_kpi.time, "time", lambda: T / 1000 + 86400)
    assert sim_kpi.live("a")["prediction_coverage"] == 0


def test_real_event_detail_and_operational_scope():
    e = account()
    e.place("AAPL", True, 10)
    commit(e)
    c = TestClient(app, base_url="http://localhost")
    path = "/api/v1/simulation/accounts/a/kpi"
    assert c.get(path + "/event/1").json()["kind"] == "INITIAL"
    assert c.get(path.replace("/a/", "/other/") + "/event/1").status_code == 404
    assert c.get(path + "/health").json()["revision"] == 1
    assert c.get(path + "/history?quality_window=unknown").status_code == 422
    k = c.get(path).json()
    assert k["frozen"] > 0 and k["checks"]["frozen"] == 0 and k["pending_buy"] > 0
    assert len({rule["code"] for rule in k["limits"]}) == len(k["limits"])
    assert k["daily_amount"] == k["remaining_daily"]
