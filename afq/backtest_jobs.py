"""Leased historical batches on the existing research worker. No brokerage connection."""

from __future__ import annotations
import gzip
import json
import os
import time
import traceback
from uuid import uuid4

import numpy as np
import pandas as pd

from . import jobs, resources, trials, factor_engine
from .backtest_analysis import bounds, review, summarize
from .backtest_data import (
    AI,
    Config,
    causal_check,
    code_id,
    forecast,
    preflight,
    prepare,
    universe,
    rules,
)
from .backtest_engine import Account, NATIVE, signals
from .data import atomic, digest, utc
from .history import checksum
from .jobs import sql
from .strategy_rules import encode
from .validation_protocol import environment
from .independent_ledger import verify_report


def pin(c):
    plan = preflight(jobs.data_root(), c)
    plan["lookback"] = 20000 if c.window == "expanding" else int((c.train + 200) * 1.6)
    plan["strategy_version"] = rules.VERSION
    plan["factors"] = {
        r["expr"]: r["id"]
        for r in factor_engine.presets()
        if r["expr"]
        in {"pct(tr,5)", "pct(tr,20)", "pct(tr,60)", "std(ret,20)", "tr/mean(tr,20)-1"}
    }
    plan["factor_engine"] = factor_engine.ENGINE
    plan["native"] = hasattr(NATIVE, "historical_match")
    plan["environment"] = environment()
    plan["evidence_type"] = ("HISTORICAL_RESEARCH" if c.mode == "research" else
                             "WALK_FORWARD" if AI.intersection(c.strategies) else "HISTORICAL_RESEARCH")
    plan["experiments"] = len(c.strategies) * (1 + len(c.stress))
    if plan["experiments"] > int(os.getenv("AFQ_HISTORY_MAX_EXPERIMENTS", "110")):
        raise ValueError("超出历史实验数量限制")
    check_holdout(plan)
    return plan


def check_holdout(plan):
    start = pd.Timestamp(plan["available"][0]) - pd.Timedelta(days=plan["lookback"])
    if trials.protected(
        max(plan["first_ohlcv"], str(start.date())), plan["available"][1]
    ):
        raise ValueError("训练或回放与受保护的前瞻区间重叠")


def submit(c, priority=5, repeat=False, expected=None):
    plan = pin(c)
    from .center_rights import historical
    historical(plan,c)
    conf = encode(c.model_dump())
    key = digest((conf + encode(plan)).encode())
    if expected and expected != key:
        raise ValueError("数据或参数已变化，请重新预检")
    jid = uuid4().hex
    with jobs.connect() as db:
        if not repeat:
            cached = sql(
                db,
                "SELECT run_id FROM historical_evidence WHERE fingerprint=? ORDER BY created DESC LIMIT 1",
                (key,),
            ).fetchone()
            if cached:
                return cached["run_id"]
        now = utc()
        res = sql(
            db,
            """INSERT INTO historical_runs(id,fingerprint,config,plan,created,changed,state,note,priority)
            VALUES(?,?,?,?,?,?,'queued','等待研究资源',?) ON CONFLICT DO NOTHING""",
            (jid, key, conf, encode(plan), now, now, priority),
        )
        if not res.rowcount:
            return sql(
                db,
                "SELECT id FROM historical_runs WHERE fingerprint=? AND state IN ('running','queued','paused')",
                (key,),
            ).fetchone()["id"]
        jobs.audit(db, jid, "history-queued", key)
        from .center_governance import link_history
        link_history(db,plan,jid)
        if plan["incomplete_days"]:
            sql(
                db,
                "INSERT INTO factor_needs VALUES(?,?,?,?,?) ON CONFLICT(field,sid) DO NOTHING",
                (
                    "daily_pit_ohlcv",
                    plan["dataset"],
                    *plan["requested"],
                    "MISSING_DATA",
                ),
            )
    return jid


def control(jid, action):
    states = {
        "pause": ("paused", ("running", "queued")),
        "continue": ("queued", ("paused", "failed")),
        "cancel": ("cancelled", ("paused", "running", "queued")),
    }
    target, allowed = states[action]
    with jobs.connect() as db:
        marks = ",".join("?" for _ in allowed)
        r = sql(
            db,
            f"UPDATE historical_runs SET state=?,owner='',lease=0,changed=?,note=? WHERE id=? AND state IN ({marks})",
            (
                target,
                utc(),
                {
                    "pause": "暂停，保留完整情景",
                    "continue": "核对检查点后继续",
                    "cancel": "已取消",
                }[action],
                jid,
                *allowed,
            ),
        )
        if not r.rowcount:
            raise ValueError("任务状态已改变")
        jobs.audit(db, jid, "history-" + action, target)
    return {"id": jid, "state": target}


