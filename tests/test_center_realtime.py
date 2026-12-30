"""KPI projections operate on disposable local data. No network or account changes."""

import json
from datetime import datetime, timezone

import pytest

from afq import (
    center_dashboard as view,
    center_kpis as api,
    center_metrics as obs,
    jobs,
    sim_runtime,
)
from tests import test_center_kpis as center_fixtures

local = center_fixtures.local

NOW = int(datetime(2025, 1, 2, 15, 30, tzinfo=timezone.utc).timestamp() * 1000)


def plan(monkeypatch):
    monkeypatch.setattr(obs, "millis", lambda: NOW)
    monkeypatch.setattr(
        sim_runtime,
        "coverage",
        lambda *a, **kw: dict(
            selected=["A", "B"],
            uncovered=["C"],
            positions=["A"],
            orders=["B"],
            exposure={"one": ["A", "B"], "two": ["A"]},
            enabled=True,
            limit=2,
        ),
    )


def ticks(db):
    pair = dict(S="A", t="2025-01-02T15:29:59Z", _received="2025-01-02T15:29:59.500Z")
    obs.feed_update(
        db,
        "iex",
        "ticks",
        [dict(pair, T="q", bp=9, ap=11), dict(pair, T="t", p=10, s=2)],
        "2025-01-02T15:30:00Z",
    )


def test_evidence_steps_and_exposure(local, monkeypatch):
    plan(monkeypatch)
    with jobs.connect() as db:
        obs.feed_update(db, "iex", "open")
        assert view.realtime(db, {}, NOW)["sent"] is None
        obs.feed_update(db, "iex", "sent", ["A", "B"])
        obs.feed_update(db, "iex", "ack", {"quotes": ["A", "B"], "trades": ["A", "B"]})
        assert view.realtime(db, {}, NOW)["received"] == 0
        ticks(db)
        f = view.realtime(db, {}, NOW)
        assert (f["sent"], f["confirmed"], f["fresh"], f["affected_accounts"]) == (
            2,
            2,
            1,
            1,
        )
        assert f["order_missing"] == ["B"] and f["unreceived"] == ["B"]
        assert f["end_to_end"] == [1000] * 3 and f["receive_ratio"] == 0.5
        row = next(r for r in f["symbols"] if r["symbol"] == "A")
        assert (row["trade"], row["bid"], row["ask"], row["age_ms"]) == (
            10,
            9,
            11,
            1000,
        )
        assert view.realtime(db, {}, NOW + 14500)["stale"] == ["A"]
        obs.feed_update(
            db,
            "iex",
            "ticks",
            [{"T": "s", "S": "A", "sc": "H"}],
            "2025-01-02T15:30:00Z",
        )
        assert view.realtime(db, {}, NOW)["halted"] == ["A"]
        obs.feed_update(db, "iex", "open")
        assert view.realtime(db, {}, NOW)["sent"] is None
        assert view.realtime(db, {}, NOW)["fresh"] == 0
        assert view.realtime(db, {}, NOW + 20000)["status"] == "连接中断"
        off = view.realtime(db, {}, NOW + 86400000 * 2)
        assert off["ratio"] is None and off["affected_accounts"] is None


def test_read_only_summary_and_missing_denominators(local):
    d = local.get("/center/kpis").raise_for_status().json()
    short = local.get("/center/kpis/summary").raise_for_status().json()
    assert len(d["metrics"]) == 12 and short["metrics"] == d["metrics"]
    for key in ("fresh", "complete", "success", "lag", "readiness", "added"):
        assert d["metrics"][key]["value"] is None and d["metrics"][key]["reason"]
    assert d["feed"]["held_ratio"] is None and d["feed"]["order_ratio"] is None
    with jobs.connect() as db:
        assert not db.execute("SELECT * FROM center_kpi_history").fetchall()


