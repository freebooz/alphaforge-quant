"""Daily feature plane. Only mature labels reach a fold's model and edge estimates."""

from __future__ import annotations
from types import SimpleNamespace

import numpy as np
import pandas as pd
from scipy.special import expit

from . import data, learning, outcomes, trials, validation
from .strategy_rules import encode, regime, matched, NAMES

# Pre-2015 SIC cohorts from docs/direction-study-02.json. All unknowns share a cap.
COHORT = {"ADBE": "7372", "MSFT": "7372", "ORCL": "7372", "TSLA": "3711", "F": "3711"}


def prepare(root, plan, check):
    raw, meta = data.reopen(root, plan.snapshot)
    if (
        not meta.get("point_in_time")
        or "member" not in raw
        or "available_at" not in raw
    ):
        raise ValueError("缺少逐日成分或可见时点")
    raw = data.validate(raw)
    recipe = learning.recipe()
    p, names, x, _ = learning.inputs(raw, recipe)
    dates = p["close"].index
    days = dates.strftime("%Y-%m-%d").tolist()
    if trials.protected(days[0], days[-1]):
        raise ValueError("与保护中的前瞻窗口重叠")
    n = len(days)
    if n < 1050:
        raise ValueError("至少需要 1050 个交易日，供训练、搜索、验证与历史模拟隔离")
    symbols = p["close"].columns[:-1].tolist()
    active = validation.eligibility(p)
    factors = {k: x[:, :, i].astype(float) for i, k in enumerate(names)}

    def rank(field, sign=1):
        return (
            pd.DataFrame(sign * factors[field])
            .where(active)
            .rank(axis=1, pct=True)
            .to_numpy()
        )

    factors["factor"] = (
        rank("return_20")
        + rank("vol_20", -1)
        + rank("macd_relative")
        + rank("acceleration")
    ) / 4
    h = plan.horizon
    y = outcomes.horizon_targets(p, active, (h,))[h]
    feats = np.concatenate([x, factors["factor"][:, :, None]], axis=2)
    valid = active & np.isfinite(feats).all(axis=2)
    factors.update(
        {
            k: np.full(active.shape, np.nan)
            for k in ("prob", "mu", "tail", "uncertainty")
        }
    )
    cols = [
        "return_1",
        "return_5",
        "return_20",
        "return_60",
        "ma_20",
        "ma_60",
        "ma_5",
        "slope",
        "rsi14",
        "atr14",
        "vol_20",
        "market_return",
        "market_vol",
        "breadth",
        "gap_reversal",
        "acceleration",
        "macd_relative",
        "channel",
        "volume_ratio",
        "factor",
    ]
    matrices = np.stack([factors[k] for k in cols], axis=2).tolist()
    rows = [
        [dict(zip(cols, vals), prob=0.0, mu=0.0, tail=0.0) for vals in day]
        for day in matrices
    ]
    start = n // 2
    valid_from = int(n * 0.7)
    shadow = int(n * 0.85)
    holdout = h + 5
    windows = {
        "search": (start, valid_from - holdout),
        "validation": (valid_from, shadow - holdout),
        "shadow": (shadow, n),
    }
    cards = []
    refs = [""] * n
    conditional = [{} for _ in days]
    # Historical cohorts for rule-specific estimated gross returns. Freeze per fold.
    masks = {k: np.zeros_like(active) for k in NAMES}
    for i, day in enumerate(rows):
        for j, v in enumerate(day):
            if valid[i, j]:
                for k, flag in matched(v, 54).items():
                    masks[k][i, j] = flag
    for phase, (begin, end) in windows.items():
        step = end - begin if phase == "shadow" else 126
        for a in range(begin, end, step):
            b = min(a + step, end)
            check("按时点训练 · " + days[a])
            cut = a - h - 5
            lo = max(180, cut - 1008)
            ix = slice(lo, cut)
            mask = valid[ix] & np.isfinite(y["return"][ix])
            if mask.sum() < 500:
                raise ValueError("缺少已成熟的训练样本")
            tr = feats[ix][mask]
            target = y["return"][ix][mask]
            card = outcomes.scaler(tr)
            train = outcomes.design(tr, card)
            coef = outcomes.logistic(train, target)
            labels = np.column_stack((target, y["drawdown"][ix][mask]))
            beta = outcomes.ridge(train, labels, 300, np.ones(len(train)))
            z = outcomes.design(feats[a:b], card)
            pred = z @ beta
            residual = float(np.quantile(np.abs(target - (train @ beta)[:, 0]), 0.9))
            factors["prob"][a:b] = expit(z @ coef)
            factors["mu"][a:b] = pred[:, :, 0]
            factors["tail"][a:b] = np.clip(pred[:, :, 1], 0, 1)
            factors["uncertainty"][a:b] = residual
            edges = {}
            for k, m in masks.items():
                sample = target[m[ix][mask]]
                edges[k] = float(sample.mean()) if len(sample) >= 30 else None
            model = dict(
                kind="logistic+ridge",
                horizon=h,
                features=names + ["factor"],
                scaler=card,
                logit=coef,
                beta=beta.tolist(),
                residual90=residual,
                edges=edges,
                examples=int(mask.sum()),
                phase=phase,
                training=[days[lo], days[cut - 1]],
                mature=days[cut - 1 + h],
                decisions=[days[a], days[b - 1]],
            )
            model["id"] = data.digest(encode(model).encode())[:20]
            cards.append(model)
            for i in range(a, b):
                refs[i] = model["id"]
                conditional[i] = edges
                for j, v in enumerate(rows[i]):
                    for k in ("prob", "mu", "tail", "uncertainty"):
                        v[k] = float(factors[k][i, j])
    arrays = {k: t.iloc[:, :-1].to_numpy() for k, t in p.items()}
    for k in ("open", "close"):
        arrays[k] = np.rint(arrays[k] * 100).astype("int64").tolist()
        if min(map(min, arrays[k])) <= 0:
            raise ValueError("报价低于最小计价单位")
    amounts = (p["volume"] * p["close"]).iloc[:, :-1]
    liquidity = amounts / amounts.shift().rolling(20).mean()
    liquidity = liquidity.where(active).median(axis=1)
    regimes = [
        regime(
            v[0]["market_return"],
            v[0]["market_vol"],
            v[0]["breadth"],
            liquidity.iat[i],
            rows[max(0, i - 5)][0]["market_return"],
        )
        for i, v in enumerate(rows)
    ]
    corr = [None] * n
    for i in range(start, n):
        with np.errstate(invalid="ignore", divide="ignore"):
            corr[i] = np.corrcoef(factors["return_1"][i - 59 : i + 1].T).tolist()
    calendar = data.sessions(dates[0], dates[-1])
    sectors = [
        COHORT.get(s, "未核验") if days[0] >= "2015-01-01" else "未核验"
        for s in symbols
    ]
    return SimpleNamespace(
        meta=meta,
        dates=dates,
        days=days,
        arrays=arrays,
        rows=rows,
        symbols=symbols,
        windows=windows,
        eligible=valid.tolist(),
        edges=conditional,
        sectors=sectors,
        regimes=regimes,
        capacity=arrays["volume"].astype(float).tolist(),
        amount=amounts.rolling(20).mean().to_numpy().tolist(),
        corr=corr,
        model=refs,
        cards=cards,
        factors=recipe,
        clock=(calendar.close + pd.Timedelta(minutes=5)).astype(str).tolist(),
        expiry=calendar.open.astype(str).tolist(),
    )
