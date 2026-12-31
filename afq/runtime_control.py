"""Persisted dispatch policy shared by the API, scheduler and queue workers."""

import json
import sqlite3
import time
from datetime import UTC, datetime

from . import jobs
from .data import utc
from .jobs import sql

NAMES = dict(
    data="数据管理中心",
    factor="因子研究中心",
    training="模型训练中心",
    strategy="策略研究中心",
    backtest="历史回测中心",
    profit="独立验证中心",
    simulation="模拟交易中心",
    evolution="自主进化中心",
)
PRESETS = {
    "all": set(NAMES),
    "research": set(NAMES) - {"simulation", "evolution"},
    "monitor": {"data", "simulation"},
}
QUEUES = dict(
    training="jobs",
    backtest="historical_runs",
    profit="profit_queue",
    strategy="strategy_runs",
    factor="factor_studies",
)
DEFAULT = dict(enabled=True, start=0, end=24, priority=5)


def read(db, *, lock=False):
    suffix = ""
    if lock:
        if isinstance(db, sqlite3.Connection):
            if not db.in_transaction:
                db.execute("BEGIN IMMEDIATE")
        else:
            suffix = " FOR SHARE"
    row = dict(sql(db, "SELECT * FROM runtime_system WHERE id=1" + suffix).fetchone())
    config = json.loads(row["settings"])
    row["settings"] = {k: DEFAULT | config.get(k, {}) for k in NAMES}
    return row


def permits(system, key, hour=None):
    p = system["settings"][key]
    if system["state"] != "RUNNING" or not p["enabled"]:
        return False
    if hour is None:
        hour = datetime.now(UTC).hour
    start, end = p["start"], p["end"]
    return start <= hour < end if start < end else hour >= start or hour < end


def allowed(db, key, *, lock=False):
    return permits(read(db, lock=lock), key)


def active(key):
    with jobs.connect() as db:
        return allowed(db, key)


def suspend(db, keys):
    # Invalidate leases. Late callbacks still need their original owner to publish.
    for key, table in QUEUES.items():
        if key not in keys:
            continue
        stamp = "updated_at" if key == "training" else "changed"
        waiting = "waiting" if key == "profit" else "queued"
        sql(
            db,
            f"""UPDATE {table} SET state=?,owner='',lease=0,{stamp}=?,note=?
            WHERE state='running'""",
            (waiting, utc(), "运行控制暂停，等待重新调度"),
        )
    if "training" in keys:
        sql(
            db,
            "UPDATE automation SET owner=NULL,lease=0 WHERE id=1 AND owner IS NOT NULL",
        )
    if "data" in keys:
        sql(
            db,
            """UPDATE center_tasks SET owner='',lease=0,state='queued'
            WHERE priority>1 AND owner<>''""",
        )


def busy(db):
    now = time.time()
    queries = [
        f"SELECT 1 FROM {t} WHERE state='running' AND lease>?" for t in QUEUES.values()
    ]
    queries += [
        "SELECT 1 FROM center_tasks WHERE priority>1 AND owner<>'' AND lease>?",
        "SELECT 1 FROM automation WHERE owner IS NOT NULL AND lease>?",
        "SELECT 1 FROM automation_tasks WHERE status IN ('CLAIMED','RUNNING','EVALUATING') AND lease>?",
    ]
    return any(sql(db, q + " LIMIT 1", (now,)).fetchone() for q in queries)


def finish_drain(db):
    state = sql(db, "SELECT state FROM runtime_system WHERE id=1").fetchone()
    if state["state"] == "DRAINING" and not busy(db):
        if sql(
            db,
            """UPDATE runtime_system SET state='STOPPED',version=version+1,changed=?
                     WHERE id=1 AND state='DRAINING'""",
            (utc(),),
        ).rowcount:
            jobs.audit(db, "system", "runtime-drained", "在途任务已收尾")


