"""Side-by-side, read-only portfolio research. Never submits an order."""

import numpy as np
from scipy.optimize import minimize

from .policy import COST_BP, FEE, TARGET, SINGLE, TOP_K

VOLATILITY = 0.15
TURNOVER = 0.92
SECTOR_CAP = 0.40
METHODS = ("equal", "minimum_variance", "risk_parity", "risk_budget", "cost")


def optimize(
    returns,
    eligible,
    current,
    method,
    *,
    sectors=None,
    budgets=None,
    forecasts=None,
    uncertainty=None,
    nav=None,
):
    """Bounded long-only portfolios using the trailing 60 completed sessions.

    The turnover limit uses the full one-way absolute change, including exits.
    The cost case uses a conservative prediction interval for adverse changes,
    not a standard error or a confidence interval for the mean.
    """
    history, active, held = (
        np.asarray(returns, float),
        np.asarray(eligible, bool),
        np.asarray(current, float),
    )
    n = len(active)
    if (
        method not in METHODS
        or active.shape != (n,)
        or not TOP_K <= n <= 31
        or history.shape != (60, n)
        or held.shape != (n,)
        or active.sum() < TOP_K
        or not np.isfinite(history).all()
        or not np.isfinite(held).all()
        or min(held) < 0
        or held.sum() > 1 + 1e-9
    ):
        raise ValueError("组合方法、历史样本、成分或多头持仓无效")
    cov = np.cov(history, rowvar=False) * 252
    cov = 0.9 * cov + 0.1 * np.diag(np.diag(cov)) + 1e-9 * np.eye(n)
    equal = active.astype(float) / active.sum()
    target = min(TARGET, VOLATILITY / np.sqrt(equal @ cov @ equal))
    groups = []
    if sectors is not None:
        if len(sectors) != n or not all(
            isinstance(v, str) and v.strip() for v in sectors
        ):
            raise ValueError("行业身份不完整")
        for sector in sorted(set(sectors)):
            ix = np.array(sectors) == sector
            groups.append(ix)
            if equal[ix].sum():
                target = min(target, SECTOR_CAP / equal[ix].sum())

    budget = equal
    if method == "risk_budget":
        if budgets is None:
            raise ValueError("缺少风险预算")
        given = np.asarray(budgets, float)
        if (
            given.shape != (n,)
            or not np.isfinite(given).all()
            or min(given) < 0
            or not given[active].sum()
        ):
            raise ValueError("无效风险预算")
        budget = given * active / given[active].sum()
    if method == "cost":
        mu, bound = np.asarray(forecasts, float), np.asarray(uncertainty, float)
        if (
            mu.shape != (n,)
            or bound.shape != (n,)
            or not np.isfinite([mu, bound]).all()
            or min(bound) < 0
            or not nav
            or nav <= 0
        ):
            raise ValueError("成本情景缺少配对的预期收益、预测区间或账户净值")

    def risk_contribution(w):
        return w * (cov @ w) / max(w @ cov @ w, 1e-14)

    def objective(z):
        w, delta = z[:n], z[n:]
        if method == "minimum_variance":
            loss = w @ cov @ w
        elif method in ("risk_parity", "risk_budget"):
            loss = np.square(risk_contribution(w) - budget).sum()
        elif method == "cost":
            loss = -mu @ w + (bound + COST_BP / 10000) @ delta
        else:
            loss = np.square(w - target * equal).sum()
        return float(loss + 1e-8 * delta.sum())

    def slack(z):
        w, delta = z[:n], z[n:]
        return np.r_[
            target - w.sum(),
            VOLATILITY**2 - w @ cov @ w,
            TURNOVER - delta.sum(),
            delta - (w - held),
            delta + (w - held),
            [SECTOR_CAP - w[ix].sum() for ix in groups],
        ]

    checks = [{"type": "ineq", "fun": slack}]
    if method != "cost":
        checks.append({"type": "eq", "fun": lambda z: z[:n].sum() - target})
    start = target * equal
    fit = minimize(
        objective,
        np.r_[start, np.abs(start - held)],
        method="SLSQP",
        bounds=[(0, SINGLE if flag else 0) for flag in active] + [(0, 1)] * n,
        constraints=checks,
        options=dict(ftol=1e-10, maxiter=300),
    )
    w = fit.x[:n].clip(min=0)
    if (
        not fit.success
        or not np.isfinite(w).all()
        or min(slack(fit.x)) < -1e-7
        or (method != "cost" and abs(w.sum() - target) > 1e-7)
    ):
        raise ValueError("未找到满足波动率、换手、现金和集中度的组合")
    reason = "研究情景，不生成委托"
    if method == "cost":
        delta = np.abs(w - held)
        edge = (
            mu @ (w - held)
            - (bound + COST_BP / 10000) @ delta
            - FEE / nav * (delta > 1e-6).sum()
        )
        if edge <= 1e-8:
            if (
                min(slack(np.r_[held, np.zeros(n)])) < -1e-7
                or max(held) > SINGLE
                or held[~active].sum() > 0
            ):
                raise ValueError("现有仓位不满足约束且无可靠的成本后增量")
            w = held
            reason = "预测区间和费用抵消了增益，保持现有仓位"
    return dict(
        method=method,
        weights=w.tolist(),
        risk_contribution=risk_contribution(w).tolist(),
        annual_volatility=float(np.sqrt(w @ cov @ w)),
        turnover=float(np.abs(w - held).sum()),
        cash_weight=float(1 - w.sum()),
        volatility_limit=VOLATILITY,
        turnover_limit=TURNOVER,
        sector_limit=SECTOR_CAP if groups else None,
        sector_verified=bool(groups),
        research_only=True,
        executable=False,
        reason=reason,
    )


def preview(run, method):
    from . import forward, jobs
    from .data import reopen
    from .signals import latest

    report = jobs.sealed_report(run)
    version, state = forward.account(run)
    if not state:
        raise ValueError("尚未初始化模拟账户")
    forward.reconcile(run, state, report)
    rows = {r["symbol"]: r for r in latest(run)["signals"]}
    axis = state["axis"][:-1]
    if set(rows) != set(axis) or any(
        r.get("decision") != state["day"] for r in rows.values()
    ):
        raise ValueError("当前日缺少可复核的策略预测")
    raw, _ = reopen(jobs.data_root(), state["snapshot"])
    last = raw[raw.date.isin(raw.date.unique()[-61:])]

    def panel(key):
        return last.pivot(index="date", columns="symbol", values=key)[axis].to_numpy(
            dtype=float
        )

    close = panel("close")
    history = (close[1:] + panel("dividend")[1:]) * panel("split")[1:] / close[:-1] - 1
    held = np.rint(close[-1] * 100) * state["ledger"]["qty"][:-1] / state["nav"]
    active = [rows[s]["eligible"] for s in axis]
    result = optimize(
        history,
        active,
        held,
        method,
        budgets=1 / history.std(axis=0).clip(min=1e-6),
        forecasts=[rows[s].get("interval_center") for s in axis],
        uncertainty=[rows[s].get("uncertainty") for s in axis],
        nav=state["nav"],
    )
    if forward.account(run)[0] != version:
        raise ValueError("计算期间账户已变化")
    return dict(
        result,
        day=state["day"],
        axis=axis,
        snapshot=state["snapshot"],
        account_version=version,
        run_id=run,
    )
