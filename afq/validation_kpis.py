"""KPI snapshots are projections of published evidence. No run or trading actions."""

from collections import Counter
from datetime import datetime, timedelta
from .rooms import cached as lru_cache
import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response

from . import data, jobs, strategy_continuous, strategy_jobs, strategy_review
from . import validation_center, validation_metrics as analytics
from .jobs import sql
from .policy import FORWARD_MIN, MIN_PERIODS
from .strategy_evolution import MIN_GAIN
from .strategy_risk import LIMITS
from .strategy_rules import encode
from .validation_protocol import STAGES

router = APIRouter(prefix="/validation-center")
INVALID = (
    OSError,
    KeyError,
    IndexError,
    ValueError,
    TypeError,
    EOFError,
    ArithmeticError,
)
HISTORY = ("validation", "replay")


def load_study(path, seal):
    body = path.read_bytes()
    if data.digest(body) != seal:
        raise ValueError("研究签章不符")
    return json.loads(body)


def projection(report, phase):
    results = report["results"]
    days = report["windows"][phase]
    control = results["hold"][phase]["metrics"]["net_return"]
    rows = []
    for key, entry in results.items():
        metrics = entry[phase]["metrics"]
        gate = entry["validation_result"]
        if not isinstance(gate.get("research_passed"), bool):
            continue
        rows.append(
            dict(
                key=key,
                version=entry["id"],
                name=entry["name"],
                day=days[-1],
                first=days[0],
                sessions=len(days),
                net=metrics["net_return"],
                excess=metrics["net_return"] - control,
                drawdown=metrics["max_drawdown"],
                sharpe=metrics["sharpe"],
                research=gate["research_passed"] if key != "hold" else None,
                blockers=gate.get("blockers", []),
                frozen=entry[phase]["frozen"],
            )
        )
    return rows


@lru_cache(maxsize=256)
def catalog_entry(path, seal, signature):
    # Never cache daily ledgers, credentials or a live approval decision.
    report = load_study(path, seal)
    return {
        env: projection(report, phase)
        for env, phase in zip(HISTORY, ("validation", "shadow"))
    }


def stamp(path):
    st = path.stat()
    return st.st_size, st.st_mtime_ns, st.st_ctime_ns


def studies(db, issues):
    entries = []
    for record in sql(
        db,
        """SELECT e.id,e.seal,e.stamped,r.sid,r.elapsed FROM strategy_evidence e
        JOIN strategy_runs r ON r.id=e.id AND r.seal=e.seal
        WHERE r.state='done' ORDER BY e.stamped DESC,e.id DESC""",
    ):
        path = strategy_jobs.folder(record["id"]) / (record["seal"] + ".json")
        try:
            rows = catalog_entry(path, record["seal"], stamp(path))
        except INVALID:
            issues.append(
                dict(id=record["id"], source_env="validation", reason="研究签章、文件或指标不完整，已隔离")
            )
            continue
        entries.append(dict(record, rows=rows))
    return entries


def cohort(entries, since):
    # Latest eligible outcome per immutable rule, not one vote per rerun.
    versions = {}
    elapsed = 0
    for entry in entries:
        if since and entry["stamped"] < since:
            continue
        elapsed += entry["elapsed"]
        for row in entry["rows"]["validation"]:
            if row["research"] is not None:
                versions.setdefault(row["version"], row)
    passed = sum(v["research"] for v in versions.values())
    reasons = Counter(
        reason
        for v in versions.values()
        if not v["research"]
        for reason in v["blockers"]
        if reason
        not in {
            "预选股票池及归档可用时间未独立核验",
            "无独立前瞻与模拟准入凭据",
            "运营费用凭据不全",
        }
    )
    return dict(
        total=len(versions),
        passed=passed,
        rate=passed / len(versions) if versions else None,
        elapsed=elapsed,
        failures=reasons.most_common(8),
        versions=list(versions),
    )


@lru_cache(maxsize=24)
def trade_history(path, seal, key, phase, signature, trace_signature):
    report = load_study(path, seal)
    records = strategy_review.trace(path.parent, report, key, phase)
    return [dict(analytics.trades(d["fills"]), regime=d["regime"][0]) for d in records]


