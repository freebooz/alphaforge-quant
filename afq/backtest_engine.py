"""Causal daily matching. Signal at close+5m, earliest execution at a later open.
All ledger values are integer cents. One pending net order per security per account.
"""

from __future__ import annotations
import ctypes
import os
from collections import Counter
from dataclasses import dataclass
from math import ceil, floor, isfinite, sqrt
from fractions import Fraction
import numpy as np

from .backtest_data import AI, NAMES
from . import sim_ledger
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
    # Without queue data a touch alone cannot establish a fill. Check before
    # crossing the FFI as well, including when replaying with an older DLL.
    if (
        any(
            type(v) is not int or abs(v) >= 2**63
            for v in (q, cap, used, ref, bp, limit)
        )
        or not q
        or ref <= 0
        or not 0 <= bp <= 1000
        or cap <= used
        or used < 0
        or limit < 0
        or limit == ref
    ):
        return 0, 0
    if hasattr(NATIVE, "historical_match"):
        amount = NATIVE.historical_match(q, cap, used, ref, bp, limit, int(fok))
        return (amount, NATIVE.execution_price(ref, amount, bp)) if amount else (0, 0)
    sign = 1 if q > 0 else -1
    price = ref + sign * ((ref * bp + 9999) // 10000)
    amount = sign * min(abs(q), cap - used)
    if (
        not 0 < price < 2**63
        or (limit and (price - limit) * sign > 0)
        or (fok and amount != q)
    ):
        return 0, 0
    return amount, price


def impact_bp(shares, volume, volatility, coefficient):
    """Causal square-root impact, in bp before one adverse price rounding."""
    if not all(
        isfinite(x) and x >= 0 for x in (shares, volume, volatility, coefficient)
    ):
        raise ValueError("冲击模型参数无效")
    return coefficient * volatility * sqrt(shares / max(1.0, volume)) * 10000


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
    executed: bool = False


class Account:
    def __init__(self, t, c, name, scenario):
        self.t, self.c, self.name, self.scenario = t, c, name, scenario
        self.initial = c.capital * 100 * (5 if scenario == "capital" else 1)
        self.book = Ledger(self.initial, len(t.p.symbols))
        self.pending = {}
        self.protection = {}
        self.session = None
        self.phase = None
        self.settlements = Counter()
        self.stale = set()
        self.mark = {}
        self.basis = Counter()
        self.principal = Counter()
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
            seq = self.stats["events"]
            identifier = f"{self.name}:{seq}"
            event = dict(
                time=self.clock,
                seq=seq,
                event_id=identifier,
                correlation_id=order.oid if order else identifier,
                version=5,
                source="historical_daily",
                # Vendor archives do not provide a historical receipt time.
                # Expose the simulation clock separately from that missing fact.
                published_at=None,
                available_at=self.clock,
                status=status,
                symbol=self.t.p.symbols[j] if j is not None else "",
                **values,
            )
            if order:
                event.update(
                    id=order.oid,
                    decision=self.t.closes[order.submitted],
                    submitted=self.t.closes[order.submitted],
                    kind=order.kind,
                    tif=order.tif,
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
        reserve = sim_ledger.reserve_cost(max(q, 0), max(ref, limit, stop), self.fee)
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
                self.protection.pop(j, None)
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
                        self.principal[j] -= round(self.principal[j] * residual / units)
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
                        self.principal.pop(j, None)
                        self.trip.pop(j, None)
            if div and j in self.mark:
                credit = sim_ledger.dividend_cents(self.book.qty[j], div)
                self.credit += credit
                self.by_symbol[j] += credit
                self.trip[j] += credit
                self.event(
                    j,
                    "DIVIDEND_RECEIVABLE",
                    amount=credit,
                    dividend_per_share=float(div),
                    pay_date=None,
                )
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

    def attempt(self, i, j):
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
        if t.opening[i, j] and not t.p.halted[i, j]:
            ref = round(float(t.p.opening[i, j]) * 100)
            if (
                order.stop
                and not order.triggered
                and (ref >= order.stop if buy else ref <= order.stop)
            ):
                order.triggered = True
                self.event(j, "TRIGGERED", order, reason="开盘穿越触发价")
                # An opening print that triggers a stop has already happened.
                # Daily bars offer no later executable observation this session.
                order.arrival = i + 1
                why = "触发后等待下一可成交事件"
            elif not order.stop or order.triggered:
                # No D1 volume, high, low or close is visible at the open.
                k = i - 1
                adv = float(t.adv[k, j])
                vol = float(t.x[k, j, 3])
                if not np.isfinite(adv) or not np.isfinite(vol) or min(adv, vol) < 0:
                    adv = vol = 0.0
                cap = floor(
                    adv * c.participation * (0.5 if self.scenario == "thin" else 1.0)
                )
                spread = c.spread * (3 if self.scenario == "spread" else 1)
                impact = impact_bp(min(abs(order.qty), cap), adv, vol, c.impact)
                bp = ceil(self.mult * (spread + c.slippage + impact))
                q, price = match(
                    order.qty,
                    cap,
                    self.used[j],
                    ref,
                    bp,
                    order.limit,
                    order.tif == "FOK",
                )
                why = "限价保护或容量不足" if bp <= 1000 else "冲击超出执行边界"
                if q:
                    if self.fill(
                        i, j, order, ref, q, price, spread, impact, cap, adv, bp
                    ):
                        if not order.qty:
                            self.pending.pop(j)
                            return
                        why = "部分成交余量"
                    else:
                        self.cancel(j, "开盘复核资金或敞口不足", "REJECTED")
                        return
            else:
                why = "开盘未触发"
                # Check an untriggered stop against the completed range at close.
                return
        if order.tif != "GTC":
            self.cancel(j, why, "EXPIRED" if order.tif == "DAY" else "CANCELLED")

    def fill(self, i, j, o, ref, q, price, spread, impact, cap, adv, bp):
        book = self.book
        consumed = self.used[j]
        if (
            self.phase != "open"
            or self.session != i
            or self.pending.get(j) is not o
            or not o.submitted < o.arrival <= i
            or self.t.p.halted[i, j]
            or not self.t.opening[i, j]
            or (o.stop and not o.triggered)
            or not q
            or (q, price)
            != match(o.qty, cap, consumed, ref, bp, o.limit, o.tif == "FOK")
        ):
            raise ValueError("非法成交时点、价格或数量")
        fee = 0 if o.executed else self.fee
        old = book.qty[j]
        remaining = o.qty - q
        reserve = (
            sim_ledger.reserve_cost(remaining, max(ref, o.limit, o.stop), 0)
            if remaining > 0 and o.tif == "GTC"
            else 0
        )
        if q > 0:
            exposure = sum(book.qty[k] * p for k, p in self.mark.items())
            nav = book.cash + self.credit + exposure - fee - q * (price - ref)
            ceiling = GROSS if self.name == "spy" else SINGLE
            if (
                self.available + o.reserve < q * price + fee + reserve
                or (old + q) * ref > nav * ceiling
                or exposure + q * ref > nav * GROSS
                or self.frozen
            ):
                return False
        elif -q > old or -q * price <= fee:
            return False
        fid = f"{o.oid}-{i}"
        expected = sim_ledger.settle(book.cash, old, q, price, fee)
        if not book.fill(fid, j, q, price, fee):
            raise ValueError("重复成交")
        if book.cash != expected or book.qty[j] != old + q:
            raise ValueError("成交后资金或股份核对失败")
        self.used[j] += abs(q)
        self.reserved += reserve - o.reserve
        o.reserve = reserve
        o.qty = remaining
        if not o.executed:
            self.stats["filled_orders"] += 1
            o.executed = True
        self.stats["fills"] += 1
        self.stats["turnover"] += abs(q) * price
        self.stats["partial"] += int(bool(remaining))
        self.cost["commission"] += fee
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
            self.principal[j] += q * price
            self.basis[j] += q * price + fee
            self.peaks[j] = max(self.peaks[j], price)
            self.stats["lots"] += 1
        else:
            gross = -q * price - fee
            days = lag(self.t.days[i], self.c.settlement)
            if days:
                self.settlements[i + days] += gross
                self.unsettled += gross
            principal, charges = sim_ledger.average_cost(
                self.principal[j], self.basis[j], old, -q
            )
            released = principal + charges
            self.principal[j] -= principal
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
                self.principal.pop(j)
        self.event(
            j,
            "PARTIALLY_FILLED" if remaining else "FILLED",
            o,
            qty=q,
            price=price,
            reference=ref,
            execution_id=fid,
            limit=o.limit,
            stop=o.stop,
            capacity=cap,
            adv=adv,
            volatility=float(self.t.x[i - 1, j, 3]),
            consumed=consumed,
            adverse_bp=bp,
            reserve=reserve,
            commission=fee,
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
        if (
            not 0 <= i < len(t.days)
            or not t.opens[i] < t.closes[i]
            or t.opens[i][:10] != t.days[i]
            or t.closes[i][:10] != t.days[i]
            or (
                self.session is not None
                and (
                    self.phase != "close"
                    or i != self.session + 1
                    or t.opens[i] <= self.clock
                    or t.days[i] <= t.days[self.session]
                )
            )
        ):
            raise ValueError("历史时钟重复、倒退或跳过账户交易日")
        self.session, self.phase = i, "open"
        self.clock = t.opens[i]
        self.used = Counter()
        self.actions(i)
        self.brackets = {}
        if self.c.stop or self.c.take or self.c.trail:
            for j in sorted(self.mark.keys() - self.stale):
                if not t.opening[i, j] or t.p.halted[i, j]:
                    continue
                if j in self.pending and self.pending[j].protective:
                    continue
                standing = self.protection.get(j)
                if not standing:
                    continue
                order, stop, take = standing
                ref = self.mark[j]
                if ref <= stop or ref >= take:
                    if j in self.pending:
                        self.cancel(j, "保护退出优先")
                    order.reason = "跳空止损" if ref <= stop else "跳空止盈"
                    order.arrival = i + 1 + int(self.scenario == "delay")
                    order.triggered = True
                    self.pending[j] = order
                    self.serial += 1
                    self.stats["accepted"] += 1
                    self.event(
                        j,
                        "TRIGGERED",
                        order,
                        reason=order.reason,
                        stop=stop,
                        take=take,
                        reference=ref,
                    )
                else:
                    self.brackets[j] = (stop, take, self.book.qty[j])
        self.protection.clear()
        for j in sorted(self.pending, key=lambda k: (self.pending[k].qty > 0, k)):
            self.attempt(i, j)

    def close_checks(self, i):
        t = self.t
        for j, filled in self.used.items():
            # Actual daily volume becomes visible only now. Do not rewrite
            # opening decisions. Disqualify even an estimated fill that exceeds
            # the full session's participation budget or lacks usable evidence.
            volume = t.p.volume[i, j]
            capacity = (
                floor(float(volume) * self.c.participation)
                if t.valid[i, j] and np.isfinite(volume) and volume > 0
                else 0
            )
            if filled > capacity:
                self.stats["volume_breaches"] += 1
                self.event(
                    j,
                    "VOLUME_BREACH",
                    filled=filled,
                    capacity=capacity,
                    reason="收盘实量无法支持开盘成交，不得作为有效验证证据",
                )
        for j, order in list(self.pending.items()):
            if order.arrival > i or not order.stop or order.triggered:
                continue
            if t.valid[i, j] and not t.p.halted[i, j]:
                buy = order.qty > 0
                extremum = t.p.high[i, j] if buy else t.p.low[i, j]
                cents = round(float(extremum) * 100)
                if cents >= order.stop if buy else cents <= order.stop:
                    order.triggered = True
                    order.arrival = i + 1
                    self.event(j, "TRIGGERED", order, reason="收盘确认日内穿越触发价")
            if order.tif != "GTC":
                self.cancel(j, "当日无后续可成交事件", "EXPIRED")

    def close(self, i, targets):
        t, c = self.t, self.c
        if self.session != i or self.phase != "open":
            raise ValueError("收盘事件重复或缺少开盘事件")
        self.phase = "close"
        self.clock = t.closes[i]
        self.close_checks(i)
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
        if c.stop or c.take or c.trail:
            for j in sorted(self.mark.keys() - self.stale):
                if j in self.pending and self.pending[j].protective:
                    continue
                stop, take = self.barriers(j)
                self.floors[j] = stop
                # Record the conditional instruction before observing tomorrow's
                # open. The current bar cannot fill a newly triggered order.
                o = Order(
                    f"{self.name}-protect-{i}-{j}",
                    i,
                    i + 1,
                    -self.book.qty[j],
                    "隔夜保护",
                    0,
                    0,
                    0,
                    "market",
                    "GTC",
                    protective=True,
                )
                self.protection[j] = (o, stop, take)
                self.event(
                    j,
                    "PROTECTION",
                    o,
                    qty=o.qty,
                    stop=stop,
                    take=take if c.take else None,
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
