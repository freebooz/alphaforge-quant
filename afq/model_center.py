"""Evidence views for versioned models. No mutation or inference on read."""

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import jobs, model_events
from .competition import calibration, ece, series_ic, avg
from .policy import TRIAL_BUDGET
from .research import PREDICTION_STATES


def overview():
    from .model_runtime import efficiency

    today = (
        datetime.now(timezone.utc)
        .astimezone(ZoneInfo("America/New_York"))
        .date()
        .isoformat()
    )
    with jobs.connect() as db:
        sql = jobs.sql
        counts = {
            r["state"]: r["n"]
            for r in sql(
                db, "SELECT state,count(*) AS n FROM model_registry GROUP BY state"
            )
        }
        plan = sql(db, "SELECT enabled,body,note FROM automation WHERE id=1").fetchone()
        config = json.loads(plan["body"]) if plan else {}
        job = sql(
            db,
            "SELECT id,note,updated_at FROM jobs WHERE state='running' ORDER BY updated_at DESC LIMIT 1",
        ).fetchone()
        logs = [
            dict(r)
            for r in sql(
                db,
                """SELECT m.run_id,m.state,m.version,m.reason,j.updated_at,
               j.id,e.hypothesis,e.previous_run FROM model_registry m JOIN jobs j ON m.run_id=j.run_id
               LEFT JOIN model_experiments e ON e.job_id=j.id ORDER BY j.created_at DESC LIMIT 100""",
            )
        ]
        for row in logs:
            if row["hypothesis"]:
                row["hypothesis"] = json.loads(row["hypothesis"])
        from .autonomous_evaluation import _forecast_evidence, _receipts

        warning = None
        try:
            verified, cohorts = _forecast_evidence(
                db, _receipts(db), datetime.now(timezone.utc)
            )
        except (
            ValueError,
            KeyError,
            TypeError,
            AssertionError,
            IndexError,
            ArithmeticError,
        ):
            verified, cohorts = {}, []
            warning = "前瞻收据或到期记录复核失败，停止计入有效样本"
        symbols = {
            v["symbol"]
            for key, v in verified.items()
            if key.endswith("-forward") and key[33:43] == today
        }
        from .policy import FAMILY

        spent = sql(
            db, "SELECT attempts FROM trial_counters WHERE family=?", (FAMILY,)
        ).fetchone()
        for cohort in cohorts:
            # Only expose counts here. Outcome statistics require checked(), rights
            # and the independent holdout guard in the scoped diagnostics endpoint.
            cohort.pop("metrics", None)
            items = [
                (key[33:43], v)
                for key, v in verified.items()
                if (v["run"], v["version"]) == (cohort["run_id"], cohort["version"])
            ]
            mature = [day for day, v in items if v["actual"] is not None]
            cohort.update(
                samples=len(mature),
                mature_days=len(set(mature)),
                today=sum(day == today for day, _ in items),
                total=len(items),
            )
        watermark = sql(
            db,
            """SELECT (SELECT count(*) FROM path_actuals) AS labels,
            (SELECT count(*) FROM forward_plans) AS plans,
            (SELECT count(*) FROM forward_verdicts) AS verdicts""",
        ).fetchone()
        return dict(
            watermark=json.dumps(dict(watermark), sort_keys=True),
            efficiency=efficiency(db, config),
            updated_at=datetime.now(timezone.utc).isoformat(),
            counts=counts,
            today=today,
            verified_symbols=len(symbols),
            cohorts=cohorts,
            settled=sum(v["actual"] is not None for v in verified.values()),
            warning=warning,
            attempts=spent["attempts"] if spent else 0,
            budget=TRIAL_BUDGET,
            job=dict(job) if job else None,
            history=logs,
            enabled=bool(plan and plan["enabled"]),
            note=plan["note"] if plan else "尚未绑定自动计划",
            recovery=config.get("last_recovery"),
            monitor=config.get("monitor"),
            hypothesis=config.get("hypothesis"),
            provider=model_events.status(db),
            comparison=model_events.compare(db),
        )


def roc(scores, truth):
    """Aggregate ties before measuring area. Undefined when a class is absent."""
    n = int(truth.sum())
    if not n or n == len(truth):
        return None, []
    indices = np.argsort(-scores, kind="stable")
    end = np.r_[np.where(np.diff(scores[indices]))[0], len(scores) - 1]
    tp = np.cumsum(truth[indices])[end]
    tpr = np.r_[0, tp / n]
    fpr = np.r_[0, (end + 1 - tp) / (len(truth) - n)]
    area = float((np.diff(fpr) * (tpr[1:] + tpr[:-1]) / 2).sum())
    grid = np.linspace(0, 1, 51)
    return area, np.interp(grid, fpr, tpr).tolist()


