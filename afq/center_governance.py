"""Evidence-backed data quality, demand intake and independent recheck queue."""

from __future__ import annotations

import json
import os
import time
from .rooms import cached as lru_cache

import pandas as pd

from . import center_rights as policy, jobs, lake, vendors
from .data import digest, sessions, utc

RULES = "v5.1"
WEIGHTS = dict(
    completeness=20,
    accuracy=20,
    consistency=15,
    timeliness=15,
    continuity=10,
    authorization=10,
    traceability=5,
    version=5,
)
LIMITS = dict(factor=90, training=95, backtest=95, validation=95, paper=98, risk=98)
FIELDS = {
    "SIP,venue,spread": "realtime",
    "bid,ask,depth,trades": "realtime",
    "daily_pit_ohlcv": "bars",
    "industry,market_cap": "securities",
    "industry_pit,security_status": "securities",
    "macro_vintages": "macro",
    "minute_bars,venue": "bars",
    "text,published_at,received_at": "news",
    "trade_price,trade_size": "realtime",
    "yields,vintages": "macro",
}
LATEST = """SELECT p.* FROM center_parts p JOIN
(SELECT stream,max(revision) r FROM center_parts GROUP BY stream) x
ON p.stream=x.stream AND p.revision=x.r"""


def query(db, sql, params=()):
    return [dict(r) for r in jobs.sql(db, sql, params).fetchall()]


def link_snapshot(db, meta, consumer, target):
    """Propagate exact dependencies, never equate an index inventory with an execution feed."""
    parent = meta.get("snapshot")
    seen = set()
    while parent and parent not in seen:
        seen.add(parent)
        refs = query(
            db,
            "SELECT part_id FROM center_dependencies WHERE consumer='dataset' AND target=?",
            (parent,),
        )
        for row in refs:
            jobs.sql(
                db,
                "INSERT INTO center_dependencies VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (
                    row["part_id"],
                    consumer,
                    target,
                    meta["start"],
                    meta["end"],
                    json.dumps(meta["symbols"]),
                    utc(),
                ),
            )
        if refs:
            return
        if parent == meta.get("snapshot"):
            current = meta
        else:
            from .data import load

            current = load(jobs.data_root() / "snapshots" / parent / "manifest.json")
        lineage = current.get("dataset")
        parent = (current.get("feed") or {}).get("parent") or (
            lineage.get("parent") if isinstance(lineage, dict) else None
        )
        if parent:
            import re

            if not re.fullmatch("[0-9a-f]{20}", parent):
                raise ValueError("数据集父链无效")


def link_history(db, plan, target):
    m = lake.latest(db, "archive")
    if m and plan.get("dataset") == m.get("archive") and plan.get("requested"):
        jobs.sql(
            db,
            "INSERT INTO center_dependencies VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (m["id"], "backtest", target, *plan["requested"], "[]", utc()),
        )


def require_archive(sid, purposes):
    """Existing historical exports remain readable. Reuse requires fresh evidence."""
    with jobs.connect() as db:
        m = lake.latest(db, "archive")
    if not m or not sid or m.get("archive") != sid:
        raise ValueError("缺少已核验的归档分区版本")
    require_partition(m, purposes)


def require_partition(m, purposes):
    ok = integrity(m)
    if ok:
        with jobs.connect() as db:
            if jobs.sql(db, """SELECT 1 FROM center_incidents WHERE part_id=?
                       AND resolved IS NULL AND state='quarantine' LIMIT 1""", (m["id"],)).fetchone():
                raise ValueError("分区隔离复核中，禁止业务使用")
    for purpose in purposes:
        check = assess(m, purpose, ok)
        if not check["admitted"]:
            raise ValueError(
                "数据分区未通过业务准入 · "
                + purpose
                + " / "
                + check["grade"]
                + " / "
                + "、".join(check["veto"])
            )


