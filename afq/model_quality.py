"""Scoped V5 diagnostics for the model workspace, on sealed evidence only."""

from collections import OrderedDict
from threading import Lock

import numpy as np
import pandas as pd

from . import center_rights, competition, jobs
from .data import digest, utc
from .model_center import _samples, describe

# Only derived statistics for immutable reports. Re-check integrity and grants
# before every lookup. Never cache provisional, shadow or forward observations.
_cache = OrderedDict()
_lock = Lock()
STATIC = ("historical", "paper-replay", "incremental")


def select(frame, window, regime):
    if frame.empty:
        return frame
    if regime != -1:
        if "regime_id" not in frame:
            raise ValueError("该实验没有冻结市场状态")
        frame = frame[frame.regime_id == regime]
    frame = frame.sort_values(["decision", "symbol"])
    if window:
        frame = frame[frame.decision.isin(frame.decision.unique()[-window:])]
    return frame.reset_index(drop=True)


def metrics(frame, h, scope):
    result = describe(frame, h, scope)
    if frame.empty:
        return result
    prefix = f"h{h}_"
    up = frame[prefix + "up"].to_numpy()
    actual = (frame.direction == 1).to_numpy()
    prior = frame.get(prefix + "prior_up")
    base = frame.get(prefix + "baseline")
    brier = (
        float(np.square(prior.to_numpy() - actual).mean())
        if prior is not None
        else None
    )
    mae = float(abs(frame.observed_return - base).mean()) if base is not None else None
    rank = frame.groupby("decision")[prefix + "rank"].nunique()
    separate = float((rank > 1).mean())
    rules = competition.RULES
    sufficient = len(frame) >= rules["min_sample"]
    concerns = (
        competition.diagnose(up, actual, separate >= rules["minimum_rank_days"])
        if sufficient
        else []
    )
    std = result["rank_std"]
    result.update(
        sufficient=sufficient,
        warnings=concerns,
        review_version=int(frame.review_version.iloc[0])
        if "review_version" in frame
        else None,
        direction_accuracy=float(((up > 0.5) == actual).mean()),
        always_up=float(actual.mean()),
        prior_brier=brier,
        skill=1 - result["up_brier"] / brier if brier else None,
        mean_mae=mae,
        error_gain=1 - result["mae"] / mae if mae else None,
        ece_raw=competition.ece(
            competition.calibration(frame[prefix + "raw_up"].to_numpy(), actual)
        ),
        icir=result["rank_ic"] / std if std and std > 1e-12 else None,
        flat_days=int((rank == 1).sum()),
        symbols_per_day=len(frame) / result["dates"],
        width=float((frame[prefix + "upper"] - frame[prefix + "lower"]).mean())
        if prefix + "upper" in frame
        else None,
        volatility_mae=float(frame.volatility_error.abs().mean())
        if "volatility_error" in frame
        else None,
        drawdown_mae=float(frame.drawdown_error.abs().mean())
        if "drawdown_error" in frame
        else None,
        excess_mae=float((frame.excess - frame[prefix + "excess"]).abs().mean())
        if prefix + "excess" in frame
        else None,
    )
    return result


def evaluate(report, scope, window, regime):
    plan = report["protocol"].get("learning") or {}
    if not plan.get("network"):
        raise ValueError("需要已封存的八周期实验")
    if (
        scope not in (*STATIC, "forward", "shadow")
        or window not in (0, 20, 60, 120, 250)
        or regime not in (-1, 0, 1, 2)
    ):
        raise ValueError("验证范围、决策日窗口或市场状态无效")
    center_rights.snapshot(report["snapshot"], "validation", "factor")
    key = (jobs.data_root(), report["run_id"], report["finished"], scope, window, regime)
    if scope in STATIC:
        with _lock:
            if key in _cache:
                _cache.move_to_end(key)
                return _cache[key]
    rows, samples, batch = {}, {}, {}
    for h in plan["periods"]:
        frame = select(_samples(report, h, scope, batch=batch), window, regime)
        rows[h] = metrics(frame, h, scope)
        if not frame.empty:
            paired = frame[
                ["decision", "symbol", "exit", "direction", "observed_return"]
            ]
            samples[h] = digest(
                pd.util.hash_pandas_object(paired, index=False).values.tobytes()
            )
    if scope in STATIC:
        with _lock:
            _cache[key] = rows, samples
            while len(_cache) > 16:
                _cache.popitem(last=False)
    return rows, samples


