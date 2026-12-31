"""One leased research task at a time. Versions and published evidence are append only."""

import json
import os
import time
import traceback
from uuid import uuid4

from . import jobs, resources, trials, learning
from .jobs import sql
from .data import load, digest, atomic, utc
from .strategy_rules import VERSION, Plan, Rule, encode, NAMES, preset


def lock(db):
    sql(db, "UPDATE strategy_schedule SET version=version WHERE id=1")


def versions(db):
    return [
        json.loads(r["body"])
        for r in sql(db, "SELECT body FROM strategy_versions ORDER BY stamp,revision")
    ]


def catalog(db):
    current = {}
    for row in versions(db):
        current[row["code"]] = row
    return current


def save_version(db, name, rule, code="", revision=0, enabled=True, restore=None):
    lock(db)
    current = catalog(db)
    if not name.strip() or len(name) > 60:
        raise ValueError("名称无效")
    if (
        code
        and code not in current
        or current.get(code, {}).get("revision", 0) != revision
    ):
        raise ValueError("版本已变化，请刷新")
    if restore is not None:
        source = sql(
            db,
            "SELECT body FROM strategy_versions WHERE code=? AND revision=?",
            (code, restore),
        ).fetchone()
        if not source:
            raise ValueError("找不到指定版本")
        old = json.loads(source["body"])
        name, rule, enabled = old["name"], Rule(**old["rule"]), old["enabled"]
    if enabled and (
        any(
            r["code"] != code and r["enabled"] and Rule(**r["rule"]).key() == rule.key()
            for r in current.values()
        )
        or any(rule.key() == preset(k).key() for k in NAMES)
    ):
        raise ValueError("已有等价规则，请调整参数或组合")
    code = code or uuid4().hex[:20]
    if (
        code in current
        and current[code]["enabled"] == enabled
        and current[code]["name"] == name.strip()
        and current[code]["id"] == rule.key()
    ):
        raise ValueError("版本没有变化")
    row = dict(
        code=code,
        revision=revision + 1,
        name=name.strip(),
        rule=rule.model_dump(),
        id=rule.key(),
        enabled=enabled,
        source=restore,
        stamp=utc(),
    )
    sql(
        db,
        "INSERT INTO strategy_versions VALUES(?,?,?,?)",
        (code, revision + 1, row["stamp"], encode(row)),
    )
    jobs.audit(db, code, "strategy-version", str(revision + 1))
    return row


def check_factors(db):
    required = {v["id"] for v in learning.recipe()["factors"].values()}
    latest = {}
    for rec in sql(db, "SELECT body FROM factor_versions ORDER BY revision"):
        row = json.loads(rec["body"])
        latest[row["code"]] = row
    if any(
        k in latest and (not latest[k]["enabled"] or latest[k]["id"] != k)
        for k in required
    ):
        raise ValueError("训练依赖因子已失效或已换版")


