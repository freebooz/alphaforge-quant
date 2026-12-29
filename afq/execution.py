"""Integer cash ledger, independent risk gate and local fills. No order transport."""

from __future__ import annotations
import ctypes
from copy import deepcopy
from .policy import SINGLE, GROSS, COST_BP, FEE
from dataclasses import dataclass
from math import isfinite, prod
import os
from pathlib import Path
import sys
from scipy.optimize import brentq


def load_core():
    name = {"win32": "afq_core.dll", "darwin": "libafq_core.dylib"}.get(
        sys.platform, "libafq_core.so"
    )
    path = Path(__file__).resolve().parents[1] / "target" / "release" / name
    if not path.is_file():
        if os.getenv("AFQ_REQUIRE_RUST") == "1":
            raise RuntimeError("需先执行 cargo build --release")
        return None
    dll = ctypes.CDLL(str(path))
    for symbol, count in [("target", 4), ("execution_price", 3), ("settle", 5)]:
        fn = getattr(dll, symbol)
        fn.argtypes = [ctypes.c_int64] * count
        fn.restype = ctypes.c_int64
    for symbol, count in [("risk_lot", 7), ("protection", 5)]:
        if hasattr(dll, symbol):
            fn = getattr(dll, symbol)
            fn.argtypes = [ctypes.c_int64] * count
            fn.restype = ctypes.c_int64
        elif os.getenv("AFQ_REQUIRE_RUST") == "1":
            raise RuntimeError("策略核心版本过旧，请重新编译")
    return dll


CORE = load_core()


def twr(periods):
    return prod(b / a for a, b in periods) - 1


def xirr(flows):
    flows = sorted((d, v) for d, v in flows if v != 0)
    if (
        len({d for d, _ in flows}) < 2
        or sum(a * b < 0 for (_, a), (_, b) in zip(flows, flows[1:])) != 1
    ):
        return None

    def npv(r):
        return sum(v / (1 + r) ** ((d - flows[0][0]) / 365) for d, v in flows)

    try:
        return brentq(npv, -0.999, 1e5)
    except (ValueError, OverflowError):
        return None


@dataclass
class Order:
    quantity: list
    rejected: str = ""
    reference: str = "monthly"
    restriction: str = ""


def intent(weights, held, prices, nav, limit, frozen=False):
    zero = [0] * len(held)
    if limit is None or not 0 < limit <= 1 or nav <= 0:
        return Order(zero, "冻结或风险参数缺失")
    if not len(held) == len(prices) == len(weights) or not len(prices):
        return Order(zero, "输入维度错误")
    if (
        any(not isfinite(w) or w < 0 or w > limit for w in weights)
        or sum(weights) > GROSS + 1e-12
    ):
        return Order(zero, "单证券或总敞口越限")
    if any(not isfinite(p) or p <= 0 for p in prices) or min(held) < 0:
        return Order(zero, "价格或持仓无效")
    qty = []
    for w, p, h in zip(weights, prices, held):
        bp = int(w * 10000 + 1e-8)
        q = (
            CORE.target(nav, p, bp, int(limit * 10000 + 1e-8))
            if CORE
            else nav * bp // (p * 10000)
        )
        if q < 0:
            return Order(zero, "核心风控拒绝")
        qty.append(int(q - h))
    if frozen:
        reductions = [min(0, q) for q in qty]
        return Order(
            reductions,
            "" if any(reductions) else "冻结禁止新增敞口",
            restriction="冻结期间仅允许减仓",
        )
    return Order(qty)


