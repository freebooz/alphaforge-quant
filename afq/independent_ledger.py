"""Read-only replay of sealed historical audit journals, independent of the engines.

The inputs are days, frozen assumptions, a strategy summary and an iterable of
daily journals. Amounts are integer USD cents. No engine state, execution helper
or mutable database record is consulted. An accounting mismatch aborts at the
first differing event. A volume overrun invalidates evidence without erasing it.
"""

from collections import Counter
from datetime import datetime
from fractions import Fraction
from math import ceil, isclose, isfinite, sqrt


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _equal(row, **fields):
    for key, expected in fields.items():
        actual = row[key]
        if actual != expected or (type(expected) is int and type(actual) is not int):
            raise ValueError(f"{key} 记录 {actual}，复算 {expected}")


def _stamp(value, day):
    t = datetime.fromisoformat(value)
    _require(t.tzinfo is not None and t.date().isoformat() == day, "时间或时区错误")
    return t


def _term(day, rule):
    if rule != "historical":
        return int(rule)
    # Session counts derived from the frozen historical settlement schedule.
    return next(
        lag
        for since, lag in (
            ("2024-05-28", 1),
            ("2017-09-05", 2),
            ("1995-06-07", 3),
            ("", 5),
        )
        if day >= since
    )


class _Replay:
    def __init__(self, config):
        self.config = config
        self.initial = self.cash = self.peak = config["capital"] * 100
        self.drawdown = 0.0
        self.fees = self.execution = self.fills = self.seq = self.orders = 0
        self.realized = self.dividends = self.fractional = 0
        self.open_orders = {}
        self.used_ids = set()
        self.executions = set()
        self.funded = {}
        self.due = Counter()
        self.shares = Counter()
        self.principal = Counter()
        self.basis = Counter()
        self.marks = {}
        self.stale = set()
        self.frozen = False
        self.fractions = {}
        self.volume_breaches = 0
        self.first_volume_breach = None
        self.missing_bars = 0
        self.strategy = None
        self.standing = {}
        self.version = None
        self.location = "起始账务"

    @property
    def available(self):
        return self.cash - sum(self.funded.values()) - sum(self.due.values())

    def order(self, e, status, s):
        oid = e["id"]
        if status in ("CREATED", "PROTECTION"):
            _require(oid and oid not in self.used_ids, "重复委托编号")
            self.used_ids.add(oid)
            _equal(e, decision=self.row["as_of"], time=self.row["as_of"])
            q = e["qty"]
            _require(type(q) is int and q, "委托数量错误")
            protection = status == "PROTECTION"
            self.open_orders[oid] = dict(
                symbol=s,
                decision=e["decision"],
                qty=q,
                left=q,
                state="ACCEPTED" if protection else status,
                limit=e.get("limit", 0),
                stop=e.get("stop", 0),
                ref=e.get("reference", 0),
                protection=protection,
                triggered=False,
            )
            self.orders += int(not protection)
            if protection:
                _require(q == -self.shares[s], "保护数量与持仓不符")
                if s in self.standing:
                    del self.open_orders[self.standing[s]]
                self.standing[s] = oid
            return
        o = self.open_orders[oid]
        _equal(e, symbol=o["symbol"], decision=o["decision"])
        if self.version == 5:
            _equal(e, submitted=o["decision"])
        if status in {"PARTIALLY_FILLED", "FILLED"}:
            self.fill(e, o, oid, s)
            return
        if status == "TRIGGERED":
            _require(o["state"] == "ACCEPTED" and not o["triggered"], "异常触发")
            _require(o["decision"][:10] < self.day, "提交当日触发")
            if o["protection"]:
                _require(self.standing.pop(s) == oid, "过期保护单触发")
                self.orders += 1
            o["triggered"] = self.clock
            return
        if status in {"REJECTED", "CANCELLED", "EXPIRED"}:
            _require(
                o["state"] in {"ACCEPTED", "PARTIALLY_FILLED"}
                or (status == "REJECTED" and o["state"] == "PENDING_RISK_CHECK"),
                "非法委托终态",
            )
            self.funded.pop(oid, None)
            del self.open_orders[oid]
            return
        prior = {
            "PENDING_RISK_CHECK": "CREATED",
            "SUBMITTED": "PENDING_RISK_CHECK",
            "ACCEPTED": "SUBMITTED",
        }[status]
        _require(o["state"] == prior, f"委托缺少 {prior}")
        o["state"] = status
        if status == "ACCEPTED":
            q = o["qty"]
            reserve = q * max(o["ref"], o["limit"], o["stop"]) + self.config["fee"]
            _equal(e, reserve=reserve if q > 0 else 0)
            self.funded[oid] = e["reserve"]
            _require(self.available >= 0 and self.shares[s] >= -q, "预留超出可用余额")

    def fill(self, e, o, oid, s):
        _require(o["state"] in {"ACCEPTED", "PARTIALLY_FILLED"}, "未接受的委托成交")
        _require(
            datetime.fromisoformat(o["decision"]) < self.clock < self.close
            and o["decision"][:10] < self.day,
            "成交早于委托或当日收盘回填",
        )
        _require(s not in self.stale, "隔离证券发生成交")
        q, price, ref = e["qty"], e["price"], e["reference"]
        _require(
            all(type(x) is int for x in (q, price, ref))
            and min(price, ref) > 0
            and 0 < abs(q) <= abs(o["left"])
            and q * o["left"] > 0,
            "超量、方向或成交价格错误",
        )
        _require(q < 0 or not self.frozen, "冻结后加仓")
        _require(not o["limit"] or q * (price - o["limit"]) <= 0, "越过委托限价")
        if self.version == 5 and (o["protection"] or o["stop"]):
            _require(
                o["triggered"] and o["triggered"] < self.clock, "未触发或触发时回填成交"
            )
        left = o["left"] - q
        implicit = q * (price - ref)
        _require(implicit >= 0, "执行成本为负")
        fee = self.config["fee"]
        if self.version == 5:
            eid = e["execution_id"]
            _require(eid and eid not in self.executions, "重复成交编号")
            self.executions.add(eid)
            cap = int(e["adv"] * self.config["participation"])
            _equal(e, consumed=self.used[s], capacity=cap, limit=o["limit"])
            _require(self.used[s] + abs(q) <= e["capacity"], "重复使用或超出开盘容量")
            _require(o["limit"] != ref, "触价无排队依据")
            bp = e["adverse_bp"]
            _require(0 <= bp <= 1000, "成交成本超限")
            _equal(
                e, price=ref + (1 if q > 0 else -1) * ceil(Fraction(ref * bp, 10000))
            )
            _require(e["volatility"] >= 0, "负波动率")
            impact = (
                self.config["impact"]
                * e["volatility"]
                * sqrt(min(abs(o["left"]), cap) / max(1.0, e["adv"]))
                * 10000
            )
            _equal(
                e,
                adverse_bp=ceil(
                    self.config["spread"] + self.config["slippage"] + impact
                ),
            )
            _require(not left or e["tif"] != "FOK", "FOK 发生部分成交")
            if o["qty"] != o["left"]:
                fee = 0
        _equal(
            e,
            remaining=left,
            status="PARTIALLY_FILLED" if left else "FILLED",
            commission=fee,
            execution_cost=implicit,
        )
        self.used[s] += abs(q)
        bar = self.row["bars"].get(s)
        if bar:
            _equal(e, reference=bar[0])
            cap = int(bar[4] * self.config["participation"])
            if self.used[s] > cap:
                self.volume_breaches += 1
                if not self.first_volume_breach:
                    self.first_volume_breach = dict(
                        day=self.day, symbol=s, order=oid, filled=self.used[s], cap=cap
                    )
        else:
            self.missing_bars += 1
        self.funded.pop(oid, None)
        if left > 0 and self.config["tif"] == "GTC":
            self.funded[oid] = left * max(ref, o["limit"], o["stop"])
            if self.version < 5:
                self.funded[oid] += fee
        if self.version == 5:
            _equal(e, reserve=self.funded.get(oid, 0))
        self.cash -= q * price + fee
        self.fees += fee
        self.execution += implicit
        self.fills += 1
        realized = 0
        if q > 0:
            self.principal[s] += q * price
            self.basis[s] += q * price + fee
            self.marks[s] = ref
        else:
            _require(self.shares[s] >= -q, "卖空")
            ratio = Fraction(-q, self.shares[s])
            if self.version == 5:
                principal = int(ratio * self.principal[s])
                released = principal + int(ratio * (self.basis[s] - self.principal[s]))
                self.principal[s] -= principal
            else:
                released = int(ratio * self.basis[s])
            self.basis[s] -= released
            proceeds = -q * price - fee
            _require(proceeds > 0, "卖出净额不足")
            realized = proceeds - released
            self.realized += realized
            lag = _term(self.day, self.config["settlement"])
            if lag:
                self.due[self.index + lag] += proceeds
        self.shares[s] += q
        _require(self.available >= 0, "透支或提前使用未结算资金")
        _equal(
            e,
            cash=self.cash,
            available=self.available,
            shares=self.shares[s],
            realized=realized,
        )
        if not self.shares[s]:
            del self.marks[s]
        if left:
            o.update(left=left, state=e["status"])
        else:
            del self.open_orders[oid]

    def split(self, s, e):
        ratio = Fraction(e["ratio"]).limit_denominator(20)
        _require(ratio > 0 and isclose(float(ratio), e["ratio"]), "拆股比例无效")
        units = self.shares[s] * ratio
        _equal(e, qty=int(units))
        residual = units % 1
        if residual:
            credit = round(residual / ratio * self.marks[s])
            amount, fraction = self.fractions.pop(s)
            _require(
                amount == credit and isclose(fraction, float(residual)), "零股应收不符"
            )
            released = round(self.basis[s] * residual / units)
            self.basis[s] -= released
            self.principal[s] -= round(self.principal[s] * residual / units)
            self.realized -= released
            self.fractional += credit
        self.shares[s] = int(units)
        if self.shares[s]:
            self.marks[s] = round(self.marks[s] / e["ratio"])
        else:
            del self.marks[s]

    def event(self, e):
        self.seq += 1
        s, status = e["symbol"], e["status"]
        at = _stamp(e["time"], self.day)
        _require(
            (self.clock is None or self.clock <= at) and at <= self.close,
            "事件时序错误",
        )
        self.clock = at
        if self.version is None:
            self.version = e.get("version", 0)
        _require(
            e.get("version", 0) == self.version and self.version in (0, 5),
            "事件版本不一致",
        )
        if self.version == 5:
            if self.strategy is None:
                self.strategy = e["event_id"].split(":")[0]
            _equal(
                e,
                seq=self.seq,
                source="historical_daily",
                available_at=e["time"],
                event_id=f"{self.strategy}:{self.seq}",
                correlation_id=e.get("id", e["event_id"]),
            )
        if status == "SETTLEMENT_COMPLETED":
            amount = self.due.pop(self.index)
            _equal(e, amount=amount)
        elif status == "DIVIDEND_RECEIVABLE":
            _require(
                self.shares[s] and type(e["amount"]) is int and e["amount"] >= 0,
                "股息资格或金额错误",
            )
            if self.version == 5:
                amount = Fraction(str(e["dividend_per_share"])) * self.shares[s] * 100
                _require(amount >= 0, "每股股息为负")
                _equal(e, amount=int(amount + Fraction(1, 2)))
            self.dividends += e["amount"]
        elif status == "FRACTION_PENDING":
            _require(s not in self.fractions, "重复零股应收")
            self.fractions[s] = e["amount"], e["units"]
        elif status == "STOCK_SPLIT":
            self.split(s, e)
        elif status == "UNPRICED":
            if (
                s not in self.row["bars"]
                and e["value"] != self.marks[s] * self.shares[s]
            ):
                # Some daily tapes retain the last observed open when no
                # close is usable. Preserve that uncertain mark, never certify it.
                self.missing_bars += 1
                self.marks[s] = e["value"] // self.shares[s]
            _equal(e, value=self.marks[s] * self.shares[s])
            self.stale.add(s)
        elif status == "RISK_CHECK":
            self.frozen = True
        elif e.get("id"):
            self.order(e, status, s)
        elif status not in {"AMBIGUOUS", "VOLUME_BREACH"} and not (
            not self.version and status in {"TRIGGERED", "PROTECTION"}
        ):
            raise ValueError(f"未知或缺少委托编号的事件 {status}")

    def day_end(self, item):
        row = self.row
        _require(
            not self.fractions and self.index not in self.due, "缺少拆股或结算事件"
        )
        for s, oid in list(self.standing.items()):
            if self.open_orders[oid]["decision"][:10] < self.day:
                del self.standing[s]
                del self.open_orders[oid]
        _require(set(self.marks) == set(row["holdings"]), "日终持仓证券不符")
        exposure = uncertain = 0
        for s in self.marks:
            if s not in self.stale and s in row["bars"]:
                self.marks[s] = row["bars"][s][1]
            holding = [self.shares[s], self.marks[s], self.basis[s], s in self.stale]
            _require(row["holdings"][s] == holding, f"{s} 股数、估值或成本不符")
            market = self.shares[s] * self.marks[s]
            exposure += market
            if s in self.stale:
                uncertain += market
        credit = self.dividends + self.fractional
        self.nav = self.cash + credit + exposure
        self.peak = max(self.peak, self.nav)
        dd = 1 - self.nav / self.peak
        self.drawdown = max(dd, self.drawdown)
        _require(
            self.nav > 0 and isclose(dd, row["drawdown"], abs_tol=1e-12), "日回撤不符"
        )
        _require(
            self.frozen == (self.drawdown >= self.config["drawdown"]), "回撤冻结不符"
        )
        _equal(
            row,
            nav=self.nav,
            cash=self.cash,
            available=self.available,
            unsettled=sum(self.due.values()),
            reserved=sum(self.funded.values()),
            receivable=credit,
            realized=self.realized,
            exposure=exposure,
            unrealized=exposure - sum(self.basis.values()),
            uncertain=uncertain + self.fractional,
        )
        _require(
            item["nav"][self.index] == self.nav
            and item["exposure"][self.index] == exposure,
            "日收益曲线或敞口与流水不符",
        )

    def result(self, item):
        metrics = item["metrics"]
        total = self.fees + self.execution
        _equal(metrics, trades=self.fills, orders=self.orders, frozen=self.frozen)
        _require(item["stats"].get("events", 0) == self.seq, "事件总数不符")
        for key, cents in dict(
            initial=self.initial,
            final_usd=self.nav,
            realized=self.realized,
            cost_usd=total,
            dividend=self.dividends,
            fractional=self.fractional,
            receivable=self.dividends + self.fractional,
            unresolved=self.row["uncertain"],
            unrealized=self.row["unrealized"],
        ).items():
            _require(
                isclose(metrics[key] * 100, cents, abs_tol=1e-5, rel_tol=0),
                f"{key} 汇总不符",
            )
        for key, value in dict(
            max_drawdown=self.drawdown,
            net_return=self.nav / self.initial - 1,
            gross_return=(self.nav + total) / self.initial - 1,
        ).items():
            _require(isclose(metrics[key], value, abs_tol=1e-12), f"{key} 汇总不符")
        costs = item["costs"]
        _require(
            round(sum(costs.values()) * 100) == total
            and round(costs.get("commission", 0) * 100) == self.fees,
            "费用分项汇总不符",
        )
        invalid = []
        if self.volume_breaches:
            invalid.append("成交量超过日终实际成交参与率上限")
        if self.missing_bars:
            invalid.append("缺少可独立核对的成交日行情")
        return dict(
            days=self.index + 1,
            events=self.seq,
            fills=self.fills,
            fees_cents=self.fees,
            execution_cost_cents=self.execution,
            final_nav_cents=self.nav,
            unresolved_cents=self.row["uncertain"],
            zero_recovery_return=(self.nav - self.row["uncertain"]) / self.initial - 1,
            max_drawdown=self.drawdown,
            volume_breaches=self.volume_breaches,
            first_volume_breach=self.first_volume_breach,
            missing_bars=self.missing_bars,
            invalid_reasons=invalid,
        )