def submit(db, plan, automatic=False, *, predecessor=None, evolution=None):
    from .cn_snapshot import settings
    plan=plan.model_copy(update={"cn_factors":[],"cn_bundle":None,**settings()})
    lock(db)
    check_factors(db)
    if sql(
        db, "SELECT 1 FROM strategy_runs WHERE state IN ('queued','running','paused')"
    ).fetchone():
        raise ValueError("已有未结束的策略研究")
    sid = plan.snapshot
    meta = load(jobs.data_root() / "snapshots" / sid / "manifest.json")
    from . import center_rights

    center_rights.snapshot(meta, "factor", "training", "backtest", "validation")
    if automatic and not evolution:
        center_rights.snapshot(meta, "automated")
    if not meta.get("point_in_time") or meta["snapshot"] != sid:
        raise ValueError("需要有逐日成分约束的研究快照")
    if meta["rows"] > 150000:
        raise ValueError("超出单批日线计算资源")
    if trials.protected(meta["start"], meta["end"]):
        raise ValueError("涉及前瞻保护区")
    definitions = catalog(db)
    if any(not definitions.get(k, {}).get("enabled") for k in plan.champions):
        raise ValueError("未知或停用的策略版本")
    manual = {k: definitions[k] for k in plan.champions}
    if evolution:
        incumbent = Rule(**evolution["rule"])
        manual["incumbent"] = dict(
            name="在用组合", rule=incumbent.model_dump(), id=incumbent.key()
        )
    if predecessor:
        if predecessor["sha"] != meta["sha256"] or predecessor["manual"] != manual:
            raise ValueError("快照或对照版本已变化，不能接续原实验")
        manual["previous"] = dict(
            name="上轮进化候选", rule=predecessor["rule"], id=predecessor["id"]
        )
    n = sql(db, "SELECT COALESCE(SUM(attempts),0) AS n FROM strategy_runs").fetchone()[
        "n"
    ]
    config = dict(
        engine=VERSION,
        plan=plan.model_dump(),
        manual=manual,
        prior=int(n),
        sha=meta["sha256"],
        automatic=automatic,
        lineage=predecessor,
        evolution=evolution,
        source={
            p.name: digest(p.read_bytes().replace(b"\r\n", b"\n"))
            for p in sorted((jobs.BASE / "afq").glob("*.py"))
            if p.name.startswith(("strategy_", "sim_"))
            or p.stem
            in {
                "policy",
                "learning",
                "outcomes",
                "data",
                "execution",
                "research",
                "model_events",
                "backtest_engine",
                "factor_engine",
                "feeds",
                "opex",
                "center_rights",
                "trials",
            }
        },
    )
    stamp = utc()
    # Freeze before worker execution. Compare data content, not a user-chosen task name.
    signature = digest(
        encode(
            [
                VERSION,
                config["source"],
                config["sha"],
                config["plan"],
                manual,
                evolution,
            ]
        ).encode()
    )
    today = 0
    reuses = 0
    for old in sql(
        db, "SELECT created,cfg,id,state FROM strategy_runs ORDER BY created DESC"
    ):
        prev = json.loads(old["cfg"])
        if prev["engine"] != VERSION:
            continue
        if (
            old["state"] == "done"
            and prev.get("registration", {}).get("fingerprint") == signature
        ):
            read_report(db, old["id"])
            return old["id"]
        if old["created"][:10] == stamp[:10]:
            today += prev["plan"]["generations"] * prev["plan"]["population"]
        if prev["sha"] == config["sha"] and old["state"] == "done":
            reuses += 1
    if today + plan.generations * plan.population * (1 + int(plan.retry_once)) > 48:
        raise ValueError("当日 48 个候选预算已用尽，等待下一研究日")
    if reuses + int(plan.retry_once) >= 2:
        raise ValueError("相同历史样本已使用两轮，等待新增行情")
    config["registration"] = dict(
        fingerprint=signature,
        created=stamp,
        uses=reuses + 1,
        hypothesis=(evolution or {}).get(
            "hypothesis", "相同股票池、时间和限额下，扣费收益能否改善且回撤不扩大"
        ),
        minimum_gain=0.005,
        daily_limit=48,
        external_calls=0,
    )
    jid = uuid4().hex
    sql(
        db,
        """INSERT INTO strategy_runs(id,created,changed,sid,cfg,state,note,attempts)
           VALUES(?,?,?,?,?,'queued','已冻结参数，等待空闲计算资源',?)""",
        (
            jid,
            stamp,
            stamp,
            sid,
            encode(config),
            plan.population * plan.generations + 11 + 2 * len(manual),
        ),
    )
    for k in (
        "SIP,venue,spread",
        "industry_pit,security_status",
        "statements_pit,events_pit",
        "macro_vintages",
    ):
        sql(
            db,
            "INSERT INTO factor_needs VALUES(?,?,?,?,?) ON CONFLICT(field,sid) DO NOTHING",
            (k, sid, meta["start"], meta["end"], "MISSING_DATA"),
        )
    from .center_governance import link_snapshot

    link_snapshot(db, meta, "strategy", jid)
    jobs.audit(db, jid, "strategy-submit", sid)
    return jid


def extend(db, jid, automatic=False):
    """One bounded continuation. Never rank parents using evaluation returns."""
    lock(db)
    previous = read_report(db, jid)
    cfg = previous["config"]
    if cfg["engine"] != VERSION or previous["qualified"] or cfg.get("lineage"):
        raise ValueError("仅允许对当前引擎中未晋级的首轮研究续研一次")
    plan = Plan(**cfg["plan"])
    if automatic and not plan.retry_once:
        raise ValueError("未开启自动续研")
    if plan.generations * plan.population > 24:
        raise ValueError("两轮合计不得超过 48 个候选")
    for row in sql(db, "SELECT cfg FROM strategy_runs WHERE sid=?", (plan.snapshot,)):
        if (json.loads(row["cfg"]).get("lineage") or {}).get("run") == jid:
            raise ValueError("该批次已登记续研")
    trials_log = [r for r in previous["search"] if r["generation"]]
    best = max(trials_log, key=lambda r: r["score"])
    if best["id"] != previous["selected"] or Rule(**best["rule"]).key() != best["id"]:
        raise ValueError("候选与开发期选择记录不一致")
    origin = dict(
        run=jid,
        sha=cfg["sha"],
        manual=cfg["manual"],
        id=best["id"],
        rule=best["rule"],
        exclude=[r["id"] for r in trials_log],
    )
    plan.seed = (plan.seed + 1) % (2**31)
    plan.retry_once = False
    return submit(db, plan, automatic, predecessor=origin)


