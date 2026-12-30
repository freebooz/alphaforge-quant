import json
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from afq import center, jobs, lake, vendors, public_data, center_quality, center_push
from fastapi import FastAPI, Depends
from afq.access import authenticate
from afq.center_api import router
from afq.collector_io import Wait
from afq import center_bars

TOKEN = "test-only-access-for-research-123"


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.setenv("AFQ_TOKEN", TOKEN)
    monkeypatch.setenv("AFQ_DEV_MODE", "0")
    monkeypatch.delenv("AFQ_FREE_SOURCES", raising=False)
    jobs.migrate()
    app = FastAPI()
    app.include_router(
        center_bars.router, prefix="/api/v1", dependencies=[Depends(authenticate)]
    )
    app.include_router(router, prefix="/api/v1", dependencies=[Depends(authenticate)])
    return TestClient(app, headers={"Authorization": "Bearer " + TOKEN})


def test_viewer_no_paid_or_live(local, monkeypatch):
    key = "v" * 32
    monkeypatch.setenv("AFQ_VIEWER_TOKEN", key)
    assert (
        local.post(
            "/api/v1/center",
            headers={"Authorization": "Bearer " + key},
            json={"enabled": True},
        ).status_code
        == 403
    )
    assert (
        local.post("/api/v1/center", json={"enabled": True, "paid": True}).status_code
        == 422
    )
    assert (
        local.post(
            "/api/v1/center", json={"enabled": True, "watch": ["../"]}
        ).status_code
        == 422
    )
    initial = local.get("/api/v1/center").json()
    assert not initial["live_trading"]
    assert initial["ingestion"] == {
        "committed_rows": 0,
        "streams": 0,
        "last_commit": None,
        "latest_part": None,
    }
    assert not vendors.allowed()
    assert not center_push.targets()
    assert not center.claim()


def test_restored_local_archive_wakes_only_missing_input(local, tmp_path, monkeypatch):
    monkeypatch.delenv("AFQ_CENTER_ARCHIVE_DOWNLOAD", raising=False)
    center.configure(True)
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE center_tasks SET due=9999999999 WHERE key_id<>'archive'")
    assert center.claim() is None
    with jobs.connect() as db:
        get = "SELECT state,due FROM center_tasks WHERE key_id='archive'"
        assert jobs.sql(db, get).fetchone()["state"] == "locked"
        (tmp_path / "history").mkdir(exist_ok=True)
        (tmp_path / "history/latest.json").write_text("{}")
        center.plan(db, center.config(db))
        assert jobs.sql(db, get).fetchone()["state"] == "queued"
        jobs.sql(db, "UPDATE center_tasks SET state='quota',due=9999999999 WHERE key_id='archive'")
        center.plan(db, center.config(db))
        assert jobs.sql(db, get).fetchone()["due"] == 9999999999


def test_leases_limit_and_recovery(local, monkeypatch):
    monkeypatch.setenv("AFQ_DATA_GRANTS",json.dumps({"nasdaq":{
        "uses":["local","retention","free","automated"],"expires":"2099-01-01T00:00:00Z","evidence":"test fixture"}}))

    monkeypatch.setattr(
        center.resources, "budget_free_bytes", lambda *args: 2**32
    )
    center.configure(True)
    center.configure(True)
    with jobs.connect() as db:
        assert (
            jobs.sql(
                db, "select count(*) as n from center_tasks where key_id='directory'"
            ).fetchone()["n"]
            == 1
        )
        jobs.sql(db, "update center_tasks set due=9999999999 where key_id<>'directory'")
        assert center.budget(db, "sec", 10) is None
        assert center.budget(db, "sec", 11) == 61
        assert center.budget(db, "sec", 61) is None
    task = center.claim()
    assert task["key_id"] == "directory" and center.claim() is None
    monkeypatch.setattr(center.time, "time", lambda: task["due"] + 1200)
    replacement = center.claim()
    assert task["owner"] != replacement["owner"]

    def quota(*args):
        raise Wait(429, 600)

    monkeypatch.setattr(lake, "process", quota)
    assert center.execute(task) is None
    assert center.execute(replacement) == "quota"
    assert center.claim() is None
    center.configure(False)
    assert center.claim() is None