def historical(entry, key, environment, benchmark, window):
    phase = "validation" if environment == "validation" else "shadow"
    path = strategy_jobs.folder(entry["id"]) / (entry["seal"] + ".json")
    report = load_study(path, entry["seal"])
    results = report["results"]
    if not benchmark:
        benchmark = "hold"
    if benchmark not in results:
        raise HTTPException(422, "对照版本不属于该研究")
    row = results[key]
    book = row[phase]
    series = analytics.returns(
        report["windows"][phase], book["nav"], results[benchmark][phase]["nav"]
    )
    trace_path = path.parent / (row["traces"][phase] + ".json.gz")
    events = trade_history(
        path, entry["seal"], key, phase, stamp(path), stamp(trace_path)
    )
    for point, event in zip(series, events[1:], strict=True):
        point.update(event)
    expenses = report.get("expenses") or {}
    op = (
        expenses.get("incremental_cents")
        if phase == "validation" and expenses.get("complete")
        else None
    )
    detail = analytics.analyze(
        series, window, sample=True, operating=None if op is None else op / 100
    )
    limits = report["limits"]
    detail.update(
        benchmark=benchmark,
        seal=entry["seal"],
        snapshot=entry["sid"],
        benchmarks={k: v["name"] for k, v in results.items()},
        freeze=limits["freeze"],
        reduce=limits["reduce"],
        correlation=analytics.correlations(results, phase, window),
        decay=row.get("decay"),
        delta=report.get("delta", {}).get(phase),
        comparator=results[report["comparator"]]["name"]
        if report.get("comparator")
        else None,
        attempts=report["attempts"],
        version=report["config"]["engine"],
        **analytics.robustness(row, results["hold"], limits["freeze"]),
    )
    if detail["metrics"] and (not window or window == len(series)):
        m = book["metrics"]
        detail["metrics"].update(
            calmar=m.get("calmar"),
            expectation=m.get("expectation"),
            turnover=m.get("turnover"),
            win_rate=m.get("win_rate"),
        )
        if benchmark == "hold" and phase == "validation":
            detail["interval"] = row["validation_result"]["interval"]
    return detail


def portfolios(db, issues):
    items = []
    for mandate in sql(db, "SELECT * FROM strategy_mandates ORDER BY created DESC"):
        uid = mandate["id"]
        book = sql(db, "SELECT * FROM strategy_books WHERE id=?", (uid,)).fetchone()
        try:
            state = strategy_continuous.restore(db, mandate, book) or {}
            pair = state.get("pair") or {}
            metrics = state.get("windows", {}).get("60", {})
            active = state.get("active") or {}
            items.append(
                dict(
                    id=uid,
                    key="managed",
                    env=mandate["mode"],
                    name="连续组合 · " + uid[:8],
                    study=active.get("study", mandate["study"]),
                    version=active.get("id"),
                    sessions=state.get("sessions", 0),
                    day=state.get("day"),
                    enabled=bool(mandate["enabled"]),
                    state=state.get("health", "pending"),
                    reason=state.get("reason")
                    or (book["note"] if book else "等待首次日结"),
                    pair_days=len(pair.get("left", []))
                    if mandate["mode"] == "observe"
                    else None,
                    candidate=(pair.get("candidate") or {}).get("id"),
                    comparison=pair.get("outcome"),
                    backup=(state.get("backup") or {}).get("id"),
                    failures=state.get("failures", 0),
                    events=[
                        {
                            k: e.get(k)
                            for k in ("day", "event", "version", "reason", "comparison")
                        }
                        for e in state.get("events", [])[-10:]
                    ],
                    **{
                        k: metrics.get(k)
                        for k in ("net", "excess", "drawdown", "sharpe")
                    },
                )
            )
        except INVALID:
            issues.append(dict(id=uid, source_env="observe", reason="组合检查点或日结证据异常"))
    return items


def portfolio(db, item, window):
    uid = item["id"]
    m = sql(db, "SELECT * FROM strategy_mandates WHERE id=?", (uid,)).fetchone()
    book = sql(db, "SELECT * FROM strategy_books WHERE id=?", (uid,)).fetchone()
    current = strategy_continuous.restore(db, m, book)
    if not current:
        return analytics.analyze([], window)
    if current["active"]["id"] != item["version"] or book["seq"] != item["sessions"]:
        raise ValueError("复评期间日结已变化")
    previous, series, count = m["seed"], [], 0
    for row in sql(
        db,
        """SELECT * FROM strategy_sessions WHERE portfolio=?
                        AND seq<=? ORDER BY seq""",
        (uid, book["seq"]),
    ):
        count += 1
        if row["previous"] != previous or row["seq"] != count:
            raise ValueError("日结链中断")
        day = strategy_continuous.verified(row)
        previous = row["seal"]
        managed = day["managed"]
        if day["prospective"] != (m["mode"] == "observe"):
            raise ValueError("组合模式不符")
        if managed["version"] != item["version"]:
            series.clear()
            continue
        series.append(
            dict(
                day=day["day"],
                prior=managed["prior"] / 100,
                change=managed["daily_return"],
                benchmark=day["daily_market"],
                regime=day["regime"][0],
                **analytics.trades(managed["fills"]),
            )
        )
    if previous != book["head"] or count != book["seq"]:
        raise ValueError("组合证据不完整")
    return dict(
        analytics.analyze(series, window),
        benchmark="market",
        benchmarks={"market": "市场基准"},
        seal=previous,
        snapshot=day["snapshot"],
        freeze=LIMITS.freeze,
        reduce=LIMITS.reduce,
    )


