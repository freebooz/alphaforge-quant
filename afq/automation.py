"""One local paper stream. Leased ticks advance append-only daily input and research jobs."""

import asyncio
import json
import logging
import os
import time
from uuid import uuid4

import pandas as pd

from . import jobs, feeds, forward, market, monitor
from .data import reopen, utc, validate, symbol_axis
from .policy import VERSION

LOG = logging.getLogger(__name__)
INTERVAL = 30
LEASE = 180


class LostLease(Exception):
    pass


def assert_owner(db, owner):
    if not jobs.sql(
        db,
        """UPDATE automation SET lease=lease WHERE id=1 AND enabled=1
                AND owner=? AND lease>?""",
        (owner, time.time()),
    ).rowcount:
        raise LostLease("调度权已变更")


def market_deadline(day):
    due = feeds.clock(day)[2]
    deadline = feeds.clock(due)[0] + pd.Timedelta(minutes=5)
    return due, bool(pd.Timestamp(utc()) >= deadline)


def market_backlog(cfg):
    """Read-only reconciliation. A receipt is not a missing day or a validated bar."""
    now = pd.Timestamp(utc())
    due = feeds.clock(cfg["day"])[2]
    close, next_open, _ = feeds.clock(due)
    deadline = close + pd.Timedelta(minutes=5)
    result = dict(next_day=due, deadline=deadline.isoformat(), through=None,
                  pending=0, missing_days=0, received_days=0, first_missing=None,
                  state="未到截止时间", missing=False, repair_blockers=[])
    if cfg.get("gpu_research"):
        result["gpu_research"] = cfg["gpu_research"]
    if now < deadline:
        return result

    from .data import sessions
    from .center_rights import archive_download

    cal = sessions(due, now.date())
    days = cal.index[cal.close + pd.Timedelta(minutes=5) <= now].strftime("%Y-%m-%d").tolist()
    sid = feeds.stream(cfg)
    with jobs.connect() as db:
        from . import free_daily
        if free_daily.enabled(cfg):
            result["free_daily"] = free_daily.status(db, cfg)
        received = {r["day"] for r in jobs.sql(db, """SELECT DISTINCT day FROM feed_candidates
            WHERE stream_id=? AND day BETWEEN ? AND ?""", (sid, due, days[-1]))}
        candidates = {r["lane"]: r for r in jobs.sql(db, """SELECT lane,source,payload,sha256
            FROM feed_candidates WHERE stream_id=? AND day=?""", (sid, due))}
        choice = jobs.sql(db, "SELECT lane,sha256,parent_id FROM feed_choices WHERE stream_id=? AND day=?",
                          (sid, due)).fetchone()
    missing = [d for d in days if d not in received]
    lane = choice["lane"] if choice else "timely" if "timely" in candidates else "archive"
    selected = candidates.get(lane)
    if (choice and (not selected or choice["parent_id"] != cfg["snapshot"] or
                    choice["sha256"] != selected["sha256"])) or (selected and (
            selected["source"] != cfg["source"] or
            feeds.digest(selected["payload"].encode("utf8")) != selected["sha256"])):
        state = "证据冲突"
    elif not selected:
        state = "未收到"
    elif choice:
        state = "已锁定待推进"
    elif lane == "archive" and now < next_open:
        state = "等待及时行情窗口结束"
    else:
        state = "已收到待处理"
    if missing:
        blockers = result["repair_blockers"]
        if not archive_download():
            blockers.append("Yahoo 归档下载开关或采集授权未就绪")
        if os.getenv("AFQ_ARCHIVE_POLL", "1") != "1":
            blockers.append("归档轮询已暂停")
        if os.getenv("AFQ_MODE", "paper") != "paper":
            blockers.append("当前环境未运行模拟归档任务")
        from .runtime_control import active
        if not active("data"):
            blockers.append("数据调度已暂停")
        try:
            if not market.archive_plan(cfg):
                blockers.append("当前计划未绑定归档来源")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            blockers.append("计划的基准快照无法核验")
    prices = result.get("free_daily") or {}
    prices_complete = (prices.get("start") == due and prices.get("through") == days[-1]
                       and prices.get("complete_days") == len(days))
    result.update(through=days[-1], pending=len(days), missing_days=len(missing),
                  received_days=len(days)-len(missing), first_missing=next(iter(missing), None),
                  missing=state == "未收到", prices_complete=prices_complete,
                  state="量价已齐，待补证据" if state == "未收到" and prices_complete else state)
    return result