def claim():
    now = time.time()
    token = uuid4().hex
    with jobs.connect() as db:
        from .runtime_control import allowed
        if not allowed(db, "backtest", lock=True):
            return
        if sql(
            db,
            "SELECT 1 FROM historical_runs WHERE state='running' AND lease>=?",
            (now,),
        ).fetchone():
            return
        r = sql(
            db,
            """SELECT * FROM historical_runs WHERE state='queued' OR (state='running' AND lease<?)
                ORDER BY priority,created,id LIMIT 1""",
            (now,),
        ).fetchone()
        if not r:
            return
        stamp = utc()
        if sql(
            db,
            """UPDATE historical_runs SET state='running',started=coalesce(started,?),changed=?,owner=?,lease=?
           WHERE id=? AND (state='queued' OR (state='running' AND lease<?))""",
            (stamp, stamp, token, now + 180, r["id"], now),
        ).rowcount:
            jobs.audit(db, r["id"], "history-claim", token)
            return dict(r), token


def put(obj):
    blob = gzip.compress(encode(obj).encode(), compresslevel=3, mtime=0)
    seal = digest(blob)
    atomic(jobs.data_root() / "historical" / seal[:2] / (seal + ".gz"), blob)
    return seal


def get(seal):
    if len(seal) != 64 or any(k not in "0123456789abcdef" for k in seal):
        raise ValueError("无效证据编号")
    blob = (jobs.data_root() / "historical" / seal[:2] / (seal + ".gz")).read_bytes()
    if digest(blob) != seal:
        raise ValueError("历史证据已变动")
    return json.loads(gzip.decompress(blob))


def predict_cached(t, c, a, start, stop, plan, check):
    if not AI.intersection(c.strategies):
        return [], {}, ""
    key = digest(
        encode(
            [
                plan["dataset"],
                plan["code"],
                plan["calendar"],
                plan.get("manifest"),
                plan.get("environment"),
                plan.get("factor_engine"),
                c.seed,
                t.days[0],
                t.days[start],
                t.days[stop - 1],
                c.train,
                c.window,
                c.test,
                c.pool,
                c.symbol,
                c.step,
            ]
        ).encode()
    )
    index = jobs.data_root() / "historical" / "predictions" / key
    if index.exists():
        seal = index.read_text()
        record = get(seal)
        if record["key"] != key:
            raise ValueError("预测快照不匹配")
        return (
            record["folds"],
            {
                int(i): (k, np.array(mu), np.array(p))
                for i, (k, mu, p) in record["scores"].items()
            },
            seal,
        )
    folds, preds = forecast(t, c, a, start, stop, check)
    seal = put(
        dict(
            key=key,
            folds=folds,
            scores={
                str(i): [k, mu.tolist(), p.tolist()] for i, (k, mu, p) in preds.items()
            },
        )
    )
    atomic(index, seal.encode())
    return folds, preds, seal


def compute(row, points, check):
    plan = json.loads(row["plan"])
    c = Config(**json.loads(row["config"]))
    from .center_rights import historical
    historical(plan,c)
    if plan.get("environment") != environment() or plan["code"] != code_id() or plan["native"] != hasattr(
        NATIVE, "historical_match"
    ):
        raise ValueError("执行代码或原生核心改变，须创建新版本")
    if digest((row["config"] + encode(plan)).encode()) != row["fingerprint"]:
        raise ValueError("实验指纹不一致")
    check_holdout(plan)
    check("校验历史行情及成分归档")
    t = prepare(jobs.data_root(), plan, check)
    a = universe(t, c)
    start, end = bounds(t, c, a, plan)
    dates = t.days[start:end]
    meta = jobs.data_root() / "history" / plan["dataset"]
    index_file = meta / "SPX.csv"
    manifest = json.loads((meta / "manifest.json").read_text(encoding="utf8"))
    if checksum(index_file) != manifest["checksums"]["SPX.csv"]:
        raise ValueError("指数归档校验失败")
    spx = pd.read_csv(index_file, index_col="date").close.reindex(dates)
    if not np.isfinite(spx).all() or (spx <= 0).any():
        raise ValueError("指数参考缺失，禁止填充")
    check("训练、标签隔离及内部校准")
    folds, preds, pred_seal = predict_cached(t, c, a, start, end, plan, check)
    targets = signals(t, c, a, preds, start, end)
    causality = causal_check(t, c, start, end, targets, check) if c.mode == "audit" else None
    rows = {}
    for name in c.strategies:
        for scenario in ["base", *c.stress]:
            key = name + "/" + scenario
            if key in points:
                result = get(points[key])
                if result["key"] != key or result["fingerprint"] != row["fingerprint"]:
                    raise ValueError("检查点版本不匹配")
                item = result["item"]
            else:
                check(key + " · 历史撮合")
                acc = Account(t, c, name, scenario)

                def progress():
                    i = len(acc.daily)
                    if i:
                        check(
                            f"{key} · {dates[i - 1]} · 净值 {acc.daily[-1][0] / 100:.2f} · 回撤 {acc.drawdown:.2%}"
                        )
                    else:
                        check()

                acc.run(start, end, targets, progress)
                item = summarize(acc, dates, folds, check)
                if acc.audit:
                    item["ledger"] = []
                    item["trade_days"] = []
                    item["event_days"] = []
                    worst = 0
                    item["worst_day"] = None
                    for i in range(0, len(dates), 63):
                        check()
                        chunk = acc.log[i : i + 63]
                        for k, day in enumerate(chunk):
                            if day["events"]:
                                item["event_days"].append(i+k)
                            for event in day["events"]:
                                if event.get("realized", 0) < worst:
                                    item["worst_day"] = i + k
                                    worst = event["realized"]
                            if any(
                                e["status"] in {"FILLED", "PARTIALLY_FILLED"}
                                for e in day["events"]
                            ):
                                item["trade_days"].append(i + k)
                        item["ledger"].append(put(chunk))
                points[key] = put(
                    dict(key=key, fingerprint=row["fingerprint"], item=item)
                )
                check(key + " · 已核算", True)
            if scenario == "base":
                rows[name] = item | {"stress": {}}
            else:
                rows[name]["stress"][scenario] = item
    for rec in rows.values():
        if (
            rec["metrics"]["net_return"] > 0
            and rec["stress"].get("double", {}).get("net_return", 1) < 0
        ):
            rec["risks"].append("双倍成本转亏")
    report = dict(
        backtest_id=row["id"],
        experiment_id=row["id"],
        configuration_fingerprint=row["fingerprint"],
        config=c.model_dump(),
        plan=plan,
        actual=[dates[0], dates[-1]],
        days=dates,
        index_price_reference=(c.capital * spx / spx.iloc[0]).round(2).tolist(),
        counts=a[start:end].sum(axis=1).tolist(),
        stocks=int(a[start:end].any(axis=0).sum()),
        valid_bars=int(t.valid[start:end].sum()),
        folds=folds,
        predictions=pred_seal,
        causality=causality,
        stress_evidence_type="STRESS_TEST",
        strategies=rows,
    )
    if c.mode == "audit":
        def read_checked(seal):
            check()
            return get(seal)

        audit = verify_report(report, read_checked)
        for name, item in rows.items():
            item["independent"] = audit["strategies"][name]
            item["risks"].extend(item["independent"]["invalid_reasons"])
    report["validation"] = review(rows)
    if plan["code"] != code_id():
        raise ValueError("运行期间执行代码变更，禁止封存")
    check_holdout(plan)
    return report