def test_immutable_asof_and_alerts(local, monkeypatch, tmp_path):
    file = tmp_path / "x"

    def fetch(root, key):
        from afq.data import digest, utc

        return file, dict(sha=digest(file.read_bytes()), received=utc(), downloaded=1)

    monkeypatch.setattr(public_data, "fetch", fetch)
    root = tmp_path / "center"

    def revision(v):
        file.write_text("observation_date,DFF\n2020-01-02," + v + "\n")
        with jobs.connect() as db:
            m, _ = lake.process(root, "DFF", "fred", {}, lake.latest(db, "DFF"))
            return lake.publish(db, m)

    m = revision("2")
    assert revision("2")["id"] == m["id"]
    assert revision("3")["revision"] == 2
    url = "/api/v1/center/records?stream=DFF"
    assert (
        local.get(url, params={"stream": "DFF", "at": m["committed"]}).json()["items"][
            0
        ]["value"]
        == 2
    )
    assert local.get(url + "&at=2020-01-03T10:00:00Z").status_code == 404
    assert local.get(url + "&at=2020-01-03T10:00:00").status_code == 422
    overview = local.get("/api/v1/center").json()
    assert len(overview["impacts"]) == 1
    assert overview["ingestion"]["committed_rows"] == 1
    assert overview["ingestion"]["streams"] == 1
    assert overview["ingestion"]["latest_part"]["rows_n"] == 1
    lake.partfile(root, m).write_bytes(b"corrupt")
    assert local.get(url + "&revision=1").status_code == 409


def test_daily_repair_scope(local, tmp_path, monkeypatch):
    p = dict(
        op="bars",
        symbol="GE",
        frame="1Day",
        start="2024-01-02",
        end="2024-01-04",
        feed="iex",
        mode="refresh",
    )
    rows = [
        dict(t="2024-01-0" + str(i) + "T05:00:00Z", o=1, h=3, l=1, c=2, v=100)
        for i in [2, 4]
    ]
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"bars": {"GE": rows}}))
    x, m = vendors.normalize(f, "alpaca", p)
    assert x.feed.eq("iex").all() and m["gaps_to_check"] == [
        ["2024-01-03", "2024-01-03"]
    ]
    monkeypatch.setattr(vendors, "allowed", lambda: {"alpaca", "massive"})
    with jobs.connect() as db:
        center.follow(
            db,
            {"provider": "alpaca", "key_id": "bars", "priority": 3},
            p,
            dict(m, rows=len(x)),
        )
        assert {
            json.loads(r["payload"])["feed"]
            for r in jobs.sql(db, "select payload from center_tasks").fetchall()
        } == {"iex", "us-aggregate"}
    with pytest.raises(ValueError):
        vendors.bars(rows + rows, "GE", "iex", "1Day")
    with pytest.raises(ValueError):
        vendors.bars([dict(rows[0], h=0.5)], "GE", "iex", "1Day")


def test_stream_and_crosscheck(local):
    items = [dict(T="t", S="GE", t="2024-11-29T18:15:00Z", p=3, s=5)]
    x = vendors.ticks(items * 2, "iex")
    assert (
        len(x) == 1 and x.iloc[0].session == "post" and x.iloc[0].trade_amount_usd == 15
    )
    center_push.publish(items)
    records = local.get("/api/v1/center/records?stream=push/iex").json()
    assert records["manifest"]["forward_eligible"] is False
    assert records["items"][0]["feed"] == "iex"
    a = pd.Series([1, 2], index=["A", "B"])
    assert center_quality.compare(a, a + 0.1, 0.01)["conflicts"] == 2


