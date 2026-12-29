"""Reconstruct integer NAV and missed opportunities from frozen, dated evidence only."""

from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP
import math
import numpy as np

from .data import digest
from .strategy_rules import encode


def identity(snapshot, rule, day, symbol):
    return digest(encode([snapshot, rule, day, symbol]).encode())[:24]


def verify(records, capital, fee, bps, cards, snapshot):
    """Independent of the ledger, router and risk-sizing implementation."""
    models = {c["id"]: c for c in cards}
    if not records or len(models) != len(cards):
        raise ValueError("复核记录为空或模型标识重复")
    seen = set()
    quantities = Counter()
    prior = {}
    previous = ""
    cash = capital
    dividends = fees = impact = signals = 0
    for d in records:
        card = models[d["model"]]
        if (
            d["day"] <= previous
            or not card["mature"]
            < card["decisions"][0]
            <= d["day"]
            <= card["decisions"][1]
            or d["expiry"]
            and d["expiry"] <= d["time"]
        ):
            raise ValueError("训练或决策时间越界")
        by = {r["symbol"]: r for r in d["rows"]}
        if len(by) != len(d["rows"]) or prior and by.keys() != prior.keys():
            raise ValueError("证券轴重复或变化")
        for s, r in by.items():
            if r["opportunity_id"] != identity(snapshot, d["rule"], d["day"], s):
                raise ValueError("机会与快照身份不一致")
            if type(r["split"]) is not int or r["split"] < 1:
                raise ValueError("无法核对拆股比例")
            quantities[s] *= r["split"]
            dividends += round(quantities[s] * r["dividend_cents"])
            if r["quantity"] > 0:
                if not r["eligible"] or not r["hits"] or r["reason"] != "风控通过":
                    raise ValueError("无有效入场凭据")
                signals += 1
        used = Counter()
        slots = set()
        for f in d["fills"]:
            if not f.get("quantity"):
                continue
            s = f["symbol"]
            slot = (s, bool(f.get("barrier")))
            if s not in prior or slot in slots or (s, True) in slots:
                raise ValueError("缺少前日委托或成交时序异常")
            slots.add(slot)
            r = by[s]
            p = prior[s]
            q = f["quantity"]
            if (
                f["id"] in seen
                or f["day"] != d["day"]
                or f["decision"] != previous
                or f["version"] != d["rule"]
                or q < -quantities[s]
            ):
                raise ValueError("重复成交或执行窗口不符")
            seen.add(f["id"])
            used[s] += abs(q)
            if (
                used[s] > p["capacity"] * r["split"]
                or q > 0
                and q > p["quantity"] * r["split"]
            ):
                raise ValueError("超出委托或容量")
            ref = f["reference_cents"]
            if f.get("barrier"):
                # Independently infer the first possible price. A gap takes
                # precedence, then the downside trigger on ambiguous bars.
                lo, op, hi = r["low_price"], r["opening"], r["high"]
                floor, take = f["floor"], f["take"] or math.inf
                gap = op <= floor or op >= take
                expected = op if gap else floor if lo <= floor else take
                if (
                    q >= 0
                    or not 0 < floor < take
                    or not 0 < lo <= op <= hi
                    or not lo <= ref <= hi
                    or ref != expected
                    or f.get("ambiguous") != (not gap and lo <= floor and hi >= take)
                ):
                    raise ValueError("日内保护价格不可核验")
            elif ref != r["opening"]:
                raise ValueError("开盘价无法匹配")
            slip = (ref * bps + 9999) // 10000
            if (
                f["price_cents"] != ref + (slip if q > 0 else -slip)
                or f["fee_cents"] != fee
                or f["impact_cents"] != abs(q) * slip
                or sum(a["shares"] for a in f["allocations"].values()) != q
                or sum(a["fee"] for a in f["allocations"].values()) != fee
            ):
                raise ValueError("交易成本或策略分摊不符")
            quantities[s] += q
            cash -= q * f["price_cents"] + fee
            fees += fee
            impact += abs(q) * slip
        if (
            not d["cash"] >= d["unsettled"] >= 0
            or d["cash"] + d["receivable"] != cash + dividends
            or any(
                quantities[s] != r["held"]
                or r["held"] < 0
                or r["target"] != r["held"] + r["quantity"]
                or sum(a["shares"] for a in d["sleeves"].get(s, {}).values())
                != r["held"]
                for s, r in by.items()
            )
        ):
            raise ValueError("现金、持仓或子策略核对失败")
        nav = (
            cash
            + dividends
            + sum(quantities[s] * r["reference"] for s, r in by.items())
        )
        if nav != d["nav"]:
            raise ValueError("独立净值复算失败")
        prior, previous = by, d["day"]
    return dict(
        days=len(records),
        fills=len(seen),
        signals=signals,
        fees=fees,
        impact=impact,
        dividends=dividends,
        final=nav,
    )