def sources(db=None):
    ready = vendors.allowed()
    stats = {}
    if db is not None:
        stats = {
            r["provider"]: r
            for r in query(
                db,
                """SELECT provider,count(*) AS checked,
            sum(CASE WHEN state IN ('ok','done') THEN 1 ELSE 0 END) AS succeeded,
            sum(CASE WHEN state IN ('locked','quarantine','retry','quota') THEN 1 ELSE 0 END) AS failed,
            max(checked) AS last_check FROM center_tasks WHERE checked IS NOT NULL GROUP BY provider""",
            )
        }
    out = []
    for k in policy.CAPABILITIES:
        spec = policy.rights(k)
        spec["ready"] = (
            spec["collect"]
            and (k not in vendors.KEYS or k in ready)
            and (k != "bea" or bool(os.getenv("BEA_API_KEY")))
        )
        spec["health"] = stats.get(k)
        out.append(spec)

    def priority(spec):
        recent = spec["health"] or {}
        failures = recent.get("failed", 0)
        passed = recent.get("succeeded", 0)
        return (
            not spec["ready"],
            (failures + 1) / (passed + failures + 2),
            spec["provider"],
        )

    return sorted(out, key=priority)


def asset(m):
    op = m.get("op")
    return (
        {
            "bars": "bars",
            "stream": "realtime",
            "snapshot": "realtime",
            "assets": "securities",
            "volume": "volume",
            "actions": "actions",
            "quote": "realtime",
            "news": "news",
            "income": "fundamentals",
            "vintage": "macro",
        }.get(op)
        or {
            "archive": "bars",
            "halts": "actions",
            "directory": "securities",
            "fed": "news",
            "SPX": "environment",
            "VIX": "environment",
        }.get(m["stream"])
        or ("fundamentals" if m["provider"] == "sec" else "macro")
    )


def integrity(m):
    root = jobs.data_root() / "center"
    try:
        if not m.get("files"):
            return False
        for name in m["files"]:
            lake.partfile(root, m, name, True)
        if m["stream"] == "archive":
            if set(m.get("source_files", {})) != {
                "prices.parquet",
                "membership_intervals.parquet",
                "no_trade_days.csv",
                "recycled_tickers.csv",
            }:
                return False
            base = jobs.data_root() / "raw/history"
            if (base / m["raw_cache"]).resolve().parent != base.resolve():
                return False
            source = digest(json.dumps(m["source_files"], sort_keys=True).encode())
            start = m.get("requested_start", m["first"])
            return digest((source + start + "coverage-v3").encode()) == m[
                "sha"
            ] and all(
                lake.checksum(jobs.data_root() / "raw/history" / m["raw_cache"] / name) == sha
                for name, sha in m["source_files"].items()
            )
        return (
            len(m["sha"]) == 64
            and lake.checksum(root / "receipts" / m["sha"]) == m["sha"]
        )
    except (ValueError, KeyError, OSError):
        return False


