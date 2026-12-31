"""Daily feature plane. Only mature labels reach a fold's model and edge estimates."""

from __future__ import annotations
from types import SimpleNamespace

import numpy as np
import pandas as pd
from . import data, learning, outcomes, trials, validation, strategy_forecast
from .strategy_rules import encode, regime, matched, NAMES

# Pre-2015 SIC cohorts from docs/direction-study-02.json. All unknowns share a cap.
COHORT = {"ADBE": "7372", "MSFT": "7372", "ORCL": "7372", "TSLA": "3711", "F": "3711"}


def prepare(root, plan, check, *, latest=False):
    from . import center_rights

    meta = data.load(root / "snapshots" / plan.snapshot / "manifest.json")
    center_rights.snapshot(
        meta, "factor", "training", "backtest", "validation", root=root
    )
    backend = strategy_forecast.device(plan.device)
    raw, meta = data.reopen(root, plan.snapshot)
    if (
        not meta.get("point_in_time")
        or "member" not in raw
        or "available_at" not in raw
    ):
        raise ValueError("缺少逐日成分或可见时点")
    raw = data.validate(raw)
    recipe = learning.recipe(cn_factors=plan.cn_factors,cn_bundle=plan.cn_bundle)
    p, names, x, _ = learning.inputs(raw, recipe)
    dates = p["close"].index
    days = dates.strftime("%Y-%m-%d").tolist()
    if trials.protected(days[0], days[-1]):
        raise ValueError("与保护中的前瞻窗口重叠")
    n = len(days)
    if n < 1050:
        raise ValueError("至少需要 1050 个交易日，供训练、搜索、验证与历史模拟隔离")
    symbols = p["close"].columns[:-1].tolist()
    calendar = data.sessions(dates[0], dates[-1])
    clock = (calendar.close + pd.Timedelta(minutes=5)).astype(str).tolist()
    sectors = [
        COHORT.get(s, "未核验") if days[0] >= "2015-01-01" else "未核验"
        for s in symbols
    ]
    extra_uses = ("paper", "risk") if latest else ()
    events = strategy_forecast.events(symbols, clock, *extra_uses)
    from .strategy_fundamentals import observations

    statements = observations(symbols, clock, p, *extra_uses)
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
    for i, day in enumerate(rows):
        for j, v in enumerate(day):
            group = [
                day[k]["return_20"]
                for k in range(len(day))
                if k != j and valid[i, k] and sectors[k] == sectors[j] != "未核验"
            ]
            v["industry_edge"] = (
                v["return_20"] - sum(group) / len(group) if group else 0.0
            )
            v["event_signal"] = events.get((i, j), {}).get("direction", 0)
            if (i, j) in statements:
                v.update(statements[i, j][0])
    start = n // 2
    valid_from = int(n * 0.7)
    shadow = int(n * 0.85)
    holdout = h + 5
    windows = {
        "search": (start, valid_from - holdout),
        "validation": (valid_from, shadow - holdout),
        "shadow": (shadow, n),
    }
    if latest:
        # New daily decisions get one expanding fit ending before today's
        # session. Yesterday's positions and orders come from the checkpoint.
        windows = {"observation": (n - 1, n)}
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
            labels = np.column_stack(
                (target, y["drawdown"][ix][mask], y["excess"][ix][mask])
            )
            z = outcomes.design(feats[a:b], card)
            coef, beta, prob, pred, residual = strategy_forecast.fit(
                train, labels, z, backend
            )
            factors["prob"][a:b] = prob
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
                beta=beta,
                device=backend,
                targets=["gross_return", "drawdown", "excess"],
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
                    v["excess"] = float(pred[i - a, j, 2])
                    for k in ("prob", "mu", "tail", "uncertainty"):
                        v[k] = float(factors[k][i, j])
    arrays = {k: t.iloc[:, :-1].to_numpy() for k, t in p.items()}
    for k in ("open", "close", "high", "low"):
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
    from .strategy_portfolio import estimate

    market = [None] * n
    returns = (
        ((p["close"] + p["dividend"]) * p["split"]) / p["close"].shift() - 1
    ).to_numpy()
    for i in range(n - 2 if latest else start, n):
        market[i] = estimate(
            returns[i - 59 : i + 1], np.where(valid[i], factors["factor"][i], 1.0)
        )
        with np.errstate(invalid="ignore", divide="ignore"):
            corr[i] = np.corrcoef(factors["return_1"][i - 59 : i + 1].T).tolist()
    return SimpleNamespace(
        backend=backend,
        horizon=h,
        events=events,
        statements=statements,
        market=market,
        ref_returns=returns[:, -1],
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
        clock=clock,
        expiry=calendar.open.astype(str).tolist(),
    )