def status():
    with jobs.connect() as db:
        row = jobs.sql(db, "SELECT * FROM automation WHERE id=1").fetchone()
        archive = market.current(db)
    if not row:
        return dict(configured=False, enabled=False, live_trading=False, mode="paper")
    cfg = json.loads(row["body"])
    job = jobs.jobs(cfg["job"])[0] if cfg.get("job") else None
    backlog = market_backlog(cfg)
    due = backlog["next_day"]
    return dict(
        **cfg,
        archive=archive,
        intake=feeds.inventory(cfg, due),
        enabled=bool(row["enabled"]),
        configured=True,
        version=row["version"],
        busy=row["lease"] > time.time(),
        updated_at=row["updated_at"],
        note=row["note"],
        training=job,
        next_day=due,
        missing=backlog["missing"],
        backlog=backlog,
        interval_seconds=INTERVAL,
        mode="paper",
        live_trading=False,
    )


def start(snapshot_id, source, epochs, every, annual_cost_usd=None, network=None):
    if os.getenv("AFQ_MODE", "paper") != "paper":
        raise ValueError("自动运行只支持本地模拟环境")
    bars, meta = reopen(jobs.data_root(), snapshot_id)
    if (meta.get("dataset") or {}).get("historical_only"):
        raise ValueError("离线研究快照不支持持续模拟")
    data = validate(bars)
    axis = symbol_axis(data.symbol.unique())
    last = str(data.date.max().date())
    if (
        meta.get("schema") != 2
        or meta["end"] != last
        or len(axis) > 32
        or len(data) // len(axis) < 1437
        or pd.Timestamp(utc()) < feeds.clock(last)[0] + pd.Timedelta(minutes=5)
    ):
        raise ValueError("需要已收盘、至少 1437 个交易日且最多 32 只证券的 v2 快照")
    config = dict(
        seed=snapshot_id,
        network=network,
        annual_cost_usd=annual_cost_usd,
        source=source,
        epochs=epochs,
        every=every,
        snapshot=snapshot_id,
        day=last,
        count=0,
        submitted=-1,
        job=None,
        run=None,
        challenger=None,
        attempt=0,
        monitor={"matured": 0},
        trigger=[],
        axis=axis,
    )
    if network is not None:
        from .learning import recipe
        from .center_rights import snapshot
        snapshot(meta,"training","factor","validation","backtest","paper","risk","automated")
        recipe(network=network)
        if len(data)//len(axis)<2100:
            raise ValueError("V5 自动训练至少需要 2100 个交易日")
    with jobs.connect() as db:
        if jobs.sql(
            db,
            """INSERT INTO automation VALUES(1,1,0,NULL,0,?,?,?)
             ON CONFLICT(id) DO NOTHING""",
            (forward.encode(config), utc(), "等待首次自动训练"),
        ).rowcount:
            jobs.audit(db, "automation", "start", forward.encode(config))
        else:
            existing = json.loads(
                jobs.sql(db, "SELECT body FROM automation WHERE id=1").fetchone()[
                    "body"
                ]
            )
            if any(
                config[k] != existing.get(k)
                for k in ("seed", "source", "epochs", "every", "annual_cost_usd","network")
            ):
                raise ValueError("已绑定其他自动计划，禁止覆盖账户")
    return status()


def control(version, action):
    if action not in ("pause", "continue", "retry", "train"):
        raise ValueError("未知的计划操作")
    with jobs.connect() as db:
        row = jobs.sql(
            db, "SELECT * FROM automation WHERE id=1 AND version=?", (version,)
        ).fetchone()
        if not row:
            raise ValueError("请刷新计划版本")
        cfg = json.loads(row["body"])
        if action == "retry":
            job = jobs.sql(
                db, "SELECT state FROM jobs WHERE id=?", (cfg["job"],)
            ).fetchone()
            if not job or job["state"] not in ("failed", "cancelled"):
                raise ValueError("仅失败或取消的任务可以重试")
            cfg.update(job=None, attempt=cfg["attempt"] + 1)
        if action == "train":
            job = jobs.sql(
                db, "SELECT state FROM jobs WHERE id=?", (cfg["job"],)
            ).fetchone()
            if (
                not row["enabled"]
                or not job
                or job["state"] != "done"
                or cfg["snapshot"] == cfg.get("submitted_snapshot")
                or cfg.get("requested")
            ):
                raise ValueError("人工重训需要启用计划、已完成的上轮训练和新行情")
            cfg["requested"] = True
        enabled = 0 if action == "pause" else 1
        if not jobs.sql(
            db,
            """UPDATE automation SET version=version+1,owner=NULL,lease=0,
              enabled=?,body=?,updated_at=?,note=? WHERE id=1 AND version=? AND body=?""",
            (
                enabled,
                forward.encode(cfg),
                utc(),
                "等待运行" if enabled else "调度已暂停",
                version,
                row["body"],
            ),
        ).rowcount:
            raise ValueError("计划已被修改")
        jobs.audit(db, "automation", action, str(version))
    return status()


