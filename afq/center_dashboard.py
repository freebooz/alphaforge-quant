"""Read-only data-center projections, keyed by committed partitions and UTC observation time."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from .rooms import cached as lru_cache

import pandas as pd

from . import center, equity_archive, jobs, lake, vendors
from . import center_governance as gov, center_metrics as metrics
from .center_governance import query
from .data import utc
from .jobs import sql
from .sim_engine import TTL, is_open


def one(db, statement, args=()):
    return dict(sql(db, statement, args).fetchone())


def fraction(a, b):
    return round(a / b, 8) if b and a is not None else None


def supply_checks(cfg):
    """Expose only missing capabilities, never credentials or operator evidence."""
    import os
    from .center_rights import rights, REQUIRED, archive_download

    purposes = ("factor", "training", "backtest", "validation")
    checks = []
    for name in ("local", "yahoo", "lean", "alpaca", "massive", "twelve"):
        spec = rights(name)
        needs = ["local", "retention", *purposes]
        if name in vendors.KEYS:
            needs.extend(sorted(REQUIRED))
        if name == "alpaca":
            needs.extend(("paper", "risk"))
        missing = [k for k in dict.fromkeys(needs) if not spec["uses"].get(k)]
        checks.append(dict(provider=name, missing=missing, expires=spec["expires"],
                           registered=bool(spec["evidence"]), collect=spec["collect"],
                           connected_source=name in vendors.allowed()))
    realtime = []
    if not cfg.get("enabled"):
        realtime.append("采集已暂停")
    if os.getenv("AFQ_PUSH") != "1":
        realtime.append("未开启实时订阅")
    if "alpaca" not in vendors.allowed():
        realtime.append("Alpaca 来源、凭据或采集授权未就绪")
    return dict(sources=checks, push_blockers=realtime, archive_download=archive_download(),
                repair_sources=sorted(vendors.allowed() & {"alpaca", "massive", "twelve"}))


def realtime(db, cfg, now):
    from .sim_runtime import coverage

    plan = coverage(db, cfg, include_exposure=True)
    state = metrics.feed_state(db, "iex")
    selected = set(plan["selected"])
    targets = selected | set(plan["uncovered"])
    held = set(plan["positions"])
    orders = set(plan.get("orders", []))
    regular = bool(is_open(now))
    active = plan["enabled"] and bool(selected)
    heartbeat = now - state["stamp"] if state else None
    connected = bool(active and state.get("connected") and 0 <= heartbeat <= 15000)
    ack = set(state.get("confirmed", [])) & selected if connected else set()
    seen, fresh = set(), set()
    halted = set(state.get("halted", [])) & targets if connected else set()
    for symbol, v in state.get("symbols", {}).items():
        if symbol not in selected or not connected or symbol in halted:
            continue
        if 0 <= now - v["received"] <= 60000:
            seen.add(symbol)
        age = now - min(v.get("q", 0), v.get("t", 0))
        if (regular and symbol in ack and symbol in seen and symbol not in halted
                and v.get("q") and v.get("t") and max(v["q"], v["t"]) <= now
                and 0 <= age <= TTL):
            fresh.add(symbol)
    sent = set(state["sent"]) & selected if connected and state.get("sent") is not None else None
    names = {}
    try:
        directory = lake.latest(db, "directory")
        if directory:
            names = _symbol_names(jobs.data_root(), directory["id"], directory["files"]["data"])
    except (KeyError, TypeError, ValueError, OSError):
        pass
    rows = []
    stale = []
    for symbol in sorted(targets, key=lambda s: (s not in (held | orders) - fresh, s not in held, s)):
        v = state.get("symbols", {}).get(symbol, {}) if connected else {}
        stamp = min(v.get("q", 0), v.get("t", 0))
        age = now - stamp if stamp else None
        if regular and age is not None and age > TTL:
            stale.append(symbol)
        reason = (
            "未启用或未授权" if not plan["enabled"] else "未计划" if symbol not in selected
            else "非正常交易时段" if not regular else "连接中断" if not connected
            else "停牌" if symbol in halted else "未确认" if symbol not in ack
            else "行情过期" if symbol in stale else "未接收" if symbol not in seen
            else "缺少双边报价" if not v.get("q") else "缺少成交" if not v.get("t")
            else "有效" if symbol in fresh else "时钟异常"
        )
        rows.append(dict(symbol=symbol,name=names.get(symbol), reasons=plan.get("reasons", {}).get(symbol, []),
                         planned=symbol in selected, sent=symbol in sent if sent is not None else None,
                         confirmed=symbol in ack, received=symbol in seen, age_ms=age, status=reason,
                         exposed=symbol in held or symbol in orders, valid=symbol in fresh,
                         **{k:v.get(k) for k in ("q","t","trade","ask","bid","delay","write_ms","committed")},
                         received_at=v.get("received")))
    measured = regular and active and connected
    observed = measured and bool(seen)
    samples = [
        [x for at, x in state.get(k, []) if 0 <= now - at <= 60000 and x >= 0]
        for k in ("latencies", "commits", "end_to_end")
    ]
    latency, commit, end_to_end = map(metrics.percentiles, samples)
    last = state.get("last")
    silence = now - (last or state.get("started", now))
    if not plan["enabled"]:
        status = "未启用或未授权"
    elif not selected:
        status = "无订阅目标"
    elif not regular:
        status = "非正常交易时段"
    elif not state:
        status = "等待连接"
    elif not connected:
        status = "连接中断"
    elif silence > 30000:
        status = "行情超时"
    elif ack != selected:
        status = "订阅待确认"
    elif latency and latency[1] > 1000:
        status = "行情延迟"
    elif targets - halted - fresh:
        status = "覆盖不足"
    else:
        status = "正常" if fresh else "停牌"
    alert = status in ("连接中断", "行情超时", "行情延迟", "覆盖不足", "订阅待确认")
    today = state.get("day") == utc()[:10]
    return dict(
        feed="IEX · 部分市场",
        regular=regular,
        status=status,
        connected=connected,
        enabled=plan["enabled"],
        alert=alert,
        target=len(targets),
        limit=plan["limit"],
        selected=len(selected),
        sent=len(sent) if sent is not None else None,
        confirmed=len(ack),
        confirmed_ratio=fraction(len(ack),len(selected)) if connected else None,
        receive_ratio=fraction(len(ack & seen),len(ack)) if measured else None,
        unreceived=sorted(ack-seen) if measured else [],
        stale=stale, symbols=rows, end_to_end=end_to_end,
        max_latency=max(samples[0], default=None), last_received=last,
        last_valid=max((min(row["q"],row["t"]) for row in rows if row["valid"]),default=None),
        held_ratio=fraction(len(held & fresh),len(held)) if observed else None,
        order_ratio=fraction(len(orders & fresh),len(orders)) if observed else None,
        orders=len(orders), order_fresh=len(orders & fresh),
        order_missing=sorted(orders - fresh) if regular else [],
        eligible=len(targets-halted),
        received=len(seen),
        fresh=len(fresh),
        missing=sorted(targets - halted - fresh) if regular else [],
        halted=sorted(halted),
        ratio=fraction(len(fresh), len(targets - halted))
        if observed
        else None,
        held=len(held),
        held_fresh=len(fresh & held),
        held_missing=sorted(held - fresh) if regular else [],
        affected_accounts=sum(
            bool(set(symbols) - fresh) for symbols in plan.get("exposure", {}).values()
        )
        if regular
        else None,
        unconfirmed=sorted(selected - ack),
        unplanned=sorted(targets - selected),
        max_age_ms=max((row["age_ms"] for row in rows if row["valid"]),default=None),
        age_limit_ms=TTL,
        reconnects=state.get("reconnects", 0) if today else None,
        errors=state.get("errors") if today else None,
        silence_ms=silence if last and connected else None,
        outage_ms=max(0, now - state.get("down", state.get("stamp", now)))
        if active and state and not connected
        else None,
        latency=latency,
        commit=commit,
        samples=len(samples[0]),
        stamp=state.get("stamp"),
    )


def history(archive):
    if not archive or not archive.get("archive"):
        return []
    try:
        return gov.windows(jobs.data_root(), archive["archive"], str(center.dates()[1]), extended=True)
    except (OSError, ValueError, KeyError, TypeError):
        return []


@lru_cache(maxsize=4)
def _inventory(root, part_id, signature):
    m = dict(id=part_id, files=dict(coverage=signature))
    frame = pd.read_parquet(lake.partfile(root / "center", m, "coverage", True))
    return {
        r.ticker: (int(r.complete_days), int(r.expected), int(r.priced_days))
        for r in frame.itertuples()
    }


def inventory(db, archive, directory, cfg, feed):
    result = dict(
        target=None,
        covered=None,
        pools=[],
        listed=(directory or {}).get("rows"),
        etfs=(directory or {}).get("etfs"),
    )
    if not archive:
        return result
    result["target"] = archive.get("securities")
    if archive.get("zero") is not None and result["target"]:
        result["covered"] = result["target"] - archive["zero"]
    try:
        stats = _inventory(jobs.data_root(), archive["id"], archive["files"]["coverage"])
    except (OSError, KeyError, ValueError, AttributeError):
        return result
    pools = {"归档代码": set(stats), "自选证券": set(cfg["watch"])}
    from .sim_runtime import coverage

    targets = coverage(db, cfg, include_exposure=True)
    pools["模拟持仓"] = set(targets["positions"])
    pools["监控目标"] = set(targets["selected"] + targets["uncovered"])
    for stream, name in (("directory", "当前上市"), ("alpha/delisted", "历史退市")):
        m = directory if stream == "directory" else lake.latest(db, stream)
        if not m or "data" not in m.get("files", {}):
            continue
        try:
            listed, etfs = _listing(jobs.data_root(), m["id"], m["files"]["data"])
        except (KeyError, OSError, ValueError):
            continue
        pools[name] = listed
        if stream == "directory":
            pools["ETF"] = etfs
    for consumer, label in (("training", "模型训练"), ("strategy", "策略研究")):
        rows = query(
            db,
            "SELECT symbols FROM center_dependencies WHERE consumer=? AND part_id=?",
            (consumer, archive["id"]),
        )
        pools[label] = {s for r in rows for s in json.loads(r["symbols"])}
    for name, symbols in pools.items():
        entries = [stats[s] for s in symbols if s in stats]
        result["pools"].append(
            dict(
                name=name,
                target=len(symbols),
                covered=sum(r[0] > 0 for r in entries),
                full=sum(r[0] for r in entries),
                expected=sum(r[1] for r in entries),
                priced=sum(r[2] for r in entries),
                unknown=len(symbols) - len(entries),
            )
        )
    return result


@lru_cache(maxsize=6)
def _listing(root, uid, signature):
    m = dict(id=uid, files=dict(data=signature))
    table = pd.read_parquet(lake.partfile(root / "center", m, "data", True))
    listed = set(table["symbol"].dropna())
    return listed, set(
        table.loc[table.etf == "Y", "symbol"]
    ) if "etf" in table else set()


@lru_cache(maxsize=2)
def _symbol_names(root, uid, signature):
    m=dict(id=uid, files={"data":signature})
    table=pd.read_parquet(lake.partfile(root / "center",m,"data",True))
    return dict(zip(table["symbol"],table["name"].fillna("").astype(str)))


def quality(db, feed, cfg):
    rows = query(
        db,
        """SELECT p.manifest,r.result,r.checked,
        (SELECT MAX(e.stamp) FROM center_evaluations e WHERE e.kind='integrity' AND e.reference=p.id) AS verified_at,
        (SELECT e.evidence FROM center_evaluations e WHERE e.kind='integrity'
        AND e.reference=p.id ORDER BY e.stamp DESC LIMIT 1) AS verified
        FROM ("""
        + gov.LATEST
        + """) p LEFT JOIN center_reviews r ON r.part_id=p.id""",
    )
    blocked = {
        r["stream"]: r["reason"]
        for r in query(
            db, "SELECT stream,reason FROM center_incidents WHERE resolved IS NULL"
        )
    }
    archive, directory, push = None, None, None
    from .center_monitor import asset_type
    partitions = []
    checked = valid = total = quarantined = 0
    latest = None
    for row in rows:
        m = json.loads(row["manifest"])
        stream = m["stream"]
        m["verified_at"]=row["verified_at"] or row["checked"]
        verified = json.loads(row["verified"] or row["result"] or "{}").get("verified")
        n = m["rows"]
        total += n
        if verified is not None:
            checked += n
        invalid = not verified or any(
            m.get(k)
            for k in (
                "identity_conflict",
                "invalid_adjustment",
                "duplicates",
                "invalid_volume",
                "invalid_actions",
                "invalid_price",
                "leakage",
                "contaminated",
                "unresolved_conflicts",
            )
        )
        invalid = invalid or any(
            c.get("conflicts") for c in m.get("comparisons", []) if c.get("comparable")
        )
        if stream in blocked and blocked[stream] != "历史缺口":
            invalid = True
        quarantined += int(m.get("rejected", 0)) + (
            n if invalid and verified is not None else 0
        )
        if not invalid:
            valid += m.get("full", n)
        partitions.append(dict(stream=stream, part_id=m.get("id"), provider=m.get("provider"),
            kind=asset_type(stream,m.get("op"),m.get("provider")), revision=m.get("revision"), updated=m["committed"],
            first=m.get("first"),last=m.get("last"),total=n,valid=(0 if invalid else m.get("full",n)) if verified is not None else None,
            verified=verified,verified_at=m["verified_at"], securities=m.get("securities"), expected=m.get("expected"),
            status="待核验" if verified is None else "隔离" if invalid else blocked.get(stream,"已核验"),
            critical=bool(m.get("contaminated") or m.get("leakage")),
            checks={k:m[k] for k in ("identity_conflict","invalid_adjustment","invalid_price","leakage","contaminated",
                "unresolved_conflicts","gaps","duplicates","unusual","invalid_volume","invalid_actions","rejected")
                if isinstance(m.get(k),(int,float))}))
        if latest is None or latest < m["committed"]:
            latest = m["committed"]
        if stream == "archive":
            archive = m, verified
        if stream == "directory":
            directory = m
        if stream == "push/iex":
            push = m, verified
    demands = defaultdict(Counter)
    for r in query(
        db,
        "SELECT purpose,state,count(*) AS n FROM center_demands WHERE origin<>'audit' GROUP BY purpose,state",
    ):
        demands[r["purpose"]][r["state"]] += r["n"]
    independent = False
    if archive:
        proof = query(
            db,
            """SELECT kind FROM center_evaluations WHERE reference=? AND
            kind IN ('independent_pass','independent_blocked') ORDER BY stamp DESC LIMIT 1""",
            (archive[0]["id"],),
        )
        independent = bool(proof and proof[0]["kind"] == "independent_pass")
    uses = []
    for k, minimum in gov.LIMITS.items():
        live = k in ("paper", "risk")
        part = push if live else archive
        count = demands.get(k, Counter())
        ok = count["resolved"]
        required = sum(count.values())
        reasons = []
        score = None
        pending = not part or part[1] is None
        authorized = None
        completeness = None
        if pending:
            reasons.append("等待实时证据" if live else "归档尚未核验")
        else:
            m, verified = part
            assessment = gov.assess(m, k, verified)
            authorized = bool(assessment["points"]["authorization"])
            if verified:
                completeness = (feed["ratio"] if live else
                                None if m.get("incomplete_page") else
                                fraction(m.get("full"), m.get("expected")))
            score = assessment["score"]
            reasons.extend(assessment["veto"])
            if score < minimum:
                reasons.append("评分未达标")
            if m["stream"] in blocked:
                reasons.append(blocked[m["stream"]])
            if not live and (m.get("gaps") or m.get("missing")):
                reasons.append("历史覆盖有缺口")
            if k == "validation" and not independent:
                reasons.append("缺少独立验证证据")
            if live and (
                feed["ratio"] != 1 or feed["held_missing"] or feed["order_missing"] or not feed["connected"]
            ):
                reasons.append("实时行情未满足要求")
        if not live and part and part[1]:
            from .center_rights import archive as require_rights
            try:
                require_rights(k)
            except ValueError as exc:
                reasons.append(str(exc))
        if required > ok:
            reasons.append("存在未解决的数据需求")
        if not pending:
            ok += int(not any(x != "存在未解决的数据需求" for x in reasons))
        if archive or push or demands:
            required += 1
        status = "待核验" if pending else "禁止使用" if reasons else "可用"
        if not pending and reasons == ["存在未解决的数据需求"] and ok:
            status = "部分可用"
        uses.append(
            dict(
                key=k,
                score=score,
                minimum=minimum,
                authorized=authorized,
                completeness=completeness,
                records=part[0].get("rows") if part and part[1] else None,
                last=part[0].get("last") if part and part[1] else None,
                part_id=part[0].get("id") if part else None,
                veto_count=None if pending else len(assessment["veto"]),
                checked_at=part[0].get("verified_at") if part else None,
                status=status,
                ok=ok,
                required=required,
                reasons=list(dict.fromkeys(reasons)),
            )
        )
    quality = (
        gov.assess(archive[0], "backtest", archive[1])
        if archive and archive[1] is not None
        else None
    )
    a = archive[0] if archive and archive[1] else None
    stock = inventory(db, a, directory, cfg, feed)
    # The legacy browser overlaps the archive. Never inflate counts or readiness.
    try:
        browse = equity_archive.inventory(jobs.data_root())
        stock["browse"] = browse["summary"] if browse else None
    except (OSError, KeyError, ValueError, TypeError):
        stock["browse"] = {"error": "历史浏览目录校验失败"}
    return dict(
        partitions=partitions,
        supply=supply_checks(cfg),
        stock=stock,
        valid=valid if checked else None,
        total=total if rows else None,
        checked=checked,
        last_commit=latest,
        quarantined=quarantined if checked else None,
        archive={
            k: a.get(k)
            for k in (
                "id",
                "archive",
                "committed",
                "first",
                "last",
                "full",
                "expected",
                "missing",
                "gaps",
                "close_days",
                "actions",
                "unusual",
            )
        }
        if a
        else None,
        windows=history(a),
        quality=quality,
        weights=gov.WEIGHTS,
        uses=uses,
        readiness=fraction(
            sum(u["ok"] for u in uses), sum(u["required"] for u in uses)
        ),
    )


def tasks(db, now):
    rows = query(
        db,
        """SELECT state,count(*) AS n,
        SUM(CASE WHEN due<? AND state NOT IN ('running','done','paused') THEN 1 ELSE 0 END) AS late
        FROM center_tasks WHERE key_id NOT LIKE 'seed/%' GROUP BY state""",
        (now / 1000 - 60,),
    )
    states = {r["state"]: r["n"] for r in rows}
    problems = query(
        db,
        """SELECT key_id,state,message,due,attempts,checked FROM center_tasks
        WHERE state IN ('locked','retry','quota','resource','quarantine','running')
        ORDER BY CASE WHEN state='running' THEN 1 ELSE 0 END, priority,due LIMIT 40""",
    )
    work = one(
        db,
        """SELECT COUNT(*) AS planned,
        SUM(CASE WHEN state='done' THEN 1 ELSE 0 END) AS done,
        SUM(CASE WHEN state IN ('quota','paused','quarantine','locked','resource') THEN 1 ELSE 0 END) AS blocked
        FROM center_tasks WHERE key_id LIKE 'bars/%/1Day/%' AND key_id NOT LIKE '%/repair'
        AND key_id NOT LIKE '%/refresh'""",
    )
    work["done"] = int(work["done"] or 0)
    work["blocked"] = int(work["blocked"] or 0)
    recent = one(
        db,
        """SELECT COUNT(*) AS n FROM center_ingestion_events WHERE kind='task'
       AND state='done' AND stream LIKE 'bars/%/1Day/%' AND stream NOT LIKE '%/repair'
       AND stream NOT LIKE '%/refresh' AND at_ms BETWEEN ? AND ?""",
        (now - 900000,now),
    )["n"]
    work["eta_s"] = (
        round(900 * (work["planned"] - work["done"]) / recent)
        if (
            recent
            and not work["blocked"]
            and work["planned"] > work["done"]
            and states.get("running")
        )
        else None
    )
    today = one(
        db,
        """SELECT count(*) AS finished,
        count(CASE WHEN state IN ('ok','done') THEN 1 END) AS succeeded,
        count(CASE WHEN state IN ('locked','quarantine') THEN 1 END) AS stopped,
        count(CASE WHEN stream LIKE '%/repair' THEN 1 END) AS repairs
        FROM center_ingestion_events WHERE kind='task' AND at_ms BETWEEN ? AND ?""",
        (now // 86400000 * 86400000, now),
    )
    return dict(
        states=states,
        today=today,
        problems=problems,
        overdue=sum(int(r["late"]) for r in rows),
        blocked=sum(
            states.get(k, 0)
            for k in ("locked", "retry", "quota", "resource", "quarantine")
        ),
        backfill=work,
    )


def throughput(db, now):
    midnight = now // 86400000 * 86400000
    batch = one(
        db,
        """SELECT SUM(added) AS added,SUM(revised) AS revised,SUM(duplicates) AS duplicates,
        SUM(rejected) AS rejected, count(*) AS batches, COUNT(added) AS measured
        FROM center_ingestion_events WHERE kind='batch' AND at_ms BETWEEN ? AND ?""",
        (midnight, now),
    )
    current = one(
        db,
        """SELECT SUM(CASE WHEN kind='batch' THEN added+revised END) AS written,
        SUM(CASE WHEN kind='batch' THEN received END) AS received,
        SUM(CASE WHEN kind='task' THEN downloaded END) AS downloaded,
        COUNT(CASE WHEN kind='batch' THEN 1 END) AS batches,
        COUNT(CASE WHEN kind='batch' THEN added+revised END) AS measured,
        MAX(CASE WHEN kind='batch' THEN at_ms END) AS observed
        FROM center_ingestion_events WHERE at_ms>? AND at_ms<=? AND kind IN ('task','batch')""",
        (now - 60000, now),
    )
    # Each channel must have its own evidence. A retry can download bytes without writing rows.
    batch = {k: int(v) if v is not None else None for k, v in batch.items()}
    batch.update(
        samples=int(current["measured"]), observed=current["observed"],
        rate=round(int(current["written"]) / 60, 2)
        if current["measured"] and current["measured"] == current["batches"] else None,
        rx=round(int(current["received"]) / 60, 2) if current["received"] is not None else None,
        bytes_s=round(int(current["downloaded"]) / 60, 2) if current["downloaded"] is not None else None,
    )
    return batch


def providers(db, now):
    day = now // 86400000
    day_key = "86400-" + str(day)
    minute_key = "60-" + str(now // 60000)
    budgets = {
        (r["provider"], r["bucket"]): r["used"]
        for r in query(
            db,
            "SELECT * FROM center_budget WHERE bucket IN (?,?)",
            (day_key, minute_key),
        )
    }
    stats = defaultdict(list)
    for r in query(
        db,
        """SELECT provider,state,elapsed_ms,at_ms,detail FROM center_ingestion_events
        WHERE kind='task' AND at_ms BETWEEN ? AND ? ORDER BY at_ms DESC""",
        (day * 86400000, now),
    ):
        stats[r["provider"]].append(r)
    results = []
    for spec in gov.sources():
        p = spec["provider"]
        rows = stats[p]
        minute, limit = vendors.LIMITS.get(p, (None, None))
        success = [r for r in rows if r["state"] in ("done", "ok")]
        elapsed = metrics.percentiles(
            [r["elapsed_ms"] for r in rows if r["elapsed_ms"] is not None]
        )
        used = budgets.get((p, day_key), 0) if limit else None
        results.append(
            dict(
                provider=p,
                ready=spec["ready"],
                authorized=spec["collect"],
                assets=spec["assets"], expires=spec["expires"], permissions=[k for k,v in spec["uses"].items() if v],
                free=spec["uses"].get("free"),
                last_ok=success[0]["at_ms"] if success else None,
                ok=len(success),
                tasks=len(rows),
                p95=elapsed[1] if elapsed else None,
                throttled=sum("HTTP 429" in r["detail"] for r in rows),
                timeouts=sum("Timeout" in r["detail"] for r in rows),
                limit=limit,
                used=used,
                remaining=max(0, limit - used) if limit else None,
                minute=minute,
                current=budgets.get((p, minute_key), 0) if minute else None,
            )
        )
    return results


def incidents(db, now):
    open_rows = query(
        db,
        """SELECT id,part_id,stream,state,reason,opened,changed FROM center_incidents
        WHERE resolved IS NULL ORDER BY changed DESC LIMIT 50""",
    )
    counts = {
        r["state"]: r["n"]
        for r in query(
            db,
            "SELECT state,count(*) AS n FROM center_incidents WHERE resolved IS NULL GROUP BY state",
        )
    }
    resolved = query(
        db,
        "SELECT opened,resolved FROM center_incidents WHERE resolved>=?",
        (utc()[:10],),
    )
    effects = query(
        db,
        """SELECT d.consumer,count(distinct d.target) AS n FROM center_dependencies d
        JOIN center_incidents i ON i.part_id=d.part_id WHERE i.resolved IS NULL GROUP BY d.consumer""",
    )
    notices = query(
        db,
        """SELECT stamp,kind,reference,evidence FROM center_evaluations
        WHERE kind IN ('revalidation','recovery_verified','crosscheck','independent_pass','independent_blocked')
        ORDER BY stamp DESC LIMIT 16""",
    )
    for r in notices:
        evidence = json.loads(r.pop("evidence"))
        r["target"] = evidence.get("target") or evidence.get("pair") or r["reference"]
        r["consumer"] = evidence.get("consumer")
        r["conflicts"] = evidence.get("conflicts")
    new = one(
        db, "SELECT count(*) AS n FROM center_incidents WHERE opened>=?", (utc()[:10],)
    )["n"]
    active = one(
        db,
        "SELECT count(*) AS n FROM center_tasks WHERE state='running' AND key_id LIKE '%/repair'",
    )["n"]
    repairs=one(db,"""SELECT count(*) AS n,count(CASE WHEN state IN ('done','ok') THEN 1 END) AS ok
        FROM center_ingestion_events WHERE kind='task' AND stream LIKE '%/repair' AND at_ms>=?""",
        (now//86400000*86400000,))
    return dict(
        repair_rate=fraction(repairs["ok"],repairs["n"]),
        items=open_rows,
        counts=counts,
        effects=effects,
        notices=notices,
        recovered=len(resolved),
        new=new,
        repairing=active,
        mttr_s=round(
            sum(
                (
                    pd.Timestamp(r["resolved"]) - pd.Timestamp(r["opened"])
                ).total_seconds()
                for r in resolved
            )
            / len(resolved)
        )
        if resolved
        else None,
    )
