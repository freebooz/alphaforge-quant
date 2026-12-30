"""No real orders, grants, network or production volumes."""
from datetime import datetime, timezone
import json
import os
import time
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import HTTPException

from afq import automation, autonomous_evaluation, data, free_daily, gpu_research, investment_goals
from afq import jobs, profit_policy, research_flow, research_intake, runtime_control, strategy_jobs
from .test_free_daily import local, response  # noqa: F401
from .test_model_v5 import synthetic


def permit(monkeypatch):
    grants = json.loads(os.environ["AFQ_DATA_GRANTS"])
    grants["local"]["uses"].append("automated")
    monkeypatch.setenv("AFQ_DATA_GRANTS", json.dumps(grants))


def packet(tmp_path, frame, fill=False):
    day = str(frame.date.max().date())
    folder = tmp_path / "inbox" / "research" / day
    folder.mkdir(parents=True, exist_ok=True)
    buf = frame.to_csv(index=False).encode()
    data.atomic(folder / "daily.csv", buf)
    data.save(folder / "manifest.json", dict(source="local", sha256=data.digest(buf),
        actions_ref="test-corporate-actions", membership_ref="test-pit", fill_market_history=fill))
    return day, folder


def register(local):
    with jobs.connect() as db:
        jobs.sql(db, "INSERT INTO automation VALUES(1,1,0,'owner',?,?,?,?)",
                 (time.time()+180, json.dumps(local), data.utc(), ""))


def test_packet_and_transient_recovery_preserve_single_job_and_paper_seed(local, tmp_path, monkeypatch):
    frame = synthetic().assign(member=True)
    frame["available_at"] = frame.date.map(data.sessions(frame.date.min(), frame.date.max()).close)
    through, folder = packet(tmp_path, frame)
    with pytest.raises(ValueError, match="automated"):
        research_intake.freeze(local, through)
    permit(monkeypatch)
    register(local)
    device = dict(time=time.time(), train_device="cuda", gpu_available=True, free_bytes=2**32)
    monkeypatch.setattr(gpu_research.resources, "status", lambda root: device)
    monkeypatch.setattr(automation, "market_backlog", lambda cfg: dict(through=through, state="未收到"))
    assert "已登记" in gpu_research.advance(local, "owner")
    state = local["gpu_research"]
    sid = state["snapshot"]
    _, meta = data.reopen(tmp_path, sid)
    assert not meta["forward_eligible"] and meta["dataset"]["center_sources"] == ["local"]
    assert research_intake.freeze(local, through) == meta
    assert local["snapshot"] == local["seed"] != sid
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE jobs SET state='failed',note='CUDA out of memory'")
    assert "退避" in gpu_research.advance(local,"owner")
    device["gpu_free_mb"] = 125
    assert "显存" in gpu_research.advance(local,"owner")
    device["gpu_free_mb"] = 4096
    for i in range(4):
        with jobs.connect() as db:
            jobs.sql(db, "UPDATE jobs SET state='failed',note='CUDA out of memory',updated_at=?",
                     (datetime.fromtimestamp(time.time()-3600,timezone.utc).isoformat(),))
        gpu_research.advance(local,"owner")
        assert state["state"] == ("queued" if i < 3 else "failed")
    with jobs.connect() as db:
        assert jobs.sql(db, "SELECT count(*) FROM audit WHERE action='gpu-retry'").fetchone()[0] == 3
        jobs.sql(db, "UPDATE jobs SET note='non-finite labels'")
    assert "人工" in gpu_research.advance(local, "owner")
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE jobs SET state='cancelled',note='已取消'")
    assert "取消" in gpu_research.advance(local,"owner")
    assert len(jobs.jobs()) == 1 and jobs.jobs()[0]["state"] == "cancelled"
    data.atomic(folder/"daily.csv", b"bad")
    with pytest.raises(ValueError,match="摘要"):
        research_intake.freeze(local, through)


def test_fill_is_all_or_nothing_and_receipt_bound(local, tmp_path, monkeypatch):
    day = "2026-12-29"
    monkeypatch.setattr(free_daily,"get",lambda path: response(path.split("/")[-2],[day]))
    free_daily.collect(local,[day])
    frame = pd.DataFrame([dict(date=day,symbol="SPY",**dict.fromkeys(free_daily.FIELDS,float("nan")))])
    assert research_intake._fill(frame,local,day)
    assert frame.loc[0,"close"] == 10
    frame.loc[0,"open"] = None
    with pytest.raises(ValueError, match="拼接"):
        research_intake._fill(frame,local,day)
    frame.loc[0,list(free_daily.FIELDS)] = None
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE free_daily_prices SET body='{}'")
    with pytest.raises(ValueError,match="冲突"):
        research_intake._fill(frame,local,day)