def control(db, jid, action):
    lock(db)
    old, new, note = {
        "pause": (("queued", "running"), "paused", "已暂停"),
        "continue": (("paused",), "queued", "按冻结参数重算"),
        "cancel": (("running", "paused", "queued"), "cancelled", "已取消"),
    }[action]
    row = sql(db, "SELECT state FROM strategy_runs WHERE id=?", (jid,)).fetchone()
    if (
        not row
        or row["state"] not in old
        or not sql(
            db,
            """UPDATE strategy_runs SET state=?,changed=?,note=?,lease=0,owner=''
       WHERE id=? AND state=?""",
            (new, utc(), note, jid, row["state"]),
        ).rowcount
    ):
        raise ValueError("任务状态已变化")
    jobs.audit(db, jid, "strategy-" + action, note)
    return new


def schedule(db):
    from .runtime_control import allowed

    if not allowed(db, "strategy", lock=True):
        return
    lock(db)
    policy = sql(db, "SELECT * FROM strategy_schedule WHERE id=1").fetchone()
    if (
        not policy["enabled"]
        or sql(
            db,
            "SELECT 1 FROM strategy_runs WHERE state IN ('queued','paused','running')",
        ).fetchone()
    ):
        return
    cfg = json.loads(policy["config"])
    auto = sql(db, "SELECT body FROM automation WHERE id=1").fetchone()
    if auto:
        sid = json.loads(auto["body"])["snapshot"]
        head = load(jobs.data_root() / "snapshots" / sid / "manifest.json")
        seen = set()
        while (
            head.get("feed")
            and head["snapshot"] != cfg["snapshot"]
            and head["snapshot"] not in seen
        ):
            seen.add(head["snapshot"])
            head = load(
                jobs.data_root() / "snapshots" / head["feed"]["parent"] / "manifest.json"
            )
        if head["snapshot"] == cfg["snapshot"]:
            cfg["snapshot"] = sid
    if not sql(
        db, "SELECT 1 FROM strategy_runs WHERE sid=?", (cfg["snapshot"],)
    ).fetchone():
        submit(db, Plan(**cfg), True)


def folder(jid):
    return jobs.data_root() / "strategy-studies" / jid


def read_report(db, jid):
    row = sql(db, "SELECT seal FROM strategy_evidence WHERE id=?", (jid,)).fetchone()
    if not row:
        raise ValueError("任务未完成或没有签章")
    payload = (folder(jid) / (row["seal"] + ".json")).read_bytes()
    if digest(payload) != row["seal"]:
        raise ValueError("研究结果校验失败")
    return json.loads(payload)


def claim():
    with jobs.connect() as db:
        from .runtime_control import allowed

        if not allowed(db, "strategy", lock=True):
            return
        lock(db)
        row = sql(
            db,
            "SELECT * FROM strategy_runs WHERE state='queued' OR (state='running' AND lease<?) ORDER BY created LIMIT 1",
            (time.time(),),
        ).fetchone()
        if not row:
            return
        owner = uuid4().hex
        if sql(
            db,
            "UPDATE strategy_runs SET state='running',owner=?,lease=?,changed=? WHERE id=? AND owner=?",
            (owner, time.time() + 120, utc(), row["id"], row["owner"]),
        ).rowcount:
            return dict(row), owner


