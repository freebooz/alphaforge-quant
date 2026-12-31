"""Account-local paper execution. Integer USD cents, timestamps in UTC milliseconds.
Only trusted collection and isolated replay adapters may advance the market clock.
"""

from .rooms import current as room_context
from datetime import date, datetime, timezone
from .rooms import cached as lru_cache
from math import ceil
from zoneinfo import ZoneInfo

import pandas as pd

from .backtest_engine import match, impact_bp
from .data import sessions
from .policy import FEE, COST_BP
from .strategy_risk import LIMITS, brake, protect, lot
from . import sim_ledger as ledger
from . import sim_insights
from .sim_monitor import timed

NY = ZoneInfo("America/New_York")
TTL = 15000
ACTIVE = {"ACCEPTED", "PARTIALLY_FILLED", "PENDING_CANCEL"}
STATES = {
    "CREATED": {"PENDING_RISK_CHECK"},
    "PENDING_RISK_CHECK": {"RISK_REJECTED", "PENDING_SUBMIT"},
    "PENDING_SUBMIT": {"SUBMITTED", "UNKNOWN", "REJECTED"},
    "SUBMITTED": {"ACCEPTED", "REJECTED", "UNKNOWN"},
    "UNKNOWN": {"RECONCILING"},
    "RECONCILING": {"ACCEPTED", "CANCELLED", "REJECTED"},
    **{
        s: {"PENDING_CANCEL", "PARTIALLY_FILLED", "FILLED", "EXPIRED", "REJECTED"}
        for s in ACTIVE - {"PENDING_CANCEL"}
    },
    "PENDING_CANCEL": {"CANCELLED", "UNKNOWN", "PARTIALLY_FILLED", "FILLED", "EXPIRED"},
}