def assess(m, purpose, verified, now=None):
    if purpose not in LIMITS:
        raise ValueError("未知业务用途")
    when = pd.Timestamp(now or utc())
    reasons = []
    try:
        if m["stream"] == "archive":
            policy.archive(purpose)
        else:
            policy.require([m["provider"]], purpose)
        authorized = True
    except ValueError:
        authorized = False
        reasons.append("用途未授权")
    n = m["rows"]
    expected = m.get("expected")
    coverage = (
        None
        if not expected or m.get("incomplete_page")
        else min(1, m.get("full", n) / expected)
    )
    comparisons = [
        c for c in m.get("comparisons", []) if c.get("comparable") and c["compared"]
    ]
    conflicts = sum(c["conflicts"] for c in comparisons)
    # Several overlapping references must never inflate the denominator.
    independent = max(
        (c["compared"] - c["conflicts"] for c in comparisons if c.get("independent")),
        default=0,
    )
    accuracy = min(1, independent / n) if n and independent else None
    consistency = (
        (0 if conflicts else min(1, max(c["compared"] for c in comparisons) / n))
        if comparisons and n
        else None
    )
    timing = None
    try:
        received, committed = map(pd.Timestamp, (m["received"], m["committed"]))
        if not received <= committed <= when:
            reasons.append("接收或入库时间越界")
        if asset(m) == "realtime":
            seconds = (when - pd.Timestamp(m["last"])).total_seconds()
            timing = int(0 <= seconds <= 30)
            if not timing:
                reasons.append("行情过期或时钟异常")
        elif m.get("published_at"):
            if pd.Timestamp(m["published_at"]) > received:
                reasons.append("发布时间晚于接收时间")
            timing = int(
                0
                <= (received - pd.Timestamp(m["published_at"])).total_seconds()
                <= 86400
            )
    except (TypeError, ValueError, KeyError):
        reasons.append("时点不可核实")
    if conflicts or m.get("unresolved_conflicts"):
        reasons.append("关键冲突")
    if m.get("identity_conflict"):
        reasons.append("证券身份变更待核验")
    if m.get("gaps_to_check") or m.get("gaps") or m.get("missing"):
        reasons.append("日线缺口待补采")
    if not verified or m["provider"] not in policy.CAPABILITIES:
        reasons.append("来源或摘要未确认")
    if (
        not n
        or m.get("rejected")
        or m.get("uncovered")
        or m.get("missing_symbols")
        or m.get("incomplete_page")
    ):
        reasons.append("存在缺失或异常记录")
    if asset(m) in {"bars", "realtime"} and not m.get("security_id"):
        reasons.append("证券身份待核验")
    if purpose in ("risk", "paper") and (
        asset(m) != "realtime" or not timing or not m.get("forward_eligible")
    ):
        reasons.append("无可用实时证据")
    for key, label in (
        ("duplicates", "重复记录"),
        ("invalid_volume", "成交量异常"),
        ("invalid_actions", "公司行为异常"),
        ("leakage", "未来数据"),
        ("invalid_price", "错误价格"),
        ("invalid_adjustment", "复权错误"),
        ("contaminated", "样本污染"),
    ):
        if m.get(key):
            reasons.append(label)
    measures = dict(
        completeness=coverage,
        accuracy=accuracy,
        consistency=consistency,
        timeliness=timing,
        continuity=None
        if coverage is None
        else int(coverage == 1 and not m.get("gaps_to_check")),
        authorization=int(authorized),
        traceability=int(verified),
        version=int(
            bool(
                m.get("id")
                and m.get("revision")
                and (m["revision"] == 1 or m.get("previous"))
            )
        ),
    )
    points = {
        k: round(v * WEIGHTS[k], 4) if v is not None else None
        for k, v in measures.items()
    }
    score = round(sum(x or 0 for x in points.values()), 4)
    grade = next(
        g
        for threshold, g in ((98, "A"), (95, "B"), (90, "C"), (80, "D"), (0, "E"))
        if score >= threshold
    )
    return dict(
        purpose=purpose,
        score=score,
        grade=grade,
        points=points,
        veto=reasons,
        minimum=LIMITS[purpose],
        admitted=not reasons and score >= LIMITS[purpose],
    )


def event(db, kind, reference, evidence):
    body = json.dumps(evidence, ensure_ascii=False, sort_keys=True, allow_nan=False)
    uid = digest(json.dumps([kind, reference, body]).encode())
    jobs.sql(
        db,
        "INSERT INTO center_evaluations VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
        (uid, utc(), kind, reference, body),
    )


def review(db, m):
    verified = integrity(m)
    result = dict(
        verified=verified,
        asset=asset(m),
        checks=[assess(m, k, verified) for k in LIMITS],
    )
    jobs.sql(
        db,
        "INSERT INTO center_reviews VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
        (m["id"], utc(), RULES, json.dumps(result, ensure_ascii=False)),
    )
    if m.get("op") == "assets" and m["provider"] == "alpaca" and verified:
        table = pd.read_parquet(lake.partfile(jobs.data_root() / "center", m))
        if (
            table.id.isna().any()
            or table.id.duplicated().any()
            or table.symbol.isna().any()
        ):
            raise ValueError("证券身份冲突")
        for item in table.to_dict("records"):
            jobs.sql(
                db,
                "INSERT INTO center_identities VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (
                    m["provider"],
                    str(item["id"]),
                    item["symbol"],
                    item.get("exchange") or "",
                    item["status"],
                    m["id"],
                    m["committed"],
                ),
            )
    return result


