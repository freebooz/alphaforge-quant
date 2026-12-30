from datetime import date,timedelta

import pytest
from afq import (archive_diagnostics as audit, center, center_dashboard,
                 center_governance as gov, center_recovery, data, jobs, lake, resources)
from tests.test_center_kpis import local  # noqa: F401


def panel(con):
    con.execute("""create table wanted as select * from
        (values (date '2026-01-05'),(date '2026-01-06')) t(date)""")
    con.execute("""create table membership as select * from (values
        ('OLD', date '2020-01-01', date '2026-01-06'),
        ('NEW', date '2026-01-06', NULL),
        ('HALT', date '2026-01-06', NULL)) t(ticker,start,"end")""")
    con.execute("""create table panel as select * from (values
        ('OLD',date '2026-01-05',NULL,'raw',true,false,1,2,1,1,0),
        ('HALT',date '2026-01-06','halt','raw',false,false,1,2,1,1,0))
        t(ticker,date,halt_reason,source,actual_price,valid_bar,open,high,low,close,volume)""")


def test_point_in_time_calendar():
    with lake.engine() as con:
        panel(con)
        gaps = audit.member_gaps(con)
        assert [(i["symbol"],i["reason"]) for i in gaps] == [
            ("HALT","停牌或无交易待核"),("NEW","缺少记录"),("OLD","成交量异常")]
        assert audit.page(dict(gaps=gaps),"old")["items"][0]["day"] == "2026-01-05"
        assert audit.page(dict(gaps=gaps),offset=2)["items"] == gaps[2:]


@pytest.mark.parametrize("table", ["panel","membership"])
def test_ambiguous_inputs_rejected(table):
    with lake.engine() as con:
        panel(con)
        con.execute(f"insert into {table} select * from {table} limit 1")
        with pytest.raises(ValueError):
            audit.member_gaps(con)


def test_gap_endpoint_version_and_damage(local, monkeypatch):
    url = "/center/member-gaps?version=one"
    assert local.get(url).status_code == 409
    assert local.get(url+"&symbol=../").status_code == 422
    monkeypatch.setattr(lake,"latest",lambda *_:dict(id="one",stream="archive"))
    assert local.get(url).status_code == 503
    monkeypatch.setattr(audit,"inspect_archive",lambda _:dict(gaps=[],missing_dates=["2026-01-06"]))
    assert local.get(url).json()==dict(items=[],total=0,missing_dates=["2026-01-06"])


@pytest.mark.parametrize("key",["duplicates","invalid_actions","invalid_volume","missing"])
def test_hard_veto_and_incident_agree(key,monkeypatch):
    monkeypatch.setattr(gov.policy,"require",lambda *a:None)
    now="2026-01-02T20:00:00+00:00"
    m=dict(provider="bls",stream="macro",rows=10,expected=10,received=now,committed=now,
           published_at=now,id="x",revision=1,comparisons=[
             dict(comparable=True,compared=10,conflicts=0,independent=True)])
    assert gov.assess(m,"training",True,now)["admitted"]
    m[key]=1
    assert not gov.assess(m,"training",True,now)["admitted"]
    assert center_recovery.reasons(m,True)


def test_repair_windows_partition_and_priority():
    today=date(2026,12,29)
    spans=list(center.repair_windows("1990-01-01",today,date(1988,1,1),today+timedelta(days=9)))
    assert not spans[0][2] and spans[-1][2]
    assert spans[0][1]=="2026-12-29" and spans[-1][0]=="1990-01-01"
    for left,right in zip(spans,spans[1:]):
        assert date.fromisoformat(left[0])==date.fromisoformat(right[1])+timedelta(days=1)
    assert not list(center.repair_windows("2026-12-30",today,today,today))


def test_future_heartbeat_is_not_fresh(tmp_path):
    import time
    data.save(tmp_path/"worker.json",dict(collector="rust",time=time.time()+3,memory_mb=42))
    status=resources.status(tmp_path)
    assert status["time"] is None and status["collector"] is None and status["memory_mb"] is None


def test_unverified_permissions_fail_closed(monkeypatch):
    monkeypatch.delenv("AFQ_DATA_GRANTS",raising=False)
    for purpose in gov.LIMITS:
        with pytest.raises(ValueError):
            gov.policy.archive(purpose)


def test_workbench_future_stamp_is_not_rounded_to_zero(local,monkeypatch):
    from types import SimpleNamespace
    from afq import api
    request=SimpleNamespace(state=SimpleNamespace(role="research"))
    monkeypatch.setattr(api.time, "time",lambda:1700000000.0)
    for difference,expected in ((0.001,None),(0,0),(-1.2,1)):
        data.save(jobs.ROOT/"worker.json", {"time":1700000000.0+difference})
        assert api.workbench(request)["worker_age"] == expected


def test_one_future_leg_invalidates_quote(monkeypatch):
    from afq import sim_runtime
    now=1700000000000
    monkeypatch.setattr(center_dashboard,"is_open",lambda _:True)
    monkeypatch.setattr(sim_runtime,"coverage",lambda *args,**kwargs:dict(
        selected=["A"],uncovered=[],positions=["A"],enabled=True,limit=1))
    tick=dict(t=now-1,q=now+1,received=now)
    monkeypatch.setattr(center_dashboard.metrics,"feed_state",lambda *_:dict(
        symbols={"A":tick},connected=True,stamp=now,confirmed=["A"]))
    monkeypatch.setattr(lake,"latest",lambda *_:None)
    assert center_dashboard.realtime(None,{},now)["held_missing"]==["A"]
    tick["q"]=now
    assert center_dashboard.realtime(None,{},now)["fresh"]==1


def test_repair_does_not_reset_quota_or_duplicate(local,monkeypatch):
    from afq import vendors
    args=("ABC","2025-01-02","2025-01-06")
    with jobs.connect() as db:
        monkeypatch.setattr(vendors,"allowed",lambda:set())
        assert not center.historical(db,*args,mode="repair")
        monkeypatch.setattr(vendors,"allowed",lambda:{"alpaca"})
        assert center.historical(db,*args,mode="repair")==1
        db.execute("UPDATE center_tasks SET state='quota',due=123456 WHERE provider='alpaca'")
        assert center.historical(db,*args,mode="repair")==0
        row=db.execute("SELECT state,due FROM center_tasks WHERE provider='alpaca'").fetchone()
        assert row["state"]=="quota" and row["due"]==123456
