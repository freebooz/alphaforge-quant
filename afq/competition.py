"""Out-of-sample diagnostics. No thresholds fitted to predictions or realized P&L."""

import numpy as np
from scipy.stats import rankdata
from .outcomes import HORIZONS

PROTOCOL = "AFQ-12"
RULES = dict(
    min_probability_std=0.001,
    min_class_share=0.01,
    max_ece=0.15,
    min_sample=100,
    minimum_rank_days=0.9,
    horizons=list(HORIZONS),
    calibration_bins=10,
    probability_weights=[1 / 3] * 3,
    selection="train correlations < 0.98",
    model="TCN + LambdaRank / linear + binary & L2 trees",
    capacity_usd=[100000, 1000000, 10000000],
    execution_bp=[10, 15, 25],
    sensitivities_usd=[0, 600, 2400],
)
MODELS = {
    "linear": ("linear_probability", "linear", "linear"),
    "rolling": ("rolling_probability", "rolling", "rolling"),
    "lightgbm": ("lightgbm_probability", "lightgbm_return", "lightgbm"),
    "tcn": ("tcn_probability", "tcn_return", "tcn"),
    "ensemble": ("probability", "expected_return", "ensemble"),
}


def baselines(x, names, seed):
    return dict(
        momentum=x[..., names.index("momentum_skip")],
        moving_average=x[..., names.index("ma_60")],
        low_vol=-x[..., names.index("vol_20")],
        random=np.random.default_rng(seed).random(x.shape[:2]),
    )


def series_ic(a, b, use, *, rank=False):
    """One correlation per date. Constant days have undefined correlation."""

    def centered(arr):
        arr = np.where(use, arr, np.nan).astype(float)
        if rank:
            arr = rankdata(arr, axis=1, nan_policy="omit")
        avg = np.nansum(arr, axis=1) / use.sum(axis=1).clip(min=1)
        return np.nan_to_num(arr - avg[:, None])

    x, y = centered(a), centered(b)
    scale = np.linalg.norm(x, axis=1) * np.linalg.norm(y, axis=1)
    return np.divide(
        (x * y).sum(axis=1), scale, out=np.full(len(x), np.nan), where=scale > 1e-14
    )


def avg(values):
    valid = np.asarray(values)
    valid = valid[np.isfinite(valid)]
    return float(valid.mean()) if len(valid) else None


def calibration(p, y):
    bins = np.minimum((p * 10).astype(int), 9)
    return [
        dict(
            bin=int(k),
            count=int((bins == k).sum()),
            probability=float(p[bins == k].mean()),
            observed=float((y[bins == k] > 0).mean()),
        )
        for k in np.unique(bins)
    ]


def ece(curve):
    return sum(abs(v["probability"] - v["observed"]) * v["count"] for v in curve) / sum(
        v["count"] for v in curve
    )


def diagnose(p, y, separable):
    if not len(p) or not np.isfinite(p).all() or (p < 0).any() or (p > 1).any():
        return ["无有效概率"]
    reasons = []
    if (p > 0.5).all() or (p <= 0.5).all():
        reasons.append("方向单一")
    elif min((p > 0.5).mean(), (p <= 0.5).mean()) < RULES["min_class_share"]:
        reasons.append("少数方向不足 1%")
    if p.std() < RULES["min_probability_std"]:
        reasons.append("概率近常数")
    if not separable:
        reasons.append("截面分数缺少区分度")
    if ece(calibration(p, y)) > RULES["max_ece"]:
        reasons.append("分箱校准偏差过大")
    return reasons


def grouped(score, y, active):
    """Midrank ties stay in the same tercile. Average dates, not observations."""
    ranks = rankdata(np.where(active, score, np.nan), axis=1, nan_policy="omit")
    groups = np.floor((ranks - 0.5) * 3 / active.sum(axis=1, keepdims=True).clip(min=1))
    daily = []
    for i in range(3):
        count = (groups == i).sum(axis=1)
        daily.append(
            np.where(
                count > 0,
                np.where(groups == i, y, 0.0).sum(axis=1) / count.clip(min=1),
                np.nan,
            )
        )
    return [avg(v) for v in daily], avg(daily[2] - daily[0])


