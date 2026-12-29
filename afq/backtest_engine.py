"""Causal daily matching. Signal at close+5m, earliest execution at a later open.
All ledger values are integer cents. One pending net order per security per account.
"""

from __future__ import annotations
import ctypes
import os
from collections import Counter
from dataclasses import dataclass
from math import ceil, floor, sqrt
from fractions import Fraction
import numpy as np

from .backtest_data import AI, NAMES
from .execution import CORE, Ledger
from .policy import GROSS, SINGLE
from .strategy_risk import protect
from .strategy_rules import baseline_matches

NATIVE = (
    ctypes.CDLL(os.environ["AFQ_HISTORY_DLL"]) if os.getenv("AFQ_HISTORY_DLL") else CORE
)
for func, n in (
    ("historical_match", 7),
    ("historical_trigger", 6),
    ("execution_price", 3),
):
    if hasattr(NATIVE, func):
        fn = getattr(NATIVE, func)
        fn.argtypes = [ctypes.c_int64] * n
        fn.restype = ctypes.c_int64
    elif os.getenv("AFQ_REQUIRE_RUST") == "1":
        raise RuntimeError("历史撮合核心版本不匹配")


def lag(day, rule):
    if rule != "historical":
        return int(rule)
    # SEC Rule 15c6-1. Pre-1995 T+5 is a research assumption.
    return (
        1
        if day >= "2024-05-28"
        else 2
        if day >= "2017-09-05"
        else 3
        if day >= "1995-06-07"
        else 5
    )