def demand(db, origin, kind, target, purpose, priority, evidence, available):
    uid = digest(
        json.dumps([origin, kind, target, purpose], ensure_ascii=False).encode()
    )
    options = [
        s["provider"]
        for s in available
        if kind in s["assets"] and s["ready"] and s["uses"][purpose]
    ]
    if origin == "factor":
        # ALFRED is the only integrated macro route that supplies historical vintages.
        fields = {
            "macro_vintages": {"alfred"},
            "yields,vintages": {"alfred"},
            "daily_pit_ohlcv": {"local"},
            "minute_bars,venue": {"alpaca"},
            "text,published_at,received_at": {"fed", "finnhub"},
            "trade_price,trade_size": {"alpaca"},
            "net_income,equity": {"sec"},
            "revenue_ttm,prior_revenue": {"sec"},
        }
        options = [p for p in options if p in fields.get(evidence["field"], ())]
    body = json.dumps(
        dict(evidence, candidates=options), ensure_ascii=False, sort_keys=True
    )
    state = "review" if options else "blocked"
    now = utc()
    jobs.sql(
        db,
        """INSERT INTO center_demands VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
        evidence=excluded.evidence,changed=excluded.changed,state=excluded.state,priority=excluded.priority
        WHERE center_demands.state<>excluded.state OR center_demands.evidence<>excluded.evidence
        OR center_demands.priority<>excluded.priority""",
        (uid, origin, kind, target, purpose, priority, state, body, now, now),
    )
    if not options:
        event(
            db,
            "development",
            uid,
            dict(origin=origin, asset=kind, reason="缺少符合用途的已配置来源"),
        )


