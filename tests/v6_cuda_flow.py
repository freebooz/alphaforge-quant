"""Opt-in CUDA integration, isolated licensed test fixtures, no live feeds or trading rights."""
from afq import automation, data, gpu_research, jobs, profit_intake, resources
from .test_free_daily import local  # noqa: F401
from .test_v6 import packet, permit, register, synthetic


def test_gpu_packet_to_review(local, tmp_path, monkeypatch):
    permit(monkeypatch)
    monkeypatch.setenv("AFQ_TRAIN_DEVICE","cuda")
    monkeypatch.setenv("AFQ_OPENAI_ENABLED","0")
    frame = synthetic().assign(member=True)
    frame["available_at"] = frame.date.map(data.sessions(frame.date.min(),frame.date.max()).close)
    through,_ = packet(tmp_path,frame)
    monkeypatch.setattr(automation,"market_backlog",lambda cfg:dict(through=through,state="未收到"))
    register(local)
    resources.worker_state(tmp_path)
    assert "已登记" in gpu_research.advance(local,"owner")
    state = local["gpu_research"]
    assert jobs.run_one(state["job"])
    profit_intake.consume()
    assert "已训练至" in gpu_research.advance(local,"owner")
    report = jobs.sealed_report(state["run_id"],readonly=True)
    models = report["models"]
    if isinstance(models,dict):
        models = list(models.values())
    assert len(models)==5 and all(m["resources"]["device"].startswith("cuda") for m in models)
    assert state.get("profit_review") and len(jobs.jobs()) == 1
    assert local["snapshot"] == local["seed"] != state["snapshot"]
    with jobs.connect() as db:
        assert not jobs.sql(db,"SELECT 1 FROM paper_days").fetchone()
        assert not jobs.sql(db,"SELECT 1 FROM strategy_mandates").fetchone()
        assert jobs.sql(db,"SELECT mode FROM runtime_trade").fetchone()["mode"] == "OFF"
    print("CUDA folds",len(models),"gate",state["gate"],"review",state["profit_review"])