def test_execution_windows_and_quota(local):
    with jobs.connect() as db:
        for state in ("ok", "retry", "quota"):
            obs.record(db, "bls", "macro/a", "task", state, elapsed=120)
        obs.record(db, "bls", "macro/a", "batch", "ok", counts=(9, 2, 1), received=12)
        obs.record(db, "bls", "macro/a", "http", "ok", elapsed=12)
        obs.record(db, "bls", "macro/a", "http", "429", elapsed=75)
    d = api.projection()
    assert d["metrics"]["added"]["value"] == 9
    assert d["metrics"]["success"]["value"] == pytest.approx(1 / 3)
    assert d["tasks"]["windows"]["5m"]["attempts"] == 3
    assert d["tasks"]["windows"]["1h"]["distinct"] == 1
    provider = next(i for i in d["providers"] if i["provider"] == "bls")
    assert provider["requests"] == 2 and provider["http_success"] == 0.5
    assert provider["http_throttled"] == 1 and provider["tasks"] == 3
    assert provider["vendor_remaining"] is None


def test_aggregation_keeps_gaps_and_reweights(local):
    minute = obs.millis() // 60000 // 10 * 10 - 40
    records = [(0, 1, 1, 4, 1), (1, 1, 9, 100, 9), (21, 0, 1, 11, 1)]
    with jobs.connect() as db:
        for offset, ok, n, lag, weight in records:
            point = dict(
                rate=20,
                success=ok / n,
                success_ok=ok,
                success_total=n,
                lag=lag,
                lag_hist={str(lag): weight},
                added=20 + offset,
            )
            db.execute(
                "INSERT INTO center_kpi_history VALUES(?,?)",
                (minute + offset, json.dumps(point)),
            )
    points = api.trends("24h")["points"]
    assert points[0]["success"] == pytest.approx(0.2)
    assert points[0]["lag"] == 100 and points[0]["added"] == 21
    assert points[1]["rate"] is None and points[-1]["lag"] == 11


def test_http_observations_are_scoped_and_sanitized(monkeypatch):
    from afq import collector_io as io
    import requests

    def timeout(*args, **kwargs):
        raise requests.Timeout("secret-not-for-metrics")

    monkeypatch.setattr(io.requests, "get", timeout)
    with io.measure_requests() as sample:
        with pytest.raises(requests.Timeout):
            io._request("https://example.invalid")
    assert len(sample) == 1 and sample[0][0] == "timeout" and sample[0][1] >= 0
    assert "secret" not in str(sample)
    assert io._http_events.get() is None


def test_projection_invalidates_when_new_evidence_arrives(local):
    import pandas as pd

    before = api.projection()
    assert not before["partitions"]
    with jobs.connect() as db:
        m = center_fixtures.publish(
            db, pd.DataFrame({"date": ["2025-01-02"], "value": [1]}), "macro"
        )
    after = api.projection()
    assert after["partitions"][0]["part_id"] == m["id"]
    assert after["metrics"]["valid"]["value"] == 1


def test_no_false_exposure_alarm_on_closure(local, monkeypatch):
    plan(monkeypatch)
    monkeypatch.setattr(api, "millis", lambda: NOW + 2 * 86400000)
    d = api.projection()
    assert d["incidents"]["levels"]["P0"] == 0 and d["feed"]["ratio"] is None
    monkeypatch.setattr(api, "millis", lambda: NOW)
    d = api.projection()
    assert d["incidents"]["level"] == "P0" and d["feed"]["affected_accounts"] == 2


def test_known_trade_days_are_distinct_from_missing_membership(local, monkeypatch):
    from afq import backtest_data, center_governance as gov
    import pandas as pd

    days = pd.Index(["2025-01-02", "2025-01-03", "2025-01-06"])
    counts = pd.DataFrame(
        dict(
            expected=[2, 2, 2], records=[2, 1, 1], observed=[2, 1, 1], ohlcv=[2, 1, 1]
        ),
        index=days,
    )
    monkeypatch.setattr(
        backtest_data,
        "catalog",
        lambda root: ({"snapshot": "A"}, counts, "2025-01-07", "2025-01-02"),
    )
    rows = gov.windows(jobs.ROOT, "A", "2025-01-07", extended=True)
    assert [r["days"] for r in rows[:4]] == [1, 5, 20, 60]
    assert [r["years"] for r in rows[4:]] == [1, 3, 5, 10, 20, 30, 50]
    r = rows[1]
    assert (r["unknown_days"], r["gap_intervals"], r["longest_gap"], r["lag"]) == (
        2,
        1,
        2,
        2,
    )
    assert r["observed_days"] == 3 and r["expected"] == 6 and r["observed"] == 4
    with pytest.raises(ValueError):
        gov.windows(jobs.ROOT, "B", "2025-01-07", extended=True)