def model_rows(candidates):
    rows = []
    for v in candidates:
        run = v["run"]
        shared = dict(
            id=run,
            key="ensemble",
            version=str(v["registered_version"] or v["version"]),
            expires_at=v["expires_at"],
            registry_version=v["version"],
            state=v["state"],
            reason=v["reason"],
            watch=v["watch"],
        )
        observed = v["observed"] or {}
        rows.append(
            dict(
                shared,
                env="forward",
                name="独立验证 · " + run[:8],
                sessions=v["sessions"],
                required=v["required"],
                pending=v["pending"],
                first=v["first"],
                day=v["latest_day"],
                periods=v["periods"],
                sealed=bool(v["required"] and not v["released"]),
                net=observed.get("net_return"),
                excess=(v["excess"] or {}).get("excess"),
                drawdown=observed.get("max_drawdown"),
                sharpe=observed.get("sharpe"),
            )
        )
        p = v["paper"]
        if p:
            recent = p["windows"].get("30", {})
            rows.append(
                dict(
                    shared,
                    env="paper",
                    version=str(v["version"]),
                    name="模拟账户 · " + p["account"][:8],
                    account=p["account"],
                    sessions=p["days"],
                    day=p["day"],
                    net=recent.get("net"),
                    drawdown=recent.get("drawdown"),
                    sharpe=recent.get("sharpe"),
                    fills=p.get("recent_fills"),
                )
            )
    return rows


def forward(db, v, window):
    if not v["released"]:
        return dict(analytics.analyze([], window), sealed=bool(v["required"]))
    # Only traverse the independent ledger after the complete verdict has been published.
    plan = json.loads(
        sql(
            db, "SELECT policy FROM forward_plans WHERE run_id=?", (v["run"],)
        ).fetchone()["policy"]
    )
    head = data.digest(encode([v["run"], plan["binding"]]).encode())
    days, values, base, trades = [], [], [], []
    for row in sql(
        db,
        """SELECT day,body,previous,seal FROM validation_shadow
                        WHERE run_id=? ORDER BY day""",
        (v["run"],),
    ):
        record = json.loads(row["body"])
        if row["previous"] != head or row["seal"] != data.digest(
            (head + encode(record)).encode()
        ):
            raise ValueError("前瞻日结链异常")
        head = row["seal"]
        days.append(row["day"])
        values.append(record["ensemble"]["risk"]["nav"])
        base.append(record["equal"]["risk"]["nav"])
        trades.append(analytics.trades(record["ensemble"]["events"]))
    series = analytics.returns(days, values, base)
    for r, event in zip(series, trades[1:], strict=True):
        r.update(event)
    if len(days) != v["required"] or days[-1] != v["last"]:
        raise ValueError("终检日期异常")
    detail = analytics.analyze(series, window, sample=True)
    detail.update(
        benchmark="equal",
        benchmarks={"equal": "同股票池等权"},
        seal=head,
        snapshot=plan["binding"].get("snapshot"),
        reviewed=v["reviewed_at"],
    )
    if not window or window == len(series):
        m, band = v["observed"], v["excess"]
        detail["interval"] = band
        detail["metrics"].update(
            net=m["net_return"],
            sharpe=m["sharpe"],
            drawdown=m["max_drawdown"],
            economic_net=v["economic_net"],
            calmar=m.get("calmar"),
        )
        detail["minimum"] = v["minimum_excess"]
        if v["economic_net"] is not None and band:
            drag = m["net_return"] - v["economic_net"]
            detail["metrics"]["operating"] = round(drag * values[0] / 100, 2)
            detail["lower"] = band["low"] - drag
            if v["minimum_excess"] is not None:
                detail["margin"] = detail["lower"] - v["minimum_excess"]
    return detail