def evaluate(prob, expected, score, y, active):
    p, truth = prob[active].astype(float), y[active].astype(float)
    if (
        not len(p)
        or not all(
            np.isfinite(v).all() for v in (p, truth, expected[active], score[active])
        )
        or np.any((p < 0) | (p > 1))
    ):
        raise ValueError("评估缺少有效可见的成熟预测")
    up, actual = p > 0.5, truth > 0
    tp = int((up & actual).sum())
    tn = int((~up & ~actual).sum())
    pos, neg = int(actual.sum()), int((~actual).sum())
    fp, fn = neg - tn, pos - tp
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / pos if pos else None
    denom = (pos * neg * (tp + fp) * (tn + fn)) ** 0.5
    mcc = (tp * tn - fp * fn) / denom if denom else 0.0
    auc = (
        float((rankdata(p)[actual].sum() - pos * (pos + 1) / 2) / (pos * neg))
        if pos * neg
        else None
    )
    # Stepwise average precision evaluated only at distinct thresholds, ties included.
    order = np.argsort(-p, kind="stable")
    last = np.flatnonzero(np.r_[np.diff(p[order]) != 0, True])
    cum = actual[order].cumsum()[last]
    ap = float((np.diff(np.r_[0, cum]) * cum / (last + 1)).sum() / pos) if pos else None
    curve = calibration(p, truth)
    err = expected[active] - truth
    ic = series_ic(score, y, active)
    rank = series_ic(score, y, active, rank=True)
    valid = ic[np.isfinite(ic)]
    # Eligibility never depends on the future label or whether the strategy traded.
    days = active.sum(axis=1) >= 2
    spread = np.max(np.where(active, score, -np.inf), axis=1) - np.min(
        np.where(active, score, np.inf), axis=1
    )
    separated = bool(
        days.any() and (spread[days] > 1e-8).mean() >= RULES["minimum_rank_days"]
    )
    reasons = diagnose(p, truth, separated)
    groups, ls = grouped(score, y, active)
    bounded = np.clip(p, 1e-7, 1 - 1e-7)
    return dict(
        count=len(p),
        accuracy=(tp + tn) / len(p),
        balanced_accuracy=(tp / pos + tn / neg) / 2 if pos * neg else None,
        precision=precision,
        recall=recall,
        f1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
        confusion=dict(tp=tp, tn=tn, fp=fp, fn=fn),
        mcc=mcc,
        auc=auc,
        pr_auc=ap,
        brier=float(np.mean((p - actual) ** 2)),
        logloss=float(-np.mean(np.where(actual, np.log(bounded), np.log1p(-bounded)))),
        mae=float(abs(err).mean()),
        rmse=float(np.sqrt((err**2).mean())),
        ic=avg(ic),
        rank_ic=avg(rank),
        ic_days=len(valid),
        groups=groups,
        long_short=ls,
        icir=float(valid.mean() / valid.std(ddof=1))
        if len(valid) > 1 and valid.std() > 1e-12
        else None,
        up_share=pos / len(p),
        predicted_up_share=float(up.mean()),
        probability_std=float(p.std()),
        probability_min=float(p.min()),
        probability_max=float(p.max()),
        calibration=curve,
        ece=ece(curve),
        degenerate=bool(reasons),
        reasons=reasons,
    )


def compare_models(pred, y, use):
    comparisons = {
        name: evaluate(pred[p], pred[r], pred[s], y, use)
        for name, (p, r, s) in MODELS.items()
    }
    if "ols" in pred:
        comparisons["sequence"]=evaluate(pred["sequence_probability"],pred["sequence_return"],pred["sequence"],y,use)
        for name in ("ols","lasso","elastic_net"):
            if name in pred and np.isfinite(pred[name][use]).all():
                comparisons[name]=evaluate(pred[name+"_probability"],pred[name],pred[name],y,use)
    return comparisons


