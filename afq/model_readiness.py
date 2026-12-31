"""Read-only training checks. No downloads, job creation or authorization writes."""
from .rooms import current as room_context
import os
from datetime import datetime, timezone

from . import center_rights, data, feeds, jobs, native_resources
from .policy import FAMILY, TRIAL_BUDGET


def check_snapshot(root, meta, v5=True):
    reasons = []
    sample = None
    sid = meta.get("snapshot")
    symbols = meta.get("symbols") or []
    days = (meta.get("rows") or 0) // max(1, len(symbols))
    legacy_restriction = None
    try:
        center_rights.snapshot(meta, "training", "validation", "factor", root=root)
    except ValueError as exc:
        legacy_restriction = str(exc)
        reasons.append(legacy_restriction)
    if v5 and not legacy_restriction:
        try:
            center_rights.snapshot(meta, "backtest", root=root)
        except ValueError as exc:
            reasons.append(str(exc))
    if (not 4 <= len(symbols) <= 32 or room_context.get().benchmark not in symbols
            or len(set(symbols)) != len(symbols)):
        reasons.append("需要 3 至 31 只股票及当前市场基准")
    minimum = 2100 if v5 else 1437
    if days < minimum:
        reasons.append(f"样本不足 {minimum} 个交易日")
    if meta.get("point_in_time") is not True:
        reasons.append("缺少历史成分时点证据")
    if not reasons:
        try:
            raw, current = data.reopen(root, sid)
            bars = data.validate(raw)
            last = str(bars.date.max().date())
            if (current != meta or len(bars) != meta["rows"] or
                    sorted(bars.symbol.unique()) != sorted(symbols) or
                    "member" not in bars or last != meta["end"] or
                    str(bars.date.min().date()) != meta["start"]):
                reasons.append("快照清单与数据不一致")
            now = datetime.now(timezone.utc)
            if bars.available_at.max() > now:
                reasons.append("行情存在尚未可见的版本")
            if feeds.clock(last)[0].timestamp() + 300 > now.timestamp():
                reasons.append("末日行情尚未完成收盘冻结")
            if not reasons and v5:
                sample = training_sample(bars)
                if sample["missing"] or sample["labeled"] == 0 or sample["immature"]:
                    reasons.append("训练期特征缺失或无成熟标签")
        except (OSError, KeyError, TypeError, ValueError):
            reasons.append("快照摘要、交易日连续性或量价与公司行为校验失败")
    return dict(snapshot=sid, end=meta.get("end"), symbols=len(symbols), days=days,
                ready=not reasons, reasons=reasons, sample=sample, legacy_restriction=legacy_restriction)


def training_sample(bars):
    """Use the initial training prefix only. Do not describe holdout labels."""
    import numpy as np
    from . import learning
    from .validation import eligibility
    plan = learning.recipe(network="auto")
    days = bars.date.drop_duplicates().sort_values()
    # Same three 252-day test folds and 126-day holdout as pipeline.research.
    first = len(days) - 3 * 252 - 126
    end = days.iloc[first - plan["embargo"] - 1]
    panel, _, x, y = learning.inputs(bars[bars.date <= end], plan)
    active = np.asarray(eligibility(panel), dtype=bool)
    start = 179
    stop = len(y) - max(plan["periods"])
    mask = active[start:stop]
    labels = y[start:stop][mask]
    immature = int((~np.isfinite(labels)).sum())
    labels = labels[np.isfinite(labels)]
    return dict(through=str(end.date()), first_test=str(days.iloc[first].date()),
                immature=immature, embargo=plan["embargo"], periods=plan["periods"],
                holdout_start=str(days.iloc[-126].date()), recipe=plan["version"],
                missing=int((~np.isfinite(x[start:stop][mask])).sum()),
                labeled=len(labels), positive=float((labels > 0).mean()) if len(labels) else None)


def input_restrictions():
    """Keep dataset-specific permissions separate from worker readiness."""
    result = {}
    for name, sources in (("lean", ("lean",)), ("archive", ("local", "yahoo"))):
        for mode in ("v5", "legacy"):
            uses = ["training", "validation", "factor"]
            if mode == "v5":
                uses.append("backtest")
            try:
                center_rights.require(sources, *uses)
                reason = None
            except ValueError as exc:
                reason = str(exc)
            result[f"{name}_{mode}"] = reason
    return result


def inspect_training():
    from .formal_evidence import notes
    from .model_runtime import live
    from . import learning
    state = live()
    rows = []
    evidence = notes()
    for path in (jobs.data_root() / "snapshots").glob("*/manifest.json"):
        try:
            meta = data.load(path)
            if meta["snapshot"] != path.parent.name:
                raise ValueError
            check = check_snapshot(jobs.data_root(), meta)
            rows.append(check)
            dataset=meta.get("dataset") or {}
            if check["ready"] and dataset.get("historical_only") and room_context.get().market=="CN":
                evidence.append(f"{meta['snapshot']} · 沪深 300 研究子集 · {meta['start']} 至 {meta['end']} · "
                    f"{dataset['distributions']} 笔现金分配 · {dataset['changes']} 只股票发生调入或调出。"
                    "按历史收盘时点假设回放，存在样本筛选偏差，仅限离线研究。")
        except (ValueError, AttributeError, TypeError, KeyError, OSError):
            rows.append(dict(snapshot=path.parent.name, ready=False, reasons=["快照清单无法核验"]))
    rows.sort(key=lambda r: r.get("end") or "", reverse=True)
    blockers = []
    plan = learning.recipe(network="auto")
    with jobs.connect() as db:
        try:
            learning.require_enabled(db, plan)
        except ValueError as exc:
            blockers.append(str(exc))
        row = jobs.sql(db, "SELECT attempts FROM trial_counters WHERE family=?", (FAMILY,)).fetchone()
    if not any(r["ready"] for r in rows):
        blockers.append("无符合 V5 要求的已核验快照")
    if not state["allowed"]:
        blockers.append("训练调度暂停")
    if row and row["attempts"] >= TRIAL_BUDGET:
        blockers.append("研究预算已用尽，仅限探索")
    if state["age"] is None or state["age"] > 90:
        blockers.append("等待训练进程心跳")
    device = state["device"]
    if device.get("train_device") == "cuda" and not device.get("gpu_available"):
        blockers.append("CUDA 未就绪")
    available = native_resources.free_bytes(jobs.data_root())
    space = None if available is None else available // 1048576
    minimum = device.get("min_free_mb")
    if minimum is None:
        minimum = int(os.getenv("AFQ_MIN_FREE_MB", "512"))
    if space is None:
        blockers.append("无法核验训练数据目录磁盘余量，请检查 Rust 采集服务和目录权限")
    elif space < minimum:
        blockers.append(f"训练磁盘余量不足 {minimum} MiB")
    elif device.get("free_bytes") is not None and device["free_bytes"] < minimum * 1048576:
        blockers.append(f"训练进程磁盘余量不足 {minimum} MiB")
    return dict(as_of=data.utc(), evidence=evidence, disk_mb=space, gpu=device.get("gpu_name"),
                gpu_free_mb=device.get("gpu_free_mb"), memory_mb=device.get("memory_free_mb"),
                budget_left=max(0, TRIAL_BUDGET-(row["attempts"] if row else 0)),
                factors=len(plan["factors"]), version=plan["version"], ready=not blockers, blockers=blockers, snapshots=rows,
                input_restrictions=input_restrictions(), backlog=state.get("backlog"),
                automatic_blockers=state["alerts"], next_day=state["next_day"],
                missing=state["missing"], enabled=state["enabled"])
