import hashlib
import json
import secrets

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from afq import access, center_official, local_login


def test_loopback_login_is_research_only_and_revocable(monkeypatch):
    salt = secrets.token_bytes(16)
    password = secrets.token_urlsafe(24)
    check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, local_login.ITERATIONS)
    monkeypatch.setenv("AFQ_LOCAL_USERNAME", "tester")
    monkeypatch.setenv("AFQ_LOCAL_PASSWORD_HASH", salt.hex() + ":" + check.hex())
    monkeypatch.setenv("AFQ_MODE", "paper")
    monkeypatch.setenv("AFQ_DEV_MODE", "1")
    monkeypatch.setenv("AFQ_TOKEN", secrets.token_urlsafe(32))
    monkeypatch.setattr(local_login, "_sessions", {})
    monkeypatch.setattr(local_login, "_attempts", local_login.deque(maxlen=3))
    app = FastAPI()
    app.include_router(local_login.router)

    @app.get("/profile", dependencies=[Depends(access.authenticate)])
    def profile(request: Request):
        return request.state.role

    @app.post("/api/v1/trading/enable", dependencies=[Depends(access.authenticate)])
    def enable():
        pytest.fail("Research cannot enable trading")

    with TestClient(app, base_url="http://127.0.0.1:8888") as c:
        url = "/api/v1/auth/login"
        params = dict(username="tester", password=password)
        assert c.get("/profile").status_code == 401
        assert c.post(url, json=params, headers={"Origin": "http://localhost:7777"}).status_code == 403
        assert c.post(url, json=params, headers={"Host": "example.invalid"}).status_code == 403
        assert c.post(url, json=dict(params, password="wrong")).status_code == 401
        assert c.post(url, json=dict(params, username="wrong")).status_code == 401
        r = c.post(url, json=params)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        assert c.post(url, json=params).status_code == 429
        c.headers["Authorization"] = "Bearer " + r.json()["token"]
        assert c.get("/profile").json() == "research"
        assert c.get("/profile", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert c.post("/api/v1/trading/enable").status_code == 403
        assert c.post("/api/v1/auth/logout").status_code == 204
        assert c.get("/profile").status_code == 401


def test_bls_denial_and_schema_are_not_missing_keys():
    from afq.collector_io import Wait
    key="bls/LNS14000000"
    with pytest.raises(Wait) as err:
        center_official.bls_series({"status":"REQUEST_NOT_PROCESSED","message":["daily threshold for total number of requests"],"Results":{}},key)
    assert err.value.status==429 and err.value.seconds==86400
    for result in ({}, {"series":[{"seriesID":key[4:],"data":[{"year":"2026"}]}]}):
        with pytest.raises(ValueError):
            center_official.bls_series({"status":"REQUEST_SUCCEEDED","Results":result},key)


def test_bls_marks_unreported_months_without_inventing_values(tmp_path):
    path = tmp_path / "series.json"
    points = [dict(year="2025", period="M09", value="3.5"), dict(year="2025", period="M10", value="-")]

    def read():
        path.write_text(json.dumps(dict(status="REQUEST_SUCCEEDED", Results={
            "series": [dict(seriesID="LNS14000000", data=points)]
        })))
        return center_official.macro(path, "bls/LNS14000000")

    result = read()
    assert result.attrs["missing_months"] == ["2025-10"]
    assert result.value.tolist() == [3.5]
    points.append(dict(year="2025", period="M10", value="3.7"))
    with pytest.raises(ValueError):
        read()
    points.pop()
    points[1]["value"] = "unexpected"
    with pytest.raises(ValueError):
        read()