def factors(x, y, active, names, card, targets):
    rows = []
    for j, name in enumerate(names):
        col = x[..., j]
        ic = series_ic(col, y, active)
        rank = series_ic(col, y, active, rank=True)
        groups, delta = grouped(col, y, active)
        ref = card["redundant"].get(str(j))
        chunks = [avg(part) for part in np.array_split(rank, 4)]
        defined = [k for k in chunks if k is not None]
        direction = avg(rank)
        stability = (
            (sum(v * direction > 0 for v in defined) / len(defined))
            if defined
            else None
        )
        rows.append(
            dict(
                name=name,
                ic=avg(ic),
                rank_ic=direction,
                stability=stability,
                selected=j in card["columns"],
                redundant_with=names[ref] if ref is not None else None,
                groups=groups,
                long_short=delta,
                quarters=chunks,
                decay={
                    str(h): avg(
                        series_ic(
                            col,
                            targets[h]["return"],
                            active & np.isfinite(targets[h]["return"]),
                            rank=True,
                        )
                    )
                    for h in HORIZONS
                },
            )
        )
    return rows


def horizon_metrics(targets, pred, active, start, end):
    summary = {}
    for h, t in targets.items():
        index = slice(start, end - h)
        mask = active[index]

        def values(k):
            return pred[f"h{h}_{k}"][index][mask]

        def truth(k):
            return t[k][index][mask]

        def mae(k):
            return float(np.mean(np.abs(values(k) - truth(k))))

        rank_ic = series_ic(
            pred[f"h{h}_rank"][index], t["return"][index], mask, rank=True
        )
        err = truth("return") - values("q10")
        summary[str(h)] = dict(
            count=int(mask.sum()),
            mae=mae("return"),
            excess_mae=mae("excess"),
            rank_ic=avg(rank_ic),
            volatility_mae=mae("volatility"),
            drawdown_mae=mae("drawdown"),
            net_mae=mae("net"),
            q10_hit=float(np.mean(err < 0)),
            pinball=float(np.mean(np.maximum(0.1 * err, -0.9 * err))),
            coverage=float(
                np.mean(
                    abs(truth("return") - values("return")) <= values("uncertainty")
                )
            ),
            three_accuracy=float(np.mean(values("three") == truth("three"))),
            three_counts={
                str(i): int((values("three") == i).sum()) for i in (-1, 0, 1)
            },
        )
        if f"h{h}_up" in pred:
            if h==20 and "garch_20" in pred:
                summary[str(h)]["garch_mae"]=float(np.abs(pred["garch_20"][index][mask]-truth("volatility")).mean())
            probabilities = np.column_stack([values(k) for k in ("down", "flat", "up")])
            labels = truth("three").astype(int) + 1
            chosen = values("three").astype(int) + 1
            matrix = np.bincount(3 * labels + chosen, minlength=9).reshape(3, 3)
            curve = calibration(probabilities[:, 2], labels == 2)
            curves = {
                k: calibration(probabilities[:, j], labels == j)
                for j, k in enumerate(("down", "flat", "up"))
            }
            loss = truth("return") - values("return")
            baseline = truth("return") - values("baseline")
            severe = truth("drawdown") >= 0.05
            flagged = values("drawdown") >= 0.05
            daily = series_ic(pred[f"h{h}_return"][index], t["return"][index], mask)
            summary[str(h)].update(
                brier=float(np.square(probabilities - np.eye(3)[labels]).sum(1).mean()),
                logloss=float(
                    -np.log(
                        probabilities[np.arange(len(labels)), labels].clip(1e-12)
                    ).mean()
                ),
                up_brier=float(np.square(values("up") - (labels == 2)).mean()),
                prior_brier=float(np.square(values("prior_up") - (labels == 2)).mean()),
                ece=ece(curve),
                calibration=curves,
                class_ece={k: ece(c) for k, c in curves.items()},
                confusion=matrix.tolist(),
                always_up=float((labels == 2).mean()),
                mse=float(np.mean(loss**2)),
                bias=float(-loss.mean()),
                rmse=float(np.sqrt(np.mean(loss**2))),
                ic=avg(daily),
                r2=float(1 - np.sum(loss**2) / np.sum(baseline**2))
                if np.any(baseline)
                else None,
                walk_mae=float(np.mean(abs(truth("return")))),
                mean_mae=float(np.mean(abs(baseline))),
                misses=avg(~flagged[severe]),
                false_alarms=avg(flagged[~severe]),
                extremes=int(severe.sum()),
                stop_first=int((truth("event") == -1).sum()),
                profit_first=int((truth("event") == 1).sum()),
                expired=int((truth("event") == 0).sum()),
            )
    return summary