def match(q, cap, used, ref, bp, limit=0, fok=False):
    if not q or ref <= 0 or not 0 <= bp <= 1000 or cap <= used or used < 0 or limit < 0:
        return 0, 0
    if hasattr(NATIVE, "historical_match"):
        amount = NATIVE.historical_match(q, cap, used, ref, bp, limit, int(fok))
        return (amount, NATIVE.execution_price(ref, amount, bp)) if amount else (0, 0)
    sign = 1 if q > 0 else -1
    price = ref + sign * ((ref * bp + 9999) // 10000)
    amount = sign * min(abs(q), cap - used)
    if price <= 0 or (limit and (price - limit) * sign > 0) or (fok and amount != q):
        return 0, 0
    return amount, price


def trigger(o, h, low, stop, take, best=False):
    if hasattr(NATIVE, "historical_trigger"):
        return NATIVE.historical_trigger(o, h, low, stop, take, int(best))
    if low <= 0 or not low <= o <= h or not 0 < stop < take:
        return 0
    if o <= stop:
        return -1
    if o >= take:
        return 1
    if low <= stop and (h < take or not best):
        return -2
    return 2 if h >= take else 0


def rank(a):
    return (np.argsort(np.argsort(a, kind="stable"), kind="stable") + 1) / max(
        len(a), 1
    )


def signals(t, c, active, preds, start, end):
    """Build only close-time cross-sections. Each slice is shared by all scenarios."""
    result = {}
    for i in range(start, end, c.step):
        ids = np.flatnonzero(active[i])
        x = t.x[i, ids]
        factor = (rank(x[:, 1]) + rank(x[:, 2]) + rank(-x[:, 3]) + rank(-x[:, 0])) / 4
        key, mu, prob = preds.get(i, ("", np.zeros(len(ids)), np.zeros(len(ids))))
        scores = {
            "ma": t.ma[i, ids],
            "momentum": x[:, 1],
            "revert": -t.ma[i, ids],
            "multi": factor,
            "ai": mu,
            "adaptive": mu / np.maximum(x[:, 3], 0.001),
        }
        pool = {k: [] for k in scores}
        detail = {}
        for z, j in enumerate(ids.tolist()):
            v = dict(
                ma_20=float(t.ma[i, j]),
                return_1=float(t.daily[i, j]),
                return_5=float(x[z, 0]),
                return_20=float(x[z, 1]),
                return_60=float(x[z, 2]),
                vol_20=float(x[z, 3]),
                factor=float(factor[z]),
                mu=float(mu[z]),
                prob=float(prob[z]),
                tail=float(4.47 * x[z, 3]),
            )
            flags = baseline_matches(v, 54)
            for k in scores:
                if flags[k]:
                    pool[k].append(z)
            detail[j] = v
        weights = {}
        for name, values in pool.items():
            chosen = sorted(values, key=lambda z: -float(scores[name][z]))[: c.top]
            weights[name] = {
                int(ids[z]): min(SINGLE * 0.95, c.gross / len(chosen))
                * (
                    min(1.0, float(prob[z]) / 0.75, 0.02 / max(float(x[z, 3]), 0.001))
                    if name == "adaptive"
                    else 1.0
                )
                for z in chosen
            }
        # Aggregate sleeve targets BEFORE sizing, reserving or consuming volume.
        blend = Counter()
        for name in ("ai", "adaptive", "multi", "momentum"):
            for j, w in weights[name].items():
                blend[j] += w / 4
        weights["blend"] = dict(blend)
        weights["equal"] = {int(j): min(SINGLE * 0.95, c.gross / len(ids)) for j in ids}
        weights["cash"] = {}
        weights["spy"] = {len(t.p.symbols) - 1: c.gross} if t.valid[i, -1] else {}
        selected = set().union(*(weights[k] for k in c.strategies))
        result[i] = (weights, {j: detail[j] for j in selected if j in detail}, key)
    return result


@dataclass
class Order:
    oid: str
    submitted: int
    arrival: int
    qty: int
    reason: str
    reserve: int
    limit: int
    stop: int
    kind: str
    tif: str
    triggered: bool = False
    protective: bool = False


class Account:
    def __init__(self, t, c, name, scenario):
        self.t, self.c, self.name, self.scenario = t, c, name, scenario
        self.initial = c.capital * 100 * (5 if scenario == "capital" else 1)
        self.book = Ledger(self.initial, len(t.p.symbols))
        self.pending = {}
        self.settlements = Counter()
        self.stale = set()
        self.mark = {}
        self.basis = Counter()
        self.peaks = Counter()
        self.floors = Counter()
        self.realized = Counter()
        self.by_symbol = Counter()
        self.trip = Counter()
        self.closed = []
        self.log = []
        self.daily = []
        self.reasons = Counter()
        self.stats = Counter()
        self.high = self.initial
        self.drawdown = 0.0
        self.frozen = False
        self.serial = 0
        self.credit = 0
        self.fractional = 0
        self.mult = {"zero": 0, "high": 1.5, "double": 2, "extreme": 5}.get(scenario, 1)
        self.fee = ceil(c.fee * self.mult)
        self.audit = c.mode == "audit" and scenario == "base"
        self.reserved = 0
        self.unsettled = 0
        self.realized_total = 0
        self.cost = Counter()
        self.day_events = []

    @property
    def available(self):
        return self.book.cash - self.unsettled - self.reserved

    def event(self, j, status, order=None, **values):
        self.stats["events"] += 1
        if status in (
            "REJECTED",
            "EXPIRED",
            "CANCELLED",
            "PARTIALLY_FILLED",
            "UNPRICED",
            "TRIGGERED",
        ):
            self.reasons[values.get("reason", status)] += 1
        if self.audit:
            event = dict(
                time=self.clock,
                status=status,
                symbol=self.t.p.symbols[j] if j is not None else "",
                **values,
            )
            if order:
                event.update(
                    id=order.oid,
                    decision=self.t.closes[order.submitted],
                    kind=order.kind,
                    remaining=order.qty,
                    signal=order.reason,
                )
            self.day_events.append(event)

    def cancel(self, j, reason, status="CANCELLED"):
        order = self.pending.pop(j)
        self.reserved -= order.reserve
        self.event(j, status, order, reason=reason)
        self.stats["cancelled"] += 1

    def place(self, i, j, q, reason, info=None, model="", protective=False):
        if not q:
            return
        if j in self.pending:
            self.cancel(j, "新目标替换余单")
        c = self.c
        ref = (
            self.mark[j] if j in self.mark else round(float(self.t.p.close[i, j]) * 100)
        )
        if ref <= 0:
            raise ValueError("价格低于计价精度")
        side = 1 if q > 0 else -1
        kind = "market" if protective else c.execution
        stop = (
            ceil(ref * (1 + side * c.offset_bp / 10000))
            if kind.startswith("stop")
            else 0
        )
        limit = (
            round(ref * (1 - side * c.offset_bp / 10000))
            if kind == "limit"
            else stop
            if kind == "stop_limit"
            else 0
        )
        reserve = max(q, 0) * max(ref, limit, stop) + (self.fee if q > 0 else 0)
        self.serial += 1
        order = Order(
            f"{self.name}-{self.serial}",
            i,
            i + 1 + int(self.scenario == "delay"),
            q,
            reason,
            reserve,
            limit,
            stop,
            kind,
            "GTC" if protective else c.tif,
            protective=protective,
        )
        self.event(
            j,
            "CREATED",
            order,
            qty=q,
            reference=ref,
            limit=limit,
            stop=stop,
            factors=info,
            model=model,
        )
        self.event(j, "PENDING_RISK_CHECK", order)
        if (q > 0 and (self.frozen or reserve > self.available)) or -q > self.book.qty[
            j
        ]:
            self.event(j, "REJECTED", order, reason="可用资金、持仓或冻结限制")
            self.stats["rejected"] += 1
            return
        self.event(j, "SUBMITTED", order)
        self.pending[j] = order
        self.reserved += reserve
        self.event(j, "ACCEPTED", order, reserve=reserve)
        self.stats["accepted"] += 1

    def actions(self, i):
        t = self.t
        amount = self.settlements.pop(i, 0)
        self.unsettled -= amount
        if amount:
            self.event(None, "SETTLEMENT_COMPLETED", amount=amount)
        for j in sorted(self.mark.keys() | self.pending.keys()):
            if j in self.stale:
                continue
            split = t.p.split[i, j]
            div = t.p.dividend[i, j]
            ratio = (
                Fraction(float(split)).limit_denominator(20)
                if np.isfinite(split) and split != 1
                else 1
            )
            if not (
                np.isfinite(split)
                and split > 0
                and abs(split - float(ratio)) < 1e-9
                and np.isfinite(div)
                and div >= 0
            ):
                if j in self.mark:
                    self.quarantine(j)
                if j in self.pending:
                    self.cancel(j, "公司行动或交易单位不明")
                continue
            if split != 1:
                if j in self.pending:
                    self.cancel(j, "拆股撤单")
                if j in self.mark:
                    units = self.book.qty[j] * ratio
                    self.book.qty[j] = int(units)
                    residual = units - int(units)
                    if residual:
                        # Until the transfer agent's cash-in-lieu amount is known this
                        # is an uncertain receivable at the last reliable reference.
                        credit = round(residual * self.mark[j] / ratio)
                        cost = round(self.basis[j] * residual / units)
                        self.basis[j] -= cost
                        self.realized_total -= cost
                        self.credit += credit
                        self.fractional += credit
                        self.by_symbol[j] += credit - cost
                        self.trip[j] += credit - cost
                        self.event(
                            j, "FRACTION_PENDING", amount=credit, units=float(residual)
                        )
                    self.mark[j] = round(self.mark[j] / split)
                    self.peaks[j] = ceil(self.peaks[j] / split)
                    self.floors[j] = ceil(self.floors[j] / split)
                    self.event(
                        j, "STOCK_SPLIT", ratio=float(split), qty=self.book.qty[j]
                    )
                    if not self.book.qty[j]:
                        self.mark.pop(j)
                        self.peaks.pop(j, None)
                        self.floors.pop(j, None)
                        self.basis.pop(j)
                        self.trip.pop(j, None)
            if div and j in self.mark:
                credit = round(self.book.qty[j] * float(div) * 100)
                self.credit += credit
                self.by_symbol[j] += credit
                self.trip[j] += credit
                self.event(j, "DIVIDEND_RECEIVABLE", amount=credit)
            if j in self.mark and t.opening[i, j]:
                self.mark[j] = round(float(t.p.opening[i, j]) * 100)

    def quarantine(self, j):
        if j not in self.stale:
            self.stale.add(j)
            self.event(
                j,
                "UNPRICED",
                reason="持仓失去可核定价格或公司行动，隔离并保留末价",
                value=self.mark[j] * self.book.qty[j],
            )

    def attempt(self, i, j, used):
        order = self.pending[j]
        if order.arrival > i:
            return
        t, c = self.t, self.c
        if order.submitted >= i:
            raise ValueError("订单提前成交")
        buy = order.qty > 0
        if j in self.stale or (buy and self.name != "spy" and not t.p.member[i, j]):
            self.cancel(j, "证券隔离或离池")
            return
        why = "停牌或无开盘价"
        if t.opening[i, j]:
            ref = round(float(t.p.opening[i, j]) * 100)
            if (
                order.stop
                and not order.triggered
                and (ref >= order.stop if buy else ref <= order.stop)
            ):
                order.triggered = True
                self.event(j, "TRIGGERED", order, reason="开盘穿越触发价")
            if not order.stop or order.triggered:
                # No D1 volume, high, low or close is visible at the open.
                k = i - 1
                adv = float(t.adv[k, j])
                vol = float(t.x[k, j, 3])
                if not np.isfinite(adv) or not np.isfinite(vol):
                    adv = vol = 0.0
                cap = floor(
                    adv * c.participation * (0.5 if self.scenario == "thin" else 1.0)
                )
                spread = c.spread * (3 if self.scenario == "spread" else 1)
                impact = (
                    c.impact
                    * vol
                    * sqrt(min(abs(order.qty), cap) / max(1.0, adv))
                    * 10000
                )
                bp = ceil(self.mult * (spread + c.slippage + impact))
                q, price = match(
                    order.qty, cap, used[j], ref, bp, order.limit, order.tif == "FOK"
                )
                why = "限价保护或容量不足" if bp <= 1000 else "冲击超出执行边界"
                if q:
                    if self.fill(i, j, order, ref, q, price, spread, impact):
                        used[j] += abs(q)
                        if not order.qty:
                            self.pending.pop(j)
                            return
                        why = "部分成交余量"
                    else:
                        self.cancel(j, "开盘复核资金或敞口不足", "REJECTED")
                        return
            else:
                why = "开盘未触发"
        if order.tif != "GTC":
            self.cancel(j, why, "EXPIRED" if order.tif == "DAY" else "CANCELLED")

    def fill(self, i, j, o, ref, q, price, spread, impact):
        book = self.book
        old = book.qty[j]
        remaining = o.qty - q
        reserve = (
            (remaining * max(ref, o.limit, o.stop) + self.fee)
            if remaining > 0 and o.tif == "GTC"
            else 0
        )
        if q > 0:
            exposure = sum(book.qty[k] * p for k, p in self.mark.items())
            nav = book.cash + self.credit + exposure - self.fee - q * (price - ref)
            ceiling = GROSS if self.name == "spy" else SINGLE
            if (
                self.available + o.reserve < q * price + self.fee + reserve
                or (old + q) * ref > nav * ceiling
                or exposure + q * ref > nav * GROSS
                or self.frozen
            ):
                return False
        elif -q > old or -q * price <= self.fee:
            return False
        fid = f"{o.oid}-{i}"
        if not book.fill(fid, j, q, price, self.fee):
            raise ValueError("重复成交")
        self.reserved += reserve - o.reserve
        o.reserve = reserve
        o.qty = remaining
        if not getattr(o, "executed", False):
            self.stats["filled_orders"] += 1
            o.executed = True
        self.stats["fills"] += 1
        self.stats["turnover"] += abs(q) * price
        self.stats["partial"] += int(bool(remaining))
        self.cost["commission"] += self.fee
        total = abs(q * (price - ref))
        parts = spread + self.c.slippage + impact
        width = floor(total * spread / parts) if parts else 0
        slip = floor(total * self.c.slippage / parts) if parts else 0
        self.cost["spread"] += width
        self.cost["slippage"] += slip
        self.cost["impact"] += total - width - slip
        pnl = 0
        if q > 0:
            self.mark[j] = ref
            self.basis[j] += q * price + self.fee
            self.peaks[j] = max(self.peaks[j], price)
            self.stats["lots"] += 1
        else:
            gross = -q * price - self.fee
            days = lag(self.t.days[i], self.c.settlement)
            if days:
                self.settlements[i + days] += gross
                self.unsettled += gross
            released = self.basis[j] * (-q) // old
            self.basis[j] -= released
            pnl = gross - released
            self.realized_total += pnl
            self.by_symbol[j] += pnl
            self.trip[j] += pnl
            if not book.qty[j]:
                self.closed.append(self.trip.pop(j))
                self.mark.pop(j)
                self.peaks.pop(j, None)
                self.floors.pop(j, None)
                self.basis.pop(j)
        self.event(
            j,
            "PARTIALLY_FILLED" if remaining else "FILLED",
            o,
            qty=q,
            price=price,
            reference=ref,
            commission=self.fee,
            execution_cost=total,
            cash=book.cash,
            available=self.available,
            shares=book.qty[j],
            realized=pnl,
        )
        if self.available < 0:
            raise ValueError("冻结或未结算资金重复使用")
        return True

    def barriers(self, j):
        basis = self.basis[j] // self.book.qty[j]
        c = self.c
        stop = (
            protect(
                self.floors[j],
                max(1, basis),
                self.peaks[j],
                c.stop or 9999,
                c.trail or 10000,
            )
            if c.stop or c.trail
            else 1
        )
        take = ceil(basis * (1 + c.take / 10000)) if c.take else 10**13
        return stop, max(stop + 1, take)

    def opening(self, i):
        t = self.t
        self.clock = t.opens[i]
        self.actions(i)
        self.brackets = {}
        if self.c.stop or self.c.take or self.c.trail:
            for j in sorted(self.mark.keys() - self.stale):
                if not t.opening[i, j]:
                    continue
                if j in self.pending and self.pending[j].protective:
                    continue
                stop, take = self.barriers(j)
                ref = self.mark[j]
                if ref <= stop or ref >= take:
                    reason = "跳空止损" if ref <= stop else "跳空止盈"
                    self.event(j, "TRIGGERED", reason=reason, stop=stop, take=take)
                    # Standing protection was installed at the previous close.
                    self.place(i - 1, j, -self.book.qty[j], reason, protective=True)
                else:
                    self.brackets[j] = (stop, take, self.book.qty[j])
        used = Counter()
        for j in sorted(self.pending, key=lambda k: (self.pending[k].qty > 0, k)):
            self.attempt(i, j, used)

    def close(self, i, targets):
        t, c = self.t, self.c
        self.clock = t.closes[i]
        exits = {}
        exposure = unreal = uncertain = 0
        for j in self.mark:
            qty = self.book.qty[j]
            if j not in self.stale:
                if t.valid[i, j]:
                    self.mark[j] = round(float(t.p.close[i, j]) * 100)
                    if j in self.brackets:
                        stop, take, prior = self.brackets[j]
                        o, h, low = [
                            round(float(a[i, j]) * 100)
                            for a in (t.p.opening, t.p.high, t.p.low)
                        ]
                        z = trigger(o, h, low, stop, take, self.scenario == "best")
                        if low <= stop and h >= take:
                            self.stats["ambiguous"] += 1
                            self.event(
                                j,
                                "AMBIGUOUS",
                                stop=stop,
                                take=take,
                                reason="日线无法确定先后",
                            )
                        if z:
                            exits[j] = (
                                min(prior, qty),
                                "盘中止损触发" if z < 0 else "盘中止盈触发",
                            )
                    self.peaks[j] = max(self.peaks[j], self.mark[j])
                    if c.stop or c.take or c.trail:
                        self.floors[j], take = self.barriers(j)
                        self.event(
                            j,
                            "PROTECTION",
                            stop=self.floors[j],
                            take=take if c.take else None,
                        )
                    if self.name != "spy" and not t.p.member[i, j]:
                        exits[j] = (qty, "离池退出")
                elif not t.p.halted[i, j]:
                    self.quarantine(j)
                else:
                    self.stats["halted_days"] += 1
            mv = qty * self.mark[j]
            if j in self.stale:
                uncertain += mv
            exposure += mv
            unreal += mv - self.basis[j]
        nav = self.book.cash + exposure + self.credit
        if (
            nav != self.initial + self.realized_total + unreal + self.credit
            or self.available < 0
            or self.reserved != sum(v.reserve for v in self.pending.values())
            or nav <= 0
        ):
            raise ValueError("账户恒等式或资金预留异常")
        self.high = max(self.high, nav)
        dd = 1 - nav / self.high
        self.drawdown = max(self.drawdown, dd)
        if dd >= c.drawdown and not self.frozen:
            self.frozen = True
            self.event(None, "RISK_CHECK", reason="回撤冻结，禁止加仓", drawdown=dd)
            for j in list(self.pending):
                if self.pending[j].qty > 0:
                    self.cancel(j, "回撤冻结")
        if self.frozen:
            # A split can cancel an exit. Keep liquidating the adjusted position
            # without resetting the arrival day of an existing protective order.
            for j in self.mark:
                exits[j] = (self.book.qty[j], "回撤退出")
        for j, (qty, reason) in exits.items():
            pending = self.pending.get(j)
            if pending and pending.protective and -pending.qty >= qty:
                continue
            if j not in self.stale:
                self.place(i, j, -qty, reason, protective=True)
        if (
            targets
            and not self.frozen
            and self.name != "cash"
            and not (self.name == "spy" and self.stats["fills"])
        ):
            weights, detail, key = targets
            goal = weights[self.name]
            affected = sorted(
                (self.mark.keys() | goal.keys() | self.pending.keys())
                - self.stale
                - exits.keys()
            )
            for j in affected:
                if j in self.pending:
                    if self.pending[j].protective:
                        continue
                    self.cancel(j, "调仓替换")
            for j in affected:
                if j in self.pending or not t.valid[i, j]:
                    continue
                ref = round(float(t.p.close[i, j]) * 100)
                if ref < 1:
                    continue
                weight = goal.get(j, 0.0) * (0.6 if self.scenario == "tight" else 1.0)
                bp = int(weight * 10000 + 1e-8)
                target = (
                    CORE.target(nav, ref, bp, 9500)
                    if CORE
                    else nav * bp // (ref * 10000)
                )
                if target < 0:
                    raise ValueError("目标敞口无效")
                self.place(
                    i,
                    j,
                    target - self.book.qty[j],
                    NAMES[self.name],
                    detail.get(j),
                    key if self.name in AI else "",
                )
        if self.audit:
            bars = {}
            traded = {e["symbol"] for e in self.day_events if "price" in e}
            for j in sorted(
                self.mark.keys()
                | {len(t.p.symbols) - 1}
                | {t.p.symbols.index(s) for s in traded}
            ):
                if t.valid[i, j]:
                    bars[t.p.symbols[j]] = [
                        round(float(col[i, j]) * 100)
                        for col in (t.p.opening, t.p.close, t.p.low, t.p.high)
                    ] + [int(t.p.volume[i, j])]
            self.log.append(
                dict(
                    day=t.days[i],
                    as_of=self.clock,
                    nav=nav,
                    cash=self.book.cash,
                    available=self.available,
                    reserved=self.reserved,
                    unsettled=self.unsettled,
                    receivable=self.credit,
                    exposure=exposure,
                    realized=self.realized_total,
                    unrealized=unreal,
                    drawdown=dd,
                    uncertain=uncertain + self.fractional,
                    holdings={
                        t.p.symbols[j]: [
                            self.book.qty[j],
                            self.mark[j],
                            self.basis[j],
                            j in self.stale,
                        ]
                        for j in self.mark
                    },
                    bars=bars,
                    events=self.day_events,
                )
            )
            self.day_events = []
        self.daily.append([nav, exposure, uncertain + self.fractional])

    def run(self, start, end, signals, check):
        for i in range(start, end):
            if (i - start) % 126 == 0:
                check()
            self.opening(i)
            self.close(i, signals.get(i))
        return self
