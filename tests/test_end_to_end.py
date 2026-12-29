import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from afq import jobs
from afq.api import app
from afq.__main__ import verify
from .test_pipeline import fixture, local_env, TOKEN


def test_end_to_end(monkeypatch, tmp_path):
    local_env(monkeypatch, tmp_path)
    frame = fixture(1450)
    extra = frame[frame.symbol == "FIXA"].copy()
    extra["symbol"] = "FIXD"
    extra[["open", "high", "low", "close"]] *= (
        1 + 0.07 * np.sin(np.arange(len(extra)) / 23)
    )[:, None]
    src = tmp_path / "fixture.csv"
    pd.concat([frame, extra], ignore_index=True).to_csv(src, index=False)
    jobs.migrate()
    jid = jobs.submit("fixture", 1, True, str(src), annual_cost_usd=120)
    assert jobs.run_one(jid)
    rec = jobs.jobs(jid)[0]
    assert rec["state"] == "done"
    rid = rec["run_id"]
    result = verify(tmp_path, rid)
    proof = result["validation"]
    assert set(proof["execution"]) == {
        "one_session_late",
        "capacity_half",
        "open_gap_100bp",
    }
    assert (
        proof["operational_costs_included"]
        and result["protocol"]["trial"]["spec"]["annual_cost_usd"] == 120
    )
    assert proof["after_operations_return"] == pytest.approx(
        result["backtest"]["strategies"]["ensemble"]["metrics"]["net_return"] - 0.0036
    )
    assert set(proof["costs"]) == {"0", "1", "2", "3"} and len(proof["folds"]) == 3
    assert all(
        set(v["strategies"]) == set(result["backtest"]["strategies"]) - {"cash"}
        for v in proof["costs"].values()
    )
    assert result["protocol"]["trial"]["ordinal"] == 1
    assert not result["protocol"]["trial"]["historical_independent"]
    assert result["protocol"]["target_exposure"] < result["protocol"]["gross_budget"]
    assert not proof["evolution"]["auto_promoted"]
    if proof["blockers"]:
        assert result["gate"]["status"] in ("quarantined", "rejected")
    assert result["pending"] == 80 and not result["live_enabled"]
    assert len(result["models"]) == 5 and result["models"][-1]["parent"] == "fold-3"
    with TestClient(app, headers={"Authorization": "Bearer " + TOKEN}) as client:
        url = f"/api/v1/models/{rid}/forecasts"
        assert client.get(url, params={"horizon": 2}).status_code == 409
        batch = client.get(url, params={"horizon": 5}).raise_for_status().json()
        assert len(batch["rows"]) == 4 and all(
            r["actual"] is None for r in batch["rows"]
        )
        assert all(
            r["up"] + r["flat"] + r["down"] == pytest.approx(1) for r in batch["rows"]
        )
        row = batch["rows"][0]
        assert sum(e["effect"] for e in row["effects"]) + row[
            "intercept"
        ] == pytest.approx(row["return"])
        earlier = (
            client.get(url, params={"day": result["backtest"]["dates"][0]})
            .raise_for_status()
            .json()
        )
        assert all(
            r["actual"]["exit"] == result["backtest"]["dates"][5]
            for r in earlier["rows"]
        )
        meta = result["snapshot"]
        body = dict(
            snapshot_id=meta["snapshot"],
            start=meta["start"],
            end=meta["end"],
            symbols=["FIXA", "FIXB", "FIXC"],
        )
        subset = (
            client.post("/api/v1/training-datasets", json=body)
            .raise_for_status()
            .json()
        )
        assert (
            subset["dataset"]["parent"] == meta["snapshot"]
            and len(subset["symbols"]) == 4
        )
        assert (
            client.post(
                "/api/v1/training-datasets", json=dict(body, symbols=["FIXA"] * 3)
            ).status_code
            == 409
        )
        resp = client.get("/api/v1/paper/" + rid + "/ledger").raise_for_status().json()
        f = next(e for e in resp["events"] if e.get("quantity"))
        pid = "-".join([rid, f["decision"], f["symbol"]])
        trace = (
            client.get("/api/v1/predictions/" + pid + "/trace")
            .raise_for_status()
            .json()
        )
        assert f in trace["events"] and trace["decision"]["date"] == f["decision"]
        assert (
            trace["raw"]["symbol"] == f["symbol"]
            and "momentum_skip" in trace["factors"]
        )
        evidence = (
            client.get(f"/api/v1/evaluations/{rid}/evidence").raise_for_status().json()
        )
        assert evidence["ledger_ok"] and evidence["cash"] == resp["cash_usd"]
        attr = (
            client.get(f"/api/v1/evaluations/{rid}/attribution")
            .raise_for_status()
            .json()
        )
        for phase in ("backtest", "paper"):
            metrics = result[phase]["strategies"]["ensemble"]["metrics"]
            series = attr[phase]["annual"]
            assert np.prod([1 + r["net"] for r in series]) - 1 == pytest.approx(
                metrics["net_return"]
            )
            assert sum(r["trades"] for r in series) == metrics["trades"]
        assert evidence["report"] == (tmp_path / "runs" / rid / "report.md").read_text(
            encoding="utf8"
        )
        assert trace["prediction"]["environment"] == "paper-replay"
        assert client.get(f"/api/v1/paper/orders/{f['id']}?rid={rid}").json() == f
        assert (
            client.get("/api/v1/predictions/" + pid + "-incremental/trace").json()[
                "prediction"
            ]["model"]
            == "incremental"
        )
        check_forward_flow(client, rid, monkeypatch, tmp_path, result)
        denied = client.post(
            f"/api/v1/models/{rid}/review",
            json={"version": 0, "reason": "research", "target": "paper"},
        )
        assert denied.status_code == 403
        monkeypatch.setenv("AFQ_VIEWER_TOKEN", "viewer-token-" + TOKEN)
        assert (
            client.post(
                "/api/v1/training-runs",
                json={},
                headers={
                    "Authorization": "Bearer viewer-token-" + TOKEN,
                    "Idempotency-Key": "readonly",
                },
            ).status_code
            == 403
        )
    (tmp_path / "runs" / rid / "models" / "fold-1" / "weights.pt").write_bytes(
        b"corrupt"
    )
    with pytest.raises(ValueError):
        verify(tmp_path, rid)
    with TestClient(app, headers={"Authorization": "Bearer " + TOKEN}) as client:
        assert client.get(f"/api/v1/evaluations/{rid}").status_code == 409
        assert client.get(f"/api/v1/paper/{rid}/ledger").status_code == 409