def _samples(report, h, scope, *, batch=None):
    run = report["run_id"]
    out = jobs.data_root() / "runs" / run
    if scope in ("forward", "shadow"):
        from .autonomous_evaluation import _forecast_evidence, _receipts
        from .trials import protected

        if (batch is None or "days" not in batch) and protected(
            report["snapshot"]["end"], datetime.now(timezone.utc).date().isoformat()
        ):
            raise ValueError("独立终检未封存，暂不展开前瞻结果")
        now = datetime.now(timezone.utc)
        records = []
        with jobs.connect() as db:
            cache = {} if batch is None else batch
            if "days" not in cache:
                cache["valid"] = (
                    _forecast_evidence(db, _receipts(db), now)[0]
                    if scope == "forward"
                    else {}
                )
                cache["days"] = {
                    r["day"]: (r["snapshot"], json.loads(r["body"]))
                    for r in jobs.sql(
                        db, "SELECT * FROM paper_days WHERE run_id=?", (run,)
                    )
                }
            valid, days = cache["valid"], cache["days"]
            for r in jobs.sql(
                db,
                """SELECT a.id,a.body,p.body AS forecast FROM path_actuals a
                     JOIN paper_forecasts p ON p.id=a.id AND p.run_id=a.run_id
                     WHERE a.run_id=? AND a.horizon=?""",
                (run, h),
            ):
                if scope == "forward" and r["id"] not in valid:
                    continue
                p, a = json.loads(r["forecast"]), json.loads(r["body"])
                sid, origin = days.get(p["decision"], (None, {}))
                if scope == "shadow" and not (
                    origin.get("model_state") == "shadow"
                    and origin.get("archive") is False
                    and all(
                        origin.get(k) is True
                        for k in ("prospective", "timely", "reconciled")
                    )
                    and p["snapshot"] == sid
                    and p["environment"] == "shadow"
                    and p["model"] == "fold-4"
                    and p["recorded_at"] == origin.get("recorded_at")
                ):
                    continue
                terminal, day = days.get(a["exit"], (None, {}))
                if (
                    day.get("timely") is not True
                    or day.get("archive") is not False
                    or terminal != a["snapshot"]
                    or not p.get("eligible")
                ):
                    continue
                if (
                    a["id"] != p["id"]
                    or a["horizon"] != h
                    or not pd.Timestamp(p["recorded_at"])
                    < pd.Timestamp(a["ready_at"])
                    <= pd.Timestamp(a["recorded_at"])
                    <= now
                    or not np.isclose(
                        a["observed_return"] - p[f"h{h}_return"], a["error"]
                    )
                ):
                    raise ValueError("前瞻标签与冻结预测不符")
                records.append(
                    {**p, **a, "review_version": origin.get("model_version")}
                )
        if len({r["review_version"] for r in records}) > 1:
            raise ValueError("存在多个审查版本，禁止合并计算")
        return pd.DataFrame(records)
    prefix = f"h{h}_"
    fields = ["id", "decision", "symbol", "eligible", "model"] + [
        prefix + k
        for k in (
            "return",
            "rank",
            "up",
            "three",
            "flat",
            "down",
            "state",
            "raw_up",
            "extreme",
            "illiquid",
            "stop",
        )
    ]
    cache = {} if batch is None else batch
    if "preds" not in cache:
        env = "historical" if scope == "historical" else "paper-replay"
        preds = pd.read_parquet(
            out / "predictions.parquet",
            columns=fields if batch is None else None,
            filters=[("environment", "=", env)],
        )
        cache["preds"] = preds[
            preds.eligible
            & ((preds.model == "incremental") == (scope == "incremental"))
        ]
        last = report["backtest" if scope == "historical" else "paper"]["dates"][-1]
        filters = [("exit", "<=", last)]
        if batch is None:
            filters.append(("horizon", "=", h))
        cache["labels"] = pd.read_parquet(
            out / "path-outcomes.parquet", filters=filters
        )
    if batch is not None:
        fields.extend(
            k
            for k in (
                "regime_id",
                prefix + "baseline",
                prefix + "prior_up",
                prefix + "excess",
                prefix + "lower",
                prefix + "upper",
            )
            if k in cache["preds"]
        )
    preds = cache["preds"][fields]
    labels = cache["labels"]
    labels = labels[labels.horizon == h]
    result = preds.merge(labels, on="id", validate="one_to_one")
    if (
        scope == "historical"
        and len(result) != report["competition"]["horizons"][str(h)]["count"]
    ):
        raise ValueError("独立样本数与封存评估不一致")
    return result


def diagnostics(report, h, scope, symbol=None):
    from .center_rights import snapshot

    plan = report["protocol"].get("learning") or {}
    if not plan.get("network") or h not in plan["periods"]:
        raise ValueError("需要对应周期的 V5 训练记录")
    if scope not in ("historical", "paper-replay", "incremental", "forward"):
        raise ValueError("预测范围非法")
    snapshot(report["snapshot"], "validation", "factor")
    frame = _samples(report, h, scope)
    return describe(frame, h, scope, symbol)


