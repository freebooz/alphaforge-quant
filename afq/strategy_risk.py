"""Independent ceilings. A rule can only request less exposure."""

from dataclasses import dataclass
from math import ceil, isfinite
from .execution import CORE
from .policy import FEE


@dataclass(frozen=True)
class Limits:
    trade: float = 0.005
    gross: float = 0.80
    single: float = 0.10
    sector: float = 0.25
    correlated: float = 0.25
    reserve: float = 0.20
    risk: float = 0.03
    daily: float = 0.02
    weekly: float = 0.04
    monthly: float = 0.065
    reduce: float = 0.08
    freeze: float = 0.10
    max_add: int = 2
    max_orders: int = 8
    streak: int = 5
    gap: int = 200
    max_cost: int = 30
    participation: float = 0.001
    names: int = 10
    turnover: float = 0.40
    beta: float = 0.85
    factor: float = 0.35
    volatility: float = 0.16
    stress_volatility: float = 0.24


LIMITS = Limits()


def protect(prior, cost, peak, stop, trail):
    args = (prior, cost, peak, stop, trail)
    if (
        not all(type(x) is int and 0 <= x < 2**63 for x in args)
        or min(cost, peak, stop, trail) <= 0
        or stop >= 10000
        or trail > 10000
    ):
        raise ValueError("保护价输入无效")
    if hasattr(CORE, "protection"):
        return CORE.protection(*args)
    return max(
        prior,
        (cost * (10000 - stop) + 9999) // 10000,
        (peak * (10000 - trail) + 9999) // 10000,
    )


def lot(cash, room, budget, ask, loss, capacity, fee=FEE):
    args = (cash, room, budget, ask, loss, fee, capacity)
    if (
        not all(isinstance(x, int) and 0 <= x < 2**63 for x in args)
        or not ask
        or not loss
    ):
        return 0
    if hasattr(CORE, "risk_lot"):
        return max(0, CORE.risk_lot(*args))
    return min(
        capacity, min(max(0, cash - fee), room) // ask, max(0, budget - 2 * fee) // loss
    )


DRAWDOWN_WARNING = 0.05
DAILY_WARNING = 0.01


def brake(nav, peak, prior, week, month, streak, emergency=False):
    if emergency:
        return "紧急停止", 0.0
    if not all(isfinite(x) and x > 0 for x in (nav, peak, prior, week, month)):
        return "账户净值异常", 0.0
    for base, limit, why in [
        (peak, LIMITS.freeze, "账户回撤冻结"),
        (prior, LIMITS.daily, "单日亏损暂停"),
        (week, LIMITS.weekly, "周亏损暂停"),
        (month, LIMITS.monthly, "月亏损暂停"),
    ]:
        if nav <= base * (1 - limit):
            return why, 0.0
    if streak >= LIMITS.streak:
        return "连续亏损暂停", 0.0
    if nav <= peak * (1 - LIMITS.reduce):
        return "回撤降仓", 0.5
    if nav <= peak * (1 - DRAWDOWN_WARNING) or nav <= prior * (1 - DAILY_WARNING):
        return "回撤或日亏损预警", 0.75
    return "", 1.0


class Budget:
    """Reserve sequentially, never spend proceeds of proposed sales."""

    def __init__(self, nav, cash, values, risks, sectors, corr, scale, market=None):
        self.nav = nav
        self.cash = cash - ceil(nav * LIMITS.reserve)
        self.values = list(values)
        self.risks = list(risks)
        self.sectors = sectors
        self.corr = corr
        self.scale = scale
        self.orders = 0
        self.market = market
        self.initial = sum(values)
        self.reductions = 0

    def request(self, i, ask, loss, capacity, target, fee):
        if self.orders >= LIMITS.max_orders:
            return 0, "当日新增委托次数上限"
        if not 0 < self.scale <= 1 or self.nav <= 0:
            return 0, "账户暂停新增风险"
        sector = sum(
            x for j, x in enumerate(self.values) if self.sectors[j] == self.sectors[i]
        )
        cluster = sum(
            x
            for j, x in enumerate(self.values)
            if j == i or not isfinite(self.corr[i][j]) or self.corr[i][j] >= 0.8
        )
        nav = self.nav - fee
        rooms = {
            "单股限额或目标已满": min(target, int(nav * LIMITS.single))
            - self.values[i],
            "总敞口限制": int(nav * LIMITS.gross * self.scale) - sum(self.values),
            "行业集中度": int(nav * LIMITS.sector) - sector,
            "相关性集中": int(nav * LIMITS.correlated) - cluster,
            "最低现金保留": self.cash - fee,
        }
        if self.market is not None:
            if not self.values[i] and sum(x > 0 for x in self.values) >= LIMITS.names:
                return 0, "持仓数量已满"
            rooms["调仓换手限制"] = (
                int(nav * LIMITS.turnover)
                - sum(self.values)
                + self.initial
                - self.reductions
            )
            rooms.update(self.market.room(i, self.values, nav, self.scale))
        why = min(rooms, key=rooms.get)
        room = rooms[why]
        if room < ask:
            return 0, why
        budget = min(
            int(nav * LIMITS.trade * self.scale) - self.risks[i],
            int(nav * LIMITS.risk * self.scale) - sum(self.risks),
        )
        q = lot(self.cash, room, budget, ask, loss, capacity, fee)
        if not q:
            return 0, "单股或组合风险预算不足" if capacity else "流动性不足"
        self.values[i] += q * ask
        self.risks[i] += q * loss + 2 * fee
        self.cash -= q * ask + fee
        self.nav -= fee
        self.orders += 1
        return q, "风控通过"
