"""Durable, bounded factor queue sharing the normal worker and data center."""

import json
import os
import re
import time
import traceback
from uuid import uuid4

from . import center_rights, jobs
from .data import digest, load, utc
from .factor_engine import ENGINE, NEEDS, presets
from .jobs import sql
from .resources import budget_free_bytes, resident_mb, worker_state

PROTOCOL = "factor-study-v5"
PURPOSES = ("factor", "training", "validation", "backtest")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True)


def catalog(db):
    data = {x["id"]: dict(x, code=x["id"], revision=0, enabled=True) for x in presets()}
    for rec in sql(db, "SELECT * FROM factor_versions ORDER BY revision"):
        data[rec["code"]] = json.loads(rec["body"])
    return list(data.values())


def output(jid):
    return jobs.data_root() / "factor-studies" / jid


def verify_artifacts(path, report):
    combo = report.get("combo") or {}
    artifacts = combo.get("artifacts", {})
    if combo.get("results") or artifacts:
        required = {"features", "labels", "predictions"}
        if report.get("protocol") == PROTOCOL:
            required.add("raw")
        if set(artifacts) != required:
            raise ValueError("因子证据文件清单不完整")
        for key, sha in artifacts.items():
            file = path / (key + ".parquet")
            if not file.is_file() or digest(file.read_bytes()) != sha:
                raise ValueError("因子证据校验失败 · " + key)


def read_report(jid, seal):
    if not re.fullmatch(r"[0-9a-zA-Z_-]{1,100}", jid) or not re.fullmatch(
        "[0-9a-f]{64}", seal
    ):
        raise ValueError("无效研究标识")
    path = output(jid)
    raw = (path / (seal + ".json")).read_bytes()
    if digest(raw) != seal:
        raise ValueError("研究证据不一致")
    report = json.loads(raw)
    verify_artifacts(path, report)
    return report


def preflight(db, sid, cfg=None):
    if not re.fullmatch("[0-9a-f]{20}", sid):
        raise ValueError("无效快照编号")
    manifest = jobs.data_root() / "snapshots" / sid / "manifest.json"
    if not manifest.is_file():
        raise ValueError("MISSING_DATA · 未找到快照")
    meta = load(manifest)
    if meta.get("snapshot") != sid or not meta.get("point_in_time"):
        raise ValueError("FUTURE_DATA_RISK · 请选择逐日成分快照")
    center_rights.snapshot(meta, *PURPOSES)
    if sql(
        db,
        """SELECT 1 FROM forward_plans p
                 LEFT JOIN forward_verdicts v ON p.run_id=v.run_id
                 WHERE p.first_day<=? AND p.last_day>=? AND v.run_id IS NULL LIMIT 1""",
        (meta["end"], meta["start"]),
    ).fetchone():
        raise ValueError("FUTURE_DATA_RISK · 正在独立观察")
    if cfg is not None and (
        cfg.get("manifest_sha") != digest(encode(meta).encode())
        or cfg["sha"] != meta["sha256"]
        or digest((manifest.parent / "bars.parquet").read_bytes()) != cfg["sha"]
    ):
        raise ValueError("快照或来源清单已变化")
    return meta


def lock(db):
    sql(db, "UPDATE factor_policy SET version=version WHERE id=1")


