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
    key = (jobs.ROOT, report["run_id"], report["finished"], scope, window, regime)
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


def quality(report, horizon, scope, window, regime, other=None):
    plan = report["protocol"].get("learning") or {}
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
