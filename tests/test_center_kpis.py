"""Isolated KPI and recovery checks without network or broker credentials."""

from datetime import datetime, timezone
from uuid import uuid4

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from afq import (
    center,
    center_api,
    center_kpis,
    center_dashboard,
    center_metrics as metrics,
    center_recovery,
    center_governance,
    data,
    jobs,
    lake,
    sim_runtime,
)


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    for key in ("AFQ_DB_HOST", "AFQ_DATA_GRANTS", "AFQ_FREE_SOURCES", "AFQ_PUSH"):
        monkeypatch.delenv(key, raising=False)
    jobs.migrate()
    app = FastAPI()
    app.include_router(center_api.router)
    return TestClient(app)


def publish(db, table, stream="macro", source="alpaca", **fields):
    frame = table
    uid = uuid4().hex
    sha = data.digest(frame.to_csv(index=False).encode())
    root = jobs.ROOT / "center"
    data.atomic(root / "receipts" / sha, frame.to_csv(index=False).encode())
    folder = root / "parts" / uid
    folder.mkdir(parents=True)
    lake.frames(folder, "data", frame)
    return lake.publish(
        db,
        dict(
            id=uid,
            stream=stream,
            sha=sha,
            provider=source,
            received=data.utc(),
            files={"data": lake.checksum(folder / "data.parquet")},
            rows=len(frame),
            **fields,
        ),
    )


def test_empty_and_read_only(local):
    d = local.get("/center/kpis").raise_for_status().json()
    assert d["open"] is d["readiness"] is d["valid"] is d["flow"]["rate"] is None
    assert d["feed"]["ratio"] is None and not d["live_trading"]
    assert len(d["uses"]) == 6 and all(u["status"] == "待核验" for u in d["uses"])
    for route in (
        "trends",
        "history",
        "providers",
        "realtime",
        "incidents",
        "readiness",
    ):
        assert local.get("/center/kpis/" + route).status_code == 200
    assert local.get("/center/kpis/trends?period=all").status_code == 422
    with jobs.connect() as db:
        for table in (
            "center_ingestion_events",
            "center_kpi_history",
            "center_tasks",
            "center_evaluations",
        ):
            assert not db.execute("SELECT * FROM " + table).fetchall()
    center_kpis.sample()
    center_kpis.sample()
    points = local.get("/center/kpis/trends?period=30d").json()["points"]
    assert len(points) == 1 and points[0]["rate"] is None


def test_incremental_counts_and_status(local):
    with jobs.connect() as db:
        first = pd.DataFrame({"date": ["2024-01-02", "2024-01-03"], "value": [1, 5]})
        second = pd.DataFrame(
            {"date": ["2024-01-02", "2024-01-03", "2024-01-04"], "value": [1, 6, 9]}
        )
        publish(db, first)
        publish(db, first)
        publish(db, second)
        center.queue(db, "bars/alpaca/X/1Day/s/e", "alpaca", {}, 3)
        db.execute("UPDATE center_tasks SET state='quota'")
        metrics.record(
            db,
            "alpaca",
            "x",
            "task",
            "quota",
            elapsed=250,
            detail={"message": "HTTP 429"},
        )
    d = local.get("/center/kpis").json()
    f = d["flow"]
    assert (f["added"], f["revised"], f["duplicates"]) == (3, 1, 3)
    assert f["rate"] == 0.07 and d["valid"] == 3 and d["open"] == 1
    assert d["tasks"]["backfill"]["blocked"] == 1
    assert (
        next(p for p in d["providers"] if p["provider"] == "alpaca")["throttled"] == 1
    )


def test_overlap_and_invalid_actions(local):
    with jobs.connect() as db:
        for i, close in enumerate([10, 11, 11]):
            publish(
                db,
                pd.DataFrame(
                    {"symbol": ["XYZ"], "date": ["2025-03-12"], "close": [close]}
                ),
                stream=f"bars/alpaca/XYZ/1Day/{i}",
                op="bars",
                frame="1Day",
            )
        m = publish(
            db,
            pd.DataFrame(
                {
                    "symbol": ["XYZ"],
                    "effective_date": ["2025-01-01"],
                    "action_type": ["forward_splits"],
                    "new_rate": [0],
                    "old_rate": [1],
                }
            ),
            stream="actions",
            op="actions",
        )
        assert m["invalid_adjustment"] == 1
        assert not center_governance.assess(m, "training", True)["admitted"]
    d = local.get("/center/kpis").json()
    assert d["flow"]["added"] == d["flow"]["revised"] == d["flow"]["duplicates"] == 1
    assert d["quarantined"] == d["flow"]["rejected"] == 1
    assert d["incidents"]["counts"]["quarantine"] == 1


