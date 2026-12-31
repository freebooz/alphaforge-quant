from concurrent.futures import ThreadPoolExecutor
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from afq import jobs, spaces, local_login, space_engine, space_market


@pytest.fixture
def clients(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    monkeypatch.setenv("AFQ_MODE", "paper")
    monkeypatch.setenv("AFQ_WORKSPACES", "1")
    monkeypatch.setenv("AFQ_DEV_MODE", "1")
    monkeypatch.setenv("AFQ_TOKEN", "a" * 32)
    monkeypatch.setattr(local_login, "_sessions", {})
    monkeypatch.setattr(local_login, "_attempts", local_login.deque(maxlen=8))
    jobs.migrate()
    jobs.migrate()
    from afq.access import authenticate
    from fastapi import Depends

    app = FastAPI()
    from afq import rooms

    app.add_middleware(rooms.Middleware)
    app.include_router(local_login.router)
    app.include_router(spaces.router)
    app.get("/legacy", dependencies=[Depends(authenticate)])(lambda: True)
    root = "http://localhost/api/v1/spaces/"
    owner = TestClient(
        app, base_url=root, headers={"Authorization": "Bearer " + "a" * 32}
    )
    users = []
    for name in ["alice", "bruce"]:
        credentials = dict(name=name, password="test-only-long")
        assert owner.post(
            "admin/users", json=dict(**credentials, markets=["CN", "US", "HK"], quota=6)
        ).is_success
        c = TestClient(app, base_url=root)
        r = c.post(
            "http://localhost/api/v1/auth/login",
            json=dict(username=name, password=credentials["password"]),
        )
        c.headers["Authorization"] = "Bearer " + r.json()["token"]
        users.append(c)
    return owner, *users


def test_isolation(clients):
    owner, a, b = clients
    assert a.get("http://localhost/legacy").status_code == 403
    assert a.get("admin").status_code == 403
    assert a.post("JP/enter").status_code == 403
    assert len(a.get("http://localhost/api/v1/spaces").json()["markets"]) == 3
    for m, s in [("CN", "600000"), ("HK", "00700"), ("US", "AAPL")]:
        days = space_market.calendar(m).sessions_in_range("2025-01-02", "2025-03-01")
        bars = [dict(day=str(d.date()), close=10 + i) for i, d in enumerate(days)]
        data = dict(
            symbol=s,
            exchange=space_market.MARKETS[m]["exchanges"][0],
            asset="股票",
            source="fixture",
            bars=bars,
            lot=100,
        )
        assert a.post(m + "/bars", json=data).status_code == 403
        assert owner.post(m + "/bars", json=data).json()["inserted"] == len(bars)
        assert owner.post(m + "/bars", json=data).json()["inserted"] == 0
        for c in [a, b]:
            assert c.post(m + "/enter").is_success
            assert c.get(m + "/summary").json()["quotes"][0]["bars"] == len(days)
            assert c.post(
                m + "/tasks", json=dict(kind="auto", symbol=s, action="start")
            ).is_success
        order = dict(symbol=s, day=bars[0]["day"], lots=1, side="buy")
        assert a.post(m + "/replay", json=dict(**order, uid="owner")).status_code == 422
        with ThreadPoolExecutor(2) as pool:
            assert sorted(
                pool.map(
                    lambda _: a.post(m + "/replay", json=order).status_code, range(2)
                )
            ) == [200, 422]
        assert b.get(m + "/summary").json()["portfolio"]["positions"] == {}
        assert a.get(m + "/summary").json()["portfolio"]["positions"] == {s: 100}
    assert len(space_engine.pending()) == 6
    for item in space_engine.pending():
        space_engine.run_one(*item)
    ident = a.get("HK/summary").json()["records"][0]["id"]
    assert a.get("HK/records/" + ident).is_success
    assert b.get("HK/records/" + ident).status_code == 404
    assert a.get("CN/records/" + ident).status_code == 404
    assert a.post(
        "HK/tasks", json=dict(kind="auto", action="pause", symbol="00700")
    ).is_success
    jobs.migrate()
    assert a.get("HK/summary").json()["tasks"][0]["state"] == "paused"
    assert b.get("HK/summary").json()["tasks"][0]["state"] == "active"
    assert a.get("US/summary").json()["tasks"][0]["state"] == "active"
    assert owner.post(
        "admin/users", json=dict(name="alice", enabled=False, markets=["US"])
    ).is_success
    assert a.get("HK/summary").status_code == 401


def test_shared_feeds(clients, monkeypatch):
    import json
    from afq import space_feed

    owner, a, b = clients
    calls = []

    def fetch(code):
        calls.append(code)
        return [["2025-01-02", "11", "10", "12", "9", "400"]]

    monkeypatch.setattr(space_feed, "fetch", fetch)
    monkeypatch.setenv("AFQ_DATA_GRANTS", "{}")
    space_feed.poll()
    assert not calls
    monkeypatch.setenv(
        "AFQ_DATA_GRANTS",
        json.dumps(
            {
                "tencent_" + m: dict(
                    evidence="fixture",
                    uses=["free", "automated", "local", "retention"],
                    expires="2099-01-01T00:00:00Z",
                )
                for m in ["us", "cn", "hk"]
            }
        ),
    )
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE ws_feeds SET due=0")
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: space_feed.poll(), range(2)))
    assert sorted(calls) == sorted(
        ["sh600000", "sz000001", "hk00700", "hk00005", "usAAPL.OQ", "usIBM.N"]
    )
    for m in ["CN", "US", "HK"]:
        for c in [a, b]:
            c.post(m + "/enter").raise_for_status()
            r = c.get(m + "/summary").json()
            assert len(r["quotes"]) == 2
            assert r["quotes"][0]["bars"] == 1
    assert (
        a.post(
            "US/feed",
            json=dict(symbol="ABC", exchange="XNYS", asset="股票", lot=1, enabled=True),
        ).status_code
        == 403
    )
    assert owner.post("admin/markets/JP?enabled=true").status_code == 403
    owner.post("admin/markets/CN?enabled=false").raise_for_status()
    assert a.get("CN/summary").status_code == 403
    assert a.get("US/summary").is_success
    with pytest.raises(ValueError):
        space_engine.check_uses([{"source": "tencent_cn"}], "training")
    with pytest.raises(ValueError):
        space_feed.parse("HK", [["2025-01-02", "10", "50", "11", "8", "40"]])