def sealed_diagnostics(report):
    """Original test statistics only. Never infer forward outcomes from a replay."""
    d = report.get("diagnostics") or {}
    fields = ("count", "hit_rate", "up_share", "predicted_up_share", "majority_accuracy",
              "balanced_accuracy", "mcc", "auc", "brier", "mae", "logloss", "below_q10")
    metrics = {key: d.get(key) for key in fields}
    metrics["rank_ic"] = (d.get("rank_ic") or {}).get("ensemble")
    folds = []
    suggestions = []
    for model in report.get("models") or []:
        info = model.get("diagnostics") or {}
        issues = []
        share = info.get("predicted_up_share")
        if share in (0, 1):
            issues.append("方向单一")
        elif share is not None and min(share, 1-share) < 0.01:
            issues.append("少数方向不足 1%")
        if info.get("hit_rate") is not None and info.get("majority_accuracy") is not None:
            if info["hit_rate"] <= info["majority_accuracy"]:
                issues.append("未超过多数类基线")
        if issues:
            suggestions.append("按时间折核对标签分布，固定样本对照类别加权与多数类基线，比较平衡准确率和 MCC")
        folds.append(dict(name=model.get("model"), count=info.get("count"),
                          share=share, accuracy=info.get("hit_rate"), issues=issues))
    blockers = (report.get("validation") or {}).get("blockers") or []
    if blockers:
        suggestions.append("冻结原始成本和容量假设，复测净超额、回撤及压力情景")
    if not suggestions and (report.get("gate") or {}).get("status") == "rejected":
        suggestions.append("复核拒绝原因与样本覆盖，登记独立对照实验后再评估")
    return dict(metrics=metrics, folds=folds, blockers=blockers,
                suggestions=list(dict.fromkeys(suggestions)))


def quality(report, horizon, scope, window, regime, other=None):
    plan = report["protocol"].get("learning") or {}
    version = report["protocol"].get("version")
    if not plan and version in {"AFM-1.0-price-v1", "AFM-1.1-price-v2", "AFM-1.2-pit-v3"}:
        if scope != "historical" or regime != -1 or horizon != report["protocol"].get("horizon"):
            raise ValueError("历史协议仅支持原始周期的封存历史评估")
        if window not in (0, 60):
            raise ValueError("历史协议不支持重新切分窗口")
        return dict(legacy=True, run_id=report["run_id"], protocol=version, scope=scope, horizon=horizon,
                    window=0, as_of=utc(), matrix=[], selected=None,
                    mismatch="历史协议缺少可配对的逐样本证据" if other else None,
                    **sealed_diagnostics(report))
    if horizon not in plan.get("periods", []):
        raise ValueError("预测周期不可用")
    rows, samples = evaluate(report, scope, window, regime)
    fields = (
        "horizon",
        "count",
        "dates",
        "start",
        "end",
        "rank_ic",
        "direction_accuracy",
        "always_up",
        "accuracy",
        "up_brier",
        "confidence_gap",
        "mae",
        "coverage",
        "sufficient",
        "volatility_mae",
        "drawdown_mae",
        "excess_mae",
        "valid_count",
        "reason",
        "width",
    )
    response = dict(
        run_id=report["run_id"],
        scope=scope,
        window=window,
        regime=regime,
        as_of=utc(),
        selected=rows[horizon],
        minimum=competition.RULES["min_sample"],
        coverage_target=plan.get("coverage"),
        matrix=[{k: rec.get(k) for k in fields} for rec in rows.values()],
    )
    if not other:
        return response
    # The full and incremental models of one run share the replay cohort.
    paired_scope = scope
    if other["run_id"] == report["run_id"]:
        if scope not in ("incremental", "paper-replay"):
            return dict(response, mismatch="同一实验仅支持留出回放与增量回放配对")
        paired_scope = "incremental" if scope == "paper-replay" else "paper-replay"

    def identity(r):
        protocol = r["protocol"]
        spec = protocol.get("learning") or {}
        return (
            r["snapshot"]["snapshot"],
            protocol["version"],
            protocol.get("axis"),
            spec.get("version"),
            spec.get("band_bp"),
            spec.get("cost"),
        )

    if scope not in STATIC or identity(report) != identity(other):
        return dict(response, mismatch="仅比较同快照、同证券池、同标签协议的已封存回放")
    baseline, keys = evaluate(other, paired_scope, window, regime)
    if horizon not in samples or samples[horizon] != keys.get(horizon):
        return dict(
            response, mismatch="决策日、证券、到期标签或有效样本不一致，无法配对"
        )
    return dict(response, comparison=baseline[horizon], compared_run=other["run_id"])
