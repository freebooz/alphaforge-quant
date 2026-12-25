"""Training-only linear challengers and path labels for the daily research panel."""

import numpy as np
from scipy.special import expit
from scipy.optimize import minimize
from scipy.stats import rankdata

HORIZONS = (1, 5, 10, 20, 60)
ROUND_TRIP = 0.0012  # 5 bp each side plus two $1 fees on $10k
TASKS = ("return", "excess", "rank", "volatility", "drawdown", "net")
FIRST = 179


def horizon_targets(panel, active):
    """Decision at close, enter next open ex-dividend, mark from entry through h."""
    c, o, d, s = [
        panel[k].to_numpy(float) for k in ("close", "open", "dividend", "split")
    ]
    daily = (c[1:] + d[1:]) * s[1:] / c[:-1]
    wealth = c[1:] / o[1:]
    realized = np.square(np.log(wealth))
    peak = np.maximum(1.0, wealth)
    draw = 1 - wealth / peak
    result = {}
    for h in range(1, max(HORIZONS) + 1):
        if h > 1:
            gross = daily[h - 1 :]
            wealth = wealth[:-1] * gross
            realized = realized[:-1] + np.square(np.log(gross))
            peak = np.maximum(peak[:-1], wealth)
            draw = np.maximum(draw[:-1], 1 - wealth / peak)
        if h not in HORIZONS:
            continue

        def pad(values):
            return np.pad(values, ((0, h), (0, 0)), constant_values=np.nan)

        r = pad(wealth[:, :-1] - 1)
        use = active & np.isfinite(r)
        rank = rankdata(np.where(use, r, np.nan), axis=1, nan_policy="omit")
        pct = (rank - 0.5) / use.sum(axis=1, keepdims=True).clip(min=1)
        result[h] = dict(
            **{"return": r},
            excess=r - pad(wealth[:, -1:] - 1),
            rank=pct,
            volatility=pad(np.sqrt(realized[:, :-1])),
            drawdown=pad(draw[:, :-1]),
            net=r - ROUND_TRIP,
            three=np.where(
                np.isnan(r),
                np.nan,
                np.where(r > ROUND_TRIP, 1.0, np.where(r < -ROUND_TRIP, -1.0, 0.0)),
            ),
        )
    return result


def design(x, card):
    z = (x[..., card["columns"]].astype(float) - card["mean"]) / card["sd"]
    return np.concatenate([np.ones((*z.shape[:-1], 1)), z.clip(-8, 8)], axis=-1)


def scaler(x):
    """Greedy correlation screen in declared feature order. Keep the intercept."""
    x = x.astype(float)
    std = x.std(0)
    standardized = (x - x.mean(0)) / std.clip(min=1e-9)
    corr = standardized.T @ standardized / len(x)
    keep, redundant = [], {}
    for i in range(len(std)):
        ref = next((j for j in keep if abs(corr[i, j]) >= 0.98), None)
        if ref is not None:
            redundant[str(i)] = ref
        elif std[i] > 1e-9:
            keep.append(i)
    return dict(
        columns=keep,
        redundant=redundant,
        mean=x.mean(0)[keep].tolist(),
        sd=std[keep].tolist(),
    )


def ridge(x, y, alpha, weights):
    # Do not shrink the intercept or estimate a scaling constant on held-out data.
    xt = x.T * weights
    penalty = np.eye(x.shape[1]) * alpha
    penalty[0, 0] = 0
    return np.linalg.solve(xt @ x + penalty, xt @ y)


def logistic(x, y):
    y = np.asarray(y > 0, float)

    def objective(w):
        z = x @ w
        reg = w.copy()
        reg[0] = 0
        return (np.logaddexp(0, z) - y * z).mean() + 0.005 * (reg @ reg), x.T @ (
            expit(z) - y
        ) / len(y) + 0.01 * reg

    result = minimize(objective, np.zeros(x.shape[1]), jac=True, method="L-BFGS-B")
    if not result.success:
        raise ValueError("逻辑回归未收敛")
    return result.x.tolist()


def fit_targets(x, targets, active, names, decision):
    """Expanding h-specific cutoffs. Residual calibration never sees a test return."""
    cards = {}
    for h, labels in targets.items():
        end = decision - h
        cal = np.arange(end - 63, end)
        train = np.arange(FIRST, cal[0] - h)
        if not len(train) or not active[train].any() or not active[cal].any():
            raise ValueError("多周期训练或校准样本不足")

        # Only data through cal[0]-1 enter any feature choice, including hyperparameters.
        def rows(ids):
            mask = active[ids]
            return (
                x[ids][mask],
                np.stack([labels[k][ids][mask] for k in TASKS], axis=1),
                np.where(mask)[0] + ids[0],
            )

        raw, y, days = rows(train)
        if not np.isfinite(y).all():
            raise ValueError("未成熟目标")
        card = scaler(raw)
        z = design(raw, card)
        # Two forward-only inner splits with h-day purge and five-session embargo.
        losses = {1: [], 100: [], 1000: []}
        for k in (0.6, 0.8):
            boundary = int(train[int(len(train) * k)])
            fit = days + h + 5 < boundary
            val = (days >= boundary) & (days < boundary + int(len(train) * 0.2))
            if fit.sum() < 20 or not val.any():
                continue
            inner = scaler(raw[fit])
            a, b = design(raw[fit], inner), design(raw[val], inner)
            for penalty, scores in losses.items():
                pred = b @ ridge(
                    a, y[fit, 0], penalty, np.exp2((days[fit] - boundary) / 756)
                )
                scores.append(float(np.mean(abs(pred - y[val, 0]))))
        alpha = min(
            losses, key=lambda key: np.mean(losses[key]) if losses[key] else np.inf
        )
        weights = np.exp2((days - train[-1]) / 756)
        beta = ridge(z, y, alpha, weights)
        classes = labels["three"][train][active[train]].astype(int) + 1
        class_beta = ridge(z, np.eye(3)[classes], alpha, weights)
        cx, cy, _ = rows(cal)
        err = cy[:, 0] - design(cx, card) @ beta[:, 0]
        card.update(
            beta=beta.tolist(),
            class_beta=class_beta.tolist(),
            alpha=alpha,
            cv_mae={str(k): v for k, v in losses.items()},
            half_life=756,
            train_last=int(train[-1]),
            calibration_last=int(cal[-1]),
            decision=int(decision),
            last_label=int(cal[-1] + h),
            samples=len(y),
            factors=[names[i] for i in card["columns"]],
            q10=float(np.quantile(err, 0.1)),
            half_width=float(np.quantile(abs(err), 0.9, method="higher")),
        )
        cards[str(h)] = card
    return cards


def predict_targets(x, cards):
    out = {}
    for h, card in cards.items():
        prefix = "h" + h + "_"
        z = design(x, card)
        fitted = z @ card["beta"]
        for i, k in enumerate(TASKS):
            pred = fitted[..., i]
            if k in ("drawdown", "rank"):
                pred = np.clip(pred, 0.0, 1.0)
            if k == "volatility":
                pred = np.maximum(pred, 0.0)
            out[prefix + k] = pred
        # Squared-loss classification, largest fitted one-hot component wins.
        out[prefix + "three"] = np.argmax(z @ card["class_beta"], axis=-1) - 1
        out[prefix + "q10"] = fitted[..., 0] + card["q10"]
        out[prefix + "uncertainty"] = np.full(x.shape[:-1], card["half_width"])
    return out