def test_quota_and_permissions(clients):
    owner, a, b = clients
    owner.post(
        "admin/users", json=dict(name="alice", markets=["HK"], quota=1)
    ).raise_for_status()
    assert a.get("US/summary").status_code == 401
    credentials = {"username": "alice", "password": "test-only-long"}
    token = a.post("http://localhost/api/v1/auth/login", json=credentials).json()[
        "token"
    ]
    a.headers["Authorization"] = "Bearer " + token
    assert a.post("US/enter").status_code == 403
    a.post("HK/enter").raise_for_status()
    days = space_market.calendar("HK").sessions_in_range("2025-02-03", "2025-05-30")
    data = dict(
        symbol="00700",
        exchange="XHKG",
        asset="股票",
        source="fixture",
        lot=100,
        bars=[dict(day=str(d.date()), close=20 + i % 4) for i, d in enumerate(days)],
    )
    owner.post("HK/bars", json=data).raise_for_status()
    a.post(
        "HK/tasks", json=dict(kind="auto", action="start", symbol="00700")
    ).raise_for_status()
    assert (
        a.post(
            "HK/tasks", json=dict(kind="train", action="start", symbol="00700")
        ).status_code
        == 409
    )
    a.post("HK/policy", json=dict(cap=1, paused=True, goal="test")).raise_for_status()
    order = dict(symbol="00700", day=str(days[0].date()), side="buy", lots=1)
    assert a.post("HK/replay", json=order).status_code == 422
    a.post("http://localhost/api/v1/auth/logout").raise_for_status()
    queue = space_engine.pending()
    assert len(queue) == 1
    space_engine.run_one(*queue[0])
    with jobs.connect() as db:
        assert (
            jobs.sql(
                db, "SELECT count(*) AS n FROM ws_records WHERE kind='auto'"
            ).fetchone()["n"]
            == 1
        )