def diagnostics(pred, extra, x, y, active, names, first, stop, targets, card):
    test = np.arange(first, stop - 20)
    last = np.arange(stop, len(y) - 20)

    def selection(src, ix):
        return {k: v[ix] for k, v in src.items()}

    main = compare_models(selection(pred, test), y[test], active[test])
    paper = compare_models(selection(pred, last), y[last], active[last])
    paper["incremental"] = compare_models(
        selection(extra, last), y[last], active[last]
    )["ensemble"]
    # At D0 only the trailing market return and volatility are known.
    vol = x[test, 0, names.index("market_vol")]
    trend = x[test, 0, names.index("market_return")]
    regime = np.where(vol >= 0.02, "high_vol", np.where(trend >= 0, "up", "down"))
    segmented = {}
    for k in np.unique(regime):
        ids = test[regime == k]
        if active[ids].any():
            segmented[str(k)] = compare_models(
                selection(pred, ids), y[ids], active[ids]
            )
    subset = {
        h: {"return": np.where((test + h < stop)[:, None], t["return"][test], np.nan)}
        for h, t in targets.items()
    }
    return dict(
        models=main,
        paper=paper,
        regimes=segmented,
        factors=factors(x[test], y[test], active[test], names, card, subset),
        horizons=horizon_metrics(targets, pred, active, first, stop),
    )


def conclude(result, notes, books, costs, robustness):
    blockers = []
    for n in notes[:4]:
        for reason in n["contest"]["ensemble"]["reasons"]:
            blockers.append(n["model"] + " · " + reason)
    for label in ("models", "paper"):
        stats = result[label]["ensemble"]
        if (
            stats["degenerate"]
            or stats["count"] < RULES["min_sample"]
            or stats["auc"] is None
        ):
            blockers.append(label + " · 主模型退化或有效样本不足")
    if costs is None:
        blockers.append("未登记增量运营成本")
    if not robustness["capacity_passed"]:
        blockers.append("扩大资金与流动性压力未通过")
    inc = result["paper"]["incremental"]
    full = result["paper"]["ensemble"]
    recent = books["incremental"]
    checks = dict(
        direction=bool(
            not inc["degenerate"]
            and inc["mcc"] > 0
            and inc["auc"]
            and inc["auc"] > 0.5
            and inc["accuracy"] > max(inc["up_share"], 1 - inc["up_share"])
        ),
        calibration=inc["brier"] <= full["brier"],
        error=inc["mae"] <= full["mae"],
        risk=not recent["frozen"] and bool(recent["metrics"]["trades"]),
        economics=recent["metrics"]["net_return"]
        > max(
            0,
            books["ensemble"]["metrics"]["net_return"],
            books["equal"]["metrics"]["net_return"],
        ),
    )
    return dict(
        **result,
        robustness=robustness,
        blockers=blockers,
        incremental_checks=checks,
        incremental_eligible=all(checks.values()),
        auto_promoted=False,
    )


def veto(gate, contest):
    if contest["blockers"] and gate["status"] != "quarantined":
        return dict(status="rejected", reason=contest["blockers"][0])
    return gate