def process():
    item = claim()
    if not item:
        return False
    row, owner = item
    jid = row["id"]
    cfg = json.loads(row["cfg"])
    start = time.monotonic()
    budget = min(cfg["plan"]["seconds"], int(os.getenv("AFQ_MAX_SECONDS", "3600")))
    next_poll = 0.0

    def update(note, state="running", seal=""):
        elapsed = row["elapsed"] + time.monotonic() - start
        with jobs.connect() as db:
            if state in ("running", "done"):
                check_factors(db)
                if elapsed > budget:
                    raise TimeoutError("策略实验超时")
                if (resources.resident_mb() or 0) > int(
                    os.getenv("AFQ_MAX_MEMORY_MB", "3072")
                ) or resources.budget_free_bytes(jobs.data_root()) < int(
                    os.getenv("AFQ_MIN_FREE_MB", "512")
                ) * 1048576:
                    raise ValueError("资源预算不足")
            if not sql(
                db,
                """UPDATE strategy_runs SET state=?,note=?,changed=?,lease=?,elapsed=?,seal=?
                WHERE id=? AND state='running' AND owner=? AND lease>?""",
                (
                    state,
                    note,
                    utc(),
                    time.time() + 120,
                    elapsed,
                    seal,
                    jid,
                    owner,
                    time.time(),
                ),
            ).rowcount:
                raise InterruptedError
            if state == "done":
                # Include every tested parent and data-dependent benchmark in
                # subsequent multiple-testing corrections, even after a restart.
                attempts = max(row["attempts"], report["attempts"] - cfg["prior"])
                sql(
                    db,
                    "UPDATE strategy_runs SET attempts=? WHERE id=?",
                    (attempts, jid),
                )
                sql(
                    db,
                    "INSERT INTO strategy_evidence VALUES(?,?,?)",
                    (jid, seal, utc()),
                )
            if state != "running":
                jobs.audit(db, jid, "strategy-" + state, note)

    def check(note):
        nonlocal next_poll
        if time.monotonic() < next_poll:
            return
        next_poll = time.monotonic() + 0.5
        resources.worker_state(jobs.data_root())
        update(note)

    try:
        from .strategy_study import run
        from . import center_rights

        center_rights.snapshot(
            load(jobs.data_root() / "snapshots" / row["sid"] / "manifest.json"),
            "factor",
            "training",
            "backtest",
            "validation",
            *(("automated",) if cfg.get("automatic") and not cfg.get("evolution") else ()),
        )

        if any(
            digest((jobs.BASE / "afq" / name).read_bytes().replace(b"\r\n", b"\n"))
            != sha
            for name, sha in cfg.get("source", {}).items()
        ):
            raise ValueError("排队后策略代码已变化，请重新登记")
        report = run(cfg, folder(jid), check)
        center_rights.snapshot(
            report["meta"], "factor", "training", "backtest", "validation"
        )
        payload = encode(report).encode()
        seal = digest(payload)
        atomic(folder(jid) / (seal + ".json"), payload)
        update(report["decision"], "done", seal)
        if cfg["plan"].get("retry_once") and not report["qualified"]:
            try:
                with jobs.connect() as db:
                    extend(db, jid, automatic=True)
            except Exception as exc:
                # Keep the sealed parent even if the new job cannot be registered.
                with jobs.connect() as db:
                    jobs.audit(db, jid, "strategy-continuation-blocked", str(exc)[:180])
    except InterruptedError:
        pass
    except Exception as exc:
        traceback.print_exc()
        try:
            update(str(exc)[:180], "failed")
        except InterruptedError:
            pass
    return True


class ScheduleBlocked(Exception):
    pass


def idle():
    from .runtime_control import active

    try:
        if not active("strategy"):
            return False
        if time.monotonic() >= getattr(idle, "next_check", 0):
            idle.next_check = time.monotonic() + max(
                10, int(os.getenv("AFQ_STRATEGY_POLL", "60"))
            )
            from . import strategy_continuous

            try:
                strategy_continuous.poll()
            except Exception:
                traceback.print_exc()
            with jobs.connect() as db:
                try:
                    schedule(db)
                except (ValueError, OSError, KeyError) as exc:
                    # Do not starve unrelated queued manual work on a blocked schedule.
                    raise ScheduleBlocked from exc
        return process()
    except ScheduleBlocked as exc:
        with jobs.connect() as db:
            issue = str(exc.__cause__)[:150] if type(exc.__cause__) is ValueError else "研究快照或配置尚未就绪"
            last = sql(db, """SELECT note FROM audit WHERE (job_id='strategy' AND action IN ('schedule','schedule-blocked'))
                OR action='strategy-submit'
                ORDER BY at_utc DESC LIMIT 1""").fetchone()
            if not last or last["note"] != issue:
                jobs.audit(db, "strategy", "schedule-blocked", issue)
        return process()
    except Exception:
        traceback.print_exc()
        return False