def tick(db, force=False):
    """Collect unresolved needs, preserve prior failure evidence and bound the audit work."""
    available = sources(db)
    jobs.sql(
        db,
        """UPDATE center_demands SET state='resolved',changed=? WHERE origin='factor'
        AND state<>'resolved' AND EXISTS(SELECT 1 FROM factor_needs n
        WHERE n.sid||'/'||n.field=center_demands.target AND n.status IN ('READY','RESOLVED'))""",
        (utc(),),
    )
    for r in query(
        db, "SELECT * FROM factor_needs WHERE status NOT IN ('READY','RESOLVED')"
    ):
        demand(
            db,
            "factor",
            FIELDS.get(r["field"], "fundamentals"),
            r["sid"] + "/" + r["field"],
            "factor",
            2,
            r,
            available,
        )
    for r in query(
        db,
        "SELECT id,validation_id,strategy,task FROM profit_feedback WHERE center=? ORDER BY created DESC LIMIT 500",
        ("数据采集中心",),
    ):
        demand(db, "profit", "bars", r["id"], "validation", 3, r, available)
    for r in query(
        db,
        "SELECT * FROM sim_feedback WHERE destination=? ORDER BY seq DESC LIMIT 200",
        ("数据采集中心",),
    ):
        record = json.loads(r["payload"])
        if record.get("mode") != "replay":
            demand(
                db,
                "simulation",
                "realtime",
                f"{r['account']}/{r['seq']}",
                "risk",
                0,
                {
                    "kind": record["event"]["kind"],
                    "symbol": record["event"].get("symbol"),
                },
                available,
            )
    for r in query(
        db,
        "SELECT key_id,state,attempts,message FROM center_tasks WHERE state IN ('locked','quarantine') OR attempts>=3 LIMIT 100",
    ):
        event(
            db, "development", r["key_id"], dict(state=r["state"], message=r["message"])
        )
    # Promote an existing collection task only when its authorized route actually
    # supplies the requested fields. Never defeat backoff, quotas or operator pause.
    if any(
        s["provider"] == "alfred" and s["ready"] and s["uses"]["factor"]
        for s in available
    ):
        for r in query(
            db,
            "SELECT field FROM factor_needs WHERE field IN ('yields,vintages','macro_vintages') AND status NOT IN ('READY','RESOLVED')",
        ):
            keys = (
                ("DGS10", "T10Y2Y")
                if r["field"] == "yields,vintages"
                else ("GDP", "CPIAUCSL", "UNRATE", "PAYEMS")
            )
            for key in keys:
                jobs.sql(
                    db,
                    "UPDATE center_tasks SET priority=2 WHERE key_id=? AND priority>2 AND owner='' AND state='queued'",
                    ("alfred/" + key,),
                )
    # Audit previously unreviewed revisions first. Rotate through older files without
    # updating the original review or making a historical version disappear.
    targets = query(
        db,
        """SELECT p.manifest,r.part_id FROM ("""
        + LATEST
        + """) p
        LEFT JOIN center_reviews r ON r.part_id=p.id
        LEFT JOIN (SELECT reference,max(stamp) stamp FROM center_evaluations WHERE kind='integrity' GROUP BY reference) e ON e.reference=p.id
        WHERE e.stamp IS NULL OR e.stamp<? ORDER BY CASE WHEN r.part_id IS NULL THEN 0 ELSE 1 END,e.stamp,p.committed LIMIT 20""",
        ((pd.Timestamp(utc()) - pd.Timedelta(days=0 if force else 1)).isoformat(),),
    )
    for r in targets:
        m = json.loads(r["manifest"])
        ok = review(db, m)["verified"] if not r["part_id"] else integrity(m)
        from .center_recovery import observe
        observe(db, m, ok, recheck=True)
        event(
            db,
            "integrity",
            m["id"],
            dict(day=utc()[:10], verified=ok, stream=m["stream"]),
        )
        if not ok:
            event(
                db, "development", m["id"], dict(reason="摘要异常", stream=m["stream"])
            )
            jobs.sql(
                db,
                """UPDATE center_tasks SET due=?,state='queued' WHERE key_id=? AND owner=''
                AND state IN ('ok','done')""",
                (time.time(), m["stream"]),
            )
        if (
            not ok
            or m.get("gaps")
            or m.get("gaps_to_check")
            or m.get("missing_symbols")
            or m.get("missing")
            or m.get("duplicates")
            or m.get("invalid_volume")
            or m.get("invalid_actions")
            or m.get("rejected")
        ):
            demand(
                db,
                "audit",
                asset(m),
                m["id"],
                "risk" if asset(m) == "realtime" else "backtest",
                1 if asset(m) == "realtime" else 4,
                dict(
                    stream=m["stream"],
                    verified=ok,
                    missing=m.get("missing"),
                    gaps=m.get("gaps_to_check", [])[:30],
                ),
                available,
            )
        if not m["stream"].startswith(("live/", "push/", "quote/")):
            event(
                db,
                "independent_review_requested",
                m["id"],
                dict(rules=RULES, sha=m["sha"], verified=ok),
            )
    from .center_recovery import crosscheck
    crosscheck(db)


def gap_causes(group):
    """Partition the OHLCV shortfall without imputing unobserved membership."""
    frame = group[group.expected > 0]
    if frame.empty or not {"records", "observed", "ohlcv"} <= set(frame):
        return None
    if frame[["records", "observed", "ohlcv"]].isna().any().any():
        return None
    result = {}
    for key, values in (("absent", frame.expected - frame.records),
                        ("unpriced", frame.records - frame.observed),
                        ("incomplete", frame.observed - frame.ohlcv)):
        if (values < 0).any():
            return None
        gaps = values[values > 0]
        result[key] = dict(records=int(gaps.sum()), days=len(gaps),
                           first=gaps.index[0] if len(gaps) else None,
                           last=gaps.index[-1] if len(gaps) else None)
    return result