class Ledger:
    def __init__(self, cash, n):
        if cash < 0 or n < 1:
            raise ValueError("无效的初始状态")
        self.cash, self.qty, self.seen = int(cash), [0] * n, {}
        self.fees = self.dividends = 0
        self.orders = {}
        self.corporate = {}
        self.frozen_reason = ""

    @property
    def receivable(self):
        return sum(e["amount"] for e in self.corporate.values() if not e["paid"])

    @property
    def reserved(self):
        return sum(o["reserve"] for o in self.orders.values())

    def cancel(self, oid):
        order = self.orders[oid]
        if order["closed"]:
            return 0
        order["cancelled"] = abs(order["remaining"])
        order["reserve"] = 0
        order["closed"] = True
        return order["cancelled"]

    def freeze(self, reason):
        if not reason:
            raise ValueError("冻结必须说明原因")
        self.frozen_reason = self.frozen_reason or reason
        for oid in self.orders:
            self.cancel(oid)

    def dump(self):
        return dict(
            cash=self.cash,
            qty=self.qty.copy(),
            seen=self.seen.copy(),
            fees=self.fees,
            dividends=self.dividends,
            orders=deepcopy(self.orders),
            corporate=deepcopy(self.corporate),
            frozen_reason=self.frozen_reason,
        )

    @classmethod
    def restore(cls, s):
        book = cls(s["cash"], len(s["qty"]))
        book.qty = list(s["qty"])
        book.seen = s["seen"].copy()
        book.fees = s["fees"]
        book.dividends = s["dividends"]
        book.orders = deepcopy(s.get("orders", {}))
        book.corporate = deepcopy(s.get("corporate", {}))
        book.frozen_reason = s.get("frozen_reason", "")
        if book.reserved > book.cash or min(book.qty) < 0:
            raise ValueError("无效账户快照")
        return book

    def fill(self, fid, i, q, p, fee):
        row = [i, q, p, fee]
        if fid in self.seen:
            if self.seen[fid] != row:
                raise ValueError("同一成交编号的内容冲突")
            return False
        if (
            not 0 <= i < len(self.qty)
            or q == 0
            or p <= 0
            or fee < 0
            or self.qty[i] + q < 0
        ):
            raise ValueError("无效的成交或卖空")
        after = self.cash - q * p - fee
        if after < 0 or after > 2**63 - 1:
            raise ValueError("资金不足或溢出")
        if CORE and CORE.settle(self.cash, self.qty[i], q, p, fee) != after:
            raise ValueError("Rust 账本校验失败")
        self.cash = int(after)
        self.qty[i] += int(q)
        self.fees += fee
        self.seen[fid] = row
        return True

    def actions(self, splits, dividends, *, day="initial", pay_dates=None):
        pay_dates = [None] * len(self.qty) if pay_dates is None else pay_dates
        if any(len(a) != len(self.qty) for a in (splits, dividends, pay_dates)):
            raise ValueError("公司行动维度错误")
        planned = {}
        for i, (s, d, pay) in enumerate(zip(splits, dividends, pay_dates)):
            if (
                not isfinite(s)
                or not isfinite(d)
                or s < 1
                or int(s) != s
                or d < 0
                or (pay and pay < day)
            ):
                raise ValueError("不支持该公司行动")
            key = f"{day}:{i}"
            terms = [int(s), float(d), pay or None]
            if key in self.corporate:
                if self.corporate[key]["terms"] != terms:
                    raise ValueError("公司行动内容冲突")
                continue
            if s == 1 and not d:
                continue
            credit = int(round(int(self.qty[i]) * int(s) * float(d)))
            planned[key] = dict(index=i, terms=terms, amount=credit, paid=False)
        for key, event in planned.items():
            self.qty[event["index"]] *= event["terms"][0]
            self.dividends += event["amount"]
            self.corporate[key] = event
        self.settle(day)

    def settle(self, day):
        for event in self.corporate.values():
            pay = event["terms"][2]
            if pay and not event["paid"] and pay <= day:
                self.cash += event["amount"]
                event["paid"] = True

    def nav(self, prices):
        return (
            self.cash
            + self.receivable
            + sum(q * int(p) for q, p in zip(self.qty, prices, strict=True))
        )


