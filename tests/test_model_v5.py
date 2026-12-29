"""Synthetic local inputs for V5 integration. No real issuers or credentials."""

import numpy as np
import pandas as pd
import pytest

from afq import jobs, learning, outcomes, data
from .test_pipeline import local_env


def synthetic(n=2240):
    days = data.sessions("2011-01-03", "2024-12-30").index[:n]
    rng = np.random.default_rng(861)
    market = rng.normal(0.0001, 0.008, n)
    frames = []
    for j, symbol in enumerate(["TESTA", "TESTB", "TESTC", "TESTD", "SPY"]):
        daily = market + rng.normal(0, 0.012 if j < 4 else 0.002, n)
        prices = (30 + 4 * j) * np.exp(daily.cumsum())
        opening = prices * np.exp(-0.65 * daily)
        frames.append(
            pd.DataFrame(
                dict(
                    date=days,
                    symbol=symbol,
                    open=opening,
                    close=prices,
                    high=np.maximum(prices, opening) * 1.007,
                    low=np.minimum(prices, opening) * 0.993,
                    split=1.0,
                    dividend=0.0,
                    volume=rng.integers(100000, 900000, n),
                )
            )
        )
    return pd.concat(frames, ignore_index=True)


@pytest.mark.parametrize("kind", [k for k in learning.NETWORKS if k != "auto"])
def test_architecture_roundtrip(kind):
    from afq.model_temporal import Sequence
    import torch

    torch.set_num_threads(1)
    net = Sequence(9, kind, 16, 17).eval()
    x = torch.randn(7, 17, 9)
    score = net(x)
    assert score.shape == (7, 4)
    score.square().mean().backward()
    assert all(
        p.grad is not None and torch.isfinite(p.grad).all() for p in net.parameters()
    )
    clone = Sequence(9, kind, 16, 17).eval()
    clone.load_state_dict(net.state_dict())
    torch.testing.assert_close(score, clone(x))


def test_tail_label_uses_next_open_and_unknown_is_nan():
    raw = synthetic(300)
    plan = learning.recipe(20, 18, "gru")
    panel, _, _, y = learning.inputs(data.validate(raw), plan)
    panel["low"].iloc[240, 0] = panel["open"].iloc[240, 0] * 0.8
    table = outcomes.horizon_targets(panel, np.ones_like(y, dtype=bool), plan=plan)
    assert list(table) == [1, 3, 5, 10, 20, 60, 120, 250]
    one = table[1]
    assert one["trough"][239, 0] == pytest.approx(-0.2)
    assert one["extreme"][239, 0] == one["stop"][239, 0] == 1
    assert one["return"][239, 0] == pytest.approx(
        panel["close"].iloc[240, 0] / panel["open"].iloc[240, 0] - 1
    )
    for h, truth in table.items():
        for series in truth.values():
            assert np.isnan(series[-h:]).all()
        assert np.all(truth["threshold"][:-h] >= 0.0018)


def test_abstention_maintains_reductions():
    from afq.execution import Order
    from afq.research import constrain_increases

    order = Order(quantity=[10, -1, 8, 0], reference="test")
    constrain_increases(order, [6, 1, 0])
    assert order.quantity == [0, -1, 8, 0]
    assert "弃权" in order.restriction