def change(db, actor, version, action, key="", settings=None, preset=""):
    from . import forward, trading_control

    stop = forward.stop_status(db)
    forward.lock_stop(db, stop)
    old = read(db)
    if version != old["version"]:
        raise ValueError("运行配置已更新，请刷新后重试")
    state = old["state"]
    prefs = old["settings"]
    mode = old["preset"]
    if action in {"start", "resume", "stop", "pause", "drain"}:
        valid = {
            "start": {"STOPPED"},
            "resume": {"PAUSED"},
            "stop": {"RUNNING", "PAUSED", "DRAINING"},
            "pause": {"RUNNING", "DRAINING"},
            "drain": {"RUNNING"},
        }
        if state not in valid[action]:
            raise ValueError("当前运行状态不允许此操作")
        state = dict(
            start="RUNNING",
            resume="RUNNING",
            stop="STOPPED",
            pause="PAUSED",
            drain="DRAINING",
        )[action]
    elif action == "preset" and preset in PRESETS:
        mode = preset
        for name in NAMES:
            prefs[name]["enabled"] = name in PRESETS[mode]
    elif key in NAMES and action in {"enable", "disable", "configure"}:
        mode = "custom"
        if action == "configure":
            if not settings or settings["start"] == settings["end"]:
                raise ValueError("请选择有效的 UTC 时段")
            if key == "simulation" and (settings["start"], settings["end"]) != (0, 24):
                raise ValueError("模拟监控不支持定时恢复交易")
            prefs[key].update(settings)
        else:
            prefs[key]["enabled"] = action == "enable"
    else:
        raise ValueError("无效的运行操作")
    if not sql(
        db,
        """UPDATE runtime_system SET state=?,version=version+1,settings=?,preset=?,changed=?
                WHERE id=1 AND version=?""",
        (state, json.dumps(prefs), mode, utc(), version),
    ).rowcount:
        raise ValueError("运行版本冲突")
    from .sim_bus import publish
    publish(db, "", "risk", "health")
    if state != "RUNNING" or not prefs["simulation"]["enabled"]:
        trading_control.disarm(db, actor, "系统或模拟监控暂停")
    if action in ("pause", "stop"):
        suspend(db, set(NAMES))
    elif action in ("preset", "disable", "configure"):
        suspend(db, {k for k, p in prefs.items() if not p["enabled"]})
    jobs.audit(
        db,
        key or "system",
        "runtime-" + action,
        f"{actor} · {state} · {mode} · v{version + 1} "
        + (json.dumps(prefs[key]) if key else ""),
    )
    finish_drain(db)


def collection_note(task, message):
    if task == "archive" and message == "FileNotFoundError":
        return "本地缺少历史归档，等待检查下载配置与授权"
    return message


def queue_info(db, key):
    now = time.time()
    if key == "data":
        query = """SELECT key_id AS id,checked AS stamp,message AS note,state,lease,NULL AS progress
                  FROM center_tasks WHERE priority>1 AND (state='running' OR due<=? OR state IN ('done','quarantine','locked','retry'))"""
        args = (now,)
    elif key == "evolution":
        query = """SELECT id, updated_at AS stamp,reason AS note,CASE
                   WHEN status IN ('CLAIMED','RUNNING','EVALUATING') THEN 'running'
                   WHEN status='READY' THEN 'queued' ELSE lower(status) END AS state,
                   lease,NULL AS progress FROM automation_tasks"""
        args = ()
    else:
        stamp = "updated_at" if key == "training" else "changed"
        progress = "progress" if key == "backtest" else "NULL"
        query = f"SELECT id,{stamp} AS stamp,note,state,lease,{progress} AS progress FROM {QUEUES[key]}"
        args = ()
    counts = sql(
        db,
        f"""SELECT COUNT(CASE WHEN state='running' AND lease>? THEN 1 END) AS running,
               COUNT(CASE WHEN state IN ('queued','waiting','retry','ready') OR
               (state='running' AND lease<=?) THEN 1 END) AS waiting FROM ({query}) q""",
        (now, now, *args),
    ).fetchone()
    last = sql(
        db,
        f"""SELECT * FROM ({query}) q ORDER BY CASE
          WHEN state='running' AND lease>? THEN 0 WHEN state IN ('queued','waiting','retry') THEN 1
          ELSE 2 END, stamp DESC LIMIT 1""",
        (*args, now),
    ).fetchone()
    return dict(counts) | dict(
        task=last["id"] if last else "",
        task_state=last["state"] if last else "",
        note=collection_note(last["id"], last["note"]) if last and key == "data" else last["note"] if last else "",
        progress=last["progress"] if last else None,
        stamp=last["stamp"] if last else "",
        failed=bool(
            last
            and last["state"] in ("failed", "blocked", "retry", "locked", "quarantine")
        ),
    )