def test_directory_does_not_create_bars(local, tmp_path, monkeypatch):
    f = tmp_path / "listing"
    f.write_text(
        "Symbol|Security Name|Listing Exchange|ETF|Financial Status|CQS Symbol|NASDAQ Symbol|Nasdaq Traded|Test Issue\nGE|Example|N|N||GE|GE|Y|N\nFile Creation Time: 1224202616:00|\n"
    )
    monkeypatch.setattr(
        public_data,
        "fetch",
        lambda root, key: (f, dict(sha="a", received="2026-12-25", downloaded=1)),
    )
    with jobs.connect() as db:
        m, _ = lake.process(tmp_path / "center", "directory", "nasdaq", {})
        lake.publish(db, m)
    result = local.get("/api/v1/center/coverage?q=GE").json()
    assert result["total"] == 1 and result["items"][0]["ticker"] is None
    assert local.get("/api/v1/center/detail?symbol=GE").json()["gaps"] == []


def test_aggregate_partitions(local, tmp_path):
    from afq.data import utc

    with jobs.connect() as db:
        for i in (2, 3):
            uid = "p" + str(i)
            folder = tmp_path / "center" / "parts" / uid
            folder.mkdir(parents=True)
            df = vendors.bars(
                [dict(t=f"2024-01-0{i}T05:00:00Z", o=1, h=4, l=1, c=i, v=100)],
                "GE",
                "iex",
                "1Day",
            )
            lake.frames(folder, "data", df)
            lake.publish(
                db,
                dict(
                    id=uid,
                    stream=f"bars/alpaca/GE/1Day/{i}",
                    sha=uid,
                    provider="alpaca",
                    symbol="GE",
                    received=utc(),
                    feed="iex",
                    frame="1Day",
                    rows=1,
                    files={"data": lake.checksum(folder / "data.parquet")},
                ),
            )
    result = local.get(
        "/api/v1/center/bars?symbol=GE&provider=alpaca&frame=1Week"
    ).json()
    assert result["items"][0]["volume"] == 200
    assert result["items"][0]["close"] == 3
    assert result["items"][0]["observed_days"] == 2
    assert local.get("/api/v1/center/bars?symbol=GE&provider=massive").json()[
        "uncovered"
    ]


def test_inactive_ticker_backfill_survives_empty_year(local, monkeypatch, tmp_path):
    monkeypatch.setattr(vendors, "allowed", lambda: {"alpaca"})
    folder = tmp_path / "center" / "parts" / "delisted"
    folder.mkdir(parents=True)
    lake.frames(
        folder, "data", pd.DataFrame([dict(symbol="OLD", delistingDate="2015-02-20")])
    )
    with jobs.connect() as db:
        lake.publish(
            db,
            dict(
                stream="alpha/delisted",
                provider="alpha",
                id="delisted",
                sha="file",
                rows=1,
                received="2026-01-01",
                files={"data": lake.checksum(folder / "data.parquet")},
            ),
        )
        _, n, _ = center.expand(db, center.config(db), {})
        assert n == 1
        rows = [
            dict(x)
            for x in jobs.sql(
                db, "select * from center_tasks where provider='alpaca'"
            ).fetchall()
        ]
        assert any(json.loads(t["payload"])["end"] == "2015-02-20" for t in rows)
        center.follow(
            db, rows[0], json.loads(rows[0]["payload"]), dict(rows=0, uncovered=True)
        )
        assert (
            jobs.sql(
                db, "select count(*) n from center_tasks where priority=8"
            ).fetchone()["n"]
            == 1
        )


def test_numeric_aggregate_json_preserves_units_and_nulls():
    import duckdb
    from afq.center_api import records

    with duckdb.connect() as con:
        rows = records(con, """SELECT 9007199254740993::HUGEINT AS shares, 3.25::DECIMAL(10,2) AS price
                               UNION ALL SELECT NULL, NULL ORDER BY shares NULLS LAST""")
    assert rows == [dict(shares=9007199254740993, price=3.25), dict(shares=None, price=None)]
