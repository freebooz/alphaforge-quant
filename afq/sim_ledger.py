"""USD cents. Postings live inside immutable, account-sequenced simulation events."""

from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from .execution import CORE
from .strategy_risk import LIMITS


def reserve_cost(shares, limit, fee):
    if any(type(v) is not int or v < 0 for v in (shares, limit, fee)):
        raise ValueError("冻结参数错误")
    return shares * limit + fee if shares else 0


def dividend_cents(shares, per_share):
    """Apply the same cash rounding to an ex-date entitlement in both engines."""
    amount = Decimal(str(per_share))
    if not amount.is_finite() or amount < 0 or type(shares) is not int or shares < 0:
        raise ValueError("分红金额或股数无效")
    return int((amount * 100 * shares).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def average_cost(principal, basis, shares, sold):
    """Release principal and charges independently, keeping residual cents on book."""
    if not 0 < sold <= shares or not 0 <= principal <= basis:
        raise ValueError("卖出数量或持仓成本无效")
    return principal * sold // shares, (basis - principal) * sold // shares


def settle(cash, held, signed_qty, price, fee):
    values = cash, held, signed_qty, price, fee
    if any(type(v) is not int or abs(v) >= 2**63 for v in values):
        raise ValueError("成交金额或数量精度错误")
    net = cash - signed_qty * price - fee
    if (
        min(cash, held, fee, net, held + signed_qty) < 0
        or not signed_qty
        or price <= 0
        or max(net, held + signed_qty) >= 2**63
    ):
        raise ValueError("禁止透支、卖空或金额溢出")
    if CORE and CORE.settle(*values) != net:
        raise ValueError("原生结算校验不一致")
    return net


def postings(e):
    """Debit positive. Spread and impact are included in the fill price once."""
    k = e["kind"]
    if k in ("INITIAL", "DEPOSIT", "WITHDRAWAL"):
        lines = {"available": e["delta"], "capital": -e["delta"]}
    elif k in ("FREEZE", "RELEASE"):
        lines = {"available": -e["change"], "reserved": e["change"]}
    elif k == "SETTLED":
        lines = {"available": e["amount"], "unsettled": -e["amount"]}
    elif k == "DIVIDEND_RECEIVABLE":
        lines = {"receivable": e["amount"], "dividends": -e["amount"]}
    elif k == "DIVIDEND_PAID":
        lines = {"available": e["delta"], "receivable": -e["delta"]}
    elif k == "FILL":
        q, px, fee = e["quantity"], e["price"], e["fee"]
        value = abs(q) * px
        if q > 0:
            lines = {"available": -value - fee, "securities": value, "fees": fee}
        else:
            released = e["principal_released"]
            lines = {
                "unsettled" if e["due"] else "available": value - fee,
                "fees": fee,
                "securities": -released,
                "realized_gross": released - value,
            }
    else:
        return []
    if any(type(v) is not int for v in lines.values()) or sum(lines.values()):
        raise ValueError("交易分录借贷不平")
    return [
        dict(ledger_account=k, debit=max(v, 0), credit=max(-v, 0))
        for k, v in lines.items()
        if v
    ]


def allocate(p, oid, qty, execution, value, fee, at, strategy):
    p.setdefault("lots", []).append(
        dict(
            id=execution,
            order_id=oid,
            qty=qty,
            principal=value,
            fees=fee,
            opened=at,
            strategy=strategy,
        )
    )
    p["principal"] = p.get("principal", 0) + value


def relieve(p, qty, method):
    """All remainder cents stay on the open position until its last share."""
    remaining = qty
    lots = p["lots"]
    if method == "average":
        principal, fees = average_cost(p["principal"], p["basis"], p["qty"], qty)
    else:
        principal = fees = 0
    sold = []
    for lot in lots:
        if remaining <= 0:
            break
        n = min(remaining, lot["qty"])
        a, c = (lot[k] * n // lot["qty"] for k in ("principal", "fees"))
        if method == "fifo":
            principal += a
            fees += c
        lot["qty"] -= n
        lot["principal"] -= a
        lot["fees"] -= c
        remaining -= n
        sold.append(dict(id=lot["id"], qty=n))
    if remaining:
        raise ValueError("持仓批次缺失")
    p["lots"] = [v for v in lots if v["qty"]]
    p["principal"] -= principal
    if method == "average":
        # Keep acquisition identity, but assign the remaining average carrying cost.
        shares = p["qty"] - qty
        net = p["principal"]
        charges = p["basis"] - principal - fees - net
        for v in p["lots"]:
            v["principal"] = net * v["qty"] // shares
            v["fees"] = charges * v["qty"] // shares
            net -= v["principal"]
            charges -= v["fees"]
            shares -= v["qty"]
    return principal, fees, sold


class Audit:
    def __init__(self):
        self.accounts = Counter()
        self.due = Counter()
        self.inventory = Counter()
        self.execution_ids = set()
        self.liquidity = Counter()
        self.orders = {}

    def apply(self, e):
        if e.get("entries", []) != postings(e):
            raise ValueError("事件与分类账不一致")
        for v in e.get("entries", []):
            self.accounts[v["ledger_account"]] += v["debit"] - v["credit"]
        k = e["kind"]
        if k == "CREATED":
            self.orders[e["order_id"]] = e["order"].copy()
        elif k in {"CANCELLED", "EXPIRED", "RISK_REJECTED", "REJECTED", "FILLED"}:
            self.orders.pop(e["order_id"], None)
        elif k == "FILL":
            eid = e["execution_id"]
            if (
                eid in self.execution_ids
                or not e["submitted"] < e["market_at"] <= e["received"] <= e["at"]
            ):
                raise ValueError("重复成交或成交时钟异常")
            self.execution_ids.add(eid)
            n = e["quantity"]
            order = self.orders[e["order_id"]]
            if e.get("match_version") == 5:
                key = e["symbol"], e["event"]
                cap = int(e["capacity_basis"] * LIMITS.participation)
                if (
                    e["capacity"] != cap
                    or self.liquidity[key] != e["consumed"]
                    or self.liquidity[key] + abs(n) > cap
                    or not n
                    or (n > 0) != order["buy"]
                    or abs(n) > order["left"]
                    or e["remaining"] != order["left"] - abs(n)
                    or (order["tif"] == "FOK" and e["remaining"])
                    or e["fee"] != order["fee"]
                    or (order["limit"] and e["limit"] != order["limit"])
                    or (e["limit"] and (e["price"] - e["limit"]) * n > 0)
                    or (e["price"] - e["reference"]) * n != e["impact"] + e["slippage"]
                    or e["cost"] != e["fee"] + e["spread"] + e["impact"] + e["slippage"]
                ):
                    raise ValueError("成交量、委托限价、剩余数量或费用复算失败")
                self.liquidity[key] += abs(n)
            order["left"] -= abs(n)
            order["fee"] = 0
            self.inventory[e["symbol"]] += (
                n * e["price"] if n > 0 else -e["principal_released"]
            )
            if e["due"]:
                self.due[e["due"]] += -n * e["price"] - e["fee"]
        elif k == "SETTLED":
            if self.due.pop(e["due"], 0) != e["amount"]:
                raise ValueError("结算流水差异")
        elif k == "RENAME":
            self.inventory[e["new_symbol"]] += self.inventory.pop(e["symbol"], 0)
        if any(
            self.accounts[k] < 0
            for k in ("reserved", "available", "unsettled", "receivable", "securities")
        ):
            raise ValueError("分类账出现非法负余额")

    def check(self, b, t):
        a = self.accounts
        expected = dict(
            available=t["available"],
            reserved=b["frozen"],
            unsettled=t["unsettled"],
            capital=-b["capital"],
            fees=b["fees"],
            receivable=b["credit"],
            securities=sum(p["principal"] for p in b["positions"].values()),
        )
        if (
            sum(a.values())
            or any(a[k] != v for k, v in expected.items())
            or self.due != Counter(b["due"])
            or self.inventory
            != Counter({s: p["principal"] for s, p in b["positions"].items()})
            or t["pnl"]
            != t["market"]
            - a["securities"]
            - a["fees"]
            - a["realized_gross"]
            - a["dividends"]
        ):
            raise ValueError("独立分类账、结算或成本差异")
        return dict(a)