def process():
    item = claim()
    if not item:
        return False
    row, token = item
    jid = row["id"]
    points = json.loads(row["checkpoints"])
    n = json.loads(row["plan"])["experiments"]
    begin = time.monotonic()
    deadline = begin + min(
        int(os.getenv("AFQ_HISTORY_MAX_SECONDS", "1800")),
        int(os.getenv("AFQ_MAX_SECONDS", "3600")),
    )
    poll = 0.0
    note = "初始化"
    peak = 0

    def update(state, seal="", feedback=""):
        with jobs.connect() as db:
            r = sql(
                db,
                """UPDATE historical_runs SET changed=?,note=?,state=?,progress=?,checkpoints=?,lease=?,seal=?
                WHERE id=? AND owner=? AND state='running' AND lease>?""",
                (
                    utc(),
                    note,
                    state,
                    100 if state == "done" else min(99, len(points) * 100 // n),
                    encode(points),
                    time.time() + 180,
                    seal,
                    jid,
                    token,
                    time.time(),
                ),
            )
            if not r.rowcount:
                raise InterruptedError
            if state == "done":
                sql(
                    db,
                    "INSERT INTO historical_evidence VALUES(?,?,?,?,?)",
                    (jid, row["fingerprint"], seal, utc(), feedback),
                )
            if state != "running":
                jobs.audit(db, jid, "history-" + state, note)

    def check(message="", force=False):
        nonlocal poll, note, peak
        now = time.monotonic()
        if message:
            note = message
        if now > deadline:
            raise TimeoutError("回测超时")
        if now < poll and not force:
            return
        # Bound heartbeat IO on long daily runs. Completed scenario checkpoints
        # still force an immediate flush and cancellation/ownership check.
        poll = now + 8.0
        peak = max(peak, resources.resident_mb() or 0)
        if (
            peak > int(os.getenv("AFQ_MAX_MEMORY_MB", "3072"))
            or resources.budget_free_bytes(jobs.data_root())
            < int(os.getenv("AFQ_MIN_FREE_MB", "512")) * 1048576
        ):
            raise ValueError("回测内存或磁盘预算不足")
        resources.worker_state(jobs.data_root())
        update("running")

    try:
        report = compute(row, points, check)
        check("封存回测证据", True)
        report["resources"] = dict(seconds=time.monotonic() - begin, peak_mb=peak)
        feedback = encode(
            dict(
                validation=report["validation"],
                factors=report["plan"]["factors"],
                predictions=report["predictions"],
                results={
                    k: {j: r[j] for j in ("risks", "metrics", "reasons", "costs")}
                    for k, r in report["strategies"].items()
                },
            )
        )
        note = "研究完成，未获模拟准入"
        update("done", put(report), feedback)
    except InterruptedError:
        pass
    except Exception as exc:
        traceback.print_exc()
        note = str(exc)[:200]
        try:
            update("failed")
        except InterruptedError:
            pass
    return True
