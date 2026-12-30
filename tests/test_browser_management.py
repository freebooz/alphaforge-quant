import json
import base64
import io
import zipfile
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from afq import (
    browser_management as admin,
    browser_export,
    center,
    center_api,
    data,
    jobs,
    lake,
    data_browser,
)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.delenv("AFQ_DATA_GRANTS", raising=False)
    jobs.migrate()
    app = FastAPI()
    for r in (
        center_api.router,
        admin.router,
        browser_export.router,
        data_browser.router,
    ):
        app.include_router(r)
    return TestClient(app)


def put(frame, stream="bls/example"):
    uid = "a" * 32
    folder = jobs.ROOT / "center/parts" / uid
    folder.mkdir(parents=True)
    lake.frames(folder, "data", frame)
    now = data.utc()
    sha = lake.checksum(folder / "data.parquet")
    m = dict(
        id=uid,
        stream=stream,
        revision=1,
        provider="bls",
        received=now,
        committed=now,
        rows=len(frame),
        files={"data": sha},
    )
    with jobs.connect() as db:
        jobs.sql(
            db,
            "insert into center_parts values(?,?,?,?,?,?,?,?,?)",
            (uid, stream, "bls", 1, sha, now, now, len(frame), json.dumps(m)),
        )
    return m


def test_server_paging_cutoff_and_exports(client, monkeypatch):
    m = put(
        pd.DataFrame(
            {
                "date": pd.date_range("2020-01-01", periods=601),
                "value": range(601),
                "label": ["=formula"] * 601,
            }
        )
    )
    url = "/center/records"
    args = dict(
        stream=m["stream"],
        sort="-value,date",
        size=20,
        q="formula",
        start="2020-01-03",
        end="2020-12-31",
    )
    result = client.get(url, params=args).json()
    assert result["total"] == 364
    assert result["items"][0]["value"] == 365
    assert client.get(url, params=dict(args, page=1)).json()["items"][0]["value"] == 345
    assert client.get(url, params=dict(args, sort="x; select 1")).status_code == 422
    assert (
        client.get(url, params=dict(args, at="2019-12-01T00:00:00Z")).status_code == 404
    )
    assert client.get("/center/browser/assets").status_code == 200
    args.update(revision=1, version=m["id"], at=data.utc())
    for fmt in ("csv", "json", "xlsx", "parquet"):
        res = client.post("/center/browser/export", json=dict(args, format=fmt))
        assert res.status_code == 200, res.text[:100]
        raw = base64.b64decode(res.json()["data"])
        if fmt == "csv":
            assert "'=formula" in raw.decode()
        if fmt == "json":
            assert len(json.loads(raw)) == 20
        if fmt == "xlsx":
            assert b"<f>" not in zipfile.ZipFile(io.BytesIO(raw)).read(
                "xl/worksheets/sheet1.xml"
            )
        if fmt == "parquet":
            assert len(pd.read_parquet(io.BytesIO(raw))) == 20
    monkeypatch.setenv("AFQ_DATA_GRANTS", '{"bls":{}}')
    assert (
        client.post("/center/browser/export", json=dict(args, format="csv")).status_code
        == 403
    )


def test_version_diff(client, monkeypatch):
    def reopen(root, sid):
        return pd.DataFrame(
            [
                dict(
                    symbol="AAA",
                    date=pd.Timestamp("2020-01-01"),
                    close=3 if sid[0] == "a" else 5,
                    volume=None,
                )
            ]
        ), {}

    monkeypatch.setattr(data, "reopen", reopen)
    r = client.get(
        "/center/browser/changes", params=dict(before="a" * 20, after="b" * 20)
    ).json()
    assert r["total"] == 1 and r["items"][0]["field"] == "close"


def test_identity_and_pinyin(client):
    put(
        pd.DataFrame(
            {
                "symbol": ["NVDA", "YWD"],
                "name": ["NVIDIA", "Different"],
                "etf": ["N", "N"],
                "exchange": ["Q", "N"],
            }
        ),
        "directory",
    )
    for q in ("英伟", "yingweida", "辉达", "NVDA"):
        assert (
            client.get("/center/coverage", params={"q": q}).json()["items"][0]["code"]
            == "NVDA"
        )
    result = client.get("/center/coverage", params={"q": "YWD"}).json()
    assert [r["code"] for r in result["items"]] == ["YWD", "NVDA"]
    assert (
        client.get("/center/coverage", params={"q": "辉达", "etf": True}).json()[
            "total"
        ]
        == 0
    )


def test_reconcile_preserves_lease_and_due(client):
    key = "bls/LNS14000000"
    raw = json.dumps(
        dict(status="REQUEST_NOT_PROCESSED", message=["daily threshold"], Results={})
    ).encode()
    folder = jobs.ROOT / "center/receipts"
    sha = data.digest(raw)
    data.save(folder / (data.digest(key.encode()) + ".json"), {"sha": sha})
    (folder / sha).write_bytes(raw)
    with jobs.connect() as db:
        center.queue(db, key, "bls", {})
        jobs.sql(
            db,
            "update center_tasks set state='retry',message='KeyError',owner='busy',due=123",
        )
        center.reconcile_bls(db)
        assert (
            jobs.sql(db, "select state from center_tasks").fetchone()["state"]
            == "retry"
        )
        jobs.sql(db, "update center_tasks set owner=''")
        center.reconcile_bls(db)
        r = jobs.sql(db, "select state,due from center_tasks").fetchone()
        assert r["state"] == "quota" and r["due"] == 123