def verify_history(days, config, item, ledger):
    """Replay a complete base scenario. Raises ValueError with the first divergence."""
    r = _Replay(config)
    try:
        _require(config["mode"] == "audit" and len(days) > 0, "需要完整审计模式日账")
        _require(len(days) == len(item["nav"]) == len(item["exposure"]), "曲线长度不符")
        for i, (day, row) in enumerate(zip(days, ledger, strict=True)):
            r.index, r.day, r.row = i, day, row
            r.location = f"{day} 日初"
            _require(not i or day > days[i - 1], "交易日期重复或错序")
            _equal(row, day=day)
            r.clock = None
            r.close = _stamp(row["as_of"], day)
            r.used = Counter()
            for j, event in enumerate(row["events"], 1):
                r.location = (
                    f"{day} 事件 {j} {event.get('id', '')} {event.get('status', '')}"
                )
                r.event(event)
            r.location = f"{day} 日终"
            r.day_end(item)
        r.location = "汇总"
        return r.result(item)
    except (
        KeyError,
        ValueError,
        TypeError,
        IndexError,
        ArithmeticError,
        AttributeError,
    ) as exc:
        raise ValueError(f"独立账务复算失败 · {r.location} · {exc}") from exc


def _forecast_dates(report, get):
    """Match all frozen prediction batches to contiguous, non-overlapping folds."""
    days, config = report["days"], report["config"]
    folds = report["folds"]
    if not {"ai", "adaptive", "blend"}.intersection(config["strategies"]):
        _require(not folds and not report["predictions"], "无模型实验包含外部预测")
        return {}
    _require(folds and report["predictions"], "缺少滚动模型证据")
    batches = get(report["predictions"])
    _require(batches["folds"] == folds, "预测与回测的模型版本不符")
    models = {}
    for fold in folds:
        a, b = fold["training"]
        c, d = fold["validation"]
        first, last = fold["test"]
        period = days[len(models) : len(models) + config["test"]]
        _require(
            a
            <= b
            < fold["maturity"]
            < c
            <= d
            < fold["validation_maturity"]
            < first
            <= last
            and period
            and (first, last) == (period[0], period[-1]),
            f"{first} 训练标签未成熟、样本外窗口缺失或重叠",
        )
        published = _stamp(fold["published"], first)
        models.update({day: (fold["id"], published) for day in period})
    _require(len(models) == len(days), "样本外窗口没有完整覆盖交易日")
    scores = sorted((int(k), v) for k, v in batches["scores"].items())
    _require(scores and len(report["counts"]) == len(days), "缺少逐日预测或股票池计数")
    start = scores[0][0]
    for (index, (key, mu, prob)), i in zip(
        scores, range(0, len(days), config["step"]), strict=True
    ):
        day = days[i]
        _require(
            index == start + i
            and key == models[day][0]
            and len(mu) == len(prob) == report["counts"][i]
            and all(isfinite(v) for v in mu)
            and all(0 <= p <= 1 for p in prob),
            f"{day} 预测版本、样本或概率不符",
        )
    return models


