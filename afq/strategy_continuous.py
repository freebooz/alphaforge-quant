"""Crash-safe continuous portfolios, segregated from executable simulation accounts."""

import json
import math
import re
import time
import traceback

import pandas as pd

from . import (
    center_rights,
    data,
    feeds,
    jobs,
    opex,
    runtime_control,
    strategy_jobs as queue,
)
from . import (
    strategy_data,
    strategy_evolution as evolution,
    strategy_managed,
    strategy_review,
)
from .jobs import sql
from .policy import CAPITAL
from .strategy_engine import apportion
from .strategy_rules import Plan, Rule, VERSION, encode

PURPOSES = ("training", "factor", "validation", "backtest")
MODES = ("rehearsal", "observe")


def sha(value):
    return data.digest(encode(value).encode())


def sources(cfg):
    if cfg.get("engine") != VERSION or not cfg.get("source"):
        raise ValueError("需要当前引擎登记的封存研究")
    for name, expected in cfg["source"].items():
        if (
            not re.fullmatch(r"[a-z0-9_]+\.py", name)
            or data.digest(
                (jobs.BASE / "afq" / name).read_bytes().replace(b"\r\n", b"\n")
            )
            != expected
        ):
            raise ValueError("源程序与研究登记不匹配，需要重新验证")


def rights(meta, mode):
    center_rights.snapshot(
        meta, *PURPOSES, *(("paper", "risk") if mode == "observe" else ())
    )


def register(db, jid, mode):
    if mode not in MODES:
        raise ValueError("未知运行类型")
    queue.lock(db)
    old = sql(
        db, "SELECT id FROM strategy_mandates WHERE study=? AND mode=?", (jid, mode)
    ).fetchone()
    if old:
        return old["id"]
    report = queue.read_report(db, jid)
    cfg = report["config"]
    sources(cfg)
    rights(report["meta"], mode)
    if mode == "observe":
        auto = sql(db, "SELECT enabled,body FROM automation WHERE id=1").fetchone()
        if (
            not auto
            or not auto["enabled"]
            or json.loads(auto["body"])["snapshot"] != report["meta"]["snapshot"]
        ):
            raise ValueError("需与当前自动日线源快照完全一致")
        if pd.Timestamp(data.utc()) >= feeds.clock(report["meta"]["end"])[1]:
            raise ValueError("须在首个观察日开盘前登记")
    if sql(
        db,
        """SELECT 1 FROM strategy_mandates WHERE mode=? AND
           (enabled=1 OR (mode='observe' AND id IN (SELECT id FROM strategy_books WHERE seq>0)))
           AND id NOT IN (SELECT id FROM strategy_books WHERE note='历史演练完成')""",
        (mode,),
    ).fetchone():
        raise ValueError("同类组合已在运行，不能重复占用研究预算")
    stamp = data.utc()
    row = sql(db, "SELECT seal FROM strategy_evidence WHERE id=?", (jid,)).fetchone()
    uid = sha([jid, mode, row["seal"], stamp])[:32]
    sql(
        db,
        "INSERT INTO strategy_mandates VALUES(?,?,?,?,?,1,1)",
        (uid, jid, mode, stamp, row["seal"]),
    )
    jobs.audit(db, uid, "portfolio-register", mode)
    return uid


def control(db, uid, revision, enabled):
    queue.lock(db)
    row = sql(db, "SELECT * FROM strategy_mandates WHERE id=?", (uid,)).fetchone()
    if not row or row["revision"] != revision or bool(row["enabled"]) == enabled:
        raise ValueError("运行版本已变化")
    if enabled:
        if sql(
            db,
            "SELECT 1 FROM strategy_mandates WHERE mode=? AND enabled=1 AND id NOT IN (SELECT id FROM strategy_books WHERE note='历史演练完成')",
            (row["mode"],),
        ).fetchone():
            raise ValueError("已有同类组合运行")
        rights(queue.read_report(db, row["study"])["meta"], row["mode"])
    sql(
        db,
        "UPDATE strategy_mandates SET enabled=?,revision=revision+1 WHERE id=?",
        (int(enabled), uid),
    )
    jobs.audit(
        db,
        uid,
        "portfolio-control",
        "允许新增" if enabled else "停止新增，保留退出管理",
    )


def spec(report, key, jid):
    row = report["results"][key]
    if Rule(**row["rule"]).key() != row["id"]:
        raise ValueError("策略指纹不符")
    return dict(id=row["id"], rule=row["rule"], blend=key == "blend", study=jid)