def submit(db, params, auto=False):
    lock(db)
    if sql(
        db, "SELECT 1 FROM factor_studies WHERE state IN ('running','paused','queued')"
    ).fetchone():
        raise ValueError("当前已有研究，请先完成或停止")
    entries = [d for d in catalog(db) if d["enabled"]]
    if len(entries) < 8:
        raise ValueError("至少需要 8 个启用的研究因子")
    if not set(params["manual"]) <= {x["id"] for x in entries}:
        raise ValueError("组合引用已变更")
    sid = params["snapshot"]
    meta = preflight(db, sid)
    if (
        meta["rows"] > 200000
        or meta["rows"] * (len(entries) + params["generations"] * params["population"])
        > 8000000
    ):
        raise ValueError("超过单批矩阵资源预算，请缩小证券池或搜索量")
    if not 1 <= params["generations"] * params["population"] <= 64:
        raise ValueError("每批限 64 次新候选")
    previous = sql(
        db, "SELECT coalesce(sum(attempts),0) AS n FROM factor_studies"
    ).fetchone()["n"]
    cfg = dict(
        **params,
        engine=ENGINE,
        protocol=PROTOCOL,
        manifest_sha=digest(encode(meta).encode()),
        definitions=entries,
        previous_tests=int(previous),
        automatic=auto,
        sha=meta["sha256"],
    )
    jid = uuid4().hex
    from .center_governance import link_snapshot

    link_snapshot(db, meta, "factor", jid)
    stamp = utc()
    sql(
        db,
        """INSERT INTO factor_studies (id,created,changed,state,sid,config,note,attempts)
         VALUES(?,?,?,'queued',?,?,?,?)""",
        (
            jid,
            stamp,
            stamp,
            sid,
            encode(cfg),
            "等待空闲工作进程",
            3 * (len(entries) + 3) + params["generations"] * params["population"] * 14,
        ),
    )
    for field in NEEDS.values():
        sql(
            db,
            "INSERT INTO factor_needs VALUES(?,?,?,?,?) ON CONFLICT(field,sid) DO NOTHING",
            (field, sid, meta["start"], meta["end"], "MISSING_DATA"),
        )
    jobs.audit(db, jid, "factor-submit", sid)
    return jid


def control(db, jid, action):
    lock(db)
    allowed = {
        "pause": ("paused", {"running", "queued"}),
        "continue": ("queued", {"paused"}),
        "stop": ("cancelled", {"running", "queued", "paused"}),
    }
    state, old = allowed[action]
    row = sql(db, "SELECT state FROM factor_studies WHERE id=?", (jid,)).fetchone()
    if (
        not row
        or row["state"] not in old
        or not sql(
            db,
            """UPDATE factor_studies SET state=?,changed=?,note=?,lease=0,owner=''
            WHERE id=? AND state=?""",
            (
                state,
                utc(),
                {"pause": "已暂停", "continue": "等待恢复", "stop": "已停止"}[action],
                jid,
                row["state"],
            ),
        ).rowcount
    ):
        raise ValueError("任务状态已变化")
    jobs.audit(db, jid, "factor-" + action, state)


def schedule(db):
    from .runtime_control import allowed
    if not allowed(db, "factor", lock=True):
        return
    policy = sql(db, "SELECT * FROM factor_policy WHERE id=1").fetchone()
    if not policy["enabled"]:
        return
    cfg = json.loads(policy["config"])
    initial = load(jobs.data_root() / "snapshots" / cfg["snapshot"] / "manifest.json")
    # Only follow the registered append chain. A fresh batch may not change universe or source.
    choice = initial
    reg = sql(db, "SELECT body FROM automation WHERE id=1").fetchone()
    if reg:
        sid = json.loads(reg["body"])["snapshot"]
        candidate = load(jobs.data_root() / "snapshots" / sid / "manifest.json")
        head, visited = candidate, set()
        while head.get("feed") and head["end"] > initial["end"]:
            parent = head["feed"]["parent"]
            if parent in visited or not re.fullmatch("[0-9a-f]{20}", parent):
                raise ValueError("快照追加链无效")
            visited.add(parent)
            head = load(jobs.data_root() / "snapshots" / parent / "manifest.json")
        if head["snapshot"] == initial["snapshot"]:
            choice = candidate
    cfg["snapshot"] = choice["snapshot"]
    if sql(
        db,
        "SELECT 1 FROM factor_studies WHERE (sid=? AND state='done') OR state IN ('running','queued','paused')",
        (cfg["snapshot"],),
    ).fetchone():
        return
    # Bound retries for this configuration. A new policy version re-arms it.
    cfg["policy_version"] = policy["version"]
    attempts = sql(
        db,
        """SELECT config FROM factor_studies WHERE sid=?
                   AND state IN ('failed','cancelled') ORDER BY created DESC LIMIT 3""",
        (cfg["snapshot"],),
    ).fetchall()
    if len(attempts) < 3 or any(
        json.loads(r["config"]).get("policy_version") != policy["version"]
        for r in attempts
    ):
        submit(db, cfg, True)