def schedule(cfg, owner, reasons):
    from .trials import protected, summary

    if protected("1900-01-01", cfg["day"]):
        return "独立影子终检尚未封存，继续接收行情并暂停重训"
    if cfg["snapshot"] == cfg.get("submitted_snapshot") and cfg["job"]:
        return "已登记该快照，等待新增数据"
    trials = summary(limit=1)
    if trials["attempts"] >= trials["budget"]:
        return "研究族试验预算已用尽，暂停自动重训"
    key = f"auto-{VERSION}-{cfg['snapshot']}-{cfg['epochs']}-{cfg['attempt']}"
    if cfg.get("network"):
        key += "-" + cfg["network"]
    local = jobs.data_root() / "snapshots" / cfg["snapshot"] / "bars.parquet"
    parent = cfg["challenger"] or cfg["run"]
    previous = parent
    proposal = None
    window = 60
    if cfg.get("network"):
        from . import model_evolution
        proposal = model_evolution.propose(cfg,reasons)
        window = proposal["window"]
    if parent:
        from .registry import get
        from .learning import recipe
        from .cn_snapshot import settings

        if (
            get(parent)["state"] == "quarantined"
            or jobs.sealed_report(parent)["protocol"]["version"] != VERSION
            or jobs.sealed_report(parent)["protocol"].get("learning") != recipe(window=window,network=cfg.get("network"),**settings())
        ):
            parent = None
    with jobs.connect() as db:
        assert_owner(db, owner)
        cfg["job"] = jobs.submit(
            key,
            cfg["epochs"],
            True,
            str(local),
            db=db,
            parent_run=parent,
            window=window,
            network=cfg.get("network"),
            annual_cost_usd=cfg.get("annual_cost_usd"),
        )
        if proposal:
            model_evolution.register(db,cfg["job"],previous,proposal)
            cfg.update(experiment_window=window,hypothesis=proposal)
        jobs.audit(
            db,
            cfg["job"],
            "research-trigger",
            forward.encode(
                dict(
                    snapshot=cfg["snapshot"],
                    reasons=reasons,
                    parent=parent,
                    monitor=cfg.get("monitor", {}),
                    attempt=cfg["attempt"],
                )
            ),
        )
    cfg["research_parent"] = parent
    cfg.update(trigger=reasons, requested=False)
    metrics = cfg.setdefault("monitor", {})
    if metrics.get("regime"):
        cfg["base_regime"] = metrics["regime"]
    metrics["matured"] = 0
    cfg.update(submitted=cfg["count"], submitted_snapshot=cfg["snapshot"])
    return "已提交自动训练与历史模拟"


def step(cfg, owner):
    job = jobs.jobs(cfg["job"])[0] if cfg["job"] else None
    if (
        job
        and job["state"] == "done"
        and job["run_id"] not in (cfg["run"], cfg["challenger"])
    ):
        rid = job["run_id"]
        report = jobs.sealed_report(rid)
        if (
            report["snapshot"]["snapshot"] != cfg["submitted_snapshot"]
            or report["protocol"]["axis"] != cfg["axis"]
            or report["protocol"]["version"] != VERSION
        ):
            raise ValueError("自动训练结果与登记快照不符")
        forward.advance(rid, cfg["snapshot"], owner=owner)
        if not cfg["run"]:
            cfg["run"] = rid
        else:
            cfg["challenger"] = rid
        competition = report.get("competition", {})
        cfg["last_evolution"] = dict(
            report["validation"]["evolution"],
            gate=report["gate"]["status"],
            reason=report["gate"]["reason"],
            blockers=competition.get("blockers", []),
            incremental_eligible=competition.get("incremental_eligible", False),
            auto_promoted=False,
        )
        return "训练复核完成，已接入独立观察账户"
    if cfg["run"]:
        meta = feeds.next_batch(cfg)
        if meta:
            observed = tracked(cfg)
            for rid in observed:
                forward.advance(rid, meta["snapshot"], owner=owner)
            from .recovery import pick
            selected = pick(cfg, observed, meta)
            if selected != cfg.get("monitor_run"):
                cfg["monitor"] = {"matured": 0}
                cfg.pop("base_regime", None)
            cfg["monitor_run"] = selected
            if selected:
                _, state = forward.account(selected)
                data = monitor.update_monitor(cfg, state)
                if not data.get("protected"):
                    from .data import sessions
                    reviewed=jobs.sealed_report(selected)
                    if reviewed["protocol"].get("learning"):
                        data["paths"]=monitor.path_monitor(selected,reviewed,sessions(meta["start"],meta["end"]).index)
                if data.get("regime"):
                    cfg.setdefault("base_regime", data["regime"])
            cfg.update(
                snapshot=meta["snapshot"], day=meta["end"], count=cfg["count"] + 1
            )
            return "交易日已处理，预测、到期结果与账本已核对"
    if job is None:
        return schedule(cfg, owner, ["人工重试" if cfg["attempt"] else "首次训练"])
    if job["state"] in ("failed", "cancelled"):
        return "自动训练未成功，保留原账户，等待重试"
    if job["state"] != "done":
        return job["note"]
    if (os.getenv("AFQ_GPU_RESEARCH") == "1" and cfg["source"] == "AFQ-LocalDaily"
            and not cfg.get("network")):
        from .gpu_research import advance
        return advance(cfg, owner)
    reasons = monitor.triggers(cfg, feeds.clock(cfg["day"])[2])
    if cfg.get("requested"):
        reasons.append("人工发起训练")
    if reasons:
        return schedule(cfg, owner, reasons)
    return "等待下一交易日行情"


