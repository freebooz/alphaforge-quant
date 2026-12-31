"""Idempotent handover from a sealed GPU study to research and historical rehearsal only."""
import json
import os

from . import center_rights, data, jobs, profit_policy, runtime_control, strategy_jobs
from .jobs import sql


def reviewed(db, topic, uid, seal):
    row = sql(db, "SELECT body FROM profit_triggers WHERE topic=? AND source_id=?", (topic, uid)).fetchone()
    if not row:
        return None
    trigger = json.loads(row["body"])
    if (trigger.get("seal") != seal or trigger.get("version") != profit_policy.VERSION
            or not trigger.get("count") or trigger.get("paper_allowed") is not False):
        return None
    return trigger


def bind(db, cfg):
    """Create only an untouched research plan. A manual change permanently takes precedence."""
    state = cfg.get("gpu_research") or {}
    sid, run = state.get("snapshot"), state.get("run_id")
    if not sid or not run or state.get("state") != "done":
        return
    model = sql(db, """SELECT s.sha256,m.state FROM run_seals s JOIN model_registry m ON m.run_id=s.run_id
        JOIN jobs j ON j.run_id=s.run_id WHERE s.run_id=? AND j.id=? AND j.state='done'""",
        (run, state["job"])).fetchone()
    if (not model or model["sha256"] != state.get("seal")
            or model["state"] in ("rejected", "quarantined", "retired")):
        return
    review = reviewed(db, "model", run, model["sha256"])
    if not review or review["status"] not in (profit_policy.GAP, profit_policy.PASS):
        return
    strategy_jobs.lock(db)
    row = sql(db, "SELECT * FROM strategy_schedule WHERE id=1").fetchone()
    if row["version"] and (not row["enabled"] or not sql(db,
            "SELECT 1 FROM audit WHERE job_id=? AND action='research-plan'",
            ("auto-plan-" + str(row["version"]),)).fetchone()):
        return
    prior = json.loads(row["config"])
    if prior.get("snapshot") == sid:
        return
    report = jobs.sealed_report(run, readonly=True)
    meta = data.load(jobs.data_root() / "snapshots" / sid / "manifest.json")
    if (report["snapshot"] != meta or meta["end"] != state.get("through")
            or sorted(meta["symbols"]) != sorted(cfg["axis"]) or not meta.get("point_in_time")):
        raise ValueError("研究移交的快照与模型不一致")
    if prior:
        old = data.load(jobs.data_root() / "snapshots" / prior["snapshot"] / "manifest.json")
        if old["symbols"] != meta["symbols"] or old["end"] >= meta["end"]:
            return
    center_rights.snapshot(meta, "training", "factor", "backtest", "validation", "automated")
    plan = strategy_jobs.Plan(snapshot=sid, device="cuda")
    if sql(db, """UPDATE strategy_schedule SET enabled=1,version=version+1,config=?
                     WHERE id=1 AND version=?""", (plan.model_dump_json(), row["version"])).rowcount:
        jobs.audit(db, "auto-plan-" + str(row["version"]+1), "research-plan", run + "/" + sid)


def rehearse(db):
    row = sql(db, """SELECT s.id,s.cfg,e.seal FROM strategy_runs s
        JOIN strategy_evidence e ON e.id=s.id JOIN strategy_schedule p ON p.id=1
        WHERE p.enabled=1 AND s.state='done' AND NOT EXISTS
        (SELECT 1 FROM strategy_mandates m WHERE m.study=s.id)
        ORDER BY s.changed DESC LIMIT 1""").fetchone()
    if not row:
        return
    cfg = json.loads(row["cfg"])
    if not cfg.get("automatic") or cfg.get("evolution"):
        return
    policy = sql(db, "SELECT config FROM strategy_schedule WHERE id=1").fetchone()
    if cfg["plan"] != json.loads(policy["config"]):
        return
    review = reviewed(db, "strategy", row["id"], row["seal"])
    if not review or review["status"] not in (profit_policy.GAP, profit_policy.PASS):
        return
    report = strategy_jobs.read_report(db, row["id"])
    if report["config"] != cfg or not report.get("research_passed"):
        return
    from . import strategy_continuous
    center_rights.snapshot(report["meta"], "automated", *strategy_continuous.PURPOSES)
    if not sql(db, """SELECT 1 FROM strategy_mandates m LEFT JOIN strategy_books b ON b.id=m.id
              WHERE m.enabled=1 AND m.mode='rehearsal' AND COALESCE(b.note,'')<>'历史演练完成'""").fetchone():
        return strategy_continuous.register(db, row["id"], "rehearsal")


def sync():
    if os.getenv("AFQ_MODE", "paper") != "paper" or os.getenv("AFQ_GPU_RESEARCH") != "1":
        return
    with jobs.connect() as db:
        if not runtime_control.allowed(db, "strategy", lock=True):
            return
        if sql(db, "SELECT frozen FROM paper_stop WHERE id=1").fetchone()["frozen"]:
            return
        row = sql(db, "SELECT body FROM automation WHERE id=1 AND enabled=1").fetchone()
        if row:
            bind(db, json.loads(row["body"]))
        rehearse(db)