def describe(frame, h, scope, symbol=None):
    if frame.empty:
        return dict(
            count=0, scope=scope, horizon=h, reason="没有符合到期及来源要求的样本"
        )
    if symbol:
        frame = frame[frame.symbol == symbol]
        if frame.empty:
            raise ValueError("当前范围没有该证券")
    frame = frame.sort_values(["decision", "symbol"])
    prefix = f"h{h}_"

    def col(key):
        return frame[prefix + key].to_numpy()

    target = (frame.direction == 1).to_numpy()
    p = col("up")
    curve = calibration(p, target)
    auc, line = roc(p, target)
    classes = frame.direction.to_numpy(int) + 1
    chosen = col("three").astype(int) + 1
    cm = np.bincount(3 * classes + chosen, minlength=9).reshape(3, 3)

    def matrix(key):
        return frame.pivot(index="decision", columns="symbol", values=key).to_numpy(
            float
        )

    fresh = matrix("observed_return")
    use = np.isfinite(fresh)
    ic = series_ic(matrix(prefix + "return"), fresh, use)
    rank_ic = series_ic(matrix(prefix + "rank"), fresh, use, rank=True)
    daily = frame.groupby("decision", sort=True)
    raw = pd.DataFrame(
        dict(
            ic=ic,
            rank_ic=rank_ic,
            accuracy=daily.correct.mean().to_numpy(),
            direction=pd.Series((p > 0.5) == target, index=frame.index)
            .groupby(frame.decision)
            .mean()
            .to_numpy(),
            mae=frame.error.abs().groupby(frame.decision).mean().to_numpy(),
            brier=pd.Series(np.square(p - target), index=frame.index)
            .groupby(frame.decision)
            .mean()
            .to_numpy(),
        ),
        index=daily.size().index,
    )
    drift = {}
    if len(raw) >= 120:
        from scipy.stats import ks_2samp, wasserstein_distance

        early = frame[frame.decision <= raw.index[59]][prefix + "up"].to_numpy()
        recent = frame[frame.decision >= raw.index[-60]][prefix + "up"].to_numpy()

        def dist(v):
            c = np.histogram(v, bins=np.linspace(0, 1, 11))[0] + 0.5
            return c / c.sum()

        a, b = dist(early), dist(recent)
        drift = dict(
            psi=float(((b - a) * np.log(b / a)).sum()),
            ks=float(ks_2samp(early, recent).statistic),
            wasserstein=float(wasserstein_distance(early, recent)),
        )
    rolling = raw.rolling(20, min_periods=1).mean().iloc[-250:]
    series = {k: json.loads(rolling[k].to_json(orient="values")) for k in rolling}
    if symbol:
        series.update(
            predicted=col("return")[-250:].tolist(),
            actual=frame.observed_return.tail(250).tolist(),
            error=frame.error.tail(250).tolist(),
        )
    risk = {}
    for key in ("extreme", "illiquid", "stop"):
        flag = frame[key].to_numpy()
        score = col(key)
        risk[key] = dict(
            frequency=float(flag.mean()),
            probability=float(score.mean()),
            brier=float(np.square(score - flag).mean()),
            auc=roc(score, flag > 0)[0],
        )
    valid = col("state") == 0
    return dict(
        scope=scope,
        horizon=h,
        count=len(frame),
        dates=len(raw),
        coverage=float(frame.covered.mean()),
        start=raw.index[0],
        end=raw.index[-1],
        ic=avg(ic),
        rank_ic=avg(rank_ic),
        rank_days=int(np.isfinite(rank_ic).sum()),
        rank_std=float(np.nanstd(rank_ic, ddof=1))
        if np.isfinite(rank_ic).sum() > 1
        else None,
        positive_rank=avg((rank_ic[np.isfinite(rank_ic)] > 0).astype(float)),
        auc=auc,
        roc=line,
        calibration=curve,
        confidence_gap=ece(curve),
        confusion=cm.tolist(),
        risk=risk,
        drift=drift,
        up_brier=float(np.square(p - target).mean()),
        raw_brier=float(np.square(col("raw_up") - target).mean()),
        accuracy=float(frame.correct.mean()),
        mae=float(frame.error.abs().mean()),
        bias=float(-frame.error.mean()),
        observed=float(target.mean()),
        valid_count=int(valid.sum()),
        valid_accuracy=avg(frame.correct.to_numpy()[valid]),
        reasons={
            PREDICTION_STATES[int(k)]: int(n)
            for k, n in frame[prefix + "state"].value_counts().items()
        },
        failures={str(k): int(n) for k, n in frame.cause.value_counts().items()},
        rolling=dict(days=rolling.index.tolist(), series=series),
    )
