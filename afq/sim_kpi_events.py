"""Account-local, read-only projection of the persisted simulation journal."""

from collections import Counter, deque
from .rooms import cached as lru_cache
import json
from threading import RLock

import numpy as np
from scipy.stats import rankdata

from . import jobs
from .data import digest
from .sim_engine import date_at
from .sim_insights import mean, percentiles


def ratio(n, d):
    return n / d if d else None


class Journal:
    """Keep only open order identities, compact day closes and bounded diagnostics."""

    def __init__(self):
        self.seq = 0
        self.chain = ""
        self.day = ""
        self.days = {}
        self.prices = deque(maxlen=61)
        self.totals = Counter()
        self.quantities = Counter()
        self.open_orders = {}
        self.latest = deque(maxlen=12)
        self.decisions = deque(maxlen=200)
        self.results = {}
        self.quality_cache = {}
        self.reviews = {}
        self.daily_execution = {}
        self.benchmark_cache = None
        self.closes = {}
        self.day_events = {}
        self.realized = Counter()
        self.dividends = Counter()
        self.rotated = False
        self.rule_hits = {}
        self.pending_feedback = {}
        self.order_left = {}
        self.outcome_seq = 0
        self.last_decision = None
        self.last_pipeline = None
        self.invalid = Counter()
        self.partial_orders = set()
        self.last_risk = None
        self.start = None
        self.new_day("")

    def new_day(self, day):
        self.day = day
        self.counts = Counter()
        self.marks = {}
        self.wait = []
        self.signals = {}
        self.sent = set()
        self.filled = set()
        self.markers = deque(maxlen=80)
        self.by_symbol = Counter()
        self.income = Counter()
        self.aliases = {}
        self.submitted = set()
        self.partial_orders = set()
        self.terminal_partial = 0
        self.failed = Counter()
        self.opening_orders = len(self.open_orders)
        self.signal_orders = {}

        self.exits = set()
        self.verified = set()
        self.signal_prices = {}

    def apply(self, e):
        k, s, oid = e["kind"], e["symbol"], e["order_id"]
        at = e["at"]
        d = e["day"] if k == "DAY" else e.get("account_day") or date_at(at)
        if d != self.day and k != "DAY":
            self.new_day(d)
        c = self.counts
        c[k] += 1
        if "before" in e:
            if (
                self.totals["cash"] != e["before"]
                or e["after"] != e["before"] + e["delta"]
            ):
                raise ValueError("资金流水不连续")
            self.totals["cash"] = e["after"]
        if k in ("FREEZE", "RELEASE"):
            self.totals["frozen"] += e["change"]
        if k in ("ACCEPTED", "PARTIALLY_FILLED"):
            self.order_left[oid] = e["left"]
        if k in ("CANCELLED", "FILLED", "EXPIRED", "REJECTED"):
            self.order_left.pop(oid, None)
        if k == "PARTIALLY_FILLED":
            self.partial_orders.add(oid)
        if k == "SUBMITTED" and oid in self.open_orders:
            self.submitted.add(self.open_orders[oid][1])
        if k == "RISK" and e.get("reason"):
            for word, code in (
                ("单日", "daily"),
                ("周亏损", "weekly"),
                ("月亏损", "monthly"),
                ("连续亏损", "streak"),
                ("回撤冻结", "freeze"),
                ("回撤降仓", "reduce"),
            ):
                if word in e["reason"]:
                    self.rule_hits[code] = at
        if k == "ROTATION" and e.get("target_ref"):
            self.rotated = True
        if k == "DIVIDEND_RECEIVABLE":
            self.dividends[s] += e["amount"]
            self.income[s] += e["amount"]
        if k == "RISK_REJECTED" and not oid:
            c["veto"] += 1
        if k in ("RISK_REJECTED", "REJECTED", "WAIT", "HALT"):
            self.failed[e.get("reason") or k] += 1
        if k == "INITIAL":
            self.start = at
        elif k == "DAY":
            self.benchmark_cache = None
            self.closes[d] = {
                s: p["qty"] * p["mark"] - p["basis"]
                for s, p in e.get("positions", {}).items()
            }
            while len(self.closes) > 2:
                del self.closes[next(iter(self.closes))]
            self.prices.append({"prices": e.get("prices", {})})
            self.days[d] = {
                key: e.get(key)
                for key in (
                    "day",
                    "nav",
                    "net_return",
                    "benchmark",
                    "today",
                    "exposure",
                    "cost",
                    "current_dd",
                )
            }
        elif k == "MARK":
            self.marks[at // 60000] = {
                key: e.get(key)
                for key in (
                    "at",
                    "nav",
                    "net_return",
                    "today",
                    "current_dd",
                    "cost",
                    "exposure",
                    "benchmark",
                )
            }
        elif k == "DECISION":
            # Older daily replay records store the prediction on the event.
            v = e.get("signal") or e
            factors = v.get("factors") or {}
            ctx = v.get("context") or {}
            item = dict(
                at=at,
                symbol=s,
                id=v.get("id") or v.get("prediction_id"),
                approved=v.get("approved", False),
                delta=v.get("delta", 0),
                reason=v.get("reason"),
                regime=ctx.get("market_regime"),
                probability=v.get("probability", factors.get("prob")),
                expected=v.get("expected_return", factors.get("mu")),
                status=v.get("prediction_status"),
                model=ctx.get("model"),
                version=ctx.get("version"),
                strategy=ctx.get("strategy"),
                horizon=v.get("horizon"),
                expires=v.get("expires_at"),
                issued=v.get("recorded_at"),
                cost=ctx.get("expected_cost"),
                edge=ctx.get("expected_net"),
                held=e.get("held"),
                target=(ctx.get("position") or {}).get("target_qty"),
                price=(ctx.get("market") or {}).get("price"),
                factor=ctx.get("factor_version"),
                snapshot=e.get("snapshot"),
                seq=e["seq"],
            )
            if item["id"] and item["id"] in self.signals:
                return
            self.latest.appendleft(item)
            self.last_decision = at
            self.last_pipeline = e.get("pipeline_us")
            if item["id"]:
                self.signals[item["id"]] = item
                if (
                    item["id"] not in self.pending_feedback
                    and len(self.pending_feedback) >= 20000
                ):
                    self.pending_feedback.pop(next(iter(self.pending_feedback)))
                self.pending_feedback[item["id"]] = item
                if item["reason"] and not item["approved"]:
                    self.failed[item["reason"]] += 1
            if e.get("duration_us") is not None:
                self.decisions.append(e["duration_us"])
        elif k == "CREATED":
            o = e["order"]
            self.open_orders[oid] = (o["qty"], o.get("signal"))
            if o.get("signal"):
                self.signal_orders[o["signal"]] = oid
        elif k == "ACCEPTED":
            if oid in self.open_orders and self.open_orders[oid][1]:
                self.sent.add(self.open_orders[oid][1])
        elif k in ("CANCELLED", "EXPIRED", "FILLED", "RISK_REJECTED", "REJECTED"):
            order = self.open_orders.pop(oid, None)
            if order and k in ("CANCELLED", "EXPIRED", "FILLED"):
                self.terminal_partial += int(0 < e["left"] < order[0])
                c["finished_qty"] += order[0]
                c["done_qty"] += order[0] - e["left"]
        elif k == "FILL":
            qty = abs(e["quantity"])
            self.quantities[s] += e["quantity"]
            self.totals["fills"] += 1
            self.realized[s] += e.get("realized") or 0
            if e.get("origin_signal") and not e.get("held"):
                self.exits.add(e["origin_signal"])
            if e.get("signal"):
                self.signal_prices[e["signal"]] = e["price"]
                self.filled.add(e["signal"])
            c["buy" if e["quantity"] > 0 else "sell"] += qty * e["price"]
            c["reference"] += qty * e["reference"]
            for name in ("fee", "spread", "impact", "slippage", "cost"):
                c[name] += e.get(name, 0)
            day = self.daily_execution.setdefault(d, Counter())
            day["trades"] += 1
            day["amount"] += qty * e["price"]
            day["reference"] += qty * e["reference"]
            for field in ("slippage", "cost"):
                day[field] += e.get(field, 0)
            self.totals["fees"] += e["fee"]
            self.by_symbol[s] += e.get("realized") or 0
            if "waiting_ms" in e:
                self.wait.append(e["waiting_ms"])
        elif k == "SPLIT":
            self.quantities[s] = e["held"]
        elif k == "RENAME":
            new = e["new_symbol"]
            self.quantities[new] += self.quantities.pop(s, 0)
            self.aliases[new] = self.aliases.pop(s, s)
            for counter in (self.dividends, self.income, self.realized, self.by_symbol):
                if s in counter:
                    counter[new] += counter.pop(s)
        elif k == "REVIEW":
            v = e["realized"]
            for t in (
                self.totals,
                self.reviews.setdefault(d, Counter()),
                self.daily_execution.setdefault(d, Counter()),
            ):
                t["closed"] += 1
                t["wins"] += int(v > 0)
                t["losses"] += int(v < 0)
                t["profit"] += max(0, v)
                t["loss"] += max(0, -v)
                t["streak"] = (
                    max(t["streak"], 0) + 1
                    if v > 0
                    else min(t["streak"], 0) - 1
                    if v < 0
                    else 0
                )
                if e.get("holding_ms") is not None:
                    t["duration"] += e["holding_ms"]
                    t["timed"] += 1
            while len(self.reviews) > 121:
                del self.reviews[next(iter(self.reviews))]
        elif k == "OUTCOME":
            self.outcome_seq = e["seq"]
            pid = e.get("prediction_id")
            v = self.pending_feedback.pop(pid, {})
            self.verified.add(pid)
            row = outcome(e, v)
            if row:
                self.results.setdefault(d, {}).setdefault(row[0], row)
                while len(self.results) > 120:
                    del self.results[next(iter(self.results))]
            else:
                self.invalid[d] += 1
            self.quality_cache.clear()
        if k in (
            "RISK",
            "RISK_REJECTED",
            "TRIGGER",
            "FILL",
            "RESTRICT",
            "DECISION",
            "CONTROL",
            "DEPOSIT",
            "WITHDRAWAL",
            "ROTATION",
            "HALT",
            "DIVIDEND_RECEIVABLE",
            "SPLIT",
            "RENAME",
        ):
            row = dict(
                kind=k,
                day=d,
                at=at,
                symbol=s,
                seq=e["seq"],
                reason=(item["reason"] if k == "DECISION" else e.get("reason")) or "",
                quantity=e.get("quantity"),
                order=oid,
            )
            if (
                k in ("RISK", "RISK_REJECTED", "RESTRICT", "HALT", "TRIGGER")
                and row["reason"]
            ):
                self.last_risk = row
            self.markers.append(row)
            self.day_events.setdefault(d, deque(maxlen=80)).append(row)
            while len(self.day_events) > 500:
                del self.day_events[next(iter(self.day_events))]

    def ingest(self, db, b):
        if self.seq > b["seq"] or (
            self.seq == b["seq"] and self.chain != b.get("chain", "")
        ):
            self.__init__()
        while self.seq < b["seq"]:
            start_seq = self.seq
            rows = jobs.sql(
                db,
                "SELECT seq,body FROM sim_events WHERE account=? AND seq>? AND seq<=? ORDER BY seq LIMIT 1024",
                (b["id"], self.seq, b["seq"]),
            )
            for row in rows:
                event = json.loads(row["body"])
                if row["seq"] != self.seq + 1 or row["seq"] != event["seq"]:
                    raise ValueError("账户事件序号不连续")
                self.apply(event)
                self.chain = digest((self.chain + row["body"]).encode())
                self.seq = row["seq"]
            if self.seq == start_seq:
                raise ValueError("账户流水存在缺口")
        if self.seq != b["seq"] or self.chain != b.get("chain", ""):
            raise ValueError("账户事件与快照摘要不符")
        # The account owns the outstanding prediction set. Resolved and retired
        # signals must not retain decision contexts for the entire account lifetime.
        if self.pending_feedback:
            waiting = b.get("awaiting") or {}
            self.pending_feedback = {
                k: v for k, v in self.pending_feedback.items() if k in waiting
            }
        if self.day != b["day"]:
            self.new_day(b["day"])

    def summary(self, b):
        t, c = self.totals, self.counts
        closed = t["closed"]
        gain = ratio(t["profit"], t["wins"])
        loss = ratio(t["loss"], t["losses"])
        position_diff = sum(
            abs(self.quantities[s] - b["positions"].get(s, {}).get("qty", 0))
            for s in set(self.quantities) | set(b["positions"])
        )
        checks = dict(
            cash=t["cash"] - b["cash"],
            positions=position_diff,
            fees=t["fees"] - b["fees"],
            frozen=t["frozen"] - b["frozen"],
            fills=t["fills"] - b["fills"],
            orders=sum(
                abs(self.order_left.get(k, 0) - b["orders"].get(k, {}).get("left", 0))
                for k in set(self.order_left) | set(b["orders"])
            ),
        )
        finished = c["FILLED"] + c["CANCELLED"] + c["EXPIRED"]
        ideas = {key for key, v in self.signals.items() if v["delta"]}
        passed = {key for key in ideas if self.signals[key]["approved"]}
        sent = passed & self.sent
        funnel = dict(
            predicted=len(self.signals),
            valid=sum(
                v["status"] in (None, "可用") and v["probability"] is not None
                for v in self.signals.values()
            ),
            holds=sum(
                not v["delta"] and v["status"] in (None, "可用")
                for v in self.signals.values()
            ),
            placed=len(passed & self.submitted),
            closed=len(sent & self.filled & self.exits),
            verified=len(set(self.signals) & self.verified),
            opportunities=len(ideas),
            buy=sum(self.signals[key]["delta"] > 0 for key in ideas),
            sell=sum(self.signals[key]["delta"] < 0 for key in ideas),
            blocked=len(ideas - passed),
            approved=len(passed),
            submitted=len(sent),
            filled=len(sent & self.filled),
            abstained=sum(
                bool(v["status"] and v["status"] != "可用")
                for v in self.signals.values()
            ),
            pending=len(b.get("awaiting", {})),
        )
        return dict(
            checks=checks,
            closed=closed,
            wins=t["wins"],
            win_rate=ratio(t["wins"], closed),
            payoff=ratio(gain, loss) if gain is not None else None,
            profit_factor=ratio(t["profit"], t["loss"]),
            expectation=ratio(t["profit"] - t["loss"], closed),
            recent=[
                dict(
                    v,
                    order=self.signal_orders.get(v["id"]),
                    fill=self.signal_prices.get(v["id"]),
                )
                for v in self.latest
            ],
            outcome_seq=self.outcome_seq,
            last_inference_us=self.last_pipeline,
            decision_at=self.last_decision,
            reasons=dict(self.failed.most_common(10)),
            execution=dict(
                opening=self.opening_orders,
                partial_orders=len(self.partial_orders),
                terminal_partial=self.terminal_partial,
                partial_rate=ratio(self.terminal_partial, finished),
                cancel_rate=ratio(c["CANCELLED"], finished),
                risk_rate=ratio(c["RISK_REJECTED"], c["CREATED"] + c["veto"]),
                reject_rate=ratio(c["REJECTED"], c["ACCEPTED"] + c["REJECTED"]),
                turnover=ratio(c["buy"] + c["sell"], b["prior"]),
                counts={
                    k: c[k]
                    for k in (
                        "CREATED",
                        "SUBMITTED",
                        "ACCEPTED",
                        "OUTCOME",
                        "FILLED",
                        "CANCELLED",
                        "EXPIRED",
                        "RISK_REJECTED",
                        "REJECTED",
                        "FILL",
                        "buy",
                        "sell",
                        "fee",
                        "slippage",
                        "spread",
                        "impact",
                        "cost",
                    )
                },
                finished=finished,
                fill_rate=ratio(c["FILLED"], finished),
                qty_rate=ratio(c["done_qty"], c["finished_qty"]),
                weighted_slip_bp=ratio(10000 * c["slippage"], c["reference"]),
                cost_rate=ratio(c["cost"], c["buy"] + c["sell"]),
                waiting_ms=percentiles(self.wait),
                average_wait=mean(self.wait),
                by_symbol=dict(self.by_symbol),
            ),
            funnel=funnel,
            decision_us=percentiles(list(self.decisions)),
            risk_event=self.last_risk,
            started_at=self.start,
        )