def contest(state, report, jid, begin, registered):
    candidate = spec(report, "challenger", jid)
    if (
        candidate["id"] != report["selected"]
        or candidate["id"] == state["active"]["id"]
    ):
        raise ValueError("候选选择证据不一致")
    row = report["results"]["challenger"]
    comparator = report["comparator"]
    if state["active"]["blend"]:
        comparator = "blend"
    base = report["results"][comparator]
    same_base = base["id"] == state["active"]["id"]
    for key in ("challenger", comparator):
        for phase in ("validation", "shadow"):
            strategy_review.trace(queue.folder(jid), report, key, phase)
    history = bool(
        row["validation_result"]["research_passed"]
        and report["improvement"]
        and report["expenses"]["complete"]
        and "executions" in row["shadow"]["simulation"]
    )
    if history and comparator != report["comparator"]:
        from .research import bootstrap

        history = all(
            row[k]["metrics"]["net_return"] - base[k]["metrics"]["net_return"]
            >= evolution.MIN_GAIN
            and row[k]["metrics"]["max_drawdown"] <= base[k]["metrics"]["max_drawdown"]
            and bootstrap(
                row[k]["nav"],
                base[k]["nav"],
                reps=5000,
                alpha=0.05 / max(1, report["attempts"]),
            )["low"]
            > 0
            for k in ("validation", "shadow")
        )
    if state["mode"] == "observe" and (
        not history or not same_base or candidate["id"] in state["excluded"]
    ):
        evolution.reject(state, candidate["id"])
        return dict(
            event="rejected",
            version=candidate["id"],
            reason="历史验证、模拟回放、费用或去重未通过",
            blockers=row["validation_result"]["blockers"],
        )
    state["pair"] = dict(
        candidate=candidate,
        base=state["active"],
        admitted=history,
        base_verified=same_base,
        registered=registered,
        start=begin,
        attempts=report["attempts"],
        left=[],
        right=[],
    )
    return dict(
        event="observing" if state["mode"] == "observe" else "diagnostic",
        version=candidate["id"],
        reason="冻结同期对照"
        if state["mode"] == "observe"
        else "历史对照仅用于诊断，不能晋级",
    )


def initial(m, report):
    mode = m["mode"]
    jid = m["study"]
    shadow = report["windows"]["shadow"]
    state = dict(
        mode=mode,
        active=spec(report, "blend", jid),
        backup=None,
        health="normal",
        weights=apportion(10000, report["blend_weights"]),
        series={},
        history=[],
        books={},
        sessions=0,
        snapshot=report["meta"]["snapshot"],
        day=report["meta"]["end"] if mode == "observe" else "",
        start=0,
        auto=mode == "observe",
        failures=0,
        weak=0,
        excluded=[],
        pair=None,
        last_research=0,
        next_research=60,
        windows={},
        request=None,
        reason="等待首个交易日",
        shadow_start=shadow[0],
        shadow_end=shadow[-1],
        events=[],
    )
    return state


def digest_record(uid, seq, prev, body, checkpoint):
    return sha([uid, seq, prev, data.digest(body.encode()), checkpoint])


def verified(row):
    if (
        digest_record(
            row["portfolio"],
            row["seq"],
            row["previous"],
            row["body"],
            row["checkpoint"],
        )
        != row["seal"]
    ):
        raise ValueError("每日组合记录摘要不符")
    day = json.loads(row["body"])
    if day["day"] != row["day"]:
        raise ValueError("组合日期不一致")
    return day


def restore(db, m, book):
    if not book or not book["seq"]:
        return None
    last = sql(
        db,
        "SELECT * FROM strategy_sessions WHERE portfolio=? AND seq=?",
        (m["id"], book["seq"]),
    ).fetchone()
    if (
        not last
        or last["seal"] != book["head"]
        or data.digest(book["state"].encode()) != last["checkpoint"]
    ):
        raise ValueError("组合检查点损坏，禁止继续运行")
    state = json.loads(book["state"])
    rec = verified(last)
    if (
        rec["day"] != state["day"]
        or state["sessions"] != book["seq"]
        or state["mode"] != m["mode"]
    ):
        raise ValueError("检查点与登记不匹配")
    return state


def next_input(db, state):
    if state["mode"] == "rehearsal":
        return state["snapshot"]
    auto = sql(db, "SELECT enabled,body FROM automation WHERE id=1").fetchone()
    if not auto or not auto["enabled"]:
        return None
    sid = json.loads(auto["body"])["snapshot"]
    if sid == state["snapshot"]:
        return None
    if not re.fullmatch("[a-f0-9]{20}", sid):
        raise ValueError("无效行情编号")
    return sid