def test_subscription_is_not_receipt_or_admission(local, monkeypatch):
    now = int(datetime(2025, 1, 2, 15, 30, tzinfo=timezone.utc).timestamp() * 1000)
    monkeypatch.setattr(metrics, "millis", lambda: now)
    monkeypatch.setattr(
        sim_runtime,
        "coverage",
        lambda db, cfg, **kwargs: dict(
            selected=["A", "B"], uncovered=["C"], positions=["A"], enabled=True, limit=2
        ),
    )
    with jobs.connect() as db:
        metrics.feed_update(db, "iex", "open")
        metrics.feed_update(db, "iex", "ack", {"trades": ["A", "B"], "quotes": ["A"]})
        d = center_dashboard.realtime(db, {}, now)
        assert (d["target"], d["selected"], d["confirmed"], d["received"]) == (
            3,
            2,
            1,
            0,
        )
        pair = dict(
            S="A", t="2025-01-02T15:29:59Z", _received="2025-01-02T15:29:59.500Z"
        )
        metrics.feed_update(
            db,
            "iex",
            "ticks",
            [dict(pair, T="q", bp=9, ap=10), dict(pair, T="t", p=10, s=5)],
            "2025-01-02T15:30:00Z",
        )
        d = center_dashboard.realtime(db, {}, now)
        assert (
            d["latency"] == [500] * 3
            and d["held_fresh"] == 1
            and d["ratio"] == pytest.approx(1 / 3)
        )
        assert center_dashboard.realtime(db, {}, now + 32000)["status"] == "连接中断"
        metrics.feed_update(db, "iex", "failed")
        metrics.feed_update(db, "iex", "open")
        d = center_dashboard.realtime(db, {}, now)
        assert d["reconnects"] == 1 and d["confirmed"] == d["fresh"] == 0


def test_governance_repair_requires_second_pass(local):
    with jobs.connect() as db:
        m = publish(db, pd.DataFrame({"date": ["2025-03-10"], "value": [1]}))
        db.execute(
            "INSERT INTO center_dependencies VALUES(?,?,?,?,?,?,?)",
            (m["id"], "training", "model-a", "a", "b", "[]", data.utc()),
        )
        center_recovery.observe(db, m, False, recheck=True)
        assert (
            center_dashboard.incidents(db, metrics.millis())["effects"][0]["consumer"]
            == "training"
        )
        publish(db, pd.DataFrame({"date": ["2025-03-10"], "value": [2]}))
        assert center_dashboard.incidents(db, metrics.millis())["counts"]["repair"] == 1
        center_governance.tick(db, force=True)
        assert center_dashboard.incidents(db, metrics.millis())["recovered"] == 1
        assert db.execute("SELECT count(*) FROM center_parts").fetchone()[0] == 2
        assert db.execute(
            "SELECT count(*) FROM center_evaluations WHERE kind='revalidation'"
        ).fetchone()[0]
        assert not db.execute(
            "SELECT * FROM center_evaluations WHERE kind='independent_pass'"
        ).fetchall()


def test_gap_recheck_requires_independent_upstream(local, monkeypatch):
    from afq import vendors

    monkeypatch.setattr(vendors, "allowed", lambda: {"alpaca", "massive"})
    fields = dict(
        feed="vendor-neutral",
        currency="USD",
        basis="raw",
        session="regular",
        security_id="instrument",
        frame="1Day",
        op="bars",
        symbol="XYZ",
    )
    table = pd.DataFrame(
        [
            dict(
                symbol="XYZ",
                date="2025-01-02",
                open=3,
                high=4,
                low=2,
                close=3,
                volume=100,
            )
        ]
    )
    with jobs.connect() as db:
        key = "bars/alpaca/XYZ/1Day/2025-01-02/2025-01-03"
        m = publish(
            db,
            table,
            key,
            upstream="a",
            gaps_to_check=[["2025-01-03", "2025-01-03"]],
            **fields,
        )
        center_recovery.observe(db, m, True, True)
        center_recovery.observe(db, m, True, True)
        assert (
            db.execute(
                "SELECT count(*) FROM center_tasks WHERE key_id LIKE '%/repair'"
            ).fetchone()[0]
            == 2
        )
        second = pd.concat([table, table.assign(date="2025-01-03")], ignore_index=True)
        replacement = publish(db, second, key, upstream="a", **fields)
        center_recovery.observe(db, replacement, True, True)
        assert center_dashboard.incidents(db, metrics.millis())["counts"]["repair"] == 1
        publish(
            db,
            second,
            key.replace("alpaca", "massive"),
            upstream="b",
            source="massive",
            **fields,
        )
        center_recovery.observe(db, replacement, True, True)
        assert center_dashboard.incidents(db, metrics.millis())["recovered"] == 1
        assert (
            db.execute(
                "SELECT count(*) FROM center_evaluations WHERE kind='independent_pass'"
            ).fetchone()[0]
            == 1
        )


def test_identity_change_and_unknown_denominator(local, monkeypatch):
    with jobs.connect() as db:
        frame = pd.DataFrame(
            [dict(id="stock-a", symbol="A", exchange="X", status="active")]
        )
        publish(db, frame, "alpaca/active", op="assets")
        changed = publish(db, frame.assign(id="stock-b"), "alpaca/active", op="assets")
        assert changed["identity_conflict"] and changed["changed_symbols"] == ["A"]
        assert (
            "证券身份变更待核验"
            in center_governance.assess(changed, "training", True)["veto"]
        )
    from afq import backtest_data

    dates = pd.Index(["2025-01-02", "2025-01-03"])
    counts = pd.DataFrame(
        dict(expected=[2, 2], records=[2, 2], observed=[2, 2], ohlcv=[2, 1]),
        index=dates,
    )
    monkeypatch.setattr(
        backtest_data,
        "catalog",
        lambda root: ({"snapshot": "test"}, counts, "2025-01-06", "2025-01-02"),
    )
    windows = center_governance.windows(jobs.ROOT, "test", "2025-01-06")
    assert [w["years"] for w in windows] == [1, 5, 10, 20, 30, 50]
    assert all(
        w["expected"] == 4
        and w["observed"] == 3
        and w["complete"] == 1
        and w["unknown_days"] > 0
        for w in windows
    )
    assert center_dashboard.fraction(0, 0) is None
