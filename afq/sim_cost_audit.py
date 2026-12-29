"""Replay v4 lots from executions only. No dependency on engine or posting helpers."""

from collections import Counter, deque
from fractions import Fraction


class CostMismatch(ValueError):
    """Only the sequence and a fixed reason may be copied into the incident log."""


class CostReplay:
    def __init__(self, method):
        self.seq = 0
        self.check(method in ("average", "fifo"), "成本法无效")
        self.method = method
        self.lots = {}
        self.costs = Counter()
        self.open_cost = Counter()
        self.open_pnl = Counter()
        self.first_print = {}
        self.realized = self.dividends = 0
        self.pending = []

    def check(self, ok, reason):
        if not ok:
            raise CostMismatch(f"事件 #{self.seq} · {reason}")

    def apply(self, e, orders):
        self.seq = e["seq"]
        kind, s = e["kind"], e["symbol"]
        if kind in ("BUY", "SELL", "FEE"):
            self.check(len(self.pending) < 2, "成交资金流水重复")
            self.pending.append((kind, s, e["order_id"], e["at"], e.get("quantity"), e["delta"]))
            return
        if kind == "FILL":
            self.fill(e, orders[e["order_id"]])
            return
        self.check(not self.pending, "资金流水缺少对应成交")
        if kind == "DIVIDEND_PAID":
            self.dividends += e["delta"]
            self.realized += e["delta"]
        elif kind == "SPLIT":
            ratio = Fraction(e["ratio"])
            self.check(s in self.lots and ratio > 0, "拆合股缺少原始持仓")
            for lot in self.lots[s]:
                q = lot["qty"] * ratio
                self.check(q.denominator == 1, "拆合股批次数量不符")
                lot["qty"] = int(q)
            self.check(self.basis(s) == e["basis"], "拆合股成本变化")
            self.first_print.pop(s, None)
        elif kind == "RENAME" and s in self.lots:
            new = e["new_symbol"]
            self.check(new not in self.lots, "更名后持仓冲突")
            for index in (self.lots, self.open_cost, self.open_pnl):
                index[new] = index.pop(s, 0)
            self.first_print.pop(s, None)
        elif kind == "REVIEW":
            self.check(
                s not in self.lots and s in self.open_pnl and e["realized"] == self.open_pnl.pop(s)
                and e["cost"] == self.open_cost.pop(s), "平仓损益或费用不符",
            )

    def basis(self, s):
        return sum(lot["principal"] + lot["fees"] for lot in self.lots[s])

    def sell(self, s, quantity):
        lots = self.lots.get(s)
        self.check(lots, "卖出缺少持仓")
        sold, left = [], quantity
        released = Counter()
        fields = ("principal", "fees")
        if self.method == "average":
            shares = sum(x["qty"] for x in lots)
            self.check(shares >= quantity, "卖出超过持仓")
            remaining = {}
            for field in fields:
                total = sum(x[field] for x in lots)
                released[field] = total * quantity // shares
                remaining[field] = total - released[field]
            shares -= quantity
        while left:
            self.check(lots, "卖出超过持仓")
            lot = lots[0]
            take = min(left, lot["qty"])
            sold.append(dict(id=lot["id"], qty=take))
            if self.method == "fifo":
                for field in fields:
                    part = lot[field] * take // lot["qty"]
                    released[field] += part
                    lot[field] -= part
            left -= take
            lot["qty"] -= take
            if not lot["qty"]:
                lots.popleft()
        if self.method == "average":
            # Apportion remaining cents by acquisition order. The last lot takes the residue.
            for lot in lots:
                for field in fields:
                    lot[field] = remaining[field] * lot["qty"] // shares
                    remaining[field] -= lot[field]
                shares -= lot["qty"]
        return sold, released["principal"], released["fees"]

    def fill(self, e, order):
        s, oid, q, fee = e["symbol"], e["order_id"], e["quantity"], e["fee"]
        value = abs(q) * e["price"]
        expected = [("BUY" if q > 0 else "SELL", s, oid, e["at"], abs(q), -q * e["price"])]
        if fee:
            expected.append(("FEE", s, oid, e["at"], None, -fee))
        self.check(self.pending == expected and fee == order["fee"], "成交与委托费用或资金流水不符")
        self.pending.clear()
        order["fee"] = 0
        for field in ("spread", "impact", "slippage"):
            self.check(type(e[field]) is int and e[field] >= 0, "交易费用精度不符")
            self.costs[field] += e[field]
        movement = (e["price"] - e["reference"]) * q
        cost = fee + movement + e["spread"]
        self.check(movement == e["impact"] + e["slippage"] and e["cost"] == cost, "成交费用不符")
        self.open_cost[s] += cost
        sold = []
        principal = pnl = 0
        if q > 0:
            if s not in self.lots:
                self.lots[s] = deque()
                self.first_print[s] = (e["event"], e["market_at"], e["reference"])
            self.lots[s].append(dict(
                id=e["execution_id"], order_id=oid, qty=q, principal=value, fees=fee, opened=e["market_at"],
            ))
        else:
            sold, principal, charges = self.sell(s, -q)
            pnl = value - fee - principal - charges
            self.realized += pnl
        self.open_pnl[s] += pnl
        self.check(
            e["lots"] == sold and e["principal_released"] == principal
            and e["realized"] == pnl and e["basis"] == self.basis(s),
            "成交批次、持仓成本或已实现盈亏不符",
        )
        if not self.lots[s]:
            del self.lots[s]
            self.first_print.pop(s, None)

    def finish(self, b):
        self.check(not self.pending and self.lots.keys() == b["positions"].keys()
                   and self.open_pnl.keys() == self.lots.keys(), "未匹配的成交、平仓或持仓")
        self.check(self.realized == b["realized"] and self.dividends == b.get("paid_dividends", 0),
                   "已实现盈亏或已付股息不符")
        self.check(all(self.costs[k] == b[k] for k in ("spread", "impact", "slippage")), "费用合计不符")
        principal = basis = market = retained = 0
        for s, lots in self.lots.items():
            p = b["positions"][s]
            self.check(len(lots) == len(p["lots"]), "持仓批次数量不符")
            for lot, actual in zip(lots, p["lots"], strict=True):
                self.check(all(type(actual[k]) is type(v) and actual[k] == v for k, v in lot.items()),
                           "批次标识、数量或成本不符")
            net, amount = sum(x["principal"] for x in lots), self.basis(s)
            self.check((net, amount, self.open_cost[s], self.open_pnl[s]) ==
                       (p["principal"], p["basis"], p["cost"], p["pnl"]), "持仓成本或损益不符")
            quote = b["quotes"].get(s)
            if quote and not (quote.get("halted") and "price" not in quote):
                # The initial fill marks at the executable reference until the next print.
                first = self.first_print.get(s)
                mark = first[2] if first and first[:2] == (quote["key"], quote["at"]) else quote["price"]
                self.check((mark, quote["at"]) == (p["mark"], p["marked"]), "持仓估值与行情不符")
            else:
                # Corporate actions or resumption can invalidate the previous print.
                mark = p["mark"]
                retained += 1
            self.check(type(mark) is int and mark > 0, "持仓估值无效")
            principal += net
            basis += amount
            market += mark * sum(x["qty"] for x in lots)
        return dict(
            costing=self.method, principal_cents=principal, basis_cents=basis, market_cents=market,
            retained_marks=retained, realized_cents=self.realized, unrealized_cents=market - basis,
            spread_cents=self.costs["spread"], impact_cents=self.costs["impact"],
            slippage_cents=self.costs["slippage"],
        )
