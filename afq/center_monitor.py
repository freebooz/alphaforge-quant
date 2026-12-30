"""Read-only operating evidence, separate from data admission and trading policy."""

import json
from itertools import groupby
from collections import Counter, defaultdict
from itertools import takewhile

from .center_governance import query
from .center_metrics import percentiles


def ratio(n, d):
    return n / d if d and n is not None else None


def statistics(db, now, tasks, providers):
    midnight = now // 86400000 * 86400000
    rows = query(
        db,
        """SELECT provider,stream,kind,state,elapsed_ms,at_ms FROM center_ingestion_events
        WHERE at_ms BETWEEN ? AND ? AND kind IN ('task','http') ORDER BY at_ms DESC""",
        (now - 86400000, now),
    )
    attempts = [r for r in rows if r["kind"] == "task"]
    windows = {}
    for key, start in (
        ("5m", now - 300000),
        ("1h", now - 3600000),
        ("24h", now - 86400000),
        ("today", midnight),
    ):
        part = list(takewhile(lambda r: r["at_ms"] >= start, attempts))
        ms = [r["elapsed_ms"] for r in part if r["elapsed_ms"] is not None]
        successes = [r for r in part if r["state"] in ("done", "ok")]
        windows[key] = dict(
            last_attempt=part[0]["at_ms"] if part else None,
            attempts=len(part),
            distinct=len({r["stream"] for r in part}),
            success=ratio(len(successes), len(part)),
            ok=len(successes),
            failed=len(part) - len(successes),
            avg=ratio(sum(ms), len(ms)),
            elapsed=percentiles(ms),
            retries=sum(r["state"] == "retry" for r in part),
            last_ok=successes[0]["at_ms"] if successes else None,
        )
    queue = query(
        db,
        """SELECT min(due) AS oldest, max(attempts) AS failures,
        sum(CASE WHEN state='running' AND lease>? THEN 1 ELSE 0 END) AS leased
        FROM center_tasks WHERE state NOT IN ('done','paused') AND key_id NOT LIKE 'seed/%'""",
        (now / 1000,),
    )[0]
    oldest = query(
        db,
        """SELECT min(due) AS t FROM center_tasks WHERE due<=? AND
        state NOT IN ('done','paused','running') AND key_id NOT LIKE 'seed/%'""",
        (now / 1000,),
    )[0]["t"]
    batches = query(
        db,
        """SELECT COUNT(*) AS n, COUNT(CASE WHEN state='committed' THEN 1 END) AS ok,
        MAX(CASE WHEN state='committed' THEN at_ms END) AS committed
        FROM center_ingestion_events WHERE kind='batch' AND at_ms BETWEEN ? AND ?""",
        (midnight, now),
    )[0]
    tasks.update(
        committed=batches["committed"],
        batch_success=ratio(batches["ok"], batches["n"]),
        windows=windows,
        leased=int(queue["leased"] or 0),
        failures=queue["failures"],
        wait_seconds=int(now / 1000 - oldest) if oldest is not None else None,
    )
    http = defaultdict(list)
    for r in rows:
        if r["kind"] == "http" and r["at_ms"] >= midnight:
            http[r["provider"]].append(r)
    for p in providers:
        requests = http[p["provider"]]
        elapsed = [r["elapsed_ms"] for r in requests if r["elapsed_ms"] is not None]
        ok = [r for r in requests if r["state"] == "ok"]
        # Budget reservations may not result in HTTP calls, or include multiple calls.
        p.update(
            requests=len(requests) or None,
            http_success=ratio(len(ok), len(requests)),
            http_latency=percentiles(elapsed),
            vendor_remaining=None,
            last_http_ok=ok[0]["at_ms"] if ok else None,
            http_throttled=sum(r["state"] == "429" for r in requests)
            if requests
            else None,
            http_timeouts=sum(r["state"] == "timeout" for r in requests)
            if requests
            else None,
            consecutive=len(list(takewhile(lambda r: r["state"] != "ok", requests)))
            if requests
            else None,
            minute_ratio=ratio(p["current"], p["minute"]),
            daily_ratio=ratio(p["used"], p["limit"]),
            minute_requests=sum(r["at_ms"] >= now // 60000 * 60000 for r in requests)
            if requests
            else None,
        )
    return tasks


def asset_type(stream, op, provider=None):
    # Older native sources use unqualified IDs, e.g. "GDP" instead of "fred/GDP".
    if provider == "cboe" and stream in {"SPX", "VIX"}:
        return "市场指数"
    if stream == "halts" and provider == "nasdaq":
        return "停复牌事件"
    if provider in {"fred", "alfred", "bls", "bea", "treasury", "fed"}:
        return "宏观经济"
    if stream == "archive":
        return "指数成分历史日线"
    if stream.startswith("push/"):
        return "实时行情与事件"
    if stream.startswith("bars/") or op == "bars":
        return "日线" if "1Day" in stream else "分时行情"
    if stream == "directory" or "delisted" in stream:
        return "证券名录"
    if op in ("actions", "splits", "dividends") or "action" in stream:
        return "公司行动"
    if stream.split("/")[0] in {"bls", "fred", "treasury", "bea", "alfred", "macro"}:
        return "宏观经济"
    if "fundamental" in stream or stream.startswith("sec/"):
        return "财务及公告"
    return op or "其他"


def assets(db, partitions, now):
    grouped = {
        r["stream"]: r
        for r in query(
            db,
            """SELECT stream, sum(added) AS added,
        sum(revised) AS revised, sum(duplicates) AS duplicates, sum(rejected) AS rejected,
        count(*) AS batches, count(added) AS measured
        FROM center_ingestion_events WHERE kind='batch' AND at_ms BETWEEN ? AND ? GROUP BY stream""",
            (now // 86400000 * 86400000, now),
        )
    }
    result = []
    for item in partitions:
        detail = grouped.get(item["stream"], {})
        result.append(dict(item, **detail))
    return result


def severity(db, feed, tasks, issues, quality):
    roots = Counter()
    priority = {}

    def flag(key, level):
        roots[key] += 1
        priority[key] = min(priority.get(key, level), level)

    for r in query(
        db,
        """SELECT provider,state,count(*) AS n FROM center_tasks
        WHERE state IN ('locked','retry','quota','resource','quarantine')
        AND key_id NOT LIKE 'seed/%' GROUP BY provider,state""",
    ):
        key = r["provider"] + " · " + r["state"]
        roots[key] += r["n"]
        priority[key] = "P1" if r["state"] in ("locked", "quarantine") else "P2"
    for r in query(
        db,
        """SELECT stream,reason,count(*) AS n FROM center_incidents
        WHERE resolved IS NULL GROUP BY stream,reason""",
    ):
        key = r["stream"] + " · " + r["reason"]
        roots[key] += r["n"]
        priority[key] = (
            "P0"
            if any(k in r["reason"] for k in ("泄漏", "污染", "未来数据"))
            else "P1"
        )
    if not feed["regular"]:
        flag("非正常交易时段", "P3")
    if feed["regular"] and (feed["held_missing"] or feed["order_missing"]):
        flag("持仓或委托行情缺口", "P0")
    elif feed["alert"] or (feed["regular"] and feed["target"] and not feed["enabled"]):
        flag("行情 · " + feed["status"], "P1")
    if any(r["critical"] for r in quality["partitions"]):
        flag("数据污染或时点泄漏", "P0")
    if any(
        u["key"] == "training" and u["status"] == "禁止使用" for u in quality["uses"]
    ):
        flag("模型训练数据受限", "P1")
    if (quality["quality"] or {}).get("veto"):
        flag("历史归档准入受限", "P1")
    groups = sorted(
        (dict(reason=key, count=n, level=priority[key]) for key, n in roots.items()),
        key=lambda x: (x["level"], -x["count"], x["reason"]),
    )
    counts = Counter(r["level"] for r in groups)
    issues.update(
        groups=groups[:50],
        levels={k: counts[k] for k in ("P0", "P1", "P2", "P3")},
        level=groups[0]["level"] if groups else None,
        repeated=sum(n - 1 for n in roots.values()),
    )
    earliest = query(
        db, "SELECT min(opened) AS t FROM center_incidents WHERE resolved IS NULL"
    )[0]["t"]
    issues["oldest"] = earliest
    return issues


def indicators(d, previous):
    f, flow, tasks = d["feed"], d["flow"], d["tasks"]
    uses, stock, quality = d["uses"], d["stock"], d.get("quality") or {}
    today = tasks["today"]
    year = next((row for row in d["windows"] if row["years"] == 1), {})
    history = d["windows"][-1] if d["windows"] else {}
    times = {
        "归档分区": (d["archive"] or {}).get("committed"),
        "行情流": f["stamp"],
        "采集批次": flow["observed"],
        "任务事件": tasks["windows"]["today"]["last_attempt"],
        "用途核验": max(
            (u["checked_at"] for u in uses if u["checked_at"]), default=None
        ),
        "任务与分区事件": max(
            (r["changed"] for r in d["incidents"]["items"]), default=None
        ),
    }
    records = {}

    def add(
        key,
        name,
        value,
        unit,
        source,
        window,
        numerator=None,
        denominator=None,
        samples=None,
        reason="",
        warning=False,
    ):
        prior = previous.get("success_today" if key == "success" else key)
        if (
            prior is not None
            and key in ("added", "success")
            and previous.get("day") != d["as_of"][:10]
        ):
            prior = None
        diff = (
            value - prior
            if isinstance(value, (int, float)) and isinstance(prior, (int, float))
            else None
        )
        records[key] = dict(
            id=key,
            name=name,
            value=value,
            unit=unit,
            source=source,
            window=window,
            numerator=numerator,
            denominator=denominator,
            samples=samples,
            scope="历史指数成分" if key in ("complete", "last_day") else window,
            raw_time=d["last_commit"]
            if key == "valid"
            else tasks["committed"]
            if key == "added"
            else times.get(source),
            calculated_at=d["assessed"] if source == "归档分区" else d["as_of"],
            expires_s=45 if source == "归档分区" else 12,
            version="3.2",
            previous=prior,
            delta=diff,
            change=diff / abs(prior) if diff is not None and prior else None,
            status="待核验" if value is None else "需关注" if warning else "已统计",
            reason=reason or ("暂无有效样本或分母" if value is None else ""),
        )

    add(
        "covered",
        "有效覆盖证券",
        stock["covered"],
        "个",
        "归档分区",
        "至少一条完整日线",
        stock["covered"],
        stock["target"],
    )
    add(
        "valid",
        "有效数据总量",
        d["valid"],
        "条",
        "归档分区",
        "各采集流最新分区",
        d["valid"],
        d["total"],
        d["checked"],
    )
    partial = flow["measured"] != flow["batches"]
    add(
        "added",
        "今日新增数据",
        flow["added"] if not partial else None,
        "条",
        "采集批次",
        "UTC 今日",
        samples=flow["measured"],
        reason="部分批次无法逐行对比" if partial else "",
    )
    add(
        "rate",
        "实时入库速度",
        flow["rate"],
        "条/s",
        "采集批次",
        "近 60 秒",
        samples=flow["samples"],
        reason="近 60 秒无入库批次"
        if not flow["observed"]
        else "存在未计量的批次"
        if flow["rate"] is None
        else "",
    )
    add(
        "fresh",
        "行情有效覆盖率",
        f["ratio"],
        "%",
        "行情流",
        "IEX 部分市场",
        f["fresh"] if f["ratio"] is not None else None,
        f["eligible"],
        f["samples"],
        f["status"],
        f["alert"],
    )
    add(
        "lag",
        "接收延迟 P95",
        f["latency"][1] if f["latency"] else None,
        "ms",
        "行情流",
        "近 60 秒",
        samples=f["samples"],
        warning=bool(f["latency"] and f["latency"][1] > 1000),
    )
    add(
        "complete",
        "近一年完整率",
        ratio(year.get("observed"), year.get("expected")),
        "%",
        "归档分区",
        "近一年 OHLCV",
        year.get("observed"),
        year.get("expected"),
        year.get("days"),
        warning=bool(
            year and (year["unknown_days"] or year["observed"] < year["expected"])
        ),
    )
    add(
        "last_day",
        "最近完整交易日",
        history.get("last_complete"),
        "日",
        "归档分区",
        "已结束交易日",
        warning=bool(history.get("lag")),
    )
    add(
        "score",
        "数据质量评分",
        quality.get("score"),
        "分",
        "归档分区",
        "历史回测",
        reason="、".join(quality.get("veto", [])),
        warning=bool(quality and not quality["admitted"]),
    )
    add(
        "readiness",
        "业务需求满足率",
        d["readiness"],
        "%",
        "用途核验",
        "六类业务需求",
        sum(u["ok"] for u in uses),
        sum(u["required"] for u in uses),
        warning=d["readiness"] != 1,
    )
    add(
        "success",
        "采集执行成功率",
        ratio(today["succeeded"], today["finished"]),
        "%",
        "任务事件",
        "UTC 今日执行尝试",
        today["succeeded"],
        today["finished"],
        today["finished"],
        warning=today["succeeded"] < today["finished"],
    )
    add(
        "issues",
        "待处理事项",
        d["open"],
        "项",
        "任务与分区事件",
        "当前未处理事项",
        warning=bool(d["open"]),
    )
    return records


def histogram(values):
    # Mergeable upper bounds. Exact milliseconds through 128, then 16 bins per octave.
    def bound(x):
        width = 1 << max(0, int(x).bit_length() - 5) if x > 128 else 1
        return ((int(x) + width - 1) // width) * width

    return dict(Counter(bound(x) for x in values))


def aggregate(rows, step):
    keys = (
        "rate",
        "rx",
        "covered",
        "valid",
        "added",
        "fresh",
        "lag",
        "commit",
        "complete",
        "score",
        "readiness",
        "issues",
        "duplicates",
        "rejected",
        "backlog",
        "new",
        "recovered",
        "quota",
        "lag_days",
        "success",
    )
    result = []
    last = None

    def segment():
        nonlocal last
        for row in rows:
            at = row["bucket"]
            if last is not None and at != last + 1:
                yield None, last + 1, None
            last = at
            yield at // step, at, json.loads(row["body"])

    for bucket, group in groupby(segment(), key=lambda x: x[0]):
        items = list(group)
        at = items[-1][1] * 60000
        if bucket is None:
            result.append(dict.fromkeys(keys) | {"at": at, "gap": True})
            continue
        parts = [r[2] for r in items]
        out = {k: parts[-1].get(k) for k in keys}
        for k in ("rate", "rx"):
            values = [r[k] for r in parts if r.get(k) is not None]
            out[k] = ratio(sum(values), len(values))
        for k in ("fresh", "complete", "readiness", "success"):
            known = [
                r for r in parts if r.get(k + "_total") and r.get(k + "_ok") is not None
            ]
            if known:
                out[k] = ratio(
                    sum(r[k + "_ok"] for r in known),
                    sum(r[k + "_total"] for r in known),
                )
            elif len(parts) > 1 or k in ("complete", "success"):
                out[k] = None
        for k in ("lag", "commit"):
            hist = Counter()
            for r in parts:
                hist.update({int(x): n for x, n in r.get(k + "_hist", {}).items()})
            if hist or len(parts) > 1 or k + "_hist" in parts[0]:
                rank = (sum(hist.values()) * 95 + 99) // 100
                out[k] = None
                for v, n in sorted(hist.items()):
                    rank -= n
                    if rank <= 0:
                        out[k] = v
                        break
        result.append(dict(out, at=at))
    return result