def claim():
    owner = uuid4().hex
    with jobs.connect() as db:
        from .runtime_control import allowed
        if not allowed(db, "factor", lock=True):
            return
        lock(db)
        row = sql(
            db,
            "SELECT * FROM factor_studies WHERE state='queued' OR (state='running' AND lease<?) ORDER BY created LIMIT 1",
            (time.time(),),
        ).fetchone()
        if not row:
            return None
        sql(
            db,
            "UPDATE factor_studies SET state='running',lease=?,owner=?,changed=? WHERE id=?",
            (time.time() + 180, owner, utc(), row["id"]),
        )
        return row["id"], owner, json.loads(row["config"])


def process():
    item = claim()
    if not item:
        return False
    jid, owner, cfg = item
    started = time.monotonic()
    path = output(jid)

    def update(note, state="running", seal=""):
        worker_state(jobs.data_root())
        with jobs.connect() as db:
            if state == "done":
                from .factor_forward import reconcile, record

                lock(db)
                meta = preflight(db, cfg["snapshot"], cfg)
                reconcile(db, meta)
                record(db, jid, seal, report)
            if (
                state == "running"
                and sql(db, "SELECT 1 FROM jobs WHERE state='queued'").fetchone()
            ):
                state, note = "queued", "让出资源给模型任务"
            if not sql(
                db,
                """UPDATE factor_studies SET state=?,note=?,changed=?,lease=?,seal=?
             WHERE id=? AND state='running' AND owner=? AND lease>?""",
                (state, note, utc(), time.time() + 180, seal, jid, owner, time.time()),
            ).rowcount:
                raise InterruptedError
            if state != "running":
                jobs.audit(db, jid, "factor-" + state, note)
        if state == "queued":
            raise InterruptedError

    def check(note):
        if time.monotonic() - started > int(os.getenv("AFQ_MAX_SECONDS", "3600")):
            raise ValueError("超出计算时限")
        if (resident_mb() or 0) > int(
            os.getenv("AFQ_MAX_MEMORY_MB", "3072")
        ) or budget_free_bytes(jobs.data_root()) < int(
            os.getenv("AFQ_MIN_FREE_MB", "512")
        ) * 1048576:
            raise ValueError("资源不足")
        update(note)

    try:
        from .factor_study import run

        if cfg["engine"] != ENGINE or cfg.get("protocol") != PROTOCOL:
            raise ValueError("版本改变，请重新登记")
        with jobs.connect() as db:
            preflight(db, cfg["snapshot"], cfg)
        report = run(cfg, path, check)
        check("复核输入")
        if report["meta"]["sha256"] != cfg["sha"]:
            raise ValueError("快照摘要发生变化")
        verify_artifacts(path, report)
        payload = encode(report).encode()
        seal = digest(payload)
        from .data import atomic

        atomic(path / (seal + ".json"), payload)
        update("已完成研究，未批准交易", "done", seal)
    except InterruptedError:
        pass
    except Exception as e:
        traceback.print_exc()
        try:
            update(str(e)[:180], "failed")
        except InterruptedError:
            pass
    return True


def settle_due(db):
    """Settlement reads existing frozen feeds even when new research is disabled."""
    from .factor_forward import reconcile

    row = sql(db, "SELECT body FROM automation WHERE id=1").fetchone()
    if not row:
        return
    cfg = json.loads(row["body"])
    if not sql(
        db,
        """SELECT 1 FROM factor_forecasts f
                 LEFT JOIN factor_settlements s ON s.study=f.study
                 WHERE f.maturity<=? AND s.study IS NULL LIMIT 1""",
        (cfg["day"],),
    ).fetchone():
        return
    lock(db)
    meta = preflight(db, cfg["snapshot"])
    if meta["end"] != cfg["day"]:
        raise ValueError("自动化行情日期与当前快照不一致")
    reconcile(db, meta)


def idle():
    try:
        if not process():
            if time.monotonic() >= getattr(idle, "next_check", 0):
                idle.next_check = time.monotonic() + 60
                for task in (settle_due, schedule):
                    try:
                        with jobs.connect() as db:
                            task(db)
                    except Exception:
                        traceback.print_exc()
    except Exception:
        traceback.print_exc()