def check_forward_flow(client, rid, monkeypatch, tmp_path, result):
    from afq import automation, feeds, forward
    from .test_automation import move_clock
    from afq.data import reopen, snapshot, sessions

    sid = result["snapshot"]["snapshot"]
    path = f"/api/v1/paper/{rid}"

    def sync(snapshot_id):
        return (
            client.post(path + "/sync", json={"snapshot_id": snapshot_id})
            .raise_for_status()
            .json()
        )

    initial = sync(sid)
    assert initial["pending"] == 160 and initial["forward_days"] == 0
    assert initial == sync(sid)
    bars, _ = reopen(tmp_path, sid)
    last = bars.date.max()
    extra = sessions(last, last + pd.Timedelta(days=60)).iloc[1:22]
    new = pd.concat(
        [
            bars,
            *[
                bars[bars.date == last].assign(
                    date=day, available_at=row.close + pd.Timedelta(minutes=5)
                )
                for day, row in extra.iterrows()
            ],
        ],
        ignore_index=True,
    )
    local = tmp_path / "next.parquet"
    new.to_parquet(local, index=False)
    target = snapshot(tmp_path, local, True)[1]["snapshot"]
    monkeypatch.setattr(
        forward,
        "utc",
        lambda: (extra.close.iloc[-1] + pd.Timedelta(minutes=6)).isoformat(),
    )
    state = sync(target)
    # Importing 21 days from disk can mature records, but has no live receipt.
    assert state["matured"] == 160 and state["pending"] == 4
    assert state["forward_days"] == 0
    assert state == sync(target)
    url = f"/api/v1/models/{rid}/forecasts"
    day = str(last.date())
    for h in (1, 3, 5, 10, 20, 60):
        old = (
            client.get(url, params={"horizon": h, "day": day}).raise_for_status().json()
        )
        assert all((p["actual"] is None) == (h > 21) for p in old["rows"])
    current = client.get(url, params={"variant": "forward"}).raise_for_status().json()
    assert current["day"] == str(extra.index[-1].date())
    assert len(client.get(path + "/days").json()) == 21
    previous = f"{rid}-{last.date()}-FIXA"
    trace = (
        client.get("/api/v1/predictions/" + previous + "/trace")
        .raise_for_status()
        .json()
    )
    assert trace["prediction"]["observed_return"] is not None
    assert (
        trace["prediction"]["snapshot"] == sid
        and trace["prediction"]["outcome_snapshot"] == target
    )
    pid = f"{rid}-{extra.index[-1].date()}-FIXA-forward"
    assert (
        client.get("/api/v1/predictions/" + pid + "/trace").json()["prediction"][
            "observed_return"
        ]
        is None
    )
    assert state["qualified_days"] == 0
    more = sessions(extra.index[-1], extra.index[-1] + pd.Timedelta(days=54)).iloc[1:21]
    history = pd.concat(
        [
            new,
            *[
                bars[bars.date == last].assign(
                    date=d, available_at=r.close + pd.Timedelta(minutes=5)
                )
                for d, r in more.iterrows()
            ],
        ],
        ignore_index=True,
    )
    history.to_parquet(local, index=False)
    outcome = snapshot(tmp_path, local, True)[1]["snapshot"]
    monkeypatch.setattr(
        forward,
        "utc",
        lambda: (more.close.iloc[-1] + pd.Timedelta(minutes=6)).isoformat(),
    )
    state = sync(outcome)
    matured = (
        client.get("/api/v1/predictions/" + pid + "/trace")
        .raise_for_status()
        .json()["prediction"]
    )
    assert matured["snapshot"] == target and matured["outcome_snapshot"] == outcome
    assert matured["observed_return"] is not None
    assert state["forward_days"] == 0
    # Prove the positive case through ingestion, selection and a one-day advance.
    next_cal = sessions(more.index[-1], more.index[-1] + pd.Timedelta(days=12)).iloc[1:]
    move_clock(monkeypatch, next_cal)
    settings = automation.start(outcome, "fixture", 1, 20)
    day = str(next_cal.index[0].date())
    daily = history[history.date == more.index[-1]].assign(
        date=day, available_at=(next_cal.close.iloc[0] + pd.Timedelta(minutes=2)).isoformat()
    )
    feeds.publish(daily.to_csv(index=False).encode(), day, "fixture")
    timely = feeds.next_batch(settings)["snapshot"]
    state = sync(timely)
    assert state["forward_days"] == 1 and state["qualified_days"] == 0
    assert state == sync(timely)
    args = {"run_id": rid, "version": state["version"], "reason": "test freeze"}
    assert (
        client.post("/api/v1/risk/freeze", json=args).json()["frozen_reason"]
        == "test freeze"
    )
    assert client.post("/api/v1/risk/freeze", json=args).status_code == 409
    assert client.post("/api/v1/risk/resume", json=args).status_code == 403
    assert sync(timely)["frozen_reason"] == "test freeze"
