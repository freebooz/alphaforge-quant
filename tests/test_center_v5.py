"""Fail-closed, isolated collector and delivery regressions. Never call a remote service."""

from __future__ import annotations

import json

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from afq import (
    center,
    center_api,
    center_bars,
    center_governance as governance,
    center_official,
    center_rights as rights,
    data,
    jobs,
    lake,
    public_data,
    vendors,
)
from afq.collector_io import Wait


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    for name in ("AFQ_DB_HOST", "AFQ_DATA_GRANTS", "AFQ_FREE_SOURCES"):
        monkeypatch.delenv(name, raising=False)
    jobs.migrate()
    app = FastAPI()
    app.include_router(center_api.router)
    app.include_router(center_bars.router)
    return TestClient(app)


def grant(*uses):
    return dict(
        evidence="test-receipt",
        expires="2099-01-01T00:00:00Z",
        uses=["local", "retention", *uses],
    )


def publish(key, source, df, **fields):
    import uuid

    raw = df.to_csv(index=False).encode()
    sha = data.digest(raw)
    root = jobs.ROOT / "center"
    data.atomic(root / "receipts" / sha, raw)
    uid = uuid.uuid4().hex
    path = root / "parts" / uid
    path.mkdir(parents=True)
    lake.frames(path, "data", df)
    m = dict(
        id=uid,
        stream=key,
        provider=source,
        received=data.utc(),
        sha=sha,
        rows=len(df),
        files={"data": lake.checksum(path / "data.parquet")},
        **fields,
    )
    with jobs.connect() as db:
        return lake.publish(db, m)


def test_credentials_do_not_authorize(local, monkeypatch):
    from afq import market

    monkeypatch.setenv("AFQ_CENTER_ARCHIVE_DOWNLOAD", "1")
    with pytest.raises(ValueError, match="下载未获授权"):
        market.collect("2024-01-02", ["SPY"])
    monkeypatch.setenv("AFQ_FREE_SOURCES", "alpaca")
    for field in vendors.KEYS["alpaca"]:
        monkeypatch.setenv(field, "test-secret")
    assert not vendors.allowed()
    with pytest.raises(Wait):
        public_data.fetch(jobs.ROOT, "directory")
    with jobs.connect() as db:
        jobs.sql(
            db,
            "INSERT INTO center_config VALUES(1,1,?,?)",
            (json.dumps(dict(watch=[], maximum=False)), data.utc()),
        )
        center.queue(db, "directory", "nasdaq", {}, 2)
    assert center.claim() is None
    with jobs.connect() as db:
        assert (
            jobs.sql(db, "SELECT state FROM center_tasks").fetchone()["state"]
            == "locked"
        )
        assert not jobs.sql(db, "SELECT 1 FROM center_budget").fetchone()
    for meta in (
        {},
        {"source": "本地导入"},
        {"files": {"a": {"declaration": {"declared": True}}}},
    ):
        with pytest.raises(ValueError):
            rights.snapshot(meta, "training")
    monkeypatch.setenv(
        "AFQ_DATA_GRANTS",
        json.dumps(dict(local=grant("factor"), alpaca=grant("free", "automated"))),
    )
    assert vendors.allowed() == {"alpaca"}
    assert "test-secret" not in local.get("/center/governance").text
    rights.snapshot(dict(source="用户登记 · 受限"), "factor")
    with pytest.raises(ValueError):
        rights.snapshot(dict(source="用户登记 · 受限"), "training")
    monkeypatch.setenv(
        "AFQ_DATA_GRANTS",
        json.dumps(dict(local=dict(grant("training"), expires="2000-01-01T00:00:00Z"))),
    )
    with pytest.raises(ValueError):
        rights.snapshot(dict(source="本地导入"), "training")


def test_lineage_and_grant_revocation(local, monkeypatch):
    sid = "a" * 20
    data.save(
        jobs.ROOT / "snapshots" / sid / "manifest.json",
        dict(snapshot=sid, source="SP500-data", sha256="sum"),
    )
    sliced = dict(source="训练子集", dataset={"parent": sid, "sha256": "sum"})
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps({"local": grant("training")}))
    with pytest.raises(ValueError, match="yahoo"):
        rights.snapshot(sliced, "training")
    monkeypatch.setenv(
        "AFQ_DATA_GRANTS",
        json.dumps({"local": grant("training"), "yahoo": grant("training")}),
    )
    with pytest.raises(ValueError, match="归档分区"):
        rights.snapshot(sliced, "training")
    with pytest.raises(ValueError, match="父版本摘要"):
        rights.snapshot(dict(dataset={"parent": sid, "sha256": "wrong"}), "training")


