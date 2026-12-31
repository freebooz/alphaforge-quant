"""V5 research runs alongside a legacy paper account. Never replace its book or its seed."""
import json
import time
from datetime import datetime

from . import rooms, center_rights, data, jobs, learning, model_readiness, resources, trials
from .policy import VERSION


def eligible(cfg, through):
    """Only the bound security universe and the latest frozen session can be used."""
    paths = sorted((jobs.data_root() / "snapshots").glob("*/manifest.json"),
                   key=lambda p: (p.parent.name != cfg["snapshot"], p.parent.name))
    issue = "等待同一证券池截至 " + through + " 的合规快照"
    for path in paths:
        try:
            m = data.load(path)
            if (m["snapshot"] != path.parent.name or m["end"] != through
                    or m["schema"] != 2 or m.get("calendar") != rooms.current.get().exchange
                    or sorted(m["symbols"]) != sorted(cfg["axis"])):
                continue
            check = model_readiness.check_snapshot(jobs.data_root(), m)
            if not check["ready"]:
                issue = check["reasons"][0]
                continue
            center_rights.snapshot(m, "automated")
            return m, None
        except ValueError as exc:
            issue = str(exc)[:110]
        except (AttributeError, OSError, KeyError, TypeError):
            continue
    return None, issue


def recover(job, state, owner):
    """Retry only identifiable transient failures. Audit is the durable counter."""
    from .automation import assert_owner
    from .runtime_control import allowed

    message = job["note"].lower()
    if not any(s in message for s in ("cuda out of memory", "cuda error: out of memory",
               "[errno 28]", "[errno 11]", "temporary failure", "训练磁盘余量不足")):
        return "失败原因需人工复核", "failed"
    with jobs.connect() as db:
        retries = jobs.sql(db, """SELECT count(*) AS n FROM audit
            WHERE job_id=? AND action='gpu-retry'""", (job["id"],)).fetchone()["n"]
    state["retries"] = retries
    if retries >= 3:
        return "三次自动恢复均失败，等待人工复核", "failed"
    due = datetime.fromisoformat(job["updated_at"]).timestamp() + (60, 300, 1800)[retries]
    state["retry_at"] = due
    if time.time() < due:
        return "瞬时故障，等待退避后复核", "backoff"
    sid = state["snapshot"]
    meta = data.load(jobs.data_root() / "snapshots" / sid / "manifest.json")
    check = model_readiness.check_snapshot(jobs.data_root(), meta)
    if not check["ready"]:
        return check["reasons"][0], "waiting"
    center_rights.snapshot(meta, "automated")
    if (meta["snapshot"] != sid or meta["end"] != state["through"]
            or trials.protected(meta["start"], meta["end"])):
        return "快照绑定或独立终检待核验", "waiting"
    with jobs.connect() as db:
        if not allowed(db, "training", lock=True):
            return "等待训练时段", "waiting"
        assert_owner(db, owner)
        learning.require_enabled(db, learning.recipe(network="auto"))
        key = f"auto-gpu-v5-{VERSION}-{sid}-"
        saved = jobs.sql(db, "SELECT job_key,params FROM jobs WHERE id=?", (job["id"],)).fetchone()
        if (not saved["job_key"].startswith(key)
                or json.loads(saved["params"]).get("local") != str(jobs.data_root() / "snapshots" / sid / "bars.parquet")):
            return "任务与原始快照不符", "failed"
        note = f"第 {retries+1} 次自动恢复，复核已有检查点"
        changed = jobs.sql(db, """UPDATE jobs SET state='queued',updated_at=?,note=?,owner=NULL,lease=0
            WHERE id=? AND state='failed' AND updated_at=?""", (data.utc(), note, job["id"], job["updated_at"]))
        if not changed.rowcount:
            return "任务状态已改变，等待复核", "waiting"
        jobs.audit(db, job["id"], "gpu-retry", note)
    state.pop("retry_at", None)
    state["retries"] += 1
    return note, "queued"