def test_orders_are_scoped_and_persistent(clients):
    owner, a, b = clients
    for c in (a, b):
        c.post("HK/enter").raise_for_status()
        c.post("CN/enter").raise_for_status()
    data = dict(
        symbol="00700",
        exchange="XHKG",
        asset="股票",
        source="fixture",
        lot=100,
        bars=[dict(day="2025-01-02", close=20)],
    )
    owner.post("HK/bars", json=data).raise_for_status()
    order = dict(symbol="00700", day="2025-01-02", side="buy", lots=2)
    ident = a.post("HK/orders", json=order).raise_for_status().json()["id"]
    assert a.post("HK/orders", json=order).status_code == 422
    assert b.post("HK/orders/" + ident + "/cancel").status_code == 404
    assert a.post("CN/orders/" + ident + "/cancel").status_code == 404
    jobs.migrate()
    spaces.settle()
    data["bars"] = [dict(day="2025-01-03", close=21)]
    owner.post("HK/bars", json=data).raise_for_status()
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: spaces.settle(), range(2)))
    result = a.get("HK/summary").json()
    assert result["orders"][0]["state"] == "filled"
    assert result["portfolio"]["positions"] == {"00700": 200}
    assert not b.get("HK/summary").json()["orders"]
    assert not a.get("CN/summary").json()["orders"]


def test_original_workbench_rooms(clients):
    from afq import api, rooms

    _, a, b = clients
    for c in [a, b]:
        c.app.include_router(api.api)
    headers = []
    for c in [a, b]:
        for market in ["CN", "US", "HK"]:
            r = c.post(market + "/enter").raise_for_status().json()
            headers.append({"Authorization": "Bearer " + r["token"]})
    api_url = "http://localhost/api/v1/"
    assert a.get(api_url + "workbench").status_code == 403
    assert (
        a.get(
            api_url + "workbench", headers={"Authorization": "Bearer room.invalid"}
        ).status_code
        == 401
    )

    def access(i):
        h = headers[i]
        client = a if i < 3 else b
        market = ["CN", "US", "HK"][i % 3]
        r = client.get(api_url + "workbench", headers=h).raise_for_status().json()
        assert r["market"] == market
        venues = {"CN": ["XSHG", "XSHE"], "US": ["XNYS"], "HK": ["XHKG"]}
        partitions = client.get(api_url + "data/partitions", headers=h).raise_for_status()
        assert partitions.json()["markets"] == venues[market]
        other = "XNYS" if market != "US" else "XHKG"
        assert client.get(api_url + "data/coverage/" + other,
                          params=dict(source="test", start="2025-01-02", end="2025-01-03"),
                          headers=h).status_code == 403
        assert client.get(api_url + "jobs", headers=h).json() == []
        response = client.post(
            api_url + "simulation/accounts",
            headers={**h, "Idempotency-Key": "same-order-key"},
            json=dict(name="isolated-" + str(i), mode="manual", capital=100000),
        )
        assert response.is_success, response.text
        return response.json()["id"]

    with ThreadPoolExecutor(3) as pool:
        ids = list(pool.map(access, range(6)))
    assert len(set(ids)) == 6
    for i, h in enumerate(headers):
        url = api_url + "simulation/accounts/"
        resp = a.get(url + ids[i], headers=h)
        assert resp.is_success, resp.text
        assert "isolated-" + str(i) in resp.text
        assert not a.get(url + ids[(i + 1) % 6], headers=h).is_success
        assert not a.get(url + ids[(i + 3) % 6], headers=h).is_success
        assert a.get(api_url + "spaces/admin", headers=h).status_code == 401
    assert len(rooms.active()) == 6
    for i, h in enumerate(headers):
        room = rooms._tickets[h["Authorization"]][0]
        with rooms.activate(room):
            root = jobs.data_root()
            assert root != jobs.ROOT
            (root / "private.txt").write_text(str(i))
            with jobs.connect() as db:
                jobs.sql(
                    db,
                    "INSERT INTO jobs(id,job_key,state,params,note,created_at,updated_at) VALUES('same','same','queued','{}',?,'','')",
                    (str(i),),
                )
    for i, h in enumerate(headers):
        assert a.get(api_url + "jobs", headers=h).json()[0]["note"] == str(i)
        with rooms.activate(rooms._tickets[h["Authorization"]][0]):
            assert (jobs.data_root() / "private.txt").read_text() == str(i)
    assert a.post(api_url + "workbench/leave", headers=headers[1]).status_code == 204
    assert a.get(api_url + "jobs", headers=headers[1]).status_code == 401
    assert a.get(api_url + "jobs", headers=headers[0]).is_success
    assert b.get(api_url + "jobs", headers=headers[4]).is_success
    a.post(api_url + "auth/logout").raise_for_status()
    assert a.get(api_url + "jobs", headers=headers[0]).status_code == 401
    assert b.get(api_url + "jobs", headers=headers[3]).is_success