def risk_reason(book, opens, i, q, px, fee, limit, oid, remainder):
    if q < 0:
        return "" if -q <= book.qty[i] and -q * px > fee else "无法证明减仓且不卖空"
    if book.frozen_reason:
        return "账户已冻结 · " + book.frozen_reason
    other = [
        v
        for k, v in book.orders.items()
        if k != oid and not v["closed"] and v["remaining"] > 0
    ]
    reserve = sum(v["reserve"] for v in other)
    if book.cash < reserve + q * px + fee + remainder * (px + fee):
        return "资金不足或有在途预留"
    holdings = list(book.qty)
    holdings[i] += q + remainder
    costs = fee + q * abs(px - opens[i]) + remainder * (fee + abs(px - opens[i]))
    for v in other:
        j = v["index"]
        holdings[j] += v["remaining"]
        costs += max(0, v["reserve"] - v["remaining"] * opens[j])
    post = book.nav(opens) - costs
    exposure = [int(p) * h for p, h in zip(opens, holdings, strict=True)]
    if max(exposure) > limit * post:
        return "开盘后超过集中度"
    if sum(exposure) > GROSS * post:
        return "开盘后超过总敞口上限"
    return ""


def execute(
    book,
    order,
    opens,
    limits,
    symbols,
    day,
    decision,
    *,
    cost_bp=COST_BP,
    fee=FEE,
    limit=SINGLE,
    execution_id="open",
    final=True,
):
    """Execute fixed quantities. Reject opening gaps, never size using the open."""
    denied = order.rejected
    if (
        any(len(a) != len(book.qty) for a in (order.quantity, opens, limits, symbols))
        or len(set(symbols)) != len(symbols)
        or not limit
        or not 0 < limit <= 1
        or fee < 0
        or not 0 <= cost_bp < 10000
        or any(not isfinite(p) or p <= 0 for p in opens)
        or any(not isfinite(v) or v < 0 for v in limits)
    ):
        denied = "行情或风控参数无效"
    if denied:
        return [dict(day=day, decision=decision, status="rejected", reason=denied)]
    events = []
    for i, req in sorted(enumerate(order.quantity), key=lambda z: z[1]):
        if not req:
            continue
        oid = f"{decision}:{day}:{symbols[i]}:{order.reference}"
        fid = f"{oid}:{execution_id}"
        p = int(opens[i])
        event = dict(
            id=fid,
            order_id=oid,
            day=day,
            decision=decision,
            symbol=symbols[i],
            requested=int(req),
            status="rejected",
            reference_cents=p,
            reason="",
        )
        events.append(event)
        record = book.orders.setdefault(
            oid,
            dict(
                index=i,
                requested=int(req),
                remaining=int(req),
                closed=False,
                reserve=0,
                cancelled=0,
                reports={},
            ),
        )
        if record["requested"] != req or record["index"] != i:
            raise ValueError("订单内容冲突")
        receipt = [p, int(limits[i]), cost_bp, fee, final]
        if fid in record["reports"]:
            if record["reports"][fid] != receipt:
                raise ValueError("重复回报内容冲突")
            event["status"] = "duplicate"
            continue
        if record["closed"]:
            event["reason"] = "订单已结束"
            continue
        left = record["remaining"]
        q = (1 if left > 0 else -1) * min(abs(left), int(limits[i]))
        px = p + (1 if q > 0 else -1) * ((p * cost_bp + 9999) // 10000)
        remaining = left - q
        reserve_qty = max(0, remaining) if not final else 0
        reason = (
            "流动性不足"
            if not q or px <= 0
            else risk_reason(book, opens, i, q, px, fee, limit, oid, reserve_qty)
        )
        if reason:
            event.update(reason=reason, remaining_cancelled=book.cancel(oid))
            continue
        if CORE and CORE.execution_price(p, q, cost_bp) != px:
            raise ValueError("成交价格校验失败")
        if not book.fill(fid, i, q, px, fee):
            raise ValueError("账本与订单回报不一致")
        record.update(
            remaining=remaining, closed=remaining == 0, reserve=reserve_qty * (px + fee)
        )
        record["reports"][fid] = receipt
        cancelled = book.cancel(oid) if final and remaining else 0
        event.update(
            status="filled"
            if not remaining
            else ("partial_cancelled" if final else "partial"),
            quantity=q,
            price_cents=px,
            fee_cents=fee,
            impact_cents=abs(px - p) * abs(q),
            cash_cents=book.cash,
            remaining_cancelled=cancelled,
            reserved_cents=book.reserved,
            gross_after=sum(h * int(price) for h, price in zip(book.qty, opens))
            / book.nav(opens),
        )
    return events
