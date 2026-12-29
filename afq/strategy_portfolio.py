"""Trailing risk estimates and bounded long-only allocation. No account writes."""

from dataclasses import dataclass
import ctypes
import math
import numpy as np

from .execution import CORE
from .strategy_risk import LIMITS as L

if hasattr(CORE, "variance_room"):
    CORE.variance_room.argtypes = [ctypes.c_double] * 4
    CORE.variance_room.restype = ctypes.c_double


def variance_room(current, cross, asset, cap):
    if hasattr(CORE, "variance_room"):
        return CORE.variance_room(current, cross, asset, cap)
    if not (
        all(map(math.isfinite, (current, cross, asset, cap)))
        and 0 <= current < cap <= 1
        and asset > 0
        and cross**2 <= current * asset + 1e-12
    ):
        return 0.0
    return min(1.0, (math.sqrt(cross**2 + asset * (cap - current)) - cross) / asset)


def simplex(vector):
    """Euclidean projection onto fully invested, nonnegative relative weights."""
    ordered = np.sort(vector)[::-1]
    shift = (ordered.cumsum() - 1) / np.arange(1, len(ordered) + 1)
    return np.maximum(vector - shift[ordered > shift][-1], 0.0)


def hierarchical(cov):
    """Single linkage on correlation distance, then recursive risk bisection."""
    n = len(cov)
    sigma = np.sqrt(np.diag(cov))
    corr = cov / np.outer(sigma, sigma)
    # Kruskal's tree fixes the leaf order, including tied distances.
    trees = {i: [i] for i in range(n)}
    groups = list(range(n))
    for _, i, j in sorted((-corr[i, j], i, j) for i in range(n) for j in range(i)):
        a, b = sorted((groups[i], groups[j]))
        if a == b:
            continue
        for k in trees[b]:
            groups[k] = a
        trees[a].extend(trees.pop(b))
        if len(trees) == 1:
            break

    def variance(ix):
        block = cov[np.ix_(ix, ix)]
        w = 1 / np.diag(block)
        w /= w.sum()
        return w @ block @ w

    out = np.ones(n)
    stack = list(trees.values())
    while stack:
        ix = stack.pop()
        if len(ix) < 2:
            continue
        a, b = ix[: len(ix) // 2], ix[len(ix) // 2 :]
        va, vb = variance(a), variance(b)
        out[a] *= vb / (va + vb)
        out[b] *= va / (va + vb)
        stack.extend((a, b))
    return out


def tail_weights(returns):
    """Minimize empirical 95% expected shortfall over the causal scenario window."""
    w = np.full(returns.shape[1], 1 / returns.shape[1])
    size = math.ceil(len(returns) * 0.05)
    best, loss = w, float("inf")
    for step in range(1, 97):
        worst = np.argsort(returns @ w, kind="stable")[:size]
        gradient = -returns[worst].mean(0)
        if gradient @ w < loss:
            best, loss = w, float(gradient @ w)
        w = simplex(
            w - gradient / (max(1e-12, np.linalg.norm(gradient)) * math.sqrt(step))
        )
    return best


@dataclass
class Market:
    cov: np.ndarray
    beta: np.ndarray
    factor: np.ndarray
    sigma: np.ndarray
    scenarios: np.ndarray | None = None

    def measure(self, w):
        w = np.asarray(w, float)
        contributions = w * (self.cov @ w)
        var = float(contributions.sum())
        return dict(
            volatility=math.sqrt(max(0, var)),
            beta=float(w @ self.beta),
            stress=float(w @ self.sigma),
            factor=float(w @ self.factor),
            risk_share=(contributions / var).tolist() if var > 0 else [0.0] * len(w),
        )

    def room(self, i, values, nav, scale):
        w = np.asarray(values, float) / nav
        product = self.cov @ w
        room = variance_room(
            float(w @ product),
            float(product[i]),
            float(self.cov[i, i]),
            L.volatility**2 * scale**2,
        )
        result = {"年化波动预算": int(nav * room)}
        for reason, vector, limit in (
            ("市场 Beta 上限", self.beta, L.beta),
            ("因子集中度", self.factor, L.factor),
            ("相关性压力上限", self.sigma, L.stress_volatility),
        ):
            result[reason] = int(
                nav * (limit * scale - w @ vector) / max(vector[i], 1e-8)
            )
        return result

    def reduction(self, weights, scale):
        risk = self.measure(weights)
        ratios = [
            getattr(L, k) * scale / max(1e-9, risk[k])
            for k in ("volatility", "beta", "factor")
        ]
        return min(
            1.0, *ratios, L.stress_volatility * scale / max(1e-9, risk["stress"])
        )

    def allocate(
        self, method, eligible, means, prior, cap, horizon, friction, *, scores=None
    ):
        # Never allocate to a new name rejected by eligibility or the cost gate.
        idx = np.flatnonzero(eligible)
        if not len(idx):
            return {}
        cov = self.cov[np.ix_(idx, idx)]
        annual = cov.copy()
        cov *= horizon / 252
        prev = np.asarray(prior)[idx]
        mu = np.asarray(means)[idx]
        if (
            not np.isfinite(mu).all()
            or not np.isfinite(cov).all()
            or np.any(np.diag(cov) <= 0)
        ):
            raise ValueError("风险或收益输入缺失")
        if not np.allclose(cov, cov.T) or not np.isfinite(prev).all():
            raise ValueError("协方差或原持仓无效")
        np.linalg.cholesky(cov)
        bounds = np.full(len(idx), cap)
        w = bounds.copy()
        if method == "black_litterman":
            # Equal-weight neutral portfolio. Identity views with diagonal uncertainty.
            equilibrium = 2.5 * cov @ np.full(len(idx), 1 / len(idx))
            prior_cov = 0.05 * cov
            noise = np.diag(np.diag(prior_cov))
            mu = equilibrium + prior_cov @ np.linalg.solve(
                prior_cov + noise, mu - equilibrium
            )
        if method in ("mean_variance", "black_litterman"):
            # Concave quadratic with an L1 turnover penalty. Proximal gradient.
            step = 1 / (12 * np.linalg.norm(cov, ord=np.inf) + 1e-9)
            for _ in range(64):
                diff = w + step * (mu - 12 * cov @ w) - prev
                new = np.clip(
                    prev + np.sign(diff) * np.maximum(abs(diff) - step * friction, 0),
                    0,
                    bounds,
                )
                if np.max(abs(w - new)) < 1e-7:
                    w = new
                    break
                w = new
        elif method == "min_variance":
            # Projected gradient for minimum variance at unit gross.
            w = np.ones(len(idx)) / len(idx)
            step = 1 / (np.linalg.norm(cov, ord=np.inf) + 1e-9)
            for _ in range(48):
                x = w - step * (cov @ w)
                w = simplex(x)
            w *= cap / w.max()
        elif method in ("factor_score", "ai_return", "market_cap"):
            if scores is None:
                raise ValueError("缺少可核验的权重输入")
            w = np.asarray(scores, float)[idx]
            if not np.isfinite(w).all() or (method == "market_cap" and np.min(w) <= 0):
                raise ValueError("权重输入无效")
            w = np.maximum(w, 0.0)
            if w.max() == 0:
                return {}
            w *= cap / w.max()
        elif method == "hrp":
            w = hierarchical(cov)
            w *= cap / w.max()
        elif method == "cvar":
            if self.scenarios is None or len(self.scenarios) < 60:
                raise ValueError("尾部风险样本不足")
            w = tail_weights(self.scenarios[:, idx])
            w *= cap / w.max()
        elif method in ("risk_parity", "max_diversification", "target_vol"):
            w = 1 / np.sqrt(np.diag(annual))
            if method == "risk_parity":
                for _ in range(32):
                    for j in range(len(w)):
                        a = annual[j, j]
                        b = annual[j] @ w - a * w[j]
                        w[j] = (math.sqrt(b * b + 4 * a) - b) / (2 * a)
            elif method == "max_diversification":
                # Minimize variance at unit weighted standalone volatility.
                sigma = np.sqrt(np.diag(annual))
                corr = annual / np.outer(sigma, sigma)
                x = np.full(len(idx), 1 / len(idx))
                for _ in range(48):
                    x = simplex(x - (corr @ x) / np.linalg.norm(corr, ord=np.inf))
                w = x / sigma
            w *= cap / w.max()
            if method == "target_vol":
                w *= min(1.0, 0.10 / math.sqrt(w @ annual @ w))
        else:
            raise ValueError("未知优化方法")
        if not np.isfinite(w).all() or np.min(w) < 0:
            raise ValueError("组合求解异常")
        return dict(zip(idx, np.minimum(w, bounds).tolist()))


def estimate(returns, factors):
    # 60 sessions. SPY is a risk reference, never a selectable constituent.
    r = np.asarray(returns, float)
    x = np.asarray(factors, float)
    if (
        r.ndim != 2
        or len(r) != 60
        or r.shape[1] != len(x) + 1
        or not np.isfinite(r).all()
        or not np.isfinite(x).all()
        or np.any((x < 0) | (x > 1))
    ):
        return None
    weights = np.exp2(np.arange(-59, 1) / 20.0)
    cov = np.cov(r.T, aweights=weights) * 252
    if not np.isfinite(cov).all() or np.min(np.diag(cov)) < 1e-10:
        return None
    beta = np.abs(cov[:-1, -1] / cov[-1, -1])
    raw = cov[:-1, :-1]
    shrink = 0.75 * raw + 0.25 * np.diag(np.diag(raw))
    return Market(shrink, beta, abs(2 * x - 1), np.sqrt(np.diag(raw)), r[:, :-1])
