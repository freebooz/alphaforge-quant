"""Room scoping, evidence boundaries and directory pagination."""
import pytest
from fastapi import HTTPException
from afq import jobs, rooms, shared_catalog, space_market


def test_market_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.delenv("AFQ_DB_HOST", raising=False)
    jobs.migrate()
    with jobs.connect() as db:
        for code, day in [("600000","02"),("000001","02"),("000001","03"),("000001","03")]:
            space_market.insert(db, "CN", "XSHE" if code=="000001" else "XSHG",
                                "股票", code, "2025-01-"+day, 10, 100, "test")
        space_market.insert(db, "US", "XNYS", "ETF", "SPY", "2025-01-02", 10, 1, "test")
    with pytest.raises(HTTPException):
        shared_catalog.summary()
    token=rooms.bound.set(True)
    try:
        for market in ("CN","HK","US"):
            with rooms.activate(rooms.Room("owner",market)):
                jobs.migrate()
                summary=shared_catalog.summary()
                assert summary["bars"]=={"CN":3,"HK":0,"US":1}[market]
                assert summary["archives"]==summary["partitions"]==0
                assert summary["examples"]=={"CN":["600000","000001"],"HK":[],"US":["SPY"]}[market]
                assert shared_catalog.coverage("",0,20,True,"")["total"]==int(market=="US")
        with rooms.activate(rooms.Room("owner","CN")):
            for q in ("000001.SZ","平安银行","000001"):
                result=shared_catalog.coverage(q,0,20,False,"")
                assert result["total"]==1 and result["items"][0]["priced_days"]==2
            assert shared_catalog.coverage("",1,1,False,"-priced_days")["items"][0]["code"]=="600000"
            assert shared_catalog.coverage("SPY",0,20,False,"")["total"]==0
            with pytest.raises(HTTPException):
                shared_catalog.coverage("",0,20,False,"unknown")
    finally:
        rooms.bound.reset(token)


def test_database_address_refresh_and_workspace_isolation(monkeypatch):
    from types import SimpleNamespace
    import psycopg

    monkeypatch.setattr(jobs, "_compose_address", ("", 0))
    monkeypatch.setattr(jobs.time, "sleep", lambda delay: None)
    calls = []

    def open_db(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise psycopg.OperationalError("Temporary failure in name resolution")
        if len(calls) == 4:
            raise psycopg.OperationalError("Connection refused")
        return SimpleNamespace(info=SimpleNamespace(hostaddr="127.0.0.1"))

    monkeypatch.setattr(psycopg, "connect", open_db)
    jobs._open_postgres(host="db", options="cn")
    jobs._open_postgres(host="db", options="hk")
    jobs._open_postgres(host="db", options="us")
    assert calls[2] == dict(host="db", options="hk", hostaddr="127.0.0.1")
    assert calls[4] == dict(host="db", options="us")
    assert len(calls) == 5