def test_grants_and_no_duplicate_v5_watermark(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    path = tmp_path / "synthetic.csv"
    synthetic().to_csv(path, index=False)
    with pytest.raises(ValueError):
        jobs.submit("unlicensed", 1, True, network="auto")
    jid = jobs.submit("one", 1, True, str(path), network="auto")
    assert jobs.submit("one", 1, True, str(path), network="auto") == jid
    assert jobs.submit("two", 1, True, str(path), network="auto") == jid
    with pytest.raises(ValueError):
        jobs.submit("one", 1, True, str(path), network="patch")
    monkeypatch.delenv("AFQ_DATA_GRANTS")
    with pytest.raises(ValueError):
        jobs.submit("three", 1, True, str(path), network="auto")


def test_model_publishes_preview_without_authorizing_any_order(tmp_path, monkeypatch):
    from afq import automation, feeds, forward, signals, trading_control
    from .test_automation import seed, attach, move_clock, batch

    meta, cal, bars = seed(tmp_path, monkeypatch, True)
    run, _ = attach(tmp_path, monkeypatch, meta, "paper")
    with jobs.connect() as db:
        trading_control.disarm(db, "dev", "只读信号测试")
    cfg = automation.start(meta["snapshot"], "fixture", 1, 20)
    move_clock(monkeypatch, cal)
    day, raw = batch(cal, bars)
    feeds.publish(raw, day, "fixture")
    state = forward.advance(run, feeds.next_batch(cfg)["snapshot"])
    assert state["outstanding"] is None
    result = signals.latest(run)
    assert not result["executable"] and result["source"] == "forward"
    assert any(s["quantity"] and s["expected_cost_cents"] > 0 for s in result["signals"])
    assert all(not s["executable"] and s["risk_check"] != "允许模拟" for s in result["signals"])


def test_recovery_limit_preserves_explicit_resume(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    path = tmp_path / "generated.csv"
    synthetic().to_csv(path, index=False)
    job = jobs.submit("limited", 1, True, str(path), network="auto")
    for _ in range(jobs.MAX_AUTOMATIC_ATTEMPTS):
        assert jobs.claim(job)[0] == job
        with jobs.connect() as db:
            db.execute("UPDATE jobs SET lease=0 WHERE id=?", (job,))
    assert jobs.claim(job) is None
    assert jobs.jobs(job)[0]["state"] == "failed"
    jobs.training_control(job, "continue")
    assert jobs.claim(job)[0] == job
    with jobs.connect() as db:
        db.execute("UPDATE jobs SET lease=0 WHERE id=?", (job,))
    assert jobs.claim(job)[0] == job


def test_database_outage_is_retryable_without_exposing_error(monkeypatch):
    from fastapi.testclient import TestClient
    from afq.api import app
    import psycopg

    monkeypatch.setenv("AFQ_DEV_MODE", "1")
    monkeypatch.setenv("AFQ_DB_HOST", "db")
    monkeypatch.setenv("POSTGRES_PASSWORD", "fixture")

    def unavailable(**kwargs):
        raise psycopg.OperationalError("fixture-db-internal")

    monkeypatch.setattr(psycopg, "connect", unavailable)
    client = TestClient(app, base_url="http://localhost")
    response = client.get("/api/v1/jobs")
    assert response.status_code == 503 and response.headers["retry-after"] == "10"
    assert "fixture" not in response.text


def test_cli_schedules_versioned_experiment(monkeypatch):
    import sys
    from afq import __main__ as cli

    values = {}
    monkeypatch.setattr(jobs, "migrate", lambda: None)
    monkeypatch.setattr(jobs, "submit", lambda *a, **kw: values.update(kw))
    monkeypatch.setattr(
        sys,
        "argv",
        ["afq", "enqueue", "--network", "gru", "--window", "40", "--band-bp", "25"],
    )
    cli.main()
    assert values == {"network": "gru", "window": 40, "band_bp": 25}


def test_research_hypothesis_never_uses_open_holdout():
    from afq.model_evolution import propose

    cfg = dict(
        network="auto",
        snapshot="a" * 20,
        monitor=dict(
            paths={
                "20": dict(
                    declining=True,
                    windows=[dict(causes={"尾部损失低估": 12, "命中": 90})],
                )
            }
        ),
    )
    result = propose(cfg, ["20 日预测连续两个窗口恶化"])
    assert result["window"] == 30 and result["causes"] == {"尾部损失低估": 12}
    cfg["monitor"]["protected"] = True
    with pytest.raises(ValueError):
        propose(cfg, [])


def test_diagnostics_ties_and_missing_classes():
    from afq.model_center import roc

    assert roc(np.array([0.4, 0.4]), np.array([True, False]))[0] == 0.5
    assert roc(np.array([0.4, 0.5]), np.array([False, True]))[0] == 1
    assert roc(np.array([0.4, 0.5]), np.array([True, True])) == (None, [])


def test_training_input_negative_or_too_short():
    from afq.models import Forecast

    m = Forecast(["price"], np.zeros(1), np.ones(1))
    x = np.zeros((200, 3, 1))
    for ids in [[], [58, 199], [-1, 72], [61.4], [200]]:
        with pytest.raises(ValueError):
            m.indices(x, ids)


def test_v5_complete_offline_experiment(tmp_path, monkeypatch):
    from afq import api

    local_env(monkeypatch, tmp_path)
    monkeypatch.setenv("AFQ_TRAIN_DEVICE", "cpu")
    monkeypatch.setenv("AFQ_OPENAI_ENABLED", "0")
    jobs.migrate()
    sid = api.import_csv(
        synthetic().to_csv(index=False).encode(), "合成验收样本 · 仅用于工程测试"
    )["snapshot"]
    path = tmp_path / "snapshots" / sid / "bars.parquet"
    jid = jobs.submit("e2e-v5", 1, True, str(path), network="auto")
    jobs.run_one(jid)
    run = jobs.jobs(jid)[0]["run_id"]
    record = api.checked(run)
    assert len(record["models"]) == 5
    assert record["validation"]["evolution"]["auto_promoted"] is False
    assert record["protocol"]["learning"]["version"] == learning.V5
    assert {"sequence", "ols", "lasso", "elastic_net"} <= set(
        record["competition"]["models"]
    )
    assert record["competition"]["horizons"]["20"]["garch_mae"] >= 0
    for h in record["protocol"]["learning"]["periods"]:
        scope = api.model_diagnostics(run, h)
        assert scope["count"] == (756 - h) * 4
        assert sum(sum(row) for row in scope["confusion"]) == scope["count"]
        assert scope["up_brier"] == pytest.approx(
            record["competition"]["horizons"][str(h)]["up_brier"]
        )
        assert scope["valid_count"] <= scope["count"]
        assert len(scope["rolling"]["days"]) == 250
        bundle = api.model_forecasts(run, h)
        assert len(bundle["rows"]) == 4
        for row in bundle["rows"]:
            assert row["projection"]["target_time"][:10] == bundle["target_day"]
            assert row["projection"]["outcome_status"] == "PENDING"
            assert row["projection"]["prediction_status"] in {
                "VALID",
                "ABSTAIN",
                "MODEL_DISAGREEMENT",
                "LOW_CONFIDENCE",
                "INSUFFICIENT_DATA",
                "HIGH_UNCERTAINTY",
                "OUT_OF_DISTRIBUTION",
            }
            assert row["q05"] <= row["q50"] <= row["q95"]
            assert sum(row["mix"].values()) == pytest.approx(1)
            assert row["up"] + row["flat"] + row["down"] == pytest.approx(1)
            assert row["actual"] is None
    single = api.model_diagnostics(run, 20, "historical", "TESTA")
    assert single["ic"] is None and len(single["rolling"]["series"]["actual"]) == 250
    assert api.model_diagnostics(run, 250, "paper-replay")["count"] == 0
    assert api.model_diagnostics(run, 5, "incremental")["count"] == 121 * 4
    assert api.model_diagnostics(run, 5, "forward")["count"] == 0
    summary = api.model_center_summary()
    assert summary["settled"] == 0 and summary["provider"]["state"] == "DISABLED"
    assert summary["comparison"]["winner"] is None
    assert summary["efficiency"]["windows"][-1]["done"] == 1
    assert summary["efficiency"]["reviews"]["incremental-screen"]
    assert summary["attempts"] == 1
    epochs = api.training_metrics(jid)["epochs"]
    assert epochs[-1]["fold"] == "incremental"
    assert epochs[0]["network"] == "tcn" and epochs[0]["checkpoint"]
    assert all(e["best_loss"] <= e["validation"] + 1e-6 for e in epochs)
    dashboard = api.model_quality(run, window=0)
    assert len(dashboard["matrix"]) == 8
    frozen = record["competition"]["horizons"]["20"]
    selected = dashboard["selected"]
    for field in ("count", "up_brier", "prior_brier", "rank_ic", "mean_mae", "mae"):
        assert selected[field] == pytest.approx(frozen[field])
    assert selected["skill"] == pytest.approx(1 - frozen["up_brier"]/frozen["prior_brier"])
    assert api.model_quality(run, window=60)["selected"]["dates"] == 60
    pair = api.model_quality(run, scope="incremental", compare=run)
    assert pair["comparison"]["scope"] == "paper-replay"
    assert pair["selected"]["count"] == pair["comparison"]["count"]
    assert pair["matrix"][-1]["count"] == 0
    assert api.model_quality(run, scope="shadow")["selected"]["count"] == 0
    assert api.model_quality(run, scope="forward")["selected"]["count"] == 0
    monkeypatch.delenv("AFQ_DATA_GRANTS")
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        api.model_forecasts(run, 5)
    with pytest.raises(HTTPException):
        api.model_diagnostics(run, 5)
    with pytest.raises(HTTPException):
        api.model_quality(run, window=0)  # Cached statistics still require grants.


def test_three_books_lock_shares_and_settle_separately(tmp_path, monkeypatch):
    from afq import model_books, model_events, model_event_eval
    from datetime import datetime, timezone

    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    bars = data.validate(synthetic(115))
    dates = bars.date.unique()
    end = next(i for i in range(25, 105) if dates[i].month != dates[i + 1].month)
    text = [str(d.date()) for d in dates]
    forecasts = {
        s: dict(
            A=[0.7, 0.02] if i == 0 else [0.4, -0.01],
            B=[0.8, 0.03] if i == 1 else [0.45, -0.01],
            C=[0.6, 0.025] if i == 2 else [0.45, -0.01],
            eligible=True,
            local_state=0,
        )
        for i, s in enumerate(["TESTA", "TESTB", "TESTC", "TESTD"])
    }
    stop = {"version": 0, "frozen": False}

    def run(prior, i, guard):
        panel = data.features(bars[bars.date <= dates[i]])[0]
        return model_books.step(prior, panel, forecasts, text[i], text[i + 1], guard)

    first = run(None, end, stop)
    for i, g in enumerate("ABC"):
        grp = first["groups"][g]
        assert grp["fills"] == []
        assert grp["pending"]["order"]["quantity"][i] > 0
    second = run(first, end + 1, stop)
    for i, g in enumerate("ABC"):
        grp = second["groups"][g]
        assert grp["state"]["trades"] == 1
        pending = first["groups"][g]["pending"]
        assert grp["fills"][0]["requested"] == pending["order"]["quantity"][i]
        assert grp["ledger"]["qty"][i] == min(
            pending["order"]["quantity"][i], pending["capacity"][i]
        )
        assert grp["state"]["impact"] > 0 and grp["ledger"]["fees"] == 100
    paused = run(first, end + 1, {"version": 1, "frozen": True})
    assert all(
        v["ledger"]["frozen_reason"] and v["state"]["trades"] == 0
        for v in paused["groups"].values()
    )
    with pytest.raises(ValueError):
        run(second, end + 3, stop)
    with jobs.connect() as db:
        parent = None
        for v in (first, second):
            stamp = datetime.fromisoformat(v["day"]).replace(tzinfo=timezone.utc)
            ms = stamp.timestamp() * 1000
            v.update(
                registered=ms - 1,
                expires=ms + 1000,
                parent=parent,
                cohort="abc",
                ids=["p"],
                frozen=stamp.isoformat(),
            )
            body = model_events._json(v)
            parent = data.digest(body.encode())
            jobs.sql(
                db,
                "INSERT INTO model_shadow_books VALUES(?,?,?,?,?)",
                ("abc", v["day"], v["frozen"], body, parent),
            )
        result = dict(
            groups={g: model_event_eval._metrics([], g) for g in "ABC"},
            samples=0,
            cohort="abc",
            incremental_cost_usd=None,
        )
        model_books.measure(db, result, [dict(day=second["day"], forecast_id="p")])
        assert result["ledger_days"] == 2 and result["ledger_sha"] == parent
        assert result["groups"]["A"]["transaction_cost"] > 1
        with pytest.raises(ValueError):
            model_books.measure(db, result, [])
