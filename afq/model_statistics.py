"""Interpretable controls. Only validation residuals calibrate direction probabilities."""

import numpy as np
from scipy.signal import lfilter

from .outcomes import design


def elastic(z, y, l1, l2):
    """Coordinate descent on the small training Gram matrix, unpenalized intercept."""
    gram = z.T @ z / len(z)
    xy = z.T @ y / len(z)
    beta = np.zeros(len(xy))
    for _ in range(1500):
        start = beta.copy()
        for j in range(len(xy)):
            r = xy[j] - gram[j] @ beta + gram[j, j] * beta[j]
            beta[j] = (
                r if j == 0 else np.sign(r) * max(abs(r) - l1, 0) / (gram[j, j] + l2)
            )
        if np.max(np.abs(beta - start)) < 1e-6:
            return beta.tolist()
    return None


def forecast_variance(returns, params):
    a, b, v = params
    r = np.nan_to_num(returns.astype(float))
    # v[t+1|t] includes today's close. No date later than t enters that forecast.
    nxt = lfilter(
        [1],
        [1, -b],
        (1 - a - b) * v + a * np.square(r),
        axis=0,
        zi=np.full((1, r.shape[1]), b * v),
    )[0]
    persist = a + b
    return np.sqrt(
        np.maximum(0, 20 * v + (nxt - v) * (1 - persist**20) / (1 - persist))
    )


def fit(model, x, y, train, val, active, check):
    train = train[active[train].any(1)]
    val = val[active[val].any(1)]
    card = model.comparison
    z = design(x[train][active[train]], card)
    target = y[train][active[train]].astype(float)
    valid = design(x[val][active[val]], card)
    truth = y[val][active[val]].astype(float)
    chosen = {}

    def add(name, beta):
        residuals = np.sort(truth - valid @ beta)
        chosen[name] = dict(beta=beta, errors=residuals.tolist())

    add("ols", np.linalg.lstsq(z, target, rcond=1e-6)[0].tolist())
    for name, strength in (("lasso", 0.0), ("elastic_net", 0.025)):
        options = []
        for l1 in (0.00025, 0.001, 0.004):
            check()
            beta = elastic(z, target, l1, strength)
            if beta is not None:
                options.append((float(np.abs(valid @ beta - truth).mean()), l1, beta))
        if options:
            _, alpha, beta = min(options)
            add(name, beta)
            chosen[name].update(l1=alpha, l2=strength)
    # Separate volatility benchmark, with the persistence grid chosen on training only.
    col = model.names.index("return_1")
    daily = x[: train[-1] + 1, :, col]
    v = max(float(np.mean(np.square(daily[train][active[train]].astype(float)))), 1e-10)
    selected = None
    for a, b in ((0.04, 0.9), (0.08, 0.9), (0.12, 0.82), (0.18, 0.7)):
        forecast = forecast_variance(daily, (a, b, v))
        # Evaluate against realized risk strictly within the training block.
        ids = train[train + 20 <= train[-1]]
        mask = active[ids]
        if mask.any():
            realized = np.sqrt(
                sum(np.square(daily[ids + k].astype(float)) for k in range(1, 21))
            )
            error = float(np.mean(np.abs(forecast[ids][mask] - realized[mask])))
            selected = min(selected or (np.inf,), (error, a, b))
    if selected:
        card["garch"] = [selected[1], selected[2], v]
    card["statistics"] = chosen


def predict(x, ids, names, z, card):
    result = {}
    for name, spec in card["statistics"].items():
        estimate = z @ spec["beta"]
        residuals = spec["errors"]
        below = np.searchsorted(residuals, -estimate, side="right")
        result[name] = estimate
        result[name + "_probability"] = (len(residuals) - below + 0.5) / (
            len(residuals) + 1
        )
    if "garch" in card:
        result["garch_20"] = forecast_variance(
            x[: max(ids) + 1, :, names.index("return_1")], card["garch"]
        )[ids]
    return result
