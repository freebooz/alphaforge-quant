"""Paired, pre-open shadow research on independently verifiable paper observations."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import re
import time

import numpy as np

from . import (
    autonomous_evaluation as evidence,
    center_rights,
    jobs,
    model_events as events,
)
from .data import digest, load
from .jobs import sql
from .policy import CAPITAL, COST_BP, FEE, FORWARD_MIN, SINGLE

VERSION = "event-shadow-1"
MIN_CALIBRATION = 20


def _sources():
    return [
        s
        for s in events.SOURCES
        if events._allowed(s, "factor", "training", "validation")
    ]


def _cohort(p, cfg):
    return events._hash([p["run"], p["version"], cfg.model, events.PROMPT, VERSION])


def _snapshots(sids):
    for sid in set(sids):
        if not re.fullmatch("[a-f0-9]{20}", sid):
            raise ValueError
        meta = load(jobs.data_root() / "snapshots" / sid / "manifest.json")
        if (
            meta.get("snapshot") != sid
            or (meta.get("feed") or {}).get("lane") != "timely"
        ):
            raise ValueError
        center_rights.snapshot(meta, "factor", "training", "validation")


def _features(body):
    # Subjective confidence is retained only as an audit field.
    if (
        body["insufficient_evidence"]
        or body["contradictions"]
        or body["expected_direction"] == "UNKNOWN"
    ):
        return None
    direction = {"POSITIVE": 1, "NEUTRAL": 0, "NEGATIVE": -1}[
        body["expected_direction"]
    ]
    return [
        body["event_importance"] * direction,
        body["sentiment"],
        body["fundamental_change"],
        body["risk_change"],
    ]


def _fit(history, x, local):
    # The target is always a matured market return. No synthetic labels or in-sample scores.
    if (
        x is None
        or len(history) < MIN_CALIBRATION
        or len({r["day"] for r in history}) < 5
    ):
        return None, None, 0.0
    returns = np.array([r["actual"] for r in history])
    y = (returns > 0).astype(float)
    if min(sum(y), len(y) - sum(y)) < 5:
        return None, None, 0.0
    X = np.array([[1, *r["features"]] for r in history])
    if not np.any(np.ptp(X, axis=0)):
        return None, None, 0.0
    v = np.array([1, *x])
    ridge = np.diag([0.001, 1, 1, 1, 1])
    beta = np.zeros(X.shape[1])
    for _ in range(15):
        p = 1 / (1 + np.exp(-np.clip(X @ beta, -30, 30)))
        hessian = X.T @ (X * (p * (1 - p))[:, None]) + ridge
        step = np.linalg.solve(hessian, X.T @ (y - p) - ridge @ beta)
        beta += step
        if np.linalg.norm(step) < 1e-7:
            break
    b = [
        float(1 / (1 + np.exp(-np.clip(v @ beta, -30, 30)))),
        float(v @ np.linalg.solve(X.T @ X + ridge, X.T @ returns)),
    ]
    # Learn the blend only on previous out-of-sample predictions, shrunk to a small prior.
    prev = [r for r in history if r["B"]]
    delta = np.array([r["B"][0] - r["A"][0] for r in prev])
    residual = np.array([float(r["actual"] > 0) - r["A"][0] for r in prev])
    weight = float(np.clip((0.2 + delta @ residual) / (1 + delta @ delta), 0, 0.4))
    if (b[0] - 0.5) * (local[0] - 0.5) < 0:
        weight *= 0.5
    return (
        b,
        [(1 - weight) * a + weight * t for a, t in zip(local, b, strict=True)],
        weight,
    )


def _verify_partition(db, row):
    from . import center_governance

    part = sql(
        db, "SELECT manifest FROM center_parts WHERE id=?", (row["part_id"],)
    ).fetchone()
    if not part:
        raise ValueError("缺少事件来源")
    manifest = json.loads(part["manifest"])
    if manifest["provider"] != row["provider"] or manifest["id"] != row["part_id"]:
        raise ValueError("事件来源不一致")
    center_governance.require_partition(manifest, ("factor", "training", "validation"))


def _lookup(db, p, cfg, sources):
    issued = datetime.fromtimestamp(p["registered"] / 1000, timezone.utc)
    for row in sql(
        db,
        """SELECT c.id,c.provider,c.part_id,c.started,c.published,c.event_id,r.finished,r.body,r.sha,
              r.state,r.elapsed_ms FROM model_event_calls c JOIN model_event_results r ON r.call_id=c.id
              WHERE c.symbol=? AND c.model=? AND c.prompt=? AND r.finished<=? AND c.published>=?
              ORDER BY c.published DESC,r.finished DESC LIMIT 20""",
        (
            p["symbol"],
            cfg.model,
            events.PROMPT,
            issued.isoformat(),
            (issued - timedelta(days=7)).isoformat(),
        ),
    ):
        if row["provider"] not in sources:
            continue
        if row["state"] != "COMPLETED":
            return row, None, row["state"]
        if digest(row["body"].encode()) != row["sha"]:
            raise ValueError
        obj = json.loads(row["body"])
        published = events._time(row["published"])
        if (
            obj["event_id"] != row["event_id"]
            or obj["analysis_id"] != row["id"]
            or obj["analysis_time"] != row["finished"]
            or obj["instrument_id"] != p["symbol"]
            or not obj["supporting_evidence"]
            or not published
            <= events._time(row["started"])
            <= events._time(row["finished"])
            <= issued
        ):
            raise ValueError
        if issued >= published + timedelta(days=obj["impact_horizon_days"]):
            continue
        # A license to extract an event alone cannot admit the record to a fit.
        try:
            _verify_partition(db, row)
        except ValueError:
            return row, None, "QUALITY_BLOCKED"
        x = _features(obj)
        return row, x, "READY" if x is not None else "ABSTAIN"
    return None, None, "MISSING"


def _read(db, forecasts, cohort, sources):
    rows = []
    verified = set()
    for row in sql(
        db,
        """SELECT t.*,c.provider,c.part_id,a.body AS outcome FROM model_event_trials t
              LEFT JOIN model_event_calls c ON t.call_id=c.id
              LEFT JOIN paper_actuals a ON a.id=t.forecast_id
              WHERE t.cohort=? ORDER BY t.frozen,t.forecast_id""",
        (cohort,),
    ):
        p = forecasts.get(row["forecast_id"])
        if not p or (row["call_id"] and row["provider"] not in sources):
            raise ValueError
        obj = json.loads(row["body"])
        stamp = events._time(row["frozen"]).timestamp() * 1000
        if (
            row["sha"] != digest(row["body"].encode())
            or not p["registered"] <= stamp < p["expires"]
            or obj["A"] != [p["probability"], p["expected"]]
            or obj["forecast_id"] != row["forecast_id"]
            or obj["call_id"] != row["call_id"]
            or obj["frozen"] != row["frozen"]
        ):
            raise ValueError
        if obj["features"] is not None and row["part_id"] not in verified:
            _verify_partition(db, row)
            verified.add(row["part_id"])
        obj.update(actual=p["actual"], snapshot=p["snapshot"])
        if p["actual"] is not None:
            actual = json.loads(row["outcome"])
            obj.update(
                ready=events._time(actual["ready_at"]),
                exit=actual["exit"],
                terminal=actual["snapshot"],
            )
        rows.append(obj)
    _snapshots([s for r in rows for s in (r["snapshot"], r.get("terminal")) if s])
    return rows


def _forecasts(db, now):
    # Reuse the independent verifier's receipt, seal, expiry and maturity checks.
    return evidence._forecast_evidence(db, evidence._receipts(db), now)[0]


def freeze(db, cfg):
    sources = _sources()
    stamp = events.utc()
    if (
        not sources
        or not sql(
            db,
            """SELECT 1 FROM paper_forecasts p
        LEFT JOIN model_event_trials t ON p.id=t.forecast_id WHERE p.model='fold-4'
        AND p.decision>=? AND t.forecast_id IS NULL LIMIT 1""",
            ((events._time(stamp) - timedelta(days=7)).date().isoformat(),),
        ).fetchone()
    ):
        return 0
    now = events._time(stamp)
    forecasts = _forecasts(db, now)
    history = {}
    latency = {}
    count = 0
    for pid, p in forecasts.items():
        if (
            p["actual"] is not None
            or not p["registered"] <= now.timestamp() * 1000 < p["expires"]
        ):
            continue
        cohort = _cohort(p, cfg)
        if cohort not in history:
            history[cohort] = _read(db, forecasts, cohort, sources)
            _snapshots([p["snapshot"]])
        if any(r["forecast_id"] == pid for r in history[cohort]):
            continue
        prior = [
            r
            for r in history[cohort]
            if r["features"]
            and r["actual"] is not None
            and r["ready"].timestamp() * 1000 < p["registered"]
        ]
        source, x, state = _lookup(db, p, cfg, sources)
        a = [p["probability"], p["expected"]]
        start = time.perf_counter_ns()
        b, c, weight = _fit(prior, x, a)
        elapsed = (time.perf_counter_ns() - start) / 1_000_000
        frozen = events.utc()
        if events._time(frozen).timestamp() * 1000 >= p["expires"]:
            raise ValueError("已超过前瞻登记截止时间")
        decision = sql(
            db, "SELECT decision FROM paper_forecasts WHERE id=?", (pid,)
        ).fetchone()["decision"]
        day_key = (p["run"], decision)
        if day_key not in latency:
            day = sql(
                db, "SELECT body FROM paper_days WHERE run_id=? AND day=?", day_key
            ).fetchone()
            us = json.loads(day["body"]).get("pipeline_us", {}).get("inference")
            latency[day_key] = us / 1000 if isinstance(us, int) and us >= 0 else None
        item = dict(
            forecast_id=pid,
            call_id=source["id"] if source else None,
            day=decision,
            frozen=frozen,
            A=a,
            B=b,
            C=c,
            weight=weight,
            state=state,
            features=x,
            calibration_n=len(prior),
            local_batch_ms=latency[day_key],
            external_ms=source["elapsed_ms"] if source else None,
            fit_ms=elapsed,
        )
        body = events._json(item)
        count += sql(
            db,
            """INSERT INTO model_event_trials VALUES(?,?,?,?,?,?)
                   ON CONFLICT(forecast_id) DO NOTHING""",
            (pid, item["call_id"], cohort, frozen, body, digest(body.encode())),
        ).rowcount
    return count


def _metrics(rows, group):
    pairs = [
        dict(probability=r[group][0], expected=r[group][1], actual=r["actual"])
        for r in rows
    ]
    result = evidence._metrics(pairs)
    result.update(
        accuracy=result["direction_accuracy"],
        paper_return=None,
        transaction_cost=None,
        max_drawdown=None,
        proxy_return=None,
        proxy_cost=None,
        proxy_drawdown=None,
        rank_ic=None,
        ece=None,
        tail_recall=None,
    )
    if not pairs:
        return result
    dates = defaultdict(list)
    buckets = defaultdict(list)
    for row in rows:
        dates[row["day"]].append(row)
        buckets[min(9, int(row[group][0] * 10))].append(
            row[group][0] - float(row["actual"] > 0)
        )
    result["ece"] = sum(abs(sum(v)) for v in buckets.values()) / len(pairs)
    crash = [r for r in pairs if r["actual"] <= -0.1]
    result["tail_recall"] = (
        sum(r["expected"] < 0 for r in crash) / len(crash) if crash else None
    )
    rank = []
    nav = peak = 1.0
    drawdown = costs = 0
    end = ""
    for day, values in sorted(dates.items()):
        if (
            len(values) >= 3
            and len({r[group][1] for r in values}) > 1
            and len({r["actual"] for r in values}) > 1
        ):
            from scipy.stats import spearmanr

            rank.append(
                float(
                    spearmanr(
                        [r[group][1] for r in values], [r["actual"] for r in values]
                    ).statistic
                )
            )
        if day <= end:
            continue
        # Non-overlapping long-only research proxy, never attributed to an execution ledger.
        end = values[0]["exit"]
        picks = [r for r in values if r[group][0] > 0.5 and r[group][1] > 0]
        if picks:
            fees = 2 * (SINGLE * nav * COST_BP / 10000 + len(picks) * FEE / CAPITAL)
            costs += fees
            nav += nav * SINGLE * float(np.mean([r["actual"] for r in picks])) - fees
            peak = max(nav, peak)
            drawdown = max(drawdown, 1 - nav / peak)
    result.update(
        rank_ic=float(np.mean(rank)) if rank else None,
        proxy_return=nav - 1,
        proxy_drawdown=drawdown,
        proxy_cost=costs,
    )
    return result


def compare(db):
    cfg, _, _ = events._config()
    result = dict(
        state="PENDING",
        reason="待验证，尚无授权且可配对的真实前瞻样本",
        samples=0,
        groups={g: _metrics([], g) for g in "ABC"},
        winner=None,
        incremental_return=None,
        incremental_cost_usd=None,
        retained="A",
        external_weight=0,
        formal=False,
        version=VERSION,
    )
    sources = _sources()
    if not cfg or not sources:
        return result
    last = sql(
        db,
        "SELECT forecast_id,cohort FROM model_event_trials ORDER BY frozen DESC LIMIT 1",
    ).fetchone()
    if not last:
        return result
    try:
        forecasts = _forecasts(db, events._time(events.utc()))
        if _cohort(forecasts[last["forecast_id"]], cfg) != last["cohort"]:
            return result
        rows = _read(db, forecasts, last["cohort"], sources)
    except (ValueError, KeyError, TypeError, ArithmeticError, IndexError, OSError):
        return dict(result, state="BLOCKED", reason="前瞻证据或授权校验失败")
    scored = [r for r in rows if r["actual"] is not None and r["B"] and r["C"]]
    if not rows:
        return result
    billed = sql(
        db,
        """SELECT sum(r.cost) AS paid,count(*) AS n,count(r.cost) AS known,
           sum(CASE WHEN r.state='COMPLETED' THEN 1 ELSE 0 END) AS ok FROM model_event_calls c
           LEFT JOIN model_event_results r ON c.id=r.call_id WHERE c.model=? AND c.prompt=?""",
        (cfg.model, events.PROMPT),
    ).fetchone()
    paid = (
        int(billed["paid"] or 0) / events.MICRO
        if billed["known"] == billed["n"]
        else None
    )
    groups = {g: _metrics(scored, g) for g in "ABC"}
    for g, m in groups.items():
        m.update(
            api_cost_usd=0 if g == "A" else paid,
            missing_rate=0
            if g == "A"
            else sum(r["state"] == "MISSING" for r in rows) / len(rows),
            refusal_rate=0
            if g == "A"
            else sum(r["state"] == "REFUSED" for r in rows) / len(rows),
            abstention_rate=sum(r[g] is None for r in rows) / len(rows),
        )
        for metric in ("local_batch_ms", "external_ms", "fit_ms"):
            times = [r[metric] for r in scored if r[metric] is not None]
            if (g == "A" and metric != "local_batch_ms") or (
                g == "B" and metric == "local_batch_ms"
            ):
                times = []
            m[metric] = float(np.mean(times)) if times else None
    latest = rows[-1]
    result.update(
        samples=len(scored),
        frozen=len(rows),
        groups=groups,
        cohort=last["cohort"],
        incremental_cost_usd=paid,
        api_success_rate=billed["ok"] / billed["n"] if billed["n"] else None,
        reason="待验证，事件校准样本不足或前瞻结果尚未到期",
        latest={
            k: latest[k]
            for k in (
                "day",
                "A",
                "B",
                "C",
                "state",
                "weight",
                "calibration_n",
                "external_ms",
                "fit_ms",
            )
        },
    )
    if scored:
        a, c = groups["A"], groups["C"]
        delta = c["proxy_return"] - a["proxy_return"]
        days = len({r["day"] for r in scored})
        net = delta - paid * 100 / CAPITAL if paid is not None else None
        result.update(
            state="RESEARCH",
            reason="暂无可核验的配对成交，保留本地模型",
            days=days,
            proxy_incremental_return=delta,
            proxy_net_after_api=net,
            proxy_improved=(
                days >= FORWARD_MIN
                and net is not None
                and net > 0
                and c["brier"] < a["brier"]
                and c["proxy_drawdown"] <= a["proxy_drawdown"]
            ),
        )
    from .model_books import measure
    try:
        measure(db,result,rows)
    except (ValueError,KeyError,TypeError,ArithmeticError,OSError):
        result.update(state="BLOCKED",reason="对照账本校验失败，禁止归因及晋升",incremental_return=None)
    return result