@lru_cache(maxsize=4)
def windows(root, sid, today, *, extended=False):
    from .backtest_data import catalog

    meta, counts, day, last = catalog(root)
    if meta["snapshot"] != sid or str(day) != today:
        raise ValueError("归档版本发生变化")
    start = pd.Timestamp(today) - pd.DateOffset(years=50)
    dates = sessions(start, pd.Timestamp(today) - pd.Timedelta(days=1)).index.strftime(
        "%Y-%m-%d"
    )
    out = []
    periods = [1, 5, 10, 20, 30, 50] if not extended else [-1, -5, -20, -60, 1, 3, 5, 10, 20, 30, 50]
    for years in periods:
        first = dates[max(years,-len(dates))] if years < 0 and len(dates) else str(start.date()) if years < 0 else str((pd.Timestamp(today) - pd.DateOffset(years=years)).date())
        group = counts.reindex(dates[dates >= first])
        complete = (group.expected > 0) & (group.ohlcv == group.expected)
        known = group.expected > 0
        missing = known & ~complete
        streak = missing.astype(int).groupby((~missing).cumsum()).sum()
        out.append(
            dict(
                years=years if years > 0 else None,
                period=f"{years} 年" if years > 0 else f"{-years} 个交易日",
                due=group.index[-1] if len(group) else None,
                lag=int(len(group)-1-complete.to_numpy().nonzero()[0][-1]) if complete.any() else None,
                gap_intervals=int((streak > 0).sum()),
                longest_gap=int(streak.max()) if len(streak) else None,
                missing_securities=None,
                gap_causes=gap_causes(group),
                first=first,
                last_complete=group.index[complete][-1] if complete.any() else None,
                dataset=sid,
                through=dates[-1] if len(dates) else None,
                days=len(group),
                observed_days=int((known & (group.records>0)).sum()) if "records" in group else None,
                complete=int(complete.sum()),
                unknown_days=int((group.expected.isna() | (group.expected <= 0)).sum()),
                expected=int(group.expected.sum()),
                records=int(group.loc[known, "records"].sum()) if "records" in group else None,
                priced=int(group.loc[known, "observed"].sum()) if "observed" in group else None,
                latest=group.index[complete][-1] if complete.any() else None,
                observed=int(group.loc[known, "ohlcv"].sum()),
                scope="历史指数成分 · 非全市场",
            )
        )
    return out


def dashboard(db, purpose):
    from .center import dates

    rows = query(
        db,
        """SELECT p.manifest,r.checked,r.result,
        (SELECT e.evidence FROM center_evaluations e WHERE e.kind='integrity' AND e.reference=p.id ORDER BY e.stamp DESC LIMIT 1) last_check
        FROM ("""
        + LATEST
        + """) p LEFT JOIN center_reviews r ON r.part_id=p.id
        ORDER BY CASE WHEN p.stream='archive' THEN 0 ELSE 1 END,p.committed DESC LIMIT 100""",
    )
    scores = []
    history = []
    for row in rows:
        m = json.loads(row["manifest"])
        verified = json.loads(row["last_check"] or row["result"] or "{}").get(
            "verified", False
        )
        scores.append(
            dict(
                stream=m["stream"],
                id=m["id"],
                asset=asset(m),
                rows=m["rows"],
                checked=row["checked"],
                **assess(m, purpose, verified),
            )
        )
        if m["stream"] == "archive":
            try:
                history = windows(jobs.data_root(), m["archive"], str(dates()[1]))
            except (OSError, KeyError, ValueError):
                pass
    demands = query(
        db,
        "SELECT * FROM center_demands WHERE state<>'resolved' ORDER BY priority,changed DESC LIMIT 100",
    )
    events = query(db, "SELECT * FROM center_evaluations ORDER BY stamp DESC LIMIT 50")
    for row in demands + events:
        row["evidence"] = json.loads(row["evidence"])
    return dict(
        rules=RULES,
        purposes=LIMITS,
        weights=WEIGHTS,
        scores=scores,
        sources=sources(db),
        windows=history,
        demands=demands,
        events=events,
        counts=query(
            db,
            "SELECT origin,priority,state,count(*) n FROM center_demands WHERE state<>'resolved' GROUP BY origin,priority,state",
        ),
        independent_pass=False,
    )