def proof(meta, state, stamp):
    close, opened, _ = feeds.clock(meta["end"])
    if not feeds.timely(meta, state["snapshot"], pd.Timestamp(stamp), close, opened):
        raise ValueError("缺少及时登记的连续日线或已过次日开盘，禁止补记前瞻")
    if (
        feeds.clock(state["day"])[2] != meta["end"]
        or meta["feed"]["source"] not in center_rights.CAPABILITIES
    ):
        raise ValueError("交易日不连续或来源不明")
    return opened


def load_day(m, state, report, sid):
    online = m["mode"] == "observe"
    meta = data.load(jobs.data_root() / "snapshots" / sid / "manifest.json")
    rights(meta, m["mode"])
    if online:
        proof(meta, state, data.utc())
        past, _ = data.reopen(jobs.data_root(), state["snapshot"])
        raw, _ = data.reopen(jobs.data_root(), sid)
        feed = meta["feed"]
        with jobs.connect() as db:
            row = sql(
                db,
                """SELECT payload FROM feed_candidates WHERE stream_id=? AND day=?
                AND lane='timely' AND sha256=?""",
                (feed["stream_id"], meta["end"], feed["sha256"]),
            ).fetchone()
        if not row:
            raise ValueError("缺少日线原始回执")
        batch = feeds.decode(row["payload"].encode("utf8"), meta["end"], past)
        expected = data.validate(pd.concat([past, batch], ignore_index=True))
        try:
            pd.testing.assert_frame_equal(
                expected, raw, check_exact=True, check_like=True, check_dtype=False
            )
        except AssertionError as exc:
            raise ValueError("历史行情或当日回执已被改写") from exc
    elif meta["sha256"] != report["config"]["sha"]:
        raise ValueError("演练行情与封存证据不一致")
    cfg = dict(report["config"]["plan"], snapshot=sid)
    deadline = time.monotonic() + min(300, cfg["seconds"])

    def check(_):
        if time.monotonic() > deadline:
            raise TimeoutError("组合时点训练超时")

    d = strategy_data.prepare(jobs.data_root(), Plan(**cfg), check, latest=online)
    if d.symbols != report["meta"]["axis"][:-1] or d.factors != report["factors"]:
        raise ValueError("股票池或因子版本已变化")
    if not online and (
        d.days[d.windows["shadow"][0] :] != report["windows"]["shadow"]
        or d.cards[-1]["id"] != report["models"][-1]["id"]
    ):
        raise ValueError("历史演练模型、设备或交易日未能重现")
    return d


def auto_research(db, m, state, report, day):
    request = state["request"]
    if request:
        r = sql(db, "SELECT state FROM strategy_runs WHERE id=?", (request,)).fetchone()
        if r and r["state"] in ("running", "queued", "paused"):
            return
        state["request"] = None
        if not r or r["state"] != "done":
            state["failures"] += 1
            state["next_research"] = state["sessions"] + 60
            day["actions"].append(
                dict(event="failed", reason="研究未完成，保留在用版本")
            )
            return
        research = queue.read_report(db, request)
        sources(research["config"])
        rights(research["meta"], state["mode"])
        prereg = research["config"].get("evolution") or {}
        if (
            prereg.get("incumbent") != state["active"]["id"]
            or state.get("switch")
            or research["meta"]["end"] >= state["day"]
        ):
            day["actions"].append(
                dict(event="expired", reason="研究登记已过期，保留在用版本")
            )
            return
        day["actions"].append(
            contest(
                state,
                research,
                request,
                state["start"] + state["sessions"],
                state["day"],
            )
        )
        return
    proposal = evolution.proposal(state)
    if not proposal or not m["enabled"]:
        return
    cfg = dict(
        report["config"]["plan"],
        snapshot=state["snapshot"],
        objective=proposal["objective"],
        retry_once=False,
        champions=[],
        seed=(report["config"]["plan"]["seed"] + state["sessions"]) % (2**31),
    )
    if proposal["objective"] == "low_turnover":
        cfg["method"] = "bayesian"
    if sql(
        db, "SELECT 1 FROM strategy_runs WHERE state IN ('running','queued','paused')"
    ).fetchone():
        return
    try:
        jid = queue.submit(db, Plan(**cfg), True, evolution=proposal)
    except ValueError as exc:
        state["next_research"] = state["sessions"] + 20
        day["actions"].append(dict(event="deferred", reason=str(exc)))
        return
    state.update(request=jid, last_research=state["sessions"])
    day["actions"].append(
        dict(event="research", study=jid, reason=proposal["hypothesis"])
    )