def paper(db, v, window):
    p = v["paper"]
    rows = []
    for rec in sql(
        db,
        "SELECT body FROM profit_watch WHERE run_id=? ORDER BY day DESC LIMIT ?",
        (v["run"], p["days"]),
    ):
        book = json.loads(rec["body"])
        if (
            book.get("source") != "REALTIME_PAPER"
            or book.get("account") != p["account"]
            or book.get("version") != p["version"]
            or not book.get("receipt", {}).get("chain")
        ):
            break
        r = book["receipt"]
        rows.append(
            dict(
                day=r["day"],
                change=r["daily_return"],
                prior=r["nav"] / 100 / (1 + r["daily_return"]),
                cost=r["transaction_cost_cents"] / 100,
                trades=r["fills"],
            )
        )
    if len(rows) != p["days"]:
        raise ValueError("模拟回执不连续")
    result = analytics.analyze(rows[::-1], window, sample=True)
    result.update(seal=p["receipt"]["chain"], account=p["account"], benchmarks={})
    return result


def alerts(objects, issues):
    important = {
        "WARNING",
        "RESTRICTED",
        "SUSPENDED",
        "INVALID_EVIDENCE",
        "LIMITED_PAPER",
        "warning",
        "suspended",
        "retiring",
    }
    result = [dict(x, state="INVALID_EVIDENCE", env="evidence") for x in issues]
    isolated = {x["id"] for x in issues}
    expiry_limit = (datetime.fromisoformat(data.utc()).date() + timedelta(days=7)).isoformat()
    for obj in objects:
        if obj["id"] in isolated:
            continue
        if obj["env"] == "paper":
            expiry = obj.get("expires_at")
            if expiry and expiry[:10] <= expiry_limit:
                result.append(dict(id=obj["id"], env="paper", state="EXPIRING",
                                   reason="正式模拟准入即将到期，需复核续期", day=expiry[:10],
                                   version=obj.get("version")))
            continue
        if obj["env"] not in ("observe", "forward"):
            continue
        if (
            obj["state"] in important
            or obj.get("watch") == "WATCHLIST"
            or obj.get("failures", 0) >= 3
        ):
            item = {
                k: obj.get(k)
                for k in ("id", "env", "key", "state", "reason", "day", "version")
            }
            if obj.get("failures", 0) >= 3:
                item.update(
                    state="warning",
                    reason="连续研究失败，自动搜索已停止 · " + obj["reason"],
                )
            elif obj.get("watch") == "WATCHLIST" and obj["state"] not in important:
                item.update(state="WATCHLIST")
            result.append(item)
    rank = {"INVALID_EVIDENCE": 0, "SUSPENDED": 0, "RESTRICTED": 0,
            "EXPIRING": 1, "WARNING": 1, "warning": 1}
    result.sort(key=lambda x: x.get("day") or "", reverse=True)
    result.sort(key=lambda x: rank.get(x["state"], 2))
    return result