def verify_simulation(records, summary, capital):
    """Reconcile the separate paper replay from its fills and ex-date entitlements."""
    fills = defaultdict(list)
    ids = set()
    for f in summary["executions"]:
        if f["execution_id"] in ids or f["submitted"] >= f["market_at"]:
            raise ValueError("模拟成交重复或委托时序异常")
        ids.add(f["execution_id"])
        fills[f["day"]].append(f)
    cash = capital
    cost = 0
    held = Counter()
    curve = []
    for day in records:
        rows = {row["symbol"]: row for row in day["rows"]}
        for s, row in rows.items():
            held[s] *= row["split"]
            # A receivable becomes cash on payment. Count it just once, on ex-date.
            cash += int(
                (Decimal(str(row["dividend_per_share"])) * 100 * held[s]).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
        used = Counter()
        for f in fills.pop(day["day"], ()):
            s, q = f["symbol"], f["quantity"]
            ref = rows[s]["opening"]
            if (
                not q
                or q < -held[s]
                or f["held"] != held[s] + q
                or f["consumed"] != used[s]
                or used[s] + abs(q) > f["capacity"]
                or f["reference"] != ref
                or (f["price"] - ref) * q < 0
                or f["cost"] != f["fee"] + abs(f["price"] - ref) * abs(q)
                or f["cost"]
                != sum(f[k] for k in ("fee", "slippage", "impact", "spread"))
            ):
                raise ValueError("模拟成交价格、容量或成本不符")
            cash -= q * f["price"] + f["fee"]
            cost += f["cost"]
            held[s] += q
            used[s] += abs(q)
        curve.append(cash + sum(held[s] * row["reference"] for s, row in rows.items()))
    if (
        not curve
        or fills
        or summary["mode"] != "replay"
        or summary["forward_days"] != 0
        or summary["days"] != len(records)
        or summary["fills"] != len(ids)
        or curve != summary["daily_nav"]
        or curve[-1] != summary["nav_cents"]
        or not math.isclose(curve[-1] / capital - 1, summary["net"], abs_tol=1e-12)
        or cost != summary["cost_cents"]
    ):
        raise ValueError("模拟账户逐日独立复算不符")


def opportunities(records, h):
    """A hypothetical one-share D+1 open to D+h mark, including splits and dividends.
    Never used to form a decision. No tradability, cost, or execution is inferred.
    """
    rows = [{r["symbol"]: r for r in d["rows"]} for d in records]
    groups = defaultdict(list)
    for i, d in enumerate(records):
        outcomes = {}
        next_fills = records[i + 1]["fills"] if i + 1 < len(records) else []
        for symbol, r in rows[i].items():
            matches = [f for f in next_fills if f["symbol"] == symbol]
            status = (
                "区间结束"
                if i + 1 == len(rows)
                else "保护退出"
                if any(f.get("barrier") and f.get("quantity") for f in matches)
                else "已成交"
                if any(f.get("quantity") for f in matches)
                else "执行拒绝"
                if matches
                else "持有"
                if r["held"]
                else "风险或资金限制"
                if r["score"] is not None
                and r["reason"] not in {"等待调仓窗口", "预期净收益不足"}
                else "主动观望"
                if r["eligible"]
                else "资格不足"
            )
            item = dict(
                status=status,
                receipts=[f.get("id") for f in matches if f.get("id")],
                mature=None,
                hypothetical=None,
                delayed=None,
            )
            if i + h < len(records) and r["eligible"]:
                end = i + h
                item["mature"] = records[end]["day"]
                for key, first in (("hypothetical", i + 1), ("delayed", i + 2)):
                    if first > end:
                        continue
                    shares = 1
                    dividends = 0.0
                    for k in range(first + 1, end + 1):
                        x = rows[k][symbol]
                        shares *= x["split"]
                        dividends += shares * x["dividend_cents"]
                    item[key] = (
                        shares * rows[end][symbol]["reference"] + dividends
                    ) / rows[first][symbol]["opening"] - 1
                groups[status].append(item["hypothetical"])
            outcomes[symbol] = item
        d["review"] = outcomes
    return {
        k: dict(
            samples=len(v),
            gross=sum(v) / len(v),
            positive=sum(x > 0 for x in v) / len(v),
        )
        for k, v in groups.items()
    }


def diagnostics(book, benchmark):
    nav = np.array(book["nav"], float)
    ret = np.diff(nav) / nav[:-1]
    active = ret - benchmark
    beta = (
        float(np.cov(ret, benchmark)[0, 1] / np.var(benchmark, ddof=1))
        if benchmark.std() > 0
        else None
    )
    excess = float(np.prod(1 + ret) - np.prod(1 + benchmark))
    monitoring = {}
    for days in (20, 60, 120, 250):
        if days > len(ret):
            continue
        x = ret[-days:]
        curve = np.r_[1.0, (1 + x).cumprod()]
        monitoring[str(days)] = dict(
            net=float(curve[-1] - 1),
            drawdown=float((1 - curve / np.maximum.accumulate(curve)).max()),
            excess=float(curve[-1] - np.prod(1 + benchmark[-days:])),
            sharpe=float(x.mean() / x.std() * math.sqrt(252)) if x.std() > 0 else None,
        )
    return dict(
        monitoring=monitoring,
        spy_excess=excess,
        beta=beta,
        alpha=float((ret.mean() - beta * benchmark.mean()) * 252)
        if beta is not None
        else None,
        information_ratio=float(active.mean() / active.std() * math.sqrt(252))
        if active.std() > 0
        else None,
        positive_months=sum(x > 0 for x in book["monthly"].values())
        / len(book["monthly"]),
    )