def verify_switch(db, target):
    """Reopen the target after liquidation. A failed check rolls back the entire daily write."""
    study = target["study"]
    report = queue.read_report(db, study)
    sources(report["config"])
    rights(report["meta"], "observe")
    key = "blend" if target["blend"] else "challenger"
    if spec(report, key, study) != target or (
        key == "challenger"
        and (
            report["selected"] != target["id"]
            or not report["improvement"]
            or not report["expenses"]["complete"]
            or not report["results"][key]["validation_result"]["research_passed"]
        )
    ):
        raise ValueError("切换目标与已核验的历史研究不符")
    for phase in ("validation", "shadow"):
        strategy_review.trace(queue.folder(study), report, key, phase)


def commit(m, state, report, d, i, prev, events):
    uid = m["id"]
    online = state["mode"] == "observe"
    due = (
        feeds.clock(d.days[i])[2]
        if online
        else d.days[i + 1]
        if i + 1 < len(d.days)
        else None
    )
    state["paused"] = not m["enabled"]
    rec = strategy_managed.step(state, d, i, due)
    stamp = data.utc()
    if online:
        proof(d.meta, state, stamp)
    rec.update(
        prospective=online,
        stamp=stamp,
        signal_time=stamp if online else d.clock[i],
        device=d.backend,
        inputs=[
            {k: x if math.isfinite(x) else None for k, x in r.items()}
            for r in d.rows[i]
        ],
        markets=[
            dict(
                symbol=s,
                opening=d.arrays["open"][i][j],
                close=d.arrays["close"][i][j],
                split=int(d.arrays["split"][i][j]),
                dividend=float(d.arrays["dividend"][i][j]),
            )
            for j, s in enumerate(d.symbols)
        ],
        model_card=next(c for c in d.cards if c["id"] == d.model[i]),
    )
    state["sessions"] += 1
    seq = state["sessions"]
    state.update(day=d.days[i], snapshot=d.meta["snapshot"])
    with jobs.connect() as db:
        if not runtime_control.allowed(db, "strategy", lock=True):
            return None
        queue.lock(db)
        if (
            sql(
                db, "SELECT revision FROM strategy_mandates WHERE id=?", (uid,)
            ).fetchone()["revision"]
            != m["revision"]
        ):
            return None
        book = sql(db, "SELECT * FROM strategy_books WHERE id=?", (uid,)).fetchone()
        if (book["head"] if book else m["seed"]) != prev:
            return None
        if sql(db, "SELECT frozen FROM paper_stop WHERE id=1").fetchone()["frozen"]:
            raise ValueError("全局风控冻结")
        queue.check_factors(db)
        rights(d.meta, m["mode"])
        incumbent = state["active"]["id"]
        evolution.transition(
            state, rec, lambda first, last: opex.coverage(db, first, last)
        )
        if state["active"]["id"] != incumbent:
            if not online:
                raise ValueError("演练禁止晋级或回退")
            verify_switch(db, state["active"])
        rec["actions"][:0] = events
        if online and not state["paused"]:
            auto_research(db, m, state, report, rec)
        if online:
            auto = sql(db, "SELECT enabled,body FROM automation WHERE id=1").fetchone()
            if (
                not auto
                or not auto["enabled"]
                or json.loads(auto["body"])["snapshot"] != state["snapshot"]
            ):
                raise ValueError("日线登记已变化，请重新核验")
            if pd.Timestamp(data.utc()) >= feeds.clock(rec["day"])[1]:
                raise ValueError("盘前检查未及时完成")
        state["events"] = (
            state["events"] + [dict(a, day=rec["day"]) for a in rec["actions"]]
        )[-40:]
        body = encode(rec)
        snapshot = encode(state)
        checkpoint = data.digest(snapshot.encode())
        seal = digest_record(uid, seq, prev, body, checkpoint)
        sql(
            db,
            "INSERT INTO strategy_sessions VALUES(?,?,?,?,?,?,?)",
            (uid, seq, state["day"], prev, seal, checkpoint, body),
        )
        note = "历史演练完成" if not due else "等待新增日线" if online else "历史演练中"
        sql(
            db,
            """INSERT INTO strategy_books VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            seq=excluded.seq,head=excluded.head,state=excluded.state,note=excluded.note,changed=excluded.changed""",
            (uid, seq, seal, snapshot, note, stamp),
        )
    return seal