def test_business_event_replay_reconnect_and_dedup(local):
    from afq import business_events
    business_events.record()
    with jobs.connect() as db:
        first = business_events.replay(db, 0)
    business_events.record()
    with jobs.connect() as db:
        assert first["events"] and not business_events.replay(db,first["cursor"])["events"]
        with pytest.raises(ValueError):
            business_events.replay(db,first["cursor"] + 10)
        jobs.sql(db, "UPDATE runtime_system SET state='PAUSED'")
    business_events.record()
    with jobs.connect() as db:
        resumed = business_events.replay(db,first["cursor"])
        assert resumed["events"] and resumed == business_events.replay(db,first["cursor"])
        assert all(e["status"] == "paused" for e in resumed["events"])


def test_prospective_goals_review_and_no_retroactive_change(local):
    actor = lambda name: SimpleNamespace(state=SimpleNamespace(role=name))
    module = investment_goals
    settings = dict(minimum_predictions=500,minimum_trades=100,observation_days=252,
                    minimum_excess_return=.05,single_trade_risk=.01,maximum_drawdown=.1,
                    statistical_test="paired_daily_t",significance=.01,benchmark="SPY",
                    fees="ledger_v4",comparison="net_minus_price_return")
    proposal = module.Proposal(revision=0,target=settings)
    info = module.propose(proposal,actor("research"))
    assert module.targets()["active"] is None
    review = module.Review(**info,approved=True,reason="isolated fixture")
    with pytest.raises(HTTPException):
        module.review(review,actor("research"))
    with pytest.raises(HTTPException):
        module.propose(proposal,actor("research"))
    with pytest.raises(HTTPException):
        module.review(review.model_copy(update={"digest":"a"*64}),actor("validator"))
    module.review(review,actor("validator"))
    with pytest.raises(HTTPException):
        module.review(review,actor("validator"))
    module.propose(proposal.model_copy(update={"revision":1}),actor("research"))
    with jobs.connect() as db:
        assert module.current(db)["revision"] == 1
        result = autonomous_evaluation.evaluate(db,"v6",{}, {},defer=True)
        assert "current_level" not in result
        assert result["investment_thresholds"]["revision"] == 1
        assert autonomous_evaluation.finalize(result)["recommended_action"]=="AUTOMATION_INCOMPLETE"
        assert result["autonomous_operation"]["critical_task_completion_rate"] is None
        assert result["engineering"]["critical_test_pass_rate"] is None
        assert not jobs.sql(db,"SELECT 1 FROM paper_days").fetchone()


def test_business_readiness_distinguishes_empty_disabled_and_active(local):
    data.save(jobs.ROOT / "worker.json", {"time":time.time()})
    with jobs.connect() as db:
        view=runtime_control.overview(db)
        strategy=lambda: next(r for r in runtime_control.overview(db)["centers"] if r["key"]=="strategy")
        assert strategy()["state"]=="未配置计划" and strategy()["permitted"]
        jobs.sql(db,"UPDATE strategy_schedule SET version=1")
        assert strategy()["state"]=="原调度已停"
        assert view["pipeline"]["blocked"] and view["trading"]["mode"]=="OFF"
        assert next(r for r in view["pipeline"]["stages"] if r["key"]=="simulation")["status"]!="ok"


def test_research_binding_respects_manual_stop_and_rejected_model(local,monkeypatch,tmp_path):
    permit(monkeypatch)
    path=tmp_path/"bars.parquet"
    synthetic().assign(member=True).to_parquet(path,index=False)
    _,meta=data.snapshot(tmp_path,path)
    sid=meta["snapshot"]
    monkeypatch.setattr(jobs,"sealed_report",lambda *a,**kw:dict(snapshot=meta))
    local["gpu_research"]=dict(job="j",run_id="r",state="done",seal="s",snapshot=sid,through=meta["end"])
    with jobs.connect() as db:
        jobs.sql(db,"INSERT INTO jobs(id,job_key,state,created_at,updated_at,note,params,run_id) VALUES('j','auto','done','','','','{}','r')")
        jobs.sql(db,"INSERT INTO model_registry VALUES('r','rejected',0,'')")
        jobs.sql(db,"INSERT INTO run_seals VALUES('r','s','')")
        jobs.sql(db,"INSERT INTO profit_triggers VALUES('model','r','',?)",
                 (json.dumps(dict(version=profit_policy.VERSION,status=profit_policy.GAP,count=1,seal="s",paper_allowed=False)),))
        enabled=lambda: jobs.sql(db,"SELECT enabled FROM strategy_schedule").fetchone()[0]
        research_flow.bind(db,local)
        assert not enabled()
        jobs.sql(db,"UPDATE model_registry SET state='candidate'")
        research_flow.bind(db,local)
        assert enabled()
        strategy_jobs.schedule(db)
        strategy_jobs.schedule(db)
        assert jobs.sql(db,"SELECT count(*) FROM strategy_runs").fetchone()[0]==1
        jobs.sql(db,"UPDATE strategy_schedule SET enabled=0,config='{}',version=2")
        research_flow.bind(db,local)
        assert not enabled()
        assert not jobs.sql(db,"SELECT 1 FROM strategy_mandates").fetchone()