def test_integrity_and_veto_survive_high_score(local, monkeypatch):
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps(dict(alpaca=grant("training"))))
    m = publish(
        "bars/alpaca/X/1Day/s",
        "alpaca",
        pd.DataFrame({"close": [3]}),
        op="bars",
        security_id="test-only",
        comparisons=[dict(comparable=True, independent=True, compared=1, conflicts=0)],
        expected=1,
        published_at=data.utc(),
    )
    score = governance.assess(m, "training", governance.integrity(m))
    assert score["grade"] == "A" and score["admitted"]
    for key in (
        "leakage",
        "contaminated",
        "invalid_price",
        "invalid_adjustment",
        "unresolved_conflicts",
    ):
        assert not governance.assess(dict(m, **{key: True}), "training", True)[
            "admitted"
        ]
    blocked = governance.assess(m, "risk", True)
    assert not blocked["admitted"] and "用途未授权" in blocked["veto"]
    lake.partfile(jobs.ROOT / "center", m).write_bytes(b"bad")
    with pytest.raises(ValueError):
        governance.require_partition(m, ["training"])
    assert (
        governance.assess(dict(m, comparisons=[]), "training", True)["points"][
            "accuracy"
        ]
        is None
    )


def test_cboe_tapes_duplicate_and_conflict(local, tmp_path):
    row = {"Day": "2025-01-03", "Market Participant": "Venue 1"}
    for field in ("Shares", "Trade Count", "Notional"):
        row.update({f"Tape {k} {field}": 2 for k in "ABC"})
        row["Total " + field] = 6
    path = tmp_path / "vol.csv"
    for bad in (
        [row, row],
        [{**row, "Total Shares": 7}],
        [{**row, "Market Participant": "Total"}],
    ):
        pd.DataFrame(bad).to_csv(path, index=False)
        with pytest.raises(ValueError):
            center_official.volume(path, "volume/2025")
    pd.DataFrame([row, {**row, "Market Participant": "Venue 2"}]).to_csv(
        path, index=False
    )
    df = center_official.volume(path, "volume/2025")
    publish("volume/2025", "cboe", df, feed="us-equities-exchanges-trf-eod")
    response = local.get("/center/volume?day=2025-01-03").raise_for_status().json()
    assert response["totals"]["shares"] == 12 and response["complete"] is None
    assert (
        local.get("/center/volume?day=2025-01-03&at=2025-01-03T19:00:00Z").status_code
        == 404
    )


def test_overlap_conflicts_never_replace_or_sum(local):
    def save(key, close):
        df = vendors.bars(
            [dict(t="2024-01-02T05:00:00Z", o=2, h=5, l=1, c=close, v=123)],
            "GE",
            "iex",
            "1Day",
        )
        return publish(
            "bars/alpaca/GE/1Day/" + key,
            "alpaca",
            df,
            symbol="GE",
            feed="iex",
            frame="1Day",
        )

    save("base", 3)
    m = save("refresh", 3)
    url = "/center/bars?symbol=GE&provider=alpaca&frame=1Month"
    r = local.get(url).raise_for_status().json()
    assert r["items"][0]["volume"] == 123 and r["items"][0]["partial"]
    save("repair", 4)
    r = local.get(url).raise_for_status().json()
    assert r["unresolved"] == 1 and not r["items"]
    assert (
        local.get(
            url, params={"symbol": "GE", "provider": "alpaca", "at": m["committed"]}
        )
        .raise_for_status()
        .json()["items"][0]["close"]
        == 3
    )


def test_knowledge_time_and_closed_session(local):
    now = data.utc()
    df = pd.DataFrame(
        dict(
            date=[pd.Timestamp("2024-01-02").date()] * 2,
            value=[1, 2],
            published_at=[now, "2099-01-01T01:00:00Z"],
        )
    )
    m = publish("sample", "bls", df)
    r = local.get("/center/records?stream=sample").raise_for_status().json()
    assert len(r["items"]) == 1 and r["items"][0]["data_version"] == m["id"]
    assert pd.Timestamp(r["items"][0]["available_at"]) >= pd.Timestamp(m["committed"])
    assert (
        center_bars.visible("1Day", "2024-11-29T17:59:59Z")[1][0].isoformat()
        == "2024-11-27"
    )
    assert (
        center_bars.visible("1Day", "2024-11-29T18:00:00Z")[1][0].isoformat()
        == "2024-11-29"
    )


def test_recovery_is_immutable(local, monkeypatch):
    root = jobs.ROOT / "center"
    raw = b"Date,10 Yr\n01/02/2025,4.5\n"
    sha = data.digest(raw)
    path = root / "receipts" / sha
    data.atomic(path, raw)
    monkeypatch.setattr(
        public_data,
        "fetch",
        lambda root, key: (path, dict(sha=sha, received=data.utc(), downloaded=0)),
    )
    with jobs.connect() as db:
        one = lake.publish(db, lake.process(root, "treasury/2025", "treasury", {})[0])
        jobs.sql(
            db,
            "INSERT INTO center_dependencies VALUES(?,?,?,?,?,?,?)",
            (one["id"], "factor", "f", "a", "b", "[]", data.utc()),
        )
    lake.partfile(root, one).write_bytes(b"damage")
    with jobs.connect() as db:
        two = lake.publish(
            db, lake.process(root, "treasury/2025", "treasury", {}, one)[0]
        )
        assert (
            two["rebuilt_from"] == one["id"]
            and two["revision"] == 2
            and governance.integrity(two)
        )
        assert lake.publish(db, two)["revision"] == 2
        assert (
            len(
                governance.query(
                    db, "SELECT * FROM center_evaluations WHERE kind='revalidation'"
                )
            )
            == 1
        )
    assert (
        local.get("/center/records?stream=treasury/2025&revision=1").status_code == 409
    )
    assert (
        local.get("/center/records?stream=treasury/2025")
        .raise_for_status()
        .json()["items"][0]["value"]
        == 4.5
    )