def tracked(cfg):
    # Keep approved or under-review challengers subscribed even after another fit.
    with jobs.connect() as db:
        rows = jobs.sql(
            db,
            """SELECT j.run_id,m.state FROM jobs j JOIN model_registry m ON j.run_id=m.run_id
                   WHERE j.job_key LIKE 'auto-%' AND j.job_key NOT LIKE 'auto-gpu-v5-%' AND j.state='done'
                   AND m.state IN ('validated','shadow','paper') ORDER BY j.created_at DESC""",
        ).fetchall()
        blocked = {
            v["run_id"]
            for v in jobs.sql(
                db, "SELECT run_id FROM model_registry WHERE state='quarantined'"
            ).fetchall()
        }
    approved = [v["run_id"] for v in rows if v["state"] == "paper"]
    return list(
        dict.fromkeys(
            r
            for r in [
                *approved,
                cfg["run"],
                cfg["challenger"],
                *(v["run_id"] for v in rows),
            ]
            if r and r not in blocked
        )
    )


def tick():
    if os.getenv("AFQ_MODE", "paper") != "paper":
        return
    owner = uuid4().hex
    with jobs.connect() as db:
        from .runtime_control import allowed
        if not allowed(db, "training", lock=True):
            return
        if not jobs.sql(
            db,
            """UPDATE automation SET owner=?,lease=?
                WHERE id=1 AND enabled=1 AND lease<=?""",
            (owner, time.time() + LEASE, time.time()),
        ).rowcount:
            return
        row = jobs.sql(db, "SELECT body,note FROM automation WHERE id=1").fetchone()
    cfg = json.loads(row["body"])
    try:
        note = step(cfg, owner)
    except LostLease:
        return
    except Exception as exc:
        LOG.exception("paper automation stopped at verified watermark")
        cfg = json.loads(row["body"])
        note = "自动推进受阻 · " + (
            str(exc)[:120] if isinstance(exc, ValueError) else type(exc).__name__
        )
    body = forward.encode(cfg)
    with jobs.connect() as db:
        changed = jobs.sql(
            db,
            """UPDATE automation SET owner=NULL,lease=0,body=?,note=?,updated_at=?
              WHERE id=1 AND owner=? AND enabled=1 AND lease>?""",
            (body, note, utc(), owner, time.time()),
        ).rowcount
        if changed and (row["body"] != body or row["note"] != note):
            recovery = cfg.get("last_recovery")
            if recovery and recovery != json.loads(row["body"]).get("last_recovery"):
                jobs.audit(db, "automation", "monitor-recovery", forward.encode(recovery))
            jobs.audit(
                db,
                "automation",
                "tick",
                forward.encode(dict(day=cfg["day"], job=cfg["job"], note=note)),
            )


async def serve(stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(tick)
            from . import rooms
            await asyncio.to_thread(rooms.each, tick)
            from .research_flow import sync
            await asyncio.to_thread(sync)
            from . import rooms
            await asyncio.to_thread(rooms.each, sync)
        except Exception:
            LOG.exception("automation unavailable")
        try:
            from .business_events import record
            if os.getenv("AFQ_MODE", "paper") == "paper":
                await asyncio.to_thread(record)
                from . import rooms
                await asyncio.to_thread(rooms.each, record)
        except Exception:
            LOG.exception("business event observation failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=INTERVAL)
        except TimeoutError:
            pass
