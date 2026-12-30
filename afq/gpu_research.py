"""V5 research runs alongside a legacy paper account. Never replace its book or its seed."""
import time

from . import center_rights, data, jobs, learning, model_readiness, resources, trials
from .policy import VERSION


def eligible(cfg, through):
    """Only the bound security universe and the latest frozen session can be used."""
    paths = sorted((jobs.ROOT / "snapshots").glob("*/manifest.json"),
                   key=lambda p: (p.parent.name != cfg["snapshot"], p.parent.name))
    issue = "等待同一证券池截至 " + through + " 的合规快照"
    for path in paths:
        try:
            m = data.load(path)
            if (m["snapshot"] != path.parent.name or m["end"] != through
                    or m["schema"] != 2 or m.get("calendar") != "XNYS"
                    or sorted(m["symbols"]) != sorted(cfg["axis"])):
                continue
            check = model_readiness.check_snapshot(jobs.ROOT, m)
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


def advance(cfg, owner):
    from .automation import assert_owner, market_backlog

    state = cfg.setdefault("gpu_research", {"network": "auto"})

    def update(note, stage="waiting"):
        state.update(note=note, state=stage)
        return "V5 GPU 自动训练 · " + note

    if state.get("job"):
        job = jobs.jobs(state["job"])[0]
        if job["state"] in ("failed", "cancelled"):
            return update("上轮未完成，等待复核或恢复任务", job["state"])
        if job["state"] != "done":
            return update(job["note"], job["state"])
    backlog = market_backlog(cfg)
    through = backlog["through"] or cfg["day"]
    if backlog["state"] == "证据冲突":
        return update("日线证据冲突，暂停提交")
    if state.get("through"):
        elapsed = len(data.sessions(state["through"], through)) - 1
        if elapsed <= 0 or (not cfg.get("requested") and elapsed < cfg["every"]):
            return update(f"已训练至 {state['through']}，新增 {max(0, elapsed)}/{cfg['every']} 日", "done")
    device = resources.status(jobs.ROOT)
    age = time.time() - (device.get("time") or 0)
    if not 0 <= age <= 90 or device.get("train_device") != "cuda" or not device.get("gpu_available"):
        return update("等待 CUDA 训练进程就绪")
    minimum = device.get("min_free_mb") or 512
    if (device.get("free_bytes") or 0) < minimum * 1048576:
        return update("训练磁盘余量不足")
    meta, reason = eligible(cfg, through)
    if not meta:
        return update(reason)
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
                              str(jobs.ROOT / "snapshots" / sid / "bars.parquet"),
                              db=db, network="auto", annual_cost_usd=cfg.get("annual_cost_usd"))
            jobs.audit(db, job, "research-trigger", "V5 CUDA 自动研究 · " + sid)
    except ValueError as exc:
        return update(str(exc)[:110])
    state.update(job=job, through=through, snapshot=sid)
    cfg["requested"] = False
    return update("已登记自动研究任务，保留原模拟账户", "queued")
