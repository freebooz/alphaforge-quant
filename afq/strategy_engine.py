"""One close-to-open state machine for historical, shadow and incremental replay."""

from __future__ import annotations

from collections import Counter
from math import ceil, isfinite
from dataclasses import dataclass, asdict, field
import numpy as np

from .execution import Ledger, Order, execute
from .policy import CAPITAL, COST_BP, FEE
from .research import summarize
from .strategy_risk import LIMITS as L, Budget, brake, protect
from .strategy_rules import AI, NO_BUY, matched


@dataclass
class Position:
    sleeves: dict = field(default_factory=dict)
    basis: int = 0
    peak: int = 0
    low: int = 0
    floor: int = 0
    since: int = -1
    last: int = -999
    adds: int = 0
    taken: bool = False
    liquidating: str = ""
    realized: int = 0
    losses: int = 0
    signal: float = 0.0

    def split(self, ratio):
        for entry in self.sleeves.values():
            entry["shares"] *= ratio
        for k in ("peak", "low", "floor"):
            setattr(self, k, ceil(getattr(self, k) / ratio))

    def attribute(self, q, px, fee, hits):
        """Allocate actual fills in whole shares and cents. Sell existing inventory."""
        weights = (
            {k: 1 for k in hits}
            if q > 0
            else {k: v["shares"] for k, v in self.sleeves.items() if v["shares"]}
        )
        if not weights:
            raise ValueError("缺少策略成交归属")
        parts = apportion(abs(q), weights)
        fees = apportion(fee, parts)
        result = {}
        for key, n in parts.items():
            if not n:
                continue
            group = self.sleeves.setdefault(
                key, dict(shares=0, basis=0, realized=0, fees=0)
            )
            group["fees"] += fees[key]
            if q > 0:
                group["basis"] += n * px + fees[key]
                group["shares"] += n
                pnl = 0
            else:
                cost = group["basis"] * n // group["shares"]
                group["basis"] -= cost
                group["shares"] -= n
                pnl = n * px - fees[key] - cost
                group["realized"] += pnl
            result[key] = dict(shares=n if q > 0 else -n, fee=fees[key], pnl=pnl)
        return result

    def fill(self, i, old, q, px, fee, signal, reason):
        self.last = i
        if q > 0:
            if not old:
                self.since = i
                self.peak = self.low = px
            else:
                self.adds += 1
            self.basis += px * q + fee
            self.signal = signal
            return None
        released = self.basis * (-q) // old
        self.basis -= released
        pnl = -q * px - fee - released
        self.realized += pnl
        self.losses = self.losses + 1 if pnl < 0 else 0
        if reason == "分批止盈":
            self.taken = True
        if old + q == 0:
            self.__dict__.update(
                asdict(
                    Position(
                        realized=self.realized,
                        losses=self.losses,
                        last=i,
                        sleeves=self.sleeves,
                    )
                )
            )
        return pnl