def _journal(name, item, models, get):
    for seal in item["ledger"]:
        for row in get(seal):
            day = row["day"]
            if day in models:
                model, published = models[day]
                _require(
                    published < _stamp(row["as_of"], day), f"{day} 模型发布晚于决策"
                )
            for event in row["events"]:
                if event.get("id"):
                    _require(event["id"].startswith(name + "-"), f"{day} 账户委托串用")
                if event.get("model"):
                    _require(
                        day in models and event["model"] == models[day][0],
                        f"{day} 成交策略使用了其他模型",
                    )
            yield row


def verify_report(report, get):
    """Read each content-addressed evidence object via the caller's verified reader.

    Checks arithmetic and time consistency of the sealed experiment. It cannot
    attest vendor history, operating costs, or future performance.
    """
    try:
        days, config, rows = report["days"], report["config"], report["strategies"]
        _require(
            days and report["actual"] == [days[0], days[-1]], "实际日期与逐日记录不符"
        )
        _require(report["backtest_id"] == report["experiment_id"], "实验编号不一致")
        _require(config["mode"] == "audit", "快速研究模式没有完整的审计日账")
        _require(
            rows
            and len(rows) == len(config["strategies"])
            and set(rows) == set(config["strategies"]),
            "实验策略缺失或重复",
        )
        models = _forecast_dates(report, get)
        results = {}
        for name, item in rows.items():
            _require(
                set(item["stress"]) == set(config["stress"]), f"{name} 压力情景缺失"
            )
            try:
                results[name] = verify_history(
                    days, config, item, _journal(name, item, models, get)
                )
            except ValueError as exc:
                raise ValueError(f"{name} · {exc}") from exc
        return dict(
            backtest_id=report["backtest_id"],
            dataset=report["plan"]["dataset"],
            actual=report["actual"],
            days=len(days),
            folds=len(report["folds"]),
            strategies=results,
            events=sum(r["events"] for r in results.values()),
            fills=sum(r["fills"] for r in results.values()),
            volume_breaches=sum(r["volume_breaches"] for r in results.values()),
            invalid_strategies=[k for k, v in results.items() if v["invalid_reasons"]],
            frozen_strategies=[k for k, v in rows.items() if v["metrics"]["frozen"]],
            unresolved_strategies=[
                k for k, v in rows.items() if v["metrics"]["unresolved"]
            ],
            paper_allowed=False,
        )
    except (KeyError, TypeError, IndexError, ArithmeticError, AttributeError) as exc:
        raise ValueError(f"历史审计报告字段无效 · {exc}") from exc
