"""Training-only linear challengers and path labels for the daily research panel."""

import numpy as np
from scipy.special import expit, softmax, log_softmax
from scipy.optimize import minimize, minimize_scalar
from scipy.stats import rankdata

HORIZONS = (1, 5, 10, 20, 60)
ROUND_TRIP = 0.0012  # 5 bp each side plus two $1 fees on $10k
TASKS = ("return", "excess", "rank", "volatility", "drawdown", "net")
FIRST = 179


def known_volatility(daily):
    import pandas as pd

    trailing = pd.DataFrame(np.log(daily)).rolling(20).std().fillna(0).to_numpy()
    return np.vstack([np.zeros_like(daily[:1]), trailing])


def horizon_targets(panel, active, horizons=HORIZONS, *, plan=None):
    """Decision at close, enter next open ex-dividend, mark from entry through h."""
    c, o, d, s = [
        panel[k].to_numpy(float) for k in ("close", "open", "dividend", "split")
    ]
    if plan:
        horizons = plan["periods"]
        threshold = plan["band_bp"] / 10000
        high, low = (panel[k].to_numpy(float) for k in ("high", "low"))
        event = np.zeros_like(c[1:])
        duration = np.zeros_like(event)
    else:
        threshold = ROUND_TRIP
    daily = (c[1:] + d[1:]) * s[1:] / c[:-1]
    dynamic = plan and "risk_band" in plan
    if dynamic:
        past = known_volatility(daily)
        amount = panel["volume"] * panel["close"]
        turnover = (
            amount.div(amount.rolling(20).mean().shift().clip(lower=1))
            .fillna(1)
            .to_numpy()
        )
        trough, liquid = low[1:] / o[1:], turnover[1:]
    wealth = c[1:] / o[1:]
    realized = np.square(np.log(wealth))
    peak = np.maximum(1.0, wealth)
    draw = 1 - wealth / peak
    result = {}
    for h in range(1, max(horizons) + 1):
        if plan:
            if h == 1:
                units, dividend = 1 / o[1:], 0.0
            else:
                event, duration = event[:-1], duration[:-1]
                units = wealth[:-1] * s[h:] / c[h - 1 : -1]
                dividend = d[h:]
            # The open is observed before the extremes. Ambiguous intrabar ties lose.
            opening = units * (o[h:] + dividend)
            if dynamic and h > 1:
                bottom = units * (low[h:] + dividend)
                trough = np.minimum(trough[:-1], bottom)
                liquid = np.minimum(liquid[:-1], turnover[h:])
            floor, cap = 1 - plan["stop_loss"], 1 + plan["take_profit"]
            hit = np.select(
                [
                    opening <= floor,
                    opening >= cap,
                    units * (low[h:] + dividend) <= floor,
                    units * (high[h:] + dividend) >= cap,
                ],
                [-1, 1, -1, 1],
                default=0,
            )
            fresh = (event == 0) & (hit != 0)
            event[fresh], duration[fresh] = hit[fresh], h
        if h > 1:
            gross = daily[h - 1 :]
            wealth = wealth[:-1] * gross
            realized = realized[:-1] + np.square(np.log(gross))
            peak = np.maximum(peak[:-1], wealth)
            draw = np.maximum(draw[:-1], 1 - wealth / peak)
        if h not in horizons:
            continue

        def pad(values):
            return np.pad(values, ((0, h), (0, 0)), constant_values=np.nan)

        r = pad(wealth[:, :-1] - 1)
        if dynamic:
            threshold = np.maximum(
                plan["band_bp"] / 10000, plan["risk_band"] * past[:, :-1] * np.sqrt(h)
            )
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
                np.where(r > threshold, 1.0, np.where(r < -threshold, -1.0, 0.0)),
            ),
        )
        if plan:
            result[h].update(
                event=pad(event[:, :-1]),
                duration=pad(np.where(duration, duration, h)[:, :-1]),
                risk_adjusted=(r - ROUND_TRIP)
                / (result[h]["volatility"] + result[h]["drawdown"] + ROUND_TRIP),
            )
        if dynamic:
            result[h].update(
                threshold=np.where(np.isfinite(r), threshold, np.nan),
                trough=pad(trough[:, :-1] - 1),
                extreme=pad((trough[:, :-1] <= 0.90).astype(float)),
                stop=pad((event[:, :-1] < 0).astype(float)),
                illiquid=pad((liquid[:, :-1] < 0.30).astype(float)),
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


def direction_weights(y):
    """Mean-one inverse frequency weights from the training partition alone."""
    up = int(np.count_nonzero(y > 0))
    down = y.size - up
    if not up or not down:
        return (1.0, 1.0)
    return (y.size / (2 * down), y.size / (2 * up))


def logistic(x, y, *, balanced=False):
    weight = np.take(direction_weights(y), (y > 0).astype(int)) if balanced else 1.0
    y = np.asarray(y > 0, float)

    def objective(w):
        z = x @ w
        reg = w.copy()
        reg[0] = 0
        return (weight * (np.logaddexp(0, z) - y * z)).mean() + 0.005 * (reg @ reg), x.T @ (
            weight * (expit(z) - y)
        ) / len(y) + 0.01 * reg

    result = minimize(objective, np.zeros(x.shape[1]), jac=True, method="L-BFGS-B")
    if not result.success:
        raise ValueError("逻辑回归未收敛")
    return result.x.tolist()


def three_way(z, classes, weights, cx, truth):
    """Regularized multinomial fit, with temperature learned on later dates only."""
    target = np.eye(3)[classes]
    w = weights[:, None] / weights.sum()

    def objective(flat):
        b = flat.reshape(-1, 3)
        scores = z @ b
        reg = b.copy()
        reg[0] = 0
        loss = (
            -np.sum(w * target * log_softmax(scores, axis=1))
            + 0.005 * np.square(reg).sum()
        )
        grad = z.T @ (w * (softmax(scores, axis=1) - target)) + 0.01 * reg
        return loss, grad.ravel()

    result = minimize(objective, np.zeros(z.shape[1] * 3), jac=True, method="L-BFGS-B")
    if not result.success:
        raise ValueError("三分类训练未收敛")
    coef = result.x.reshape(-1, 3)
    scores = cx @ coef

    def nll(t):
        return float(
            -log_softmax(scores / t, axis=1)[np.arange(len(truth)), truth].mean()
        )

    fit = minimize_scalar(nll, bounds=(0.25, 8), method="bounded")
    usable = (
        len(truth) >= 60 and len(np.unique(truth)) == 3 and len(np.unique(classes)) == 3
    )
    temp = float(fit.x) if usable and fit.success and fit.fun < nll(1) else 1.0
    return coef, dict(
        temperature=temp,
        count=len(truth),
        classes=np.bincount(truth, minlength=3).tolist(),
        sufficient=usable,
        raw_nll=nll(1),
        nll=nll(temp),
    )


def return_weight(blocks):
    """Estimate the signal slope against the training mean on purged inner folds."""
    if len(blocks) < 2:
        return 1.0
    slopes = []
    for forecast, observed, prior in blocks:
        delta = forecast - prior
        energy = float(delta @ delta)
        slopes.append(float(delta @ (observed - prior)) / max(energy, 1e-12))
    # One unshrunk prior fold preserves variation with only two validation blocks.
    return float((1.0 + np.clip(slopes, 0.0, 1.0).sum()) / (1 + len(slopes)))


def fit_targets(x, targets, active, names, decision, *, plan=None, check=lambda: None):
    """Expanding h-specific cutoffs. Residual calibration never sees a test return."""
    cards = {}
    for h, labels in targets.items():
        check()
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
        # Two forward-only inner splits with h-day purge and five-session embargo.
        penalties = plan["penalties"] if plan else [1, 100, 1000]
        histories = plan["histories"] if plan else [None]
        losses = {(length, a): [] for length in histories for a in penalties}
        forecasts = {key: [] for key in losses}
        for k in (0.6, 0.8):
            boundary = int(train[int(len(train) * k)])
            eligible = days + h + (plan["embargo"] if plan else 5) < boundary
            val = (days >= boundary) & (days < boundary + int(len(train) * 0.2))
            if eligible.sum() < 20 or not val.any():
                continue
            for length in histories:
                fit = (
                    eligible
                    if length is None
                    else eligible & (days > days[eligible].max() - length)
                )
                inner = scaler(raw[fit])
                a, b = design(raw[fit], inner), design(raw[val], inner)
                for penalty in penalties:
                    pred = b @ ridge(
                        a, y[fit, 0], penalty, np.exp2((days[fit] - boundary) / 756)
                    )
                    losses[length, penalty].append(
                        float(np.mean(abs(pred - y[val, 0])))
                    )
                    forecasts[length, penalty].append((pred, y[val, 0], y[fit, 0].mean()))
        history, alpha = min(
            losses, key=lambda key: np.mean(losses[key]) if losses[key] else np.inf
        )
        if history:
            train = train[-history:]
            raw, y, days = rows(train)
        card = scaler(raw)
        z = design(raw, card)
        weights = np.exp2((days - train[-1]) / 756)
        beta = ridge(z, y, alpha, weights)
        if plan:
            weight = return_weight(forecasts[history, alpha])
            card["return_weight"] = weight
            for task in ("return", "net"):
                j = TASKS.index(task)
                beta[:, j] *= weight
                beta[0, j] += (1 - weight) * y[:, j].mean()
        classes = labels["three"][train][active[train]].astype(int) + 1
        cx, cy, _ = rows(cal)
        if not np.isfinite(cy).all() or not np.isfinite(cx).all():
            raise ValueError("校准目标或因子尚未成熟")
        cz = design(cx, card)
        if plan:
            observed = labels["three"][cal][active[cal]].astype(int) + 1
            class_beta, info = three_way(z, classes, weights, cz, observed)
            card.update(
                probability_calibration=info,
                history=history,
                train_first=int(train[0]),
                train_class_counts=np.bincount(classes, minlength=3).tolist(),
                train_mean=float(y[:, 0].mean()),
                calibration_first=int(cal[0]),
            )
        else:
            class_beta = ridge(z, np.eye(3)[classes], alpha, weights)
        err = cy[:, 0] - cz @ beta[:, 0]
        if "extreme" in labels:
            card["residuals"] = np.quantile(err, [0.05, 0.5, 0.95]).tolist()
            card["train_risk"] = float(np.std(y[:, 0]))
            card["risks"] = {}
            for key in ("extreme", "stop", "illiquid"):
                check()
                event = labels[key][train][active[train]]
                if not np.isfinite(event).all():
                    raise ValueError("未成熟风险标签")
                if event.min() == event.max():
                    prior = (event.sum() + 0.5) / (len(event) + 1)
                    coeff = [
                        float(np.log(prior / (1 - prior))),
                        *([0.0] * (z.shape[1] - 1)),
                    ]
                else:
                    coeff = logistic(z, event)
                card["risks"][key] = dict(beta=coeff, events=int(event.sum()))
        card.update(
            beta=beta.tolist(),
            class_beta=class_beta.tolist(),
            alpha=alpha,
            cv_mae={
                (f"{length or 'all'}/{a}" if plan else str(a)): v
                for (length, a), v in losses.items()
            },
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
        scores = z @ card["class_beta"]
        out[prefix + "three"] = np.argmax(scores, axis=-1) - 1
        if "probability_calibration" in card:
            probabilities = softmax(
                scores / card["probability_calibration"]["temperature"], axis=-1
            )
            for idx, key in enumerate(("down", "flat", "up")):
                out[prefix + key] = probabilities[..., idx]
            out[prefix + "lower"] = fitted[..., 0] - card["half_width"]
            out[prefix + "upper"] = fitted[..., 0] + card["half_width"]
            out[prefix + "baseline"] = np.full(x.shape[:-1], card["train_mean"])
            out[prefix + "prior_up"] = np.full(
                x.shape[:-1], card["train_class_counts"][2] / card["samples"]
            )
            if "risks" in card:
                for key, model in card["risks"].items():
                    out[prefix + key] = expit(z @ model["beta"])
                for key, offset in zip(
                    ("q05", "q50", "q95"), card["residuals"], strict=True
                ):
                    out[prefix + key] = fitted[..., 0] + offset
                out[prefix + "raw_up"] = softmax(scores, axis=-1)[..., 2]
                deviation = np.max(np.abs(z[..., 1:]), axis=-1, initial=0.0)
                out[prefix + "deviation"] = deviation
                out[prefix + "state"] = np.select(
                    [
                        deviation >= 8,
                        not card["probability_calibration"]["sufficient"],
                        card["half_width"] > 3 * card["train_risk"],
                        out[prefix + "extreme"] >= 0.5,
                        probabilities.max(-1) < 0.4,
                        out[prefix + "net"] <= 0,
                    ],
                    [1, 2, 3, 4, 5, 6],
                    default=0,
                )
        out[prefix + "q10"] = fitted[..., 0] + card["q10"]
        out[prefix + "uncertainty"] = np.full(x.shape[:-1], card["half_width"])
    return out