def outcome(e, signal=None):
    from .sim_engine import millis
    from math import isfinite

    v = signal or {}
    c = e.get("context") or e
    pid = e.get("prediction_id")
    p = c.get("probability", v.get("probability"))
    x = c.get("expected", c.get("prediction", v.get("expected")))
    y = e.get("actual")
    try:
        if not pid or p is None or y is None or not (0 <= p <= 1 and isfinite(y)):
            return None
        if x is not None and not isfinite(x):
            return None
        if e.get("ready_at") and millis(e["ready_at"]) > e["at"]:
            return None
        if e.get("exit") and e["exit"] > (e.get("account_day") or date_at(e["at"])):
            return None
        if c.get("prediction_status", v.get("status")) not in (None, "可用"):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    cohort = (
        e.get("model") or v.get("model"),
        c.get("version", v.get("version")),
        c.get("strategy", v.get("strategy")),
        c.get("strategy_version"),
        c.get("horizon", v.get("horizon")),
    )
    return (
        pid,
        cohort,
        c.get("regime", v.get("regime")),
        p,
        y,
        x,
        c.get("selected", v.get("approved")),
        c.get("decision"),
    )


def quality(rows):
    # Group by decision date and model, not by the date a late receipt arrived.
    pairs = {}
    bins = Counter()
    total = 0
    error = 0
    correct = 0
    confident = []
    for p, y, x, selected, decision, model in rows:
        total += 1
        hit = (p > 0.5) == (y > 0)
        correct += int(hit)
        error += (p - int(y > 0)) ** 2
        bins[min(9, int(p * 10))] += p - int(y > 0)
        if max(p, 1 - p) >= 0.7:
            confident.append(int(hit))
        if decision and x is not None:
            pairs.setdefault((decision, model), []).append((x, y))
    ranks = []
    for group in pairs.values():
        x, y = zip(*group)
        if len(x) >= 3 and max(x) > min(x) and max(y) > min(y):
            ranks.append(float(np.corrcoef(rankdata(x), rankdata(y))[0, 1]))
    return dict(
        samples=total,
        accuracy=ratio(correct, total),
        brier=ratio(error, total),
        ece=ratio(sum(abs(n) for n in bins.values()), total),
        rank_ic=mean(ranks),
        rank_days=len(ranks),
        mae=mean([abs(x - y) for _, y, x, *_ in rows if x is not None]),
        rmse=float(np.sqrt(np.mean(errors)))
        if (errors := [(x - y) ** 2 for _, y, x, *_ in rows if x is not None])
        else None,
        icir=ratio(mean(ranks), float(np.std(ranks, ddof=1)))
        if len(ranks) >= 2
        else None,
        confident=mean(confident),
        confidence_n=len(confident),
        selected=mean([r[1] for r in rows if r[3] is True]),
        skipped=mean([r[1] for r in rows if r[3] is False]),
    )


@lru_cache(maxsize=24)
def cached(root, uid):
    return RLock(), Journal()