def test_minutes_crossing_midnight_never_reuse_daily_counts(local, monkeypatch):
    from afq import center_monitor as monitor

    midnight = NOW // 86400000 * 86400000
    with jobs.connect() as db:
        monkeypatch.setattr(obs, "millis", lambda: midnight - 1)
        obs.record(db, "bls", "macro/a", "task", "ok", elapsed=15)
        obs.record(db, "bls", "macro/a", "batch", "committed", counts=(1, 0, 0))
        t = monitor.statistics(db, midnight + 1, {}, [])
        assert t["windows"]["today"]["success"] is None
        assert t["windows"]["5m"]["success"] == 1 and t["batch_success"] is None
        assert view.throughput(db, midnight + 1)["added"] is None


def test_high_frequency_monitor_has_one_snapshot_per_cache_interval(local, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    calls = []
    raw = api.projection

    def counted():
        calls.append(1)
        return raw()

    monkeypatch.setattr(api, "projection", counted)
    with ThreadPoolExecutor(max_workers=8) as pool:
        snapshots = list(pool.map(lambda _: api.summary(), range(100)))
    assert len(calls) == 1 and len({id(s) for s in snapshots}) == 1
    old = api.cache["summary"]
    api.cache["summary"] = (old[0], old[1] - 3, old[2])
    api.compact()
    assert len(calls) == 2


def test_rates_only_use_observed_channels_in_current_window(local, monkeypatch):
    with jobs.connect() as db:
        monkeypatch.setattr(obs, "millis", lambda: NOW - 60001)
        obs.record(
            db, "bls", "series", "batch", "committed", counts=(10, 3, 1), received=14
        )
        monkeypatch.setattr(obs, "millis", lambda: NOW + 1)
        obs.record(
            db, "bls", "series", "batch", "committed", counts=(15, 0, 0), received=15
        )
        obs.record(db, "bls", "series", "task", "done", downloaded=15)
        d = view.throughput(db, NOW)
        assert d["added"] == 10 and d["batches"] == 1
        assert d["rate"] is d["rx"] is d["bytes_s"] is None
        assert view.tasks(db, NOW)["today"]["finished"] == 0
        monkeypatch.setattr(obs, "millis", lambda: NOW)
        obs.record(db, "bls", "series", "task", "retry", downloaded=120)
        d = view.throughput(db, NOW)
        assert d["rate"] is d["rx"] is None and d["bytes_s"] == 2
        obs.record(
            db, "bls", "series", "batch", "committed", counts=(0, 0, 12), received=12
        )
        d = view.throughput(db, NOW)
        assert d["rate"] == 0 and d["rx"] == 0.2 and d["samples"] == 1


def test_provider_names_classify_native_stream_ids():
    from afq.center_monitor import asset_type

    assert asset_type("DFF", None, "fred") == "宏观经济"
    assert asset_type("SPX", None, "cboe") == "市场指数"
    assert asset_type("halts", None, "nasdaq") == "停复牌事件"
    assert asset_type("other", None, "unknown") == "其他"


def test_quote_observation_separates_no_samples_from_measured_zero(local, monkeypatch):
    plan(monkeypatch)
    with jobs.connect() as db:
        obs.feed_update(db, "iex", "open")
        obs.feed_update(db, "iex", "ack", {"trades": ["A"], "quotes": ["A"]})
        empty = view.realtime(db, {}, NOW)
        assert empty["ratio"] is None and empty["received"] == 0
        ticks(db)
        delayed = view.realtime(db, {}, NOW + 14500)
        assert (
            delayed["connected"] and delayed["ratio"] == 0 and delayed["samples"] == 2
        )
        off = view.realtime(db, {}, NOW + 15001)
        assert off["ratio"] is None and not off["connected"]