def handoff(state, run):
    with jobs.connect() as db:
        row = jobs.sql(db, """SELECT m.state,s.sha256,p.body FROM model_registry m
            JOIN run_seals s ON s.run_id=m.run_id LEFT JOIN profit_triggers p
            ON p.topic='model' AND p.source_id=m.run_id WHERE m.run_id=?""", (run,)).fetchone()
    if not row:
        raise ValueError("模型缺少登记或独立签章")
    if state.get("run_id") != run or state.get("seal") != row["sha256"]:
        report = jobs.sealed_report(run, readonly=True)
        if report["snapshot"]["snapshot"] != state["snapshot"]:
            raise ValueError("模型与研究快照不匹配")
    review = json.loads(row["body"] or "{}")
    state.update(run_id=run, seal=row["sha256"], gate=row["state"],
                 profit_review=review.get("status") if review.get("seal") == row["sha256"] else None)


def advance(cfg, owner):
    from .automation import assert_owner, market_backlog

    state = cfg.setdefault("gpu_research", {"network": "auto"})

    def update(note, stage="waiting"):
        state.update(note=note, state=stage)
        return "V5 GPU 自动训练 · " + note

    failed = None
    if state.get("job"):
        records = jobs.jobs(state["job"])
        if not records:
            return update("原任务登记缺失，禁止重复提交", "failed")
        job = records[0]
        if job["state"] == "failed":
            failed = job
        elif job["state"] != "done":
            return update(job["note"], job["state"])
        else:
            try:
                handoff(state, job["run_id"])
            except (OSError, KeyError, ValueError, TypeError):
                return update("模型签章、快照或登记未通过复核", "failed")
    backlog = market_backlog(cfg)
    through = backlog["through"] or cfg["day"]
    if backlog["state"] == "证据冲突":
        return update("日线证据冲突，暂停提交")
    state["target"] = through
    if state.get("through") and not failed:
        elapsed = len(data.sessions(state["through"], through)) - 1
        if elapsed <= 0 or (not cfg.get("requested") and elapsed < cfg["every"]):
            return update(f"已训练至 {state['through']}，新增 {max(0, elapsed)}/{cfg['every']} 日", "done")
    device = resources.status(jobs.data_root())
    age = time.time() - (device.get("time") or 0)
    if not 0 <= age <= 90 or device.get("train_device") != "cuda" or not device.get("gpu_available"):
        return update("等待 CUDA 训练进程就绪")
    minimum = device.get("min_free_mb") or 512
    if (device.get("free_bytes") or 0) < minimum * 1048576:
        return update("训练磁盘余量不足")
    if device.get("gpu_free_mb") is not None and device["gpu_free_mb"] < 512:
        return update("等待 CUDA 可用显存恢复至 512 MiB")
    if failed:
        try:
            return update(*recover(failed, state, owner))
        except (OSError, ValueError, KeyError, TypeError):
            return update("恢复前需核验快照、权限和训练方案", "waiting")
    meta, reason = eligible(cfg, through)
    if not meta:
        from .research_intake import freeze
        try:
            meta = freeze(cfg, through)
        except (OSError, TypeError, ValueError, AttributeError, KeyError, OverflowError) as exc:
            detail = str(exc)[:110] if type(exc) is ValueError and str(exc)[:1] in "研究缺等拒量长数" else "请核验格式、凭证与可见时间"
            return update("研究证据包待核验 · " + detail)
        if not meta:
            return update(reason + " · 待补历史成分、公司行为及可见时间")
    if trials.protected(meta["start"], through):
        return update("独立影子终检尚未封存")
    budget = trials.summary(limit=1)
    if budget["attempts"] >= budget["budget"]:
        return update("研究族试验预算已用尽")
    sid = meta["snapshot"]
    key = f"auto-gpu-v5-{VERSION}-{sid}-{cfg['epochs']}"
    try:
        with jobs.connect() as db:
            assert_owner(db, owner)
            learning.require_enabled(db, learning.recipe(network="auto"))
            job = jobs.submit(key, cfg["epochs"], True,
                              str(jobs.data_root() / "snapshots" / sid / "bars.parquet"),
                              db=db, network="auto", annual_cost_usd=cfg.get("annual_cost_usd"))
            jobs.audit(db, job, "research-trigger", "V5 CUDA 自动研究 · " + sid)
    except ValueError as exc:
        return update(str(exc)[:110])
    state.clear()
    state.update(network="auto", job=job, through=through, snapshot=sid, retries=0)
    cfg["requested"] = False
    return update("已登记自动研究任务，保留原模拟账户", "queued")