def millis(stamp):
    t = pd.Timestamp(stamp)
    if t.tzinfo is None:
        raise ValueError("时间缺少时区")
    return int(t.value // 1_000_000)


def date_at(at):
    return (
        datetime.fromtimestamp(at / 1000, timezone.utc)
        .astimezone(ZoneInfo(room_context.get().zone))
        .date()
        .isoformat()
    )


@lru_cache(maxsize=2048)
def calendar(day):
    d = pd.Timestamp(day)
    rows = sessions(d, d + pd.Timedelta(days=45))
    return [
        (str(i.date()), millis(r.open), millis(r.close)) for i, r in rows.iterrows()
    ]


def is_open(at):
    _, start, end = calendar(date_at(at))[0]
    if not start <= at < end:
        return False
    if room_context.get().market=="US":
        return True
    from . import cn_calendar as xc
    return xc.get_calendar(room_context.get().exchange).is_open_on_minute(pd.Timestamp(at,unit="ms",tz="UTC").floor("min"))


def runtime_state(b, now, *, fault=False):
    if fault or b["status"] == "RECONCILING":
        return "RECONCILING"
    if b["status"] == "ARCHIVED":
        return "STOPPED"
    if b["status"] != "NORMAL":
        return b["status"]
    if b["mode"] == "replay":
        return "TRADING"
    if now < b["clock"]:
        return "ERROR"
    if b["issues"]:
        return "RESTRICTED"
    day, start, end = calendar(date_at(now))[0]
    if day != date_at(now):
        return "READY"
    if now < start:
        return "PRE_MARKET"
    if now >= end:
        return "POST_MARKET"
    for s in b["positions"]:
        q = b["quotes"].get(s, {})
        if q.get("halted") or not 0 <= now - q.get("at", 0) <= freshness(b):
            return "DEGRADED"
    if not any(
        0 <= now - q["at"] <= freshness(b) and not q.get("halted")
        for q in b["quotes"].values()
    ):
        return "WARMING_UP"
    return "TRADING"


def new_book(
    uid,
    name,
    mode,
    capital,
    now,
    *,
    model="",
    version=0,
    strategy="manual",
    lag=1,
    fee=FEE,
    slip=COST_BP,
    watch=None,
    stop=500,
    trail=800,
    take=1000,
    costing="average",
    precision="L3",
    fee_buffer=None,
):
    if (
        mode not in {"manual", "auto", "assisted", "shadow", "replay"}
        or not 0 <= lag <= 20
        or (lag == 0 and mode != "replay")
    ):
        raise ValueError("不支持的通道或结算周期")
    if not 0 < capital <= 10**11 or not 0 <= fee <= 10000 or not 0 <= slip <= 100:
        raise ValueError("无效资金或成本参数")
    if (
        precision not in {"L2", "L3"}
        or costing not in {"fifo", "average"}
        or (fee_buffer is not None and not fee <= fee_buffer <= 10000)
    ):
        raise ValueError("成本核算或费用预留无效")
    b = dict(
        accounting_version=4,
        costing=costing,
        precision="L1" if mode == "replay" else precision,
        fee_buffer=fee if fee_buffer is None else fee_buffer,
        id=uid,
        name=name,
        mode=mode,
        currency=room_context.get().currency,
        model=model,
        version=version,
        strategy=strategy,
        lag=lag,
        fee=fee,
        slip=slip,
        watch=watch or [],
        stop=stop,
        trail=trail,
        take=take,
        status="NORMAL" if mode == "replay" else "PAUSED",
        reason="",
        seq=0,
        clock=now,
        day=date_at(now),
        action_start=date_at(now),
        initial=capital,
        capital=capital,
        deposit=0,
        withdrawal=0,
        cash=0,
        frozen=0,
        due={},
        credit=0,
        positions={},
        orders={},
        quotes={},
        seen={},
        signals={},
        return_factor=1.0,
        return_base=capital,
        fees=0,
        impact=0,
        spread=0,
        slippage=0,
        realized=0,
        peak=capital,
        prior=capital,
        week=capital,
        month=capital,
        streak=0,
        drawdown=0.0,
        buys=0,
        fills=0,
        closed=0,
        serial=0,
        last_decision="",
        last_review="",
        risk="",
        scale=1.0,
        watermark="",
        issues=[],
    )
    engine = Engine(b)
    engine.cash("INITIAL", capital)
    return engine


def totals(b):
    mv = sum(p["qty"] * p["mark"] for p in b["positions"].values())
    basis = sum(p["basis"] for p in b["positions"].values())
    unsettled = sum(b["due"].values())
    nav = b["cash"] + mv + b["credit"]
    return dict(
        nav=nav,
        market=mv,
        unsettled=unsettled,
        settled=b["cash"] - unsettled,
        net_return=b.get("return_factor", 1.0)
        * nav
        / b.get("return_base", b["initial"])
        - 1,
        available=b["cash"] - unsettled - b["frozen"],
        unrealized=mv - basis,
        pnl=nav - b["capital"],
        today=nav - b["prior"],
        exposure=mv / max(1, nav),
        current_dd=max(0, 1 - nav / max(b["peak"], nav, 1)),
        cost=b["fees"] + b["impact"] + b["slippage"] + b["spread"],
    )


def verify(b):
    t = totals(b)
    if any(
        type(b[k]) is not int
        for k in ("cash", "capital", "frozen", "credit", "fees", "realized")
    ) or any(type(x) is not int or x < 0 for x in b["due"].values()):
        raise ValueError("资金或结算精度异常")
    if (
        t["available"] < 0
        or b["capital"] != b["initial"] + b["deposit"] - b["withdrawal"]
    ):
        raise ValueError("可用现金或出入金不一致")
    if t["pnl"] != b["realized"] + t["unrealized"] + b["credit"]:
        raise ValueError("净资产与损益不一致")
    if sum(o["reserve"] for o in b["orders"].values()) != b["frozen"]:
        raise ValueError("资金冻结不一致")
    for o in b["orders"].values():
        if (
            o["state"] not in ACTIVE
            or (o["state"] == "PENDING_CANCEL" and o.get("cancel_at", 0) <= b["clock"])
            or not 0 < o["left"] <= o["qty"]
            or o["reserve"]
            != (
                ledger.reserve_cost(o["left"], o["cap"], o.get("fee_hold", o["fee"]))
                if o["buy"]
                else 0
            )
            or not o["buy"]
            and o["symbol"] not in b["positions"]
        ):
            raise ValueError("委托状态或剩余数量异常")
    for s, p in b["positions"].items():
        if b.get("accounting_version") == 4:
            lots = p["lots"]
            if (
                sum(line["qty"] for line in lots) != p["qty"]
                or any(
                    line["qty"] <= 0 or min(line["principal"], line["fees"]) < 0
                    for line in lots
                )
                or sum(line["principal"] for line in lots) != p["principal"]
                or p["principal"] + sum(line["fees"] for line in lots) != p["basis"]
            ):
                raise ValueError("持仓批次与成本不一致")
        locked = sum(
            o["left"] for o in b["orders"].values() if o["symbol"] == s and not o["buy"]
        )
        if (
            not 0 <= locked <= p["qty"]
            or locked != p["locked"]
            or min(p["basis"], p["qty"], p["mark"]) <= 0
        ):
            raise ValueError("持仓或可卖股数异常")
    return t


class Engine:
    def __init__(self, book):
        self.b = book
        self.events = []
        self.source = None
        for p in book["positions"].values():
            if "lots" not in p and not book.get("accounting_version"):
                ledger.allocate(
                    p,
                    p["entry"],
                    p["qty"],
                    p["entry"] + "/legacy",
                    p["basis"],
                    0,
                    p["opened"],
                    book["strategy"],
                )

    def log(self, kind, symbol="", oid="", **data):
        b = self.b
        b["seq"] += 1
        self.events.append(
            dict(
                seq=b["seq"],
                kind=kind,
                account_day=b["day"],
                at=b["clock"],
                symbol=symbol,
                order_id=oid,
                **data,
            )
        )
        e = self.events[-1]
        src = self.source or {}
        identifier = f"{b['id']}:{b['seq']}"
        e.update(
            event_id=identifier,
            account_id=b["id"],
            payload_version=4,
            source=src.get("feed", "simulation"),
            event_time=src.get("at", b["clock"]),
            received_at=src.get("received", b["clock"]),
            processed_at=b["clock"],
            correlation_id=oid or data.get("prediction_id") or identifier,
            causation_id=src.get("key") or data.get("cause"),
        )
        entries = ledger.postings(e)
        sim_insights.sample(b, e)
        if entries:
            e.update(
                journal_id=identifier,
                transaction_id=e.get("execution_id", identifier),
                currency=room_context.get().currency,
                entries=entries,
            )

    def cash(self, kind, amount, s="", oid="", **kw):
        b = self.b
        before = b["cash"]
        b["cash"] += amount
        self.log(kind, s, oid, before=before, delta=amount, after=b["cash"], **kw)

    def transfer(self, amount):
        b = self.b
        t = totals(b)
        if (
            not amount
            or amount < 0
            and (
                -amount > t["available"]
                or t["nav"] + amount <= 0
                or t["market"] + b["frozen"] > (t["nav"] + amount) * LIMITS.gross
            )
        ):
            raise ValueError("资金不足或提取后风险超限")
        if b["orders"] or b["positions"] or b["due"] or b["credit"]:
            raise ValueError("请在清仓并完成结算后存取实验资金")
        if (
            min(b[k] + amount for k in ("capital", "prior", "week", "month", "peak"))
            <= 0
        ):
            raise ValueError("提取超出本金或基准余额")
        for k in ("capital", "prior", "week", "month", "peak"):
            b[k] += amount
        b.update(return_factor=1 + t["net_return"], return_base=t["nav"] + amount)
        b["deposit" if amount > 0 else "withdrawal"] += abs(amount)
        self.cash("DEPOSIT" if amount > 0 else "WITHDRAWAL", amount)

    def advance(self, now):
        b = self.b
        if now < b["clock"]:
            raise ValueError("账户时钟倒退")
        day = date_at(now)
        b["clock"] = now
        if day != b["day"] and calendar(day)[0][0] == day:
            if calendar(b["day"])[0][0] == b["day"]:
                self.review()
            nav = totals(b)["nav"]
            b["streak"] = b["streak"] + 1 if nav < b["prior"] else 0
            if (
                pd.Timestamp(day).isocalendar()[:2]
                != pd.Timestamp(b["day"]).isocalendar()[:2]
            ):
                b["week"] = nav
            if day[:7] != b["day"][:7]:
                b["month"] = nav
            b.update(day=day, prior=nav, buys=0)
        for due in sorted(list(b["due"])):
            if due <= day:
                self.log("SETTLED", amount=b["due"].pop(due), due=due)
        for o in list(b["orders"].values()):
            deadline = o.get("cancel_at")
            if (
                deadline
                and now >= deadline
                and (not o["expires"] or deadline < o["expires"])
            ):
                self.cancel(o, "撤单确认")
            elif o["expires"] and now >= o["expires"]:
                self.cancel(o, "有效期结束", expired=True)

    def review(self):
        b = self.b
        if b["day"] != b["last_review"]:
            sim_insights.diagnose(self)
            self.log(
                "DAY",
                day=b["day"],
                fees=b["fees"],
                realized=b["realized"],
                prices={
                    s: q["price"]
                    for s, q in b["quotes"].items()
                    if q.get("price")
                    and not q.get("halted")
                    and date_at(q["at"]) == b["day"]
                },
                candles=b.pop("closing_bars", {}),
                benchmark=b["quotes"].get(room_context.get().benchmark, {}).get("price")
                if date_at(b["quotes"].get(room_context.get().benchmark, {}).get("at", 0)) == b["day"]
                else None,
                positions={
                    s: {
                        k: p[k]
                        for k in ("qty", "mark", "basis", "floor", "take", "marked")
                    }
                    for s, p in b["positions"].items()
                },
                **verify(b),
            )
            b["last_review"] = b["day"]

    @timed("transition")
    def transition(self, o, state, reason=""):
        if state not in STATES.get(o["state"], set()):
            raise ValueError("非法订单状态转换")
        o["state"] = state
        self.log(
            state,
            o["symbol"],
            o["id"],
            left=o["left"],
            reason=reason,
            reserve=o["reserve"],
        )

    def reserve(self, o, new):
        b = self.b
        change = new - o["reserve"]
        if change:
            b["frozen"] += change
            o["reserve"] = new
            self.log(
                "FREEZE" if change > 0 else "RELEASE",
                o["symbol"],
                o["id"],
                change=change,
                frozen=b["frozen"],
            )

    def cancel(self, o, reason, expired=False, *, latency_ms=0):
        b = self.b
        if type(latency_ms) is not int or not 0 <= latency_ms <= 60000:
            raise ValueError("撤单确认延迟必须为 0 至 60000 毫秒")
        if b["orders"].get(o["id"]) is not o:
            raise ValueError("订单已结束")
        if latency_ms:
            if expired or o["state"] == "PENDING_CANCEL":
                raise ValueError("订单已过期或正在撤销")
            o["cancel_at"] = b["clock"] + latency_ms
            self.transition(o, "PENDING_CANCEL", reason)
            self.log("CANCEL_REQUEST", o["symbol"], o["id"], cancel_at=o["cancel_at"])
            return
        if not expired and o["state"] != "PENDING_CANCEL":
            self.transition(o, "PENDING_CANCEL", reason)
        self.reserve(o, 0)
        if not o["buy"]:
            b["positions"][o["symbol"]]["locked"] -= o["left"]
        self.transition(o, "EXPIRED" if expired else "CANCELLED", reason)
        del b["orders"][o["id"]]

    def restrict(self, status, why):
        b = self.b
        if status != "NORMAL":
            for o in list(b["orders"].values()):
                if o["buy"] or status == "EMERGENCY_STOP":
                    self.cancel(o, why)
        if b["status"] != status or b["reason"] != why:
            b.update(status=status, reason=why)
            self.log("CONTROL", status=status, reason=why)

    @timed("risk")
    def risk(self):
        b = self.b
        nav = totals(b)["nav"]
        b["peak"] = max(b["peak"], nav)
        b["drawdown"] = max(b["drawdown"], 1 - nav / b["peak"])
        why, scale = brake(
            nav, b["peak"], b["prior"], b["week"], b["month"], b["streak"]
        )
        if b["risk"] != why:
            self.log("RISK", reason=why, scale=scale)
        b.update(risk=why, scale=scale)
        if scale <= 0.5:
            if b["status"] == "NORMAL":
                self.restrict("REDUCE_ONLY", why)
            for o in list(b["orders"].values()):
                if o["buy"]:
                    self.cancel(o, why)
        return nav

    def allowance(self, s, cap, exclude=None):
        b = self.b
        t = totals(b)
        nav = t["nav"]
        orders = [o for o in b["orders"].values() if o["buy"] and o is not exclude]
        gross = t["market"] + sum(o["reserve"] for o in orders)
        p = b["positions"].get(s)
        used = (p["qty"] * max(p["mark"], cap) if p else 0) + sum(
            o["reserve"] for o in orders if o["symbol"] == s
        )
        # Unknown sectors and correlations are conservatively one cluster.
        room = min(
            int(nav * LIMITS.single) - used,
            int(nav * min(LIMITS.sector, LIMITS.correlated, LIMITS.gross * b["scale"]))
            - gross,
        )
        budget = min(
            int(nav * LIMITS.trade * b["scale"]) - ceil(used * b["stop"] / 10000),
            int(nav * LIMITS.risk * b["scale"]) - ceil(gross * b["stop"] / 10000),
        )
        cash = (
            t["settled"]
            - sum(o["reserve"] for o in orders)
            - ceil(nav * LIMITS.reserve)
        )
        return lot(
            max(0, cash),
            max(0, room),
            max(0, budget),
            cap,
            max(1, ceil(cap * b["stop"] / 10000)),
            10**8,
            b["fee"],
        )

    @timed("order")
    def place(
        self,
        s,
        buy,
        qty,
        *,
        kind="market",
        tif="DAY",
        expire_date=None,
        limit=0,
        stop=0,
        take=0,
        trail=0,
        reason="手动模拟",
        signal="",
        protective=False,
        slice_qty=0,
        plan=False,
    ):
        b = self.b
        now = b["clock"]
        q = b["quotes"].get(s, {})
        ref = q.get("ask" if buy else "bid") or q.get("price", 0)
        b["serial"] += 1
        oid = f"{b['id']}-{b['serial']}"
        cap = (
            limit or (max(ref, stop if buy and kind == "stop" else 0) * 102 + 99) // 100
        )
        day, start, end = calendar(date_at(now))[0]
        if plan and now >= end:
            day, start, end = calendar(date_at(now))[1]
        expires = end + 1 if tif != "GTC" else 0
        if tif == "GTD":
            if (
                not expire_date
                or date.fromisoformat(expire_date).isoformat() != expire_date
            ):
                raise ValueError("GTD 需要指定失效交易日")
            expiry, _, last = calendar(expire_date)[0]
            if expiry != expire_date or expiry < day or last < now:
                raise ValueError("GTD 截止日期须为不早于生效日的交易日")
            expires = last + 1
        elif expire_date is not None:
            raise ValueError("仅 GTD 可指定失效交易日")
        o = dict(
            id=oid,
            symbol=s,
            buy=buy,
            qty=qty,
            left=qty,
            kind=kind,
            tif=tif,
            limit=limit,
            stop=stop,
            take=take,
            trail=trail,
            cap=cap,
            fee=b["fee"],
            fee_hold=b.get("fee_buffer", b["fee"]),
            serial=b["serial"],
            slice_qty=slice_qty,
            signal=signal,
            protective=protective,
            triggered=False,
            ref=ref,
            reason=reason,
            reserve=0,
            amount=0,
            submitted=now,
            planned_open=start if plan else 0,
            expires=expires,
            state="CREATED",
        )
        self.log(
            "CREATED", s, oid, order=o.copy(), quote=q.copy(), nav=totals(b)["nav"]
        )
        self.transition(o, "PENDING_RISK_CHECK")
        p = b["positions"].get(s)
        why = ""
        if (
            not 0 < qty <= 10**8
            or kind
            not in {
                "market",
                "limit",
                "stop",
                "stop_limit",
                "trailing",
                "open",
                "close",
                "oco",
                "bracket",
                "slice",
            }
            or tif not in {"DAY", "GTC", "GTD", "IOC", "FOK"}
        ):
            why = "数量、类型或有效期无效"
        elif (
            (kind in {"limit", "stop_limit"}) != bool(limit)
            or (kind in {"stop", "stop_limit", "oco", "bracket"}) != bool(stop)
            or (kind in {"oco", "bracket"}) != bool(take)
            or (kind == "trailing") != bool(trail)
            or (kind == "slice") != bool(slice_qty)
        ):
            why = "关联价格或分批参数不匹配"
        elif (
            kind == "bracket"
            and not buy
            or kind in {"oco", "trailing"}
            and buy
            or kind in {"bracket", "oco"}
            and not 0 < stop < ref < take
            or tif in {"IOC", "FOK"}
            and kind not in {"market", "limit"}
            or kind in {"open", "close"}
            and (tif != "DAY" or b["mode"] != "replay")
        ):
            why = "通道或方向不支持该组合"
        elif not plan and not is_open(now):
            why = "非正常交易时段"
        elif (
            s in b.get("suspended", {})
            or not ref
            or q.get("halted")
            or (
                not plan
                and (
                    now - q["at"] > freshness(b)
                    or q["feed"] in {"delayed_sip", "daily"}
                )
            )
        ):
            why = "行情缺失、过期、延迟或停牌"
        elif buy:
            if b["status"] != "NORMAL" or b["scale"] <= 0.5 or b["issues"]:
                why = b["risk"] or b["reason"] or "账户禁止新增风险"
            elif not plan and runtime_state(b, now) != "TRADING":
                why = "账户未就绪或行情监控降级"
            elif q.get("ask") and (q["ask"] - q["bid"]) * 10000 > LIMITS.max_cost * ref:
                why = "买卖价差过大"
            elif any(
                z.get("halted") or not plan and now - z["at"] > freshness(b)
                for z in (b["quotes"].get(x, {"at": 0}) for x in b["positions"])
            ):
                why = "已有持仓缺少可靠监控"
            elif b["buys"] >= LIMITS.max_orders or p and p["adds"] >= LIMITS.max_add:
                why = "新增频率或加仓次数达到上限"
            elif (
                qty > self.allowance(s, cap)
                or ledger.reserve_cost(qty, cap, o["fee_hold"]) > totals(b)["available"]
            ):
                why = "超出可用资金、仓位或风险预算"
            elif kind == "bracket" and (cap - stop) * qty + 2 * b["fee"] > int(
                totals(b)["nav"] * LIMITS.trade
            ):
                why = "止损预算超限"
        elif not p or qty > p["qty"] - p["locked"]:
            why = "可卖股份不足"
        if not self.permitted(buy):
            why = "交易已锁定或仅允许减仓"
        if why:
            self.transition(o, "RISK_REJECTED", why)
            return dict(id=oid, state=o["state"], reason=why)
        self.transition(o, "PENDING_SUBMIT")
        if buy:
            b["buys"] += 1
            self.reserve(o, ledger.reserve_cost(qty, cap, o["fee_hold"]))
        else:
            p["locked"] += qty
        self.transition(o, "SUBMITTED")
        self.transition(o, "ACCEPTED")
        b["orders"][oid] = o
        return dict(id=oid, state=o["state"], reason=reason)

    @timed("fill")
    def fill(self, o, n, price, ref, spread, impact, event, *, consumed=0):
        b = self.b
        s, oid, buy = o["symbol"], o["id"], o["buy"]
        if not self.permitted(buy):
            return False
        if b["orders"].get(oid) is not o or event["key"] == o.get("last_execution"):
            return False
        side = 1 if buy else -1
        cap = int(event["volume"] * LIMITS.participation)
        if (
            event is not self.source
            or o["state"] not in ACTIVE
            or not 0 < n <= o["left"]
            or not 0 <= consumed <= cap - n
            or (o["tif"] == "FOK" and n != o["left"])
            or (o["limit"] and ((price - o["limit"]) * side > 0 or ref == o["limit"]))
            or (price - ref) * side < impact
            or impact < 0
            or (
                o["kind"] in {"stop", "stop_limit", "trailing", "oco"}
                and not o["triggered"]
            )
            or (o.get("cancel_at") and o["cancel_at"] <= b["clock"])
            or (o["expires"] and o["expires"] <= b["clock"])
            or event["symbol"] != s
            or not o["submitted"] < event["at"] <= event["received"] <= b["clock"]
            or event["at"] < o["planned_open"]
            or event.get("halted")
            or event["feed"] == "delayed_sip"
        ):
            raise ValueError("非法成交回报或时钟")
        if buy and (
            runtime_state(b, b["clock"]) != "TRADING"
            or b["scale"] <= 0.5
            or b["issues"]
        ):
            self.cancel(o, "成交前禁止新增风险")
            return False
        fee = o["fee"]
        value = n * price
        if buy and (
            price > min(o["cap"], o.get("entry_ceiling", o["cap"]))
            or n > self.allowance(s, o["cap"], o)
        ):
            self.cancel(o, "成交时价格缓冲、资金或风险预算不足")
            return False
        if not buy and value <= fee:
            self.cancel(o, "卖出净额不足以支付费用")
            return False
        expected = ledger.settle(
            b["cash"],
            b["positions"].get(s, {}).get("qty", 0),
            n if buy else -n,
            price,
            fee,
        )
        first = o["qty"] == o["left"]
        execution_id = oid + "/" + event["key"]
        o["last_execution"] = event["key"]
        o["left"] -= n
        o["amount"] += value
        o["fee"] = 0
        o["fee_hold"] = 0
        self.reserve(o, o["left"] * o["cap"] if buy else 0)
        b["fees"] += fee
        b["fills"] += 1
        b["impact"] += impact * n
        b["spread"] += spread * n
        slip = abs(price - ref) - impact
        b["slippage"] += slip * n
        cost = fee + (abs(price - ref) + spread) * n
        self.cash(
            "BUY" if buy else "SELL", -value if buy else value, s, oid, quantity=n
        )
        if fee:
            self.cash("FEE", -fee, s, oid)
        if b["cash"] != expected:
            raise ValueError("成交结算与现金余额不符")
        pnl = 0
        due = None
        principal = 0
        sold = []
        if buy:
            p = b["positions"].setdefault(
                s,
                dict(
                    qty=0,
                    locked=0,
                    basis=0,
                    high=price,
                    low=price,
                    floor=0,
                    take=0,
                    adds=0,
                    entry=oid,
                    origin_signal=o["signal"],
                    opened=event["at"],
                    mark=ref,
                    marked=event["at"],
                    cost=0,
                    pnl=0,
                ),
            )
            if first and p["qty"]:
                p["adds"] += 1
            ledger.allocate(
                p, oid, n, execution_id, value, fee, event["at"], b["strategy"]
            )
            p["qty"] += n
            p["basis"] += value + fee
            avg = (p["basis"] + p["qty"] - 1) // p["qty"]
            p["floor"] = protect(p["floor"], avg, p["high"], b["stop"], b["trail"])
            p["take"] = (avg * (10000 + b["take"]) + 9999) // 10000 if b["take"] else 0
        else:
            p = b["positions"][s]
            principal, charges, sold = ledger.relieve(p, n, b.get("costing", "average"))
            basis = principal + charges
            p["qty"] -= n
            p["locked"] -= n
            p["basis"] -= basis
            pnl = value - fee - basis
            b["realized"] += pnl
            p["pnl"] += pnl
            if b["lag"]:
                due = calendar(date_at(event["at"]))[b["lag"]][0]
                b["due"][due] = b["due"].get(due, 0) + value - fee
        p["cost"] += cost
        self.log(
            "FILL",
            s,
            oid,
            quantity=n if buy else -n,
            principal_released=principal,
            lots=sold,
            execution_id=execution_id,
            submitted=o["submitted"],
            due=due,
            precision="L1"
            if event["feed"] == "replay"
            else "L2"
            if event.get("bar_start")
            else "L3",
            coverage="partial" if event["feed"] == "iex" else event["feed"],
            estimated=event["feed"] == "replay" or bool(event.get("bar_start")),
            waiting_ms=event["at"] - o["submitted"],
            price=price,
            reference=ref,
            market_at=event["at"],
            received=event["received"],
            feed=event["feed"],
            event=event["key"],
            capacity_basis=event["volume"],
            match_version=5,
            capacity=cap,
            consumed=consumed,
            limit=o["limit"],
            remaining=o["left"],
            tif=o["tif"],
            fee=fee,
            spread=n * spread,
            impact=n * impact,
            slippage=n * slip,
            cost=cost,
            realized=pnl,
            avg=o["amount"] / (o["qty"] - o["left"]),
            held=p["qty"],
            basis=p["basis"],
            signal=o["signal"],
            origin_signal=p.get("origin_signal", ""),
        )
        self.transition(o, "PARTIALLY_FILLED" if o["left"] else "FILLED")
        if o["left"] and o.get("cancel_at"):
            self.transition(o, "PENDING_CANCEL", "部分成交后余量仍在撤销")
        if not o["left"]:
            del b["orders"][oid]
        if not p["qty"]:
            b["closed"] += 1
            self.log(
                "REVIEW",
                s,
                oid,
                entry=p["entry"],
                opened=p["opened"],
                high=p["high"],
                low=p["low"],
                holding_ms=event["at"] - p["opened"],
                exit_price=price,
                cost=p["cost"],
                realized=p["pnl"],
                reason=o["reason"],
                trigger=o.get("trigger_price"),
            )
            del b["positions"][s]
        if buy and o["kind"] == "bracket":
            self.place(
                s,
                False,
                n,
                kind="oco",
                stop=o["stop"],
                take=o["take"],
                tif="GTC",
                signal=oid,
                reason="成交份额关联保护",
                protective=True,
                plan=b["mode"] == "replay",
            )
        return True

    def permitted(self, buy):
        # Persisted accounts get a transaction-scoped permission in sim_store.cycle.
        mode = getattr(self, "permission", "PAPER_ENABLED")
        return mode == "PAPER_ENABLED" or (mode == "REDUCE_ONLY" and not buy)

    def guard(self, s, price, plan):
        if not self.permitted(False):
            return
        b = self.b
        p = b["positions"].get(s)
        if not p:
            return
        p["floor"] = protect(
            p["floor"], ceil(p["basis"] / p["qty"]), p["high"], b["stop"], b["trail"]
        )
        reason = (
            "账户回撤退出"
            if 1 - totals(b)["nav"] / b["peak"] >= LIMITS.reduce
            else "移动或固定止损"
            if price <= p["floor"]
            else "止盈"
            if p["take"] and price >= p["take"]
            else ""
        )
        if not reason or (
            b["mode"] == "replay"
            and b["strategy"] == "spy"
            and reason != "账户回撤退出"
        ):
            return
        for o in list(b["orders"].values()):
            if o["symbol"] == s and not (o["protective"] and o["kind"] == "market"):
                if (
                    not o["buy"]
                    and reason != "账户回撤退出"
                    and o["kind"]
                    in {
                        "oco",
                        "stop",
                        "stop_limit",
                        "trailing",
                    }
                ):
                    continue
                self.cancel(o, reason + "优先")
        free = p["qty"] - p["locked"]
        if free:
            self.log(
                "EXIT_SIGNAL",
                s,
                reason=reason,
                price=price,
                floor=p["floor"],
                take=p["take"],
            )
            self.place(
                s, False, free, reason=reason, tif="GTC", protective=True, plan=plan
            )

    def tick(self, e):
        self.source = e
        try:
            return self._tick(e)
        finally:
            self.source = None

    def _tick(self, e):
        b = self.b
        s, at, price, volume = e["symbol"], e["at"], e["price"], e["volume"]
        now = b["clock"]
        replay = b["mode"] == "replay"
        if s in b.get("suspended", {}):
            return
        if replay != (e["feed"] == "replay") or e["feed"] not in {
            "iex",
            "sip",
            "delayed_sip",
            "replay",
        }:
            raise ValueError("行情与执行环境不匹配")
        if (
            not at <= e["received"] <= now
            or type(price) is not int
            or price < 1
            or type(volume) is not int
            or volume < 0
        ):
            raise ValueError("行情价格、容量或可用时间错误")
        prev = b["quotes"].get(s, {})
        lane = s + "/" + e["feed"]
        last = b["seen"].get(lane, [-1, []])
        if at < last[0] or at == last[0] and e["key"] in last[1]:
            return
        b["seen"][lane] = [at, ([*last[1], e["key"]] if at == last[0] else [e["key"]])]
        if e["feed"] == "delayed_sip":
            # Separate field clocks. Never reuse SIP volume for an IEX print.
            if prev:
                prev.update(sip_at=at, sip_received=e["received"], sip_size=volume)
            return
        if at < prev.get("at", -1):
            return
        if not replay and (now - at > TTL or not is_open(at) or not is_open(now)):
            if s in b["positions"] or any(
                o["symbol"] == s for o in b["orders"].values()
            ):
                self.log("WAIT", s, reason="行情过期或非交易时段", market_at=at)
            return
        if e.get("halted"):
            if prev:
                prev["halted"] = True
            self.log("HALT", s, reason="证券暂停或状态不明，保留末次估值")
            for o in list(b["orders"].values()):
                if o["symbol"] == s and o["buy"]:
                    self.cancel(o, "停牌")
            return
        if prev.get("halted") and not e.get("resumed"):
            return
        quote = {k: v for k, v in prev.items() if k.startswith("sip_")}
        quote.update(e)
        b["quotes"][s] = quote
        if not replay:
            h = b.setdefault("monitor", dict(events=0, latencies=[]))
            h["events"] += 1
            h["latencies"] = (h["latencies"] + [e["received"] - at])[-512:]
            b["watermark"] = e["key"]
        if s in b["positions"]:
            p = b["positions"][s]
            p.update(
                mark=price,
                marked=at,
                high=max(p["high"], price),
                low=min(p["low"], price),
            )
        self.risk()
        # Cancel conflicting exposure before matching this print. A new protective
        # order still waits for a later, executable event.
        self.guard(s, price, replay)
        cap = int(volume * LIMITS.participation)
        used = 0
        orders = sorted(
            (o for o in b["orders"].values() if o["symbol"] == s),
            key=lambda o: (
                not o["protective"],
                o["buy"],
                bool(o["limit"]),
                -o["limit"] if o["buy"] else o["limit"],
                o["submitted"],
                o.get("serial", 0),
                o["id"],
            ),
        )
        for o in orders:
            if (
                o["id"] not in b["orders"]
                or at <= o["submitted"]
                or at < o["planned_open"]
                or e.get("bar_start", at) <= o["submitted"]
            ):
                continue
            k, buy = o["kind"], o["buy"]
            if k in {"open", "close"} and e.get("phase") != k:
                continue
            if k == "trailing":
                o["stop"] = max(o["stop"], ceil(price * (1 - o["trail"] / 10000)))
            if k == "oco" and o["triggered"] and o["limit"] and price <= o["stop"]:
                o.update(
                    limit=0, trigger_price=price, submitted=now, reason="部分止盈后止损"
                )
                self.log(
                    "TRIGGER",
                    s,
                    o["id"],
                    price=price,
                    threshold=o["stop"],
                    reason=o["reason"],
                )
                continue
            if k in {"stop", "stop_limit", "trailing", "oco"} and not o["triggered"]:
                hit = price >= o["stop"] if buy else price <= o["stop"]
                profit = k == "oco" and price >= o["take"]
                if hit or profit:
                    o.update(
                        triggered=True,
                        trigger_price=price,
                        submitted=now,
                        reason="关联止盈" if profit else "止损触发",
                    )
                    if profit:
                        o["limit"] = o["take"]
                    self.log(
                        "TRIGGER",
                        s,
                        o["id"],
                        price=price,
                        threshold=o["take"] if profit else o["stop"],
                        reason=o["reason"],
                    )
                continue
            if e.get("mark_only") and k != "close":
                continue
            if (
                buy
                and e.get("ask")
                and (e["ask"] - e["bid"]) * 10000 > LIMITS.max_cost * price
            ):
                self.cancel(o, "成交前价差超限")
                continue
            ref = e.get("ask" if buy else "bid") or price
            spread = abs(ref - price)
            needed = min(o["left"], o["slice_qty"] or o["left"])
            bp = b["slip"] + ceil(
                impact_bp(
                    min(needed, max(0, cap - used)),
                    volume,
                    e.get("volatility", 0.02),
                    0.1,
                )
            )
            qty, px = match(
                needed if buy else -needed,
                cap,
                used,
                ref,
                bp,
                o["limit"],
                o["tif"] == "FOK",
            )
            if qty:
                impact = max(0, abs(px - ref) - ceil(ref * b["slip"] / 10000))
                if self.fill(o, abs(qty), px, ref, spread, impact, e, consumed=used):
                    used += abs(qty)
                    self.risk()
            elif o["triggered"] and not o.get("warned"):
                self.log("WAIT", s, o["id"], reason="保护已触发，限价或流动性阻止退出")
                o["warned"] = True
            if o["id"] in b["orders"] and o["tif"] in {"IOC", "FOK"}:
                self.cancel(o, "即时委托剩余量")
        self.guard(s, price, replay)
        if not replay and (s in b["positions"] or s == room_context.get().benchmark or used):
            if b.get("last_mark", -1) != at // 60000 or used:
                benchmark = b["quotes"].get(room_context.get().benchmark, {})
                self.log(
                    "MARK", s, price=price,
                    benchmark=benchmark.get("price") if (
                        not benchmark.get("halted")
                        and benchmark.get("feed") not in (None, "daily", "delayed_sip")
                        and 0 <= at - benchmark.get("at", 0) <= freshness(b)
                    ) else None,
                    **totals(b),
                )
                b["last_mark"] = at // 60000
        if not replay and e.get("ohlc"):
            self.log("BAR", s, ohlc=e["ohlc"], volume=volume, bar_start=e["bar_start"])


def freshness(b):
    return 75000 if b.get("precision") == "L2" else TTL