def overview(db):
    from . import resources, trading_control

    system = read(db)
    trade = trading_control.status(db)
    rows = []
    try:
        from .data import load
        stamp = load(jobs.data_root() / "worker.json").get("time")
        online = type(stamp) in (int, float) and 0 < stamp <= time.time() < stamp + 180
    except (OSError, ValueError, AttributeError, TypeError):
        online = False
    native = {
        k: bool(sql(db, f"SELECT 1 FROM {t} WHERE id=1 AND enabled=1").fetchone())
        for k, t in dict(
            data="center_config",
            training="automation",
            factor="factor_policy",
            strategy="strategy_schedule",
        ).items()
    }
    auto = sql(
        db, "SELECT paused,heartbeat FROM automation_state WHERE id=1"
    ).fetchone()
    native["evolution"] = not auto["paused"]
    strategy = sql(db, "SELECT config,version FROM strategy_schedule WHERE id=1").fetchone()
    for key, name in NAMES.items():
        if key == "simulation":
            accounts = trade["accounts"]
            info = dict(
                running=sum(
                    a["status"] == "NORMAL" and a["mode"] != "daily" for a in accounts
                ),
                waiting=0,
                task="监控账户" if accounts else "",
                progress=None,
                stamp=trade["checked"],
                note=f"纳入 {len(accounts)} 个模拟账户",
                failed=any(a["status"] == "FAULT" for a in accounts),
            )
        else:
            info = queue_info(db, key)
        p = system["settings"][key]
        permitted = permits(system, key)
        if key == "evolution" and not info["stamp"]:
            info["stamp"] = auto["heartbeat"]
        if key == "simulation" and info["running"] and not trade["checked"]:
            info["running"] = 0
            info["note"] = "等待监控进程首次对账"
        if info["running"] and key != "simulation":
            state = "运行中" if permitted else "收尾中"
        elif not p["enabled"]:
            state = "已关闭"
        elif system["state"] != "RUNNING":
            state = "已暂停" if system["state"] == "PAUSED" else "已停止"
        elif not permitted:
            state = "等待时段"
        elif key in QUEUES and not online:
            state = "工作进程离线"
        elif key == "evolution" and (
            not auto["heartbeat"]
            or time.time() - datetime.fromisoformat(auto["heartbeat"]).timestamp() > 180
        ):
            state = "调度器离线"
        elif key == "strategy" and not native[key] and not strategy["version"] and not json.loads(strategy["config"]):
            state = "未配置计划"
        elif not native.get(key, True):
            state = "原调度已停"
        elif info["failed"]:
            state = "需检查"
        elif info["running"]:
            state = "运行中"
        else:
            state = "排队中" if info["waiting"] else "空闲"
        rows.append(
            dict(
                key=key,
                name=name,
                state=state,
                permitted=permitted,
                native=native.get(key),
                **p,
                **info,
            )
        )
    records = [
        dict(x)
        for x in sql(
            db,
            """SELECT * FROM audit WHERE action LIKE 'runtime-%'
          OR action LIKE 'trade-%' OR action LIKE 'global-%' ORDER BY at_utc DESC LIMIT 50""",
        )
    ]
    system.pop("settings")
    from .business_health import pipeline
    device = resources.status(jobs.data_root())
    return dict(
        pipeline=pipeline(db, rows, trade, device),
        **system,
        centers=rows,
        trading=trade,
        records=records,
        resources=device,
        observed=utc(),
    )