def run(uid, limit=32):
    with jobs.connect() as db:
        m = dict(
            sql(db, "SELECT * FROM strategy_mandates WHERE id=?", (uid,)).fetchone()
        )
        if sha([m["study"], m["mode"], m["seed"], m["created"]])[:32] != uid:
            raise ValueError("组合登记摘要不符")
        book = sql(db, "SELECT * FROM strategy_books WHERE id=?", (uid,)).fetchone()
        state = restore(db, m, book)
        if (not m["enabled"] and (m["mode"] == "rehearsal" or not state)) or (
            state and m["mode"] == "rehearsal" and state["day"] == state["shadow_end"]
        ):
            return 0
        if (
            not runtime_control.allowed(db, "strategy")
            or sql(db, "SELECT frozen FROM paper_stop WHERE id=1").fetchone()["frozen"]
        ):
            return 0
        report = queue.read_report(db, m["study"])
        if sha(report) != m["seed"]:
            raise ValueError("初始研究签章不一致")
        state = state or initial(m, report)
        sid = next_input(db, state)
        if not sid:
            return 0
        sources(report["config"])
        prev = book["head"] if book else m["seed"]
    d = load_day(m, state, report, sid)
    first = (
        d.windows["shadow"][0] + state["sessions"]
        if m["mode"] == "rehearsal"
        else len(d.days) - 1
    )
    events = []
    if not state["sessions"]:
        state["start"] = first
        events = [
            contest(state, report, m["study"], first, state["day"] or d.days[first - 1])
        ]
    count = 0
    for i in range(first, min(first + limit, len(d.days))):
        seal = commit(m, state, report, d, i, prev, events)
        if not seal:
            break
        prev = seal
        events = []
        count += 1
    return count


def poll():
    with jobs.connect() as db:
        rows = list(
            sql(
                db,
                """SELECT m.id FROM strategy_mandates m LEFT JOIN strategy_books b ON m.id=b.id
            WHERE (m.enabled=1 OR (m.mode='observe' AND b.seq>0)) AND COALESCE(b.note,'')<>'历史演练完成'
            ORDER BY m.mode,m.created""",
            )
        )
    for r in rows:
        try:
            run(r["id"])
        except Exception as exc:
            traceback.print_exc()
            with jobs.connect() as db:
                note = "组合暂停 · " + str(exc)[:180]
                sql(
                    db,
                    """INSERT INTO strategy_books SELECT id,0,seed,'{}',?,? FROM strategy_mandates WHERE id=?
                    ON CONFLICT(id) DO UPDATE SET note=excluded.note,changed=excluded.changed""",
                    (note, data.utc(), r["id"]),
                )


def overview(db):
    result = []
    for row in sql(db, "SELECT * FROM strategy_mandates ORDER BY created DESC"):
        m = dict(row)
        book = sql(db, "SELECT * FROM strategy_books WHERE id=?", (m["id"],)).fetchone()
        state = restore(db, m, book)
        item = dict(
            m,
            note=book["note"] if book else "等待首次运行",
            sessions=book["seq"] if book else 0,
        )
        if state:
            item.update(
                {
                    k: state[k]
                    for k in (
                        "active",
                        "backup",
                        "day",
                        "snapshot",
                        "health",
                        "reason",
                        "events",
                        "failures",
                        "request",
                        "next_research",
                    )
                }
            )
            pair = state["pair"] or {}
            item["pair_days"] = (
                len(pair.get("left", [])) if m["mode"] == "observe" else 0
            )
            item["candidate"] = pair.get("candidate")
            item["comparison"] = pair.get("outcome")
            item["pending_version"] = (state.get("switch") or {}).get("target")
        result.append(item)
    return result


def detail(db, uid, seq=None):
    m = sql(db, "SELECT * FROM strategy_mandates WHERE id=?", (uid,)).fetchone()
    if not m:
        raise ValueError("未知组合")
    book = sql(db, "SELECT * FROM strategy_books WHERE id=?", (uid,)).fetchone()
    if not restore(db, m, book):
        raise ValueError("尚无日结记录")
    prev = m["seed"]
    selected = None
    curve = []
    for row in sql(
        db,
        "SELECT * FROM strategy_sessions WHERE portfolio=? AND seq<=? ORDER BY seq",
        (uid, book["seq"]),
    ):
        if row["previous"] != prev or row["seq"] != len(curve) + 1:
            raise ValueError("组合证据链中断")
        rec = verified(row)
        prev = row["seal"]
        if row["seq"] == (seq if seq is not None else book["seq"]):
            selected = rec
        curve.append(
            dict(day=row["day"], nav=rec["managed"]["nav"], fees=rec["managed"]["fees"])
        )
    if not selected or prev != book["head"]:
        raise ValueError("组合证据与检查点不符")
    return dict(record=selected, curve=curve, initial=CAPITAL, head=prev)