def snapshot(db, environment, source, strategy_id, benchmark, window, period):
    now = data.utc()
    recent = (datetime.fromisoformat(now) - timedelta(hours=24)).isoformat()
    since = (
        (datetime.fromisoformat(now) - timedelta(days=period)).isoformat()
        if period
        else None
    )
    issues = []
    catalog = list(strategy_jobs.catalog(db).values())
    tasks = [
        dict(t)
        for t in sql(
            db,
            """SELECT id,state,created,changed,sid,note,elapsed FROM strategy_runs
          WHERE state IN ('running','queued','paused') ORDER BY created DESC""",
        )
    ]
    failures = [
        dict(t) for t in sql(
            db,
            """SELECT id,state,created,changed,sid,note,elapsed FROM strategy_runs
            WHERE state='failed' AND changed>=? ORDER BY changed DESC LIMIT 20""",
            (recent,),
        )
    ]
    failed_count = sql(
        db, "SELECT count(*) AS n FROM strategy_runs WHERE state='failed' AND changed>=?",
        (recent,),
    ).fetchone()["n"]
    last_success = sql(
        db, "SELECT changed FROM strategy_runs WHERE state='done' ORDER BY changed DESC LIMIT 1",
    ).fetchone()
    entries = studies(db, issues)
    oos = cohort(entries, since)
    candidates = validation_center.candidates(db)
    books = portfolios(db, issues)
    independent = model_rows(candidates)
    objects = [*books, *independent]
    for entry in entries:
        for env, rows in entry["rows"].items():
            for row in rows:
                objects.append(
                    dict(
                        {k: v for k, v in row.items() if k != "blockers"},
                        env=env,
                        id=entry["id"],
                        stamp=entry["stamped"],
                        state="frozen" if row["frozen"] else "history",
                        reason=" · ".join(row["blockers"]),
                    )
                )
    if not environment:
        environment = next(
            (
                env
                for env in ("observe", "paper", "validation", "forward", "rehearsal")
                if any(
                    o["env"] == env
                    and (not source or o["id"] == source)
                    and (not strategy_id or o["key"] == strategy_id)
                    for o in objects
                )
            ),
            "validation",
        )
    eligible = [
        o
        for o in objects
        if o["env"] == environment
        and (not source or o["id"] == source)
        and (not strategy_id or o["key"] == strategy_id)
    ]
    if not eligible and (source or strategy_id):
        raise HTTPException(404, "验证对象已变化，请重新选择")
    selected = next(
        (
            o
            for o in eligible
            if o["key"] == "challenger" and o["id"] == eligible[0]["id"]
        ),
        eligible[0] if eligible else None,
    )
    detail = analytics.analyze([], window)
    if selected:
        uid = selected["id"]
        try:
            if environment in HISTORY:
                entry = next(e for e in entries if e["id"] == uid)
                detail = historical(
                    entry, selected["key"], environment, benchmark, window
                )
            elif environment in ("observe", "rehearsal"):
                detail = portfolio(db, selected, window)
            else:
                model = next(v for v in candidates if v["run"] == uid)
                detail = (forward if environment == "forward" else paper)(
                    db, model, window
                )
        except INVALID:
            detail["error"] = "日结、交易明细或签章未通过核验，暂停展示该项指标"
            for key in ("net", "excess", "drawdown", "sharpe"):
                selected[key] = None
            selected["reason"] = detail["error"]
            selected["state"] = "INVALID_EVIDENCE"
            issues.append(dict(id=uid, source_env=environment, reason=detail["error"]))
    warnings = alerts(objects, issues)
    enabled = [v for v in catalog if v["enabled"]]
    stages = Counter(v["state"] for v in candidates)
    summary = dict(
        active=len(enabled),
        running=sum(t["state"] == "running" for t in tasks),
        queued=sum(t["state"] == "queued" for t in tasks),
        paused=sum(t["state"] == "paused" for t in tasks),
        failed_24h=failed_count,
        last_success=last_success["changed"] if last_success else None,
        oos=oos,
        observing=sum(
            v["state"] == "SHADOW_APPROVED" and bool(v["required"]) for v in candidates
        ),
        approved=stages["PAPER_APPROVED"],
        pending=stages["AWAITING_APPROVAL"],
        alert_count=len(warnings),
        stages=stages,
        study_count=len(entries),
    )
    latest_forward = next(
        (v for v in sorted(candidates, key=lambda c: c["reviewed_at"] or "", reverse=True)
         if v["released"] and v["reviewed_at"]), None
    )
    latest_paper = next(
        (v for v in sorted(candidates, key=lambda c: (c["paper"] or {}).get("day") or "", reverse=True)
         if v["paper"] and v["paper"].get("day")), None
    )
    return dict(
        as_of=now,
        evidence=dict(
            research=(
                dict(stamped=entries[0]["stamped"], day=next(
                    (r["day"] for r in entries[0]["rows"]["validation"]), None
                )) if entries else None
            ),
            forward=(dict(stamped=latest_forward["reviewed_at"], day=latest_forward["latest_day"])
                     if latest_forward else None),
            paper=(dict(day=latest_paper["paper"]["day"]) if latest_paper else None),
        ),
        environment=environment,
        period=period,
        window=window,
        summary=summary,
        objects=objects,
        selected=selected,
        detail=detail,
        alerts=warnings,
        tasks=tasks,
        recent_failures=failures,
        catalog=[
            {k: v[k] for k in ("code", "name", "revision", "id", "stamp", "enabled")}
            for v in catalog
        ],
        rules=dict(
            pair_days=FORWARD_MIN,
            minimum_gain=MIN_GAIN,
            milestones=STAGES,
            periods=MIN_PERIODS,
        ),
        live_trading=False,
    )


@router.get("/kpis")
def kpis(
    response: Response,
    environment: Literal[
        "", "validation", "replay", "observe", "rehearsal", "forward", "paper"
    ] = "",
    source: str = Query("", max_length=128),
    strategy_id: str = Query("", max_length=100),
    benchmark: str = Query("", max_length=100),
    window: int = Query(0, ge=0, le=10000),
    period: int = Query(30, ge=0, le=3650),
):
    response.headers["Cache-Control"] = "no-store"
    with jobs.connect() as db:
        return snapshot(db, environment, source, strategy_id, benchmark, window, period)
