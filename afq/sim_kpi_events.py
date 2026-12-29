"""Account-local, read-only projection of the persisted simulation journal."""

from collections import Counter, deque
from functools import lru_cache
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

    def apply(self, e):
        k, s, oid = e["kind"], e["symbol"], e["order_id"]
        at = e["at"]
        d = e["day"] if k == "DAY" else date_at(at)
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
        if k == "INITIAL":
            self.start = at
        elif k == "DAY":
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
                snapshot=e.get("snapshot"),
                seq=e["seq"],
            )
            self.latest.appendleft(item)
            if item["id"]:
                self.signals[item["id"]] = item
            if e.get("duration_us") is not None:
                self.decisions.append(e["duration_us"])
        elif k == "CREATED":
            o = e["order"]
            self.open_orders[oid] = (o["qty"], o.get("signal"))
        elif k == "ACCEPTED":
            if oid in self.open_orders and self.open_orders[oid][1]:
                self.sent.add(self.open_orders[oid][1])
        elif k in ("CANCELLED", "EXPIRED", "FILLED", "RISK_REJECTED", "REJECTED"):
            order = self.open_orders.pop(oid, None)
            if order and k in ("CANCELLED", "EXPIRED", "FILLED"):
                c["finished_qty"] += order[0]
                c["done_qty"] += order[0] - e["left"]
        elif k == "FILL":
            qty = abs(e["quantity"])
            self.quantities[s] += e["quantity"]
            if e.get("signal"):
                self.filled.add(e["signal"])
            c["buy" if e["quantity"] > 0 else "sell"] += qty * e["price"]
            c["reference"] += qty * e["reference"]
            for name in ("fee", "spread", "impact", "slippage", "cost"):
                c[name] += e.get(name, 0)
            self.totals["fees"] += e["fee"]
            self.by_symbol[s] += e.get("realized") or 0
            if "waiting_ms" in e:
                self.wait.append(e["waiting_ms"])
        elif k == "SPLIT":
            self.quantities[s] = e["held"]
        elif k == "RENAME":
            self.quantities[e["new_symbol"]] += self.quantities.pop(s, 0)
        elif k == "REVIEW":
            v = e["realized"]
            self.totals["closed"] += 1
            self.totals["wins"] += int(v > 0)
            self.totals["losses"] += int(v < 0)
            self.totals["profit"] += max(0, v)
            self.totals["loss"] += max(0, -v)
        elif k == "OUTCOME":
            ctx = e.get("context", e)
            p = ctx.get("probability")
            if p is not None and e.get("actual") is not None:
                self.results.setdefault(d, []).append(
                    (
                        p,
                        e["actual"],
                        ctx.get("expected", ctx.get("prediction")),
                        ctx.get("selected"),
                        ctx.get("decision"),
                        e.get("model"),
                    )
                )
                while len(self.results) > 120:
                    del self.results[next(iter(self.results))]
        if k in ("RISK", "RISK_REJECTED", "TRIGGER", "FILL", "RESTRICT", "DECISION"):
            row = dict(
                kind=k,
                at=at,
                symbol=s,
                seq=e["seq"],
                reason=(item["reason"] if k == "DECISION" else e.get("reason")) or "",
                quantity=e.get("quantity"),
                order=oid,
            )
            if k not in ("DECISION", "FILL") and row["reason"]:
                self.last_risk = row
            self.markers.append(row)

    def ingest(self, db, b):
        if self.seq > b["seq"] or (
            self.seq == b["seq"] and self.chain != b.get("chain", "")
        ):
            self.__init__()
        if self.seq != b["seq"]:
            rows = jobs.sql(
                db,
                "SELECT seq,body FROM sim_events WHERE account=? AND seq>? AND seq<=? ORDER BY seq",
                (b["id"], self.seq, b["seq"]),
            )
            for row in rows:
                event = json.loads(row["body"])
                if row["seq"] != self.seq + 1 or row["seq"] != event["seq"]:
                    raise ValueError("账户事件序号不连续")
                self.apply(event)
                self.chain = digest((self.chain + row["body"]).encode())
                self.seq = row["seq"]
        if self.seq != b["seq"] or self.chain != b.get("chain", ""):
            raise ValueError("账户事件与快照摘要不符")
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
        )
        finished = c["FILLED"] + c["CANCELLED"] + c["EXPIRED"]
        ideas = {key for key, v in self.signals.items() if v["delta"]}
        passed = {key for key in ideas if self.signals[key]["approved"]}
        sent = passed & self.sent
        funnel = dict(
            predicted=len(self.signals),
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
            execution=dict(
                counts={
                    k: c[k]
                    for k in (
                        "CREATED",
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
            recent=list(self.latest),
            decision_us=percentiles(list(self.decisions)),
            risk_event=self.last_risk,
            started_at=self.start,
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
        confident=mean(confident),
        confidence_n=len(confident),
        selected=mean([r[1] for r in rows if r[3] is True]),
        skipped=mean([r[1] for r in rows if r[3] is False]),
    )


@lru_cache(maxsize=24)
def cached(root, uid):
    return RLock(), Journal()