def apportion(amount, weights):
    total = sum(weights.values())
    if total <= 0 or min(weights.values()) < 0:
        raise ValueError("无法分摊")
    result = {k: amount * v // total for k, v in weights.items()}
    priority = sorted(weights, key=lambda k: (-(amount * weights[k] % total), k))
    for key in priority[: amount - sum(result.values())]:
        result[key] += 1
    return result


def protection(rule, v):
    if not rule.dynamic:
        return rule.stop, rule.trail
    atr = v.get("atr14")
    if atr is None or not isfinite(atr) or atr <= 0:
        return rule.stop, rule.trail
    return max(100, min(rule.stop, round(2 * atr * 10000))), max(
        100, min(rule.trail, round(2.5 * atr * 10000))
    )


def exit_signal(s, qty, cost, px, age, rule, v, states, account, eligible, over):
    if account in {"紧急停止", "账户回撤冻结"}:
        return qty, account
    if s.liquidating:
        return qty, s.liquidating
    if not eligible:
        return qty, "失去成分或数据资格"
    if "极端恐慌" in states:
        return qty, "市场风险退出"
    if px <= s.floor:
        return qty, "移动保护" if s.floor > cost else "止损"
    if rule.legs != ["hold"]:
        if age >= rule.days:
            return qty, "持仓到期"
        if AI.intersection(rule.legs) and not all(
            isfinite(v.get(k, float("nan")))
            for k in ("prob", "mu", "tail", "uncertainty")
        ):
            return qty, "预测失效"
        if AI.intersection(rule.legs) and (
            v["prob"] < 0.44 or v["mu"] < -0.01 or v["tail"] > 0.16
        ):
            return qty, "预测反转"
        if (
            set(rule.legs) & {"ma", "momentum", "macd", "cross", "multi", "resonance"}
            and v["ma_20"] < -0.02
        ):
            return qty, "趋势反转"
        if px * 10000 >= cost * (10000 + rule.profit):
            return qty, "止盈"
        if (
            rule.staged
            and not s.taken
            and qty > 1
            and px * 10000 >= cost * (10000 + rule.profit // 2)
        ):
            return qty // 2, "分批止盈"
    if over > 0:
        return min(qty, over), "组合降仓"
    return 0, ""


def assess(rule, v, edges, states, eligible, price, amount, fee, bps, nav):
    if (
        not eligible
        or not isfinite(amount)
        or not isfinite(price)
        or price < 500
        or amount < 1_000_000
    ):
        return [], None, None, "成分、价格或流动性不足"
    if not all(
        isfinite(v[k]) for k in v if k not in ("prob", "mu", "tail", "uncertainty")
    ):
        return [], None, None, "因子异常"
    use_ai = bool(AI.intersection(rule.legs))
    if use_ai and (
        not all(
            isfinite(v.get(k, float("nan")))
            for k in ("prob", "mu", "tail", "uncertainty")
        )
        or not 0 <= v["prob"] <= 1
        or v["tail"] < 0
        or v["uncertainty"] < 0
    ):
        return [], None, None, "预测缺失或异常"
    if (
        NO_BUY.intersection(states)
        or rule.regimes
        and not set(rule.regimes).intersection(states)
    ):
        return [], None, None, "市场状态限制"
    if abs(v["return_1"]) >= 0.25 or v["vol_20"] > 0.07 or v["ma_20"] > 0.18:
        return [], None, None, "异常波动或过热"
    flags = matched(dict(prob=0.0, mu=0.0, tail=0.0) | v, rule.threshold)
    hits = [k for k in rule.legs if flags[k]]
    if not hits or rule.mode == "all" and len(hits) != len(rule.legs):
        return hits, None, None, "入场条件不足"
    estimates = [v["mu"] if k in AI else edges[k] for k in hits]
    if None in estimates:
        return hits, None, None, "历史匹配样本不足"
    gross = sum(estimates) / len(estimates)
    net = gross - 2 * (bps / 10000 + fee / max(1, nav * rule.weight / 10000))
    risk = max(0.005, v["vol_20"] * 4.47)
    if use_ai:
        risk += v["tail"] + v["uncertainty"]
    score = net / risk * (0.5 + v["factor"]) * len(hits) / len(rule.legs)
    if rule.legs != ["hold"] and net <= rule.edge / 10000:
        return hits, gross, score, "预期净收益不足"
    return hits, gross, score, ""


class Account:
    def __init__(self, size):
        self.book = Ledger(CAPITAL, size)
        self.pos = [Position() for _ in range(size)]
        self.nav = self.peak = self.week = self.month = CAPITAL
        self.streak = self.unsettled = 0
        self.pending = []
        self.guards = {}
        self.opened = ""
        self.previous = ""
        self.brake = ""
        self.scale = 1.0
        self.frozen = False

    def dump(self):
        return dict(
            vars(self), book=self.book.dump(), pos=[asdict(s) for s in self.pos]
        )

    @classmethod
    def restore(cls, body):
        state = cls(len(body["pos"]))
        state.__dict__.update(body)
        state.book = Ledger.restore(body["book"])
        state.pos = [Position(**s) for s in body["pos"]]
        return state

    def limits(self, values, prices, nav, available, sectors, corr, scale):
        risks = [
            max(0, p - s.floor) * q + (2 * FEE if q else 0)
            for p, q, s in zip(prices, self.book.qty, self.pos)
        ]
        return Budget(nav, available, values, risks, sectors, corr, scale)

    def mark(self, d, i, emergency=False):
        if not all(isfinite(x) and x > 0 for x in d.arrays["close"][i]):
            raise ValueError("收盘行情不可用")
        if self.previous and self.previous >= d.days[i]:
            raise ValueError("交易时钟必须递增")
        if (
            not self.previous
            or d.dates[i].isocalendar()[:2] != d.dates[i - 1].isocalendar()[:2]
        ):
            self.week = self.nav
        if self.previous[:7] != d.days[i][:7]:
            self.month = self.nav
        current = self.book.nav(d.arrays["close"][i])
        self.peak = max(self.peak, current)
        self.streak = self.streak + 1 if current < self.nav else 0
        self.brake, self.scale = brake(
            current, self.peak, self.nav, self.week, self.month, self.streak, emergency
        )
        if current <= self.peak * (1 - L.freeze):
            self.frozen = True
        if self.frozen and not emergency:
            self.brake, self.scale = "账户回撤冻结", 0.0
        self.previous = d.days[i]
        self.nav = current

    def decide(self, d, i, rule, start, fee=FEE, bps=COST_BP, capacity_scale=1.0):
        if self.pending:
            raise ValueError("尚有在途意图，禁止重复计算")
        px = d.arrays["close"][i]
        states = d.regimes[i]
        values = [p * q for q, p in zip(self.book.qty, px)]
        nav = self.nav
        scale = self.scale
        if rule.dynamic and set(states) & {"高波动", "下跌", "转换期"}:
            scale *= 0.5
        rows = []
        for j, (symbol, s, q, p) in enumerate(
            zip(d.symbols, self.pos, self.book.qty, px)
        ):
            v = d.rows[i][j]
            eligible = d.eligible[i][j]
            stop, trail = protection(rule, v)
            cost = ceil(s.basis / q) if q else 0
            if q:
                s.peak = max(s.peak, p)
                s.low = min(s.low, p)
                s.floor = protect(s.floor, cost, s.peak, stop, trail)
            cap = int(d.capacity[i][j] * L.participation * min(1.0, capacity_scale))
            hits, gross, score, why = assess(
                rule, v, d.edges[i], states, eligible, p, d.amount[i][j], fee, bps, nav
            )
            delta = 0
            if q:
                group = sum(
                    x for k, x in enumerate(values) if d.sectors[k] == d.sectors[j]
                )
                cluster = sum(
                    x
                    for k, x in enumerate(values)
                    if k == j or not isfinite(d.corr[i][j][k]) or d.corr[i][j][k] >= 0.8
                )
                limit = min(
                    L.single, rule.weight / 10000 if rule.legs != ["hold"] else L.single
                )
                allowed = min(
                    1.0,
                    nav * limit / values[j],
                    nav * L.sector / group,
                    nav * L.correlated / cluster,
                    nav * L.gross / sum(values),
                )
                if 0 < scale < 1:
                    allowed = min(allowed, nav * limit * scale / values[j])
                over = max(0, q - int(q * allowed))
                sale, reason = exit_signal(
                    s,
                    q,
                    cost,
                    p,
                    i - s.since,
                    rule,
                    v,
                    states,
                    self.brake,
                    eligible,
                    over,
                )
                if sale:
                    delta = -sale
                    why = reason
                    if sale == q:
                        s.liquidating = reason
                elif rule.legs == ["hold"]:
                    why = "持有基准"
                elif (
                    s.adds >= L.max_add
                    or s.taken
                    or p <= cost
                    or score is None
                    or score <= s.signal
                ):
                    why = why or "不满足加仓条件"
            if delta == 0:
                if not scale:
                    why = self.brake
                elif s.losses >= 3:
                    why = "个股连续亏损"
                elif rule.legs == ["hold"] and self.book.seen:
                    why = why or "持有基准不补买"
                elif (i - start) % rule.interval or i - s.last < rule.interval:
                    why = why or "等待调仓窗口"
            rows.append(
                dict(
                    symbol=symbol,
                    held=q,
                    quantity=delta,
                    reference=p,
                    max_deviation_bp=L.gap,
                    order_type="next_open",
                    min_price=ceil(p * (1 - L.gap / 10000)),
                    max_price=int(p * (1 + L.gap / 10000)),
                    capacity=cap,
                    reason=why,
                    score=score,
                    gross=gross,
                    hits=hits,
                    stop_bp=stop,
                    trail_bp=trail,
                    cost=cost,
                    peak=s.peak,
                    low=s.low,
                    age=i - s.since if q else 0,
                    realized=s.realized,
                    floor=s.floor if q else protect(0, p, p, stop, trail),
                    profit=ceil((cost or p) * (1 + rule.profit / 10000))
                    if rule.legs != ["hold"]
                    else None,
                    risk=max(0, p - s.floor) * q,
                    sector=d.sectors[j],
                )
            )
        budget = self.limits(
            values,
            px,
            nav,
            self.book.cash - self.book.reserved - self.unsettled,
            d.sectors,
            d.corr[i],
            scale,
        )
        for rank, j in enumerate(
            sorted(
                range(len(rows)),
                key=lambda k: -(
                    rows[k]["score"] if rows[k]["score"] is not None else -1e9
                ),
            ),
            1,
        ):
            r = rows[j]
            r["rank"] = rank
            p = px[j]
            if not r["reason"]:
                v = d.rows[i][j]
                weight = rule.weight / 10000
                if rule.allocation == "inverse_vol":
                    weight *= min(1, 0.015 / max(v["vol_20"], 1e-6))
                if rule.dynamic:
                    weight *= (
                        min(1, max(0.3, (v["prob"] - 0.4) * 4))
                        if AI.intersection(rule.legs)
                        else min(1, 0.02 / max(v["vol_20"], 1e-6))
                    )
                if rule.legs == ["hold"]:
                    weight = min(weight, L.gross / len(rows))
                if rule.staged and not r["held"]:
                    weight *= 0.6
                if set(rule.legs) & AI and v["tail"] > 0.12:
                    weight *= 0.5
                target = int(nav * weight * scale)
                ask = ceil(p * (1 + L.gap / 10000) * (1 + bps / 10000))
                loss = ceil(ask * (r["stop_bp"] + bps * 2) / 10000) + 1
                if rule.allocation == "risk":
                    target = min(target, int(nav * L.trade * scale / loss) * ask)
                before = (
                    budget.values[j],
                    budget.risks[j],
                    budget.cash,
                    budget.nav,
                    budget.orders,
                )
                q, reason = budget.request(j, ask, loss, r["capacity"], target, fee)
                if (
                    q
                    and rule.legs != ["hold"]
                    and (r["gross"] - 2 * bps / 10000 - rule.edge / 10000) * q * p
                    <= 2 * fee
                ):
                    q, reason = 0, "整股交易成本抵消收益"
                if q and r["held"] and q * p < nav * 0.003:
                    q, reason = 0, "低于最小调仓幅度"
                if not q:
                    (
                        budget.values[j],
                        budget.risks[j],
                        budget.cash,
                        budget.nav,
                        budget.orders,
                    ) = before
                r.update(quantity=q, reason=reason)
            r.update(
                net_estimate=r["gross"] - 2 * (bps / 10000 + fee / (r["quantity"] * p))
                if r["quantity"] > 0
                else None,
                risk_budget=int(nav * L.trade * scale),
                target=r["held"] + r["quantity"],
                action=("加仓" if r["held"] else "买入")
                if r["quantity"] > 0
                else ("减仓" if r["held"] + r["quantity"] else "退出")
                if r["quantity"] < 0
                else "持有"
                if r["held"]
                else "等待",
            )
        return sorted(rows, key=lambda r: r["rank"])

    def open(self, d, i, fee=FEE, bps=COST_BP, emergency=False, halted=()):
        day = d.days[i]
        if (
            day <= self.previous
            or day <= self.opened
            or i < 1
            or self.previous != d.days[i - 1]
        ):
            raise ValueError("禁止倒签交易")
        splits = [int(x) for x in d.arrays["split"][i]]
        prices = d.arrays["open"][i]
        if len(prices) != len(self.pos) or not all(
            isfinite(x) and x > 0 for x in prices
        ):
            raise ValueError("开盘行情不可用")
        self.opened = day
        book = self.book
        pay = d.arrays["pay_date"][i] if "pay_date" in d.arrays else [""] * len(prices)
        book.actions(splits, d.arrays["dividend"][i] * 100, day=day, pay_dates=pay)
        for s, ratio in zip(self.pos, splits):
            if ratio != 1:
                s.split(ratio)
        self.unsettled = 0
        nav = book.nav(prices)
        _, scale = brake(
            nav,
            self.peak,
            self.nav,
            self.week,
            self.month,
            self.streak,
            emergency or self.frozen,
        )
        values = [p * q for p, q in zip(prices, book.qty)]
        budget = self.limits(
            values,
            prices,
            nav,
            book.cash - book.reserved,
            d.sectors,
            d.corr[i - 1],
            min(scale, self.scale),
        )
        events = []
        queue, self.pending = self.pending, []
        # Guards are placed at the previous close. A gap fills against the
        # actual open and replaces any order for that symbol, including buys.
        for j, (p, s, q) in enumerate(zip(prices, self.pos, book.qty)):
            symbol = d.symbols[j]
            guard = self.guards.get(symbol)
            if q and guard and (p <= s.floor or emergency):
                queue = [r for r in queue if r["symbol"] != symbol]
                reason = "紧急停止" if emergency else "跳空保护"
                s.liquidating = reason
                queue.append(dict(guard, quantity=-q // splits[j], reason=reason))
        self.guards = {}
        seen = set()
        for r in sorted(queue, key=lambda r: (r["quantity"] > 0, r["rank"])):
            symbol = r["symbol"]
            j = d.symbols.index(symbol)
            s = self.pos[j]
            old = book.qty[j]
            req = r["quantity"] * splits[j]
            cap = r["capacity"] * splits[j]
            p = prices[j]
            why = ""
            if symbol in seen:
                why = "重复订单"
            elif r["due"] != day or r["decision"] != self.previous:
                why = "信号过期"
            elif symbol in halted or cap <= 0:
                why = "停牌或流动性不足"
            elif req > 0:
                ask = p + ceil(p * bps / 10000)
                loss = ceil(ask * (r["stop_bp"] + 2 * bps) / 10000) + 1
                if (
                    bps > L.max_cost
                    or abs(p * splits[j] / r["reference"] - 1) > L.gap / 10000
                ):
                    why = "开盘偏差或滑点越限"
                elif old and p <= max(s.floor, ceil(s.basis / old)):
                    why = "加仓前风险变化"
                else:
                    size, reason = budget.request(
                        j, ask, loss, min(cap, req), int(nav * L.single), fee
                    )
                    if not size:
                        why = reason
                    else:
                        cap = size
            seen.add(symbol)
            if why:
                events.append(
                    dict(
                        day=day,
                        decision=r["decision"],
                        symbol=symbol,
                        status="rejected",
                        requested=req,
                        reason=why,
                        trigger=r["reason"],
                    )
                )
                continue
            orders = [0] * len(prices)
            orders[j] = req
            event = execute(
                book,
                Order(orders, reference=r["version"]),
                prices,
                [cap] * len(prices),
                d.symbols,
                day,
                r["decision"],
                cost_bp=bps,
                fee=fee,
                limit=L.single,
            )[0]
            event.update(
                trigger=r["reason"],
                expected_return=r.get("gross"),
                version=r["version"],
                model=r["model"],
                hits=r["hits"],
            )
            if "quantity" in event:
                q, px = event["quantity"], event["price_cents"]
                event["allocations"] = s.attribute(q, px, fee, r["hits"])
                event["pnl"] = s.fill(i, old, q, px, fee, r["score"], r["reason"])
                if sum(t["shares"] for t in s.sleeves.values()) != book.qty[j]:
                    raise ValueError("子策略持仓与账户不符")
                if q < 0:
                    self.unsettled += -q * px - fee
                if q > 0:
                    s.floor = protect(
                        s.floor,
                        ceil(s.basis / book.qty[j]),
                        s.peak,
                        r["stop_bp"],
                        r["trail_bp"],
                    )
            events.append(event)
        return events


def replay(
    d,
    rule,
    window,
    *,
    fee=FEE,
    bps=COST_BP,
    capacity=1.0,
    trace=None,
    check=None,
    restart=False,
):
    start, end = window
    state = Account(len(d.symbols))
    nav = []
    exposure = []
    events = []
    triggers = Counter()
    blocked = Counter()
    version = rule.key()
    audit_cash = CAPITAL
    audit_qty = [0] * len(d.symbols)
    by_state = {}
    for i in range(start, end):
        if check and (i - start) % 100 == 0:
            check("回放 " + d.days[i])
        fills = []
        if i > start:
            fills = state.open(d, i, fee, bps)
            events.extend(fills)
            audit_qty = [q * int(s) for q, s in zip(audit_qty, d.arrays["split"][i])]
            for f in fills:
                if "quantity" in f:
                    audit_qty[d.symbols.index(f["symbol"])] += f["quantity"]
                    audit_cash -= f["quantity"] * f["price_cents"] + f["fee_cents"]
                    triggers[f["trigger"]] += 1
        state.mark(d, i)
        book = state.book
        if (
            audit_qty != book.qty
            or audit_cash + book.dividends != book.cash + book.receivable
            or book.cash < state.unsettled
            or min(book.qty) < 0
        ):
            raise ValueError("逐日账本对账失败")
        if nav:
            by_state.setdefault(d.regimes[i - 1][0], []).append(state.nav / nav[-1] - 1)
        nav.append(state.nav)
        exposure.append(1 - (book.cash + book.receivable) / state.nav)
        rows = state.decide(d, i, rule, start, fee, bps, capacity)
        due = d.days[i + 1] if i + 1 < end else None
        for r in rows:
            if r["held"] and due:
                state.guards[r["symbol"]] = dict(
                    r, decision=d.days[i], due=due, version=version, model=d.model[i]
                )
            if not r["quantity"]:
                blocked[r["reason"]] += 1
            elif due:
                state.pending.append(
                    dict(
                        r,
                        decision=d.days[i],
                        due=due,
                        version=version,
                        model=d.model[i],
                    )
                )
        if trace is not None:
            for r in rows:
                v = d.rows[i][d.symbols.index(r["symbol"])]
                r["inputs"] = {k: x if isfinite(x) else None for k, x in v.items()}
            trace(
                dict(
                    day=d.days[i],
                    time=d.clock[i],
                    expiry=d.expiry[i + 1] if due else None,
                    rule=version,
                    model=d.model[i],
                    regime=d.regimes[i],
                    cash=book.cash,
                    unsettled=state.unsettled,
                    receivable=book.receivable,
                    nav=state.nav,
                    drawdown=1 - state.nav / state.peak,
                    brake=state.brake,
                    sleeves={
                        symbol: asdict(p)["sleeves"]
                        for symbol, p in zip(d.symbols, state.pos)
                        if p.sleeves
                    },
                    rows=rows,
                    fills=fills,
                )
            )
        if restart:
            state = Account.restore(state.dump())
    m = summarize(nav, d.dates[start:end], events, book.dividends)
    pnl = [f["pnl"] / 100 for f in events if f.get("pnl") is not None]
    changes = np.diff(nav) / np.asarray(nav[:-1])
    annual = {}
    monthly = {}
    for i, r in enumerate(changes, start + 1):
        for table, k in ((annual, d.days[i][:4]), (monthly, d.days[i][:7])):
            table[k] = float((1 + table.get(k, 0.0)) * (1 + r) - 1)
    attributed = {}
    for f in events:
        if f.get("pnl") is None:
            continue
        item = attributed.setdefault(f["trigger"], dict(count=0, losses=0, pnl_cents=0))
        item["count"] += 1
        item["losses"] += int(f["pnl"] < 0)
        item["pnl_cents"] += f["pnl"]
    gains = sum(x for x in pnl if x > 0)
    losses = -sum(x for x in pnl if x < 0)
    m.update(
        closed=len(pnl),
        profit_factor=gains / losses if losses else None,
        without_best_three=(nav[-1] - CAPITAL) / 100
        - sum(sorted((x for x in pnl if x > 0), reverse=True)[:3]),
        win_rate=sum(x > 0 for x in pnl) / len(pnl) if pnl else None,
        expectation=sum(pnl) / len(pnl) if pnl else None,
        exposure=sum(exposure) / len(nav),
        cvar=float(changes[changes <= m["tail_05"]].mean()),
        partial=sum(f["status"] == "partial_cancelled" for f in events),
        realized=sum(pnl),
        unrealized=sum(
            q * p - s.basis
            for q, p, s in zip(book.qty, d.arrays["close"][end - 1], state.pos)
        )
        / 100,
    )
    if (
        abs(
            m["realized"]
            + m["unrealized"]
            + m["dividend_usd"]
            - (nav[-1] - CAPITAL) / 100
        )
        > 0.005
    ):
        raise ValueError("持仓成本与净收益不一致")
    return dict(
        metrics=m,
        monthly=monthly,
        annual=annual,
        attribution=attributed,
        nav=nav,
        triggers=dict(triggers),
        blocked=dict(blocked),
        frozen=state.frozen,
        regimes={
            k: dict(days=len(v), net=float(np.prod(np.add(v, 1)) - 1))
            for k, v in by_state.items()
        },
    )