def test_needs_idempotency_and_field_level_match(local):
    with jobs.connect() as db:
        jobs.sql(
            db,
            "INSERT INTO factor_needs VALUES(?,?,?,?,?)",
            ("yields,vintages", "sid", "a", "b", "MISSING_DATA"),
        )
        governance.tick(db)
        governance.tick(db)
        rows = governance.query(db, "SELECT * FROM center_demands")
        assert (
            len(rows) == 1
            and rows[0]["priority"] == 2
            and rows[0]["state"] == "blocked"
        )
        assert json.loads(rows[0]["evidence"])["candidates"] == []
    assert local.get("/center/governance?purpose=unsupported").status_code == 422


def test_gaps_include_empty_and_boundaries(local, tmp_path):
    p = dict(
        op="bars",
        symbol="GE",
        frame="1Day",
        start="2024-01-02",
        end="2024-01-04",
        feed="iex",
    )
    path = tmp_path / "vendor.json"
    one = dict(t="2024-01-03T05:00:00Z", o=1, h=3, l=1, c=2, v=0)
    for items, n in (([one], 2), ([], 1)):
        path.write_text(json.dumps({"bars": {"GE": items}}))
        frame, m = vendors.normalize(path, "alpaca", p)
        assert len(m["gaps_to_check"]) == n and m["expected"] == 3
        if items:
            assert frame.volume.iloc[0] == 0
    with pytest.raises(ValueError):
        vendors.bars([dict(one, v=-1)], "GE", "iex", "1Day")


def test_current_macro_vintage_skips_superseded_and_future_values(local):
    df = pd.DataFrame(
        dict(
            date=["2020-01-01"] * 3,
            value=[1, 2, 9],
            realtime_start=["2020-03-01", "2021-05-01", "2099-01-01"],
            realtime_end=["2021-04-30", "2098-12-31", "9999-12-31"],
        )
    )
    publish("alfred/GDP", "alfred", df, op="vintage")
    current = local.get("/center/records?stream=alfred/GDP").raise_for_status().json()
    assert [p["value"] for p in current["items"]] == [2]
    assert current["items"][0]["published_at"] is None


def test_repair_detects_changed_bars_across_different_request_ranges(local):
    from afq import center_quality

    fields = dict(
        feed="iex",
        basis="unadjusted USD/shares",
        currency="USD",
        session="provider-defined",
        symbol="GE",
        frame="1Day",
        op="bars",
    )
    df = vendors.bars(
        [dict(t="2024-01-02T05:00:00Z", o=2, h=5, l=1, c=3, v=123)], "GE", "iex", "1Day"
    )
    publish("bars/alpaca/GE/1Day/2024-01-01/2024-01-12", "alpaca", df, **fields)
    original = publish(
        "bars/massive/GE/1Day/2024-01-01/2024-01-14", "massive", df, **fields
    )
    with jobs.connect() as db:
        result = center_quality.price_checks(
            db,
            "bars/alpaca/GE/1Day/2024-01-02/2024-01-02/repair",
            df.assign(close=4),
            fields,
        )
    assert any(x["provider"] == "alpaca" and x["conflicts"] == 1 for x in result)
    assert any(x["other"] == original["id"] and not x["comparable"] for x in result)


def test_intraday_bar_is_visible_only_after_close(local):
    with lake.engine() as con:
        for native, at in (
            ("1Min", "2024-02-02T14:31:00Z"),
            ("1Hour", "2024-02-02T15:30:00Z"),
        ):
            for shift, expected in ((0, 1), (-1, 0)):
                condition, params = center_bars.visible(
                    native, (pd.Timestamp(at) + pd.Timedelta(seconds=shift)).isoformat()
                )
                assert (
                    con.execute(
                        """select count(*) from (select timestamptz '2024-02-02 14:30:00+00' as "at") where """
                        + condition,
                        params,
                    ).fetchone()[0]
                    == expected
                )


def test_market_data_rights_and_timing_are_distinct(local, monkeypatch):
    from afq import center_push, sim_runtime

    monkeypatch.setenv(
        "AFQ_DATA_GRANTS",
        json.dumps(dict(alpaca=grant("free", "automated", "risk", "paper"))),
    )
    received = []
    monkeypatch.setattr(
        sim_runtime, "ingest", lambda db, items, *args: received.extend(items)
    )
    rows = [
        dict(T="s", S="GE", sc="H", rc="news", t="2024-01-02T15:30:00Z"),
        dict(T="t", S="GE", s=10, p=5, i="1", t="2024-01-02T15:30:00Z"),
    ]
    center_push.publish(rows)
    center_push.publish(rows)
    assert received == rows[:1]
    with jobs.connect() as db:
        assert jobs.sql(db, "SELECT count(*) FROM center_parts").fetchone()[0] == 1