@pytest.mark.parametrize("market,stocks", [
    ("CN", ["600000", "000001", "300001"]),
    ("HK", ["00700", "00005", "00941"]),
    ("US", ["IBM", "AAPL", "BAC"]),
])
def test_market_training_inputs(market, stocks, tmp_path, monkeypatch):
    import pandas as pd
    from afq import data, feeds, rooms, investment_goals

    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    room = rooms.Room("a" * 32, market)
    with rooms.activate(room):
        symbols = stocks + [room.benchmark]
        days = data.sessions("2018-01-01", "2025-01-01").iloc[:1440]
        rows = pd.DataFrame([
            (str(day.date()), symbol, 10, 11, 9, 10, 50000, 1, 0, close.isoformat())
            for day, close in days.close.items()
            for symbol in symbols
        ], columns=["date", "symbol", *data.COLS, "available_at"])
        local = tmp_path / "test.csv"
        rows.to_csv(local, index=False)
        frame, meta = data.snapshot(jobs.data_root(), local, True)
        assert meta["calendar"] == room.exchange
        assert meta["axis"] == sorted(stocks) + [room.benchmark]
        panel, _, features, labels = data.features(frame)
        assert panel["close"].columns[-1] == room.benchmark
        assert features.shape[:2] == labels.shape == (1440, 3)
        last = rows.tail(4).to_csv(index=False).encode()
        assert set(feeds.decode(last, meta["end"], frame).symbol) == set(symbols)
        assert investment_goals.Target.market_benchmark(room.benchmark) == room.benchmark
        with pytest.raises(ValueError):
            investment_goals.Target.market_benchmark("SPY" if market != "US" else "02800")
        with rooms.activate(rooms.Room("b" * 32, market)):
            with pytest.raises(FileNotFoundError):
                data.reopen(jobs.data_root(), meta["snapshot"])


def test_scoped_roles(clients):
    from afq import api

    owner, a, b = clients
    a.app.include_router(api.api)
    url = "http://localhost/api/v1/"
    password = "test-role-password"
    for role in ["viewer", "validator", "trader", "risk"]:
        data = dict(name="alice", role=role)
        assert b.post("admin/roles", json=dict(**data, password=password)).status_code == 403
        owner.post("admin/roles", json=dict(**data, password=password)).raise_for_status()
        login = a.post(url+"auth/login", json=dict(
            username="alice:"+role, password=password)).raise_for_status().json()
        assert login["role"] == role
        h = {"Authorization": "Bearer "+login["token"]}
        assert a.get(url+"workbench", headers=h).status_code == 403
        assert a.get("admin", headers=h).status_code == 403
        assert a.get("HK/summary", headers=h).status_code == 403
        token = a.post("HK/enter", headers=h).raise_for_status().json()["token"]
        scoped = {"Authorization": "Bearer "+token}
        wb = a.get(url+"workbench", headers=scoped).raise_for_status().json()
        assert wb["market"] == "HK" and wb["role"] == role
        assert a.post(url+"training-runs", headers=scoped, json={}).status_code == 403
        sim = a.post(url+"simulation/accounts", headers={**scoped, "Idempotency-Key":role},
                     json=dict(name="private", mode="manual", capital=100000))
        if role == "trader":
            sim.raise_for_status()
            for client, expected in [(a, 200), (b, 404)]:
                ticket = client.post("HK/enter").json()["token"]
                detail = client.get(url+"simulation/accounts/"+sim.json()["id"],
                                    headers={"Authorization":"Bearer "+ticket})
                assert detail.status_code == expected
        else:
            assert sim.status_code == 403
        owner.post("admin/roles", json=data).raise_for_status()
        assert a.get(url+"workbench", headers=scoped).status_code == 401
