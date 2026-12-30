import json
from datetime import datetime, timedelta
import pytest
from fastapi.testclient import TestClient

from afq import data, jobs, strategy_continuous, strategy_jobs, validation_kpis
from afq import validation_metrics as stats
from afq.api import app
from .test_pipeline import TOKEN, local_env
from .test_strategy_continuous import study

URL = "/api/v1/validation-center/kpis"


def client():
    return TestClient(app, headers={"Authorization": "Bearer " + TOKEN})


def test_windows_exposure_and_cost_units():
    series = [
        dict(
            day=str(i),
            prior=100.0,
            change=change,
            benchmark=0.01,
            fee=0.15,
            impact=0.05,
            sales=[1, -2],
        )
        for i, change in enumerate([0.1, -0.1, 0.1, 0.1])
    ]
    detail = stats.analyze(series, 2, operating=10.0)
    m = detail["metrics"]
    assert m["net"] == pytest.approx(0.21)
    assert m["excess"] == pytest.approx(0.21 - 0.0201)
    assert m["cost"] == pytest.approx(0.4)
    assert m["sharpe"] is None and "economic_net" not in m
    assert detail["prior"]["drawdown"] == pytest.approx(0.1)
    full = stats.analyze(series, 0, operating=10.0)["metrics"]
    assert full["economic_net"] == pytest.approx(full["net"] - 0.1)
    assert full["win_rate"] == 0.5 and full["factor"] == 0.5
    assert not stats.analyze(series, 20)["metrics"]


def test_no_data_access_and_sealing(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    api = client()
    assert TestClient(app).get(URL).status_code == 401
    assert api.post(URL).status_code == 405
    assert api.get(URL + "?window=-3").status_code == 422
    response = api.get(URL).raise_for_status()
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["summary"]["oos"]["rate"] is None
    assert response.json()["summary"]["last_success"] is None
    assert response.json()["evidence"]["forward"] is None
    assert response.json()["selected"] is None
    run = "b" * 32
    with jobs.connect() as db:
        jobs.sql(
            db, "INSERT INTO model_registry VALUES(?,?,?,?)", (run, "shadow", 2, "")
        )
        jobs.sql(
            db,
            "INSERT INTO forward_plans VALUES(?,?,?,?,?,?)",
            (
                run,
                "x",
                data.utc(),
                "2024-01-02",
                "2024-12-31",
                json.dumps({"sessions": 252}),
            ),
        )
        jobs.sql(
            db,
            "INSERT INTO forward_verdicts VALUES(?,?,?)",
            (
                run,
                data.utc(),
                json.dumps(
                    {
                        "forward_execution": {
                            "ensemble": {"net_return": 9.87654},
                            "after_operations": 9.87654,
                            "interval": {"low": 9.87654},
                        }
                    }
                ),
            ),
        )
    response = api.get(URL + "?environment=forward").raise_for_status()
    assert "9.87654" not in response.text
    assert "9.87654" not in api.get("/api/v1/profit/independent").text
    assert response.json()["detail"]["sealed"]
    assert not response.json()["detail"]["curve"]
    assert response.json()["summary"]["alert_count"] == 1


def test_task_counts_use_persisted_state_and_change_time(tmp_path, monkeypatch):
    local_env(monkeypatch, tmp_path)
    jobs.migrate()
    now = datetime.fromisoformat(data.utc())
    recent = (now - timedelta(hours=2)).isoformat()
    old = (now - timedelta(hours=26)).isoformat()
    with jobs.connect() as db:
        for state, changed in (("running", recent), ("queued", recent),
                               ("paused", recent), ("failed", recent),
                               ("failed", old), ("done", old)):
            jobs.sql(db, """INSERT INTO strategy_runs
                (id,created,changed,sid,cfg,state,note,attempts)
                VALUES(?,?,?,?,?,?,?,?)""",
                (state + changed, old, changed, "snapshot", "{}", state,
                 "持久化任务状态", 0))
    result = client().get(URL).raise_for_status().json()
    summary = result["summary"]
    assert (summary["running"], summary["queued"], summary["paused"]) == (1, 1, 1)
    assert summary["failed_24h"] == 1
    assert summary["last_success"] == old
    assert len(result["recent_failures"]) == 1
    assert result["evidence"]["research"] is None


def test_expiring_paper_admission_is_an_action_item():
    expiry = (datetime.fromisoformat(data.utc()).date() + timedelta(days=3)).isoformat()
    result = validation_kpis.alerts([dict(id="paper", env="paper", expires_at=expiry)], [])
    assert result == [dict(id="paper", env="paper", state="EXPIRING",
                           reason="正式模拟准入即将到期，需复核续期", day=expiry,
                           version=None)]


def test_sealed_history_and_isolated_portfolio(tmp_path, monkeypatch):
    jid, meta, _, _ = study(tmp_path, monkeypatch)
    api = client()
    with jobs.connect() as db:
        report = strategy_jobs.read_report(db, jid)
    result = api.get(URL).raise_for_status().json()
    assert result["selected"]["key"] == "challenger"
    detail = result["detail"]
    row = report["results"]["challenger"]
    assert detail.get("error") is None
    assert detail["metrics"]["net"] == pytest.approx(
        row["validation"]["metrics"]["net_return"]
    )
    assert detail["metrics"]["cost"] == pytest.approx(
        row["validation"]["metrics"]["fee_usd"]
        + row["validation"]["metrics"]["impact_usd"]
    )
    assert detail["interval"] == row["validation_result"]["interval"]
    assert len(detail["checks"]) == 6
    assert detail["snapshot"] == meta["snapshot"]
    assert result["summary"]["oos"]["total"] == len(
        {v["id"] for k, v in report["results"].items() if k != "hold"}
    )
    assert result["summary"]["approved"] == 0
    assert api.get(URL + "?environment=validation&benchmark=missing").status_code == 422
    part = (
        api.get(URL + "?environment=replay&window=60&benchmark=adaptive")
        .raise_for_status()
        .json()
    )
    assert len(part["detail"]["curve"]) == 60 and "interval" not in part["detail"]
    assert "economic_net" not in part["detail"]["metrics"]
    with jobs.connect() as db:
        uid = strategy_continuous.register(db, jid, "rehearsal")
    assert strategy_continuous.run(uid, 21) == 21
    portfolio = (
        api.get(URL + "?environment=rehearsal&window=20").raise_for_status().json()
    )
    assert portfolio["summary"]["observing"] == 0
    assert portfolio["selected"]["pair_days"] is None
    assert len(portfolio["detail"]["curve"]) == 20
    with jobs.connect() as db:
        evidence = strategy_continuous.detail(db, uid)["record"]["windows"]["20"]
    assert portfolio["detail"]["metrics"]["net"] == pytest.approx(evidence["net"])
    assert portfolio["detail"]["metrics"]["cost"] == pytest.approx(
        evidence["cost"] / 100
    )
    path = strategy_jobs.folder(jid) / (detail["seal"] + ".json")
    path.write_bytes(b"invalid")
    isolated = api.get(URL).raise_for_status().json()
    assert isolated["summary"]["oos"]["rate"] is None
    assert isolated["alerts"][0]["id"] == jid
