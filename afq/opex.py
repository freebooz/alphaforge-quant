"""Reviewed monthly incremental USD expenses. Only the local accounting CLI can append."""

from __future__ import annotations

import argparse
import calendar
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path

from . import jobs
from .data import digest, load, utc
from .docproof import label, proof, reviewed

CATEGORIES = ("market_data", "server", "training")
BASIS = "incremental-usd-v1"


def encode(row):
    return json.dumps(row, sort_keys=True, ensure_ascii=False, allow_nan=False)


def entry(base, row):
    reviewed(row)
    category = row["category"]
    month = date.fromisoformat(row["period"] + "-01")
    if (
        month.strftime("%Y-%m") != row["period"]
        or category not in CATEGORIES
        or row["basis"] != BASIS
    ):
        raise ValueError("按月提供行情、服务器及训练的实际增量费用")
    if month >= date.fromisoformat(utc()[:10]).replace(day=1):
        raise ValueError("只能登记已结束的月份")
    amount, allocation = row["settled_usd_cents"], row["allocation_bps"]
    if (
        type(amount) is not int
        or not 0 <= amount <= 10**12
        or type(allocation) is not int
        or not 0 <= allocation <= 10000
    ):
        raise ValueError("美元分或项目分摊基点无效")
    bill, method = proof(base, row["bill"]), proof(base, row["allocation"])
    if bill == method:
        raise ValueError("请分别提供月度账单和分摊依据")
    return dict(
        category=category,
        period=row["period"],
        basis=BASIS,
        statement_id=label(row["statement_id"]),
        bill_sha256=bill,
        allocation_sha256=method,
        settled_usd_cents=amount,
        allocation_bps=allocation,
        project_cents=(amount * allocation + 5000) // 10000,
        reviewer=row["reviewer"],
        prepared_by=row["prepared_by"],
    )


def append(db, path):
    rows = [entry(path.parent, row) for row in load(path)["statements"]]
    if not rows:
        raise ValueError("不得导入空对账单")
    added = 0
    for r in rows:
        body = encode(r)
        sha = digest(body.encode())
        added += jobs.sql(
            db,
            """INSERT INTO operating_statements
        (category,period,statement_id,bill_sha256,digest,recorded_at,body)
        VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
            (
                r["category"],
                r["period"],
                r["statement_id"],
                r["bill_sha256"],
                sha,
                utc(),
                body,
            ),
        ).rowcount
        row = jobs.sql(
            db, "SELECT body FROM operating_statements WHERE digest=?", (sha,)
        ).fetchone()
        if not row or row["body"] != body:
            raise ValueError("账期、账单或凭据已被使用，拒绝重复计费和覆盖")
    return added


def coverage(db, start, end):
    """Prorate partial months by calendar days with additive cent rounding; both endpoints inclusive."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last:
        raise ValueError("费用起止日期错误")
    rows = jobs.sql(
        db,
        """SELECT * FROM operating_statements WHERE period BETWEEN ? AND ?
                ORDER BY period,category""",
        (start[:7], end[:7]),
    ).fetchall()
    costs = {}
    seals = []
    for r in rows:
        item = json.loads(r["body"])
        if (
            digest(r["body"].encode()) != r["digest"]
            or item["basis"] != BASIS
            or any(
                item[k] != r[k]
                for k in ("period", "category", "bill_sha256", "statement_id")
            )
            or item["project_cents"]
            != (item["settled_usd_cents"] * item["allocation_bps"] + 5000) // 10000
        ):
            raise ValueError("运营费用台账校验失败")
        costs[r["period"], r["category"]] = item["project_cents"]
        seals.append(r["digest"])
    amounts = dict.fromkeys(CATEGORIES, 0)
    missing = {k: [] for k in CATEGORIES}
    cursor = first.replace(day=1)
    months = 0
    while cursor <= last:
        period = cursor.strftime("%Y-%m")
        n = calendar.monthrange(cursor.year, cursor.month)[1]
        after = cursor + timedelta(days=n)
        lo = max((first - cursor).days, 0)
        hi = min((last - cursor).days + 1, n)
        for k in CATEGORIES:
            cents = costs.get((period, k))
            if cents is None:
                missing[k].append(period)
                continue
            amounts[k] += (cents * hi + n // 2) // n - (cents * lo + n // 2) // n
        cursor = after
        months += 1
    ready = not any(missing.values())
    return dict(
        basis=BASIS,
        start=start,
        end=end,
        missing=missing,
        verified_months={k: months - len(v) for k, v in missing.items()},
        months=months,
        category_cents={k: None if missing[k] else v for k, v in amounts.items()},
        complete=ready,
        incremental_cents=sum(amounts.values()) if ready else None,
        sha256=digest(encode([BASIS, start, end, seals]).encode()),
    )


def annual(db, stamp):
    first = date.fromisoformat(stamp[:10]).replace(day=1)
    start = first.replace(year=first.year - 1)
    result = coverage(db, start.isoformat(), (first - timedelta(days=1)).isoformat())
    cents = result["incremental_cents"]
    return dict(
        **result, annual_cost_usd=(cents + 99) // 100 if cents is not None else None
    )


def require(db, protocol, audit):
    spec = protocol["trial"]["spec"]
    frozen = spec.get("operating_evidence")
    if not frozen or not frozen["complete"]:
        raise ValueError("冻结前缺少连续十二个已结束月份的三类成本凭据")
    record = coverage(db, frozen["start"], frozen["end"])
    expected = frozen["annual_cost_usd"]
    if (
        not record["complete"]
        or record["sha256"] != frozen["sha256"]
        or (record["incremental_cents"] + 99) // 100 != expected
        or any(
            row.get("annual_cost_usd") != expected for row in (spec, protocol, audit)
        )
        or audit.get("operational_costs_included") is not True
    ):
        raise ValueError("已登记成本与复核台账或压力测试不符")


def compare(data, costs):
    if (
        not data["reconciled"]
        or data["protocol"]["competition"] != "AFQ-12"
        or (data["backtest"]["dates"][0], data["backtest"]["dates"][-1])
        != (costs["start"], costs["end"])
    ):
        raise ValueError("需要同区间、已对账的容量实验")
    result = {}
    total = costs["incremental_cents"]
    for key, case in data["competition"]["robustness"]["capacity"].items():
        capital = int(key) * 100
        a, b = (case["strategies"][k] for k in ("ensemble", "equal"))
        x, y = (int(Decimal(str(r["final_usd"])) * 100) for r in (a, b))
        delta = x - y
        result[key] = dict(
            ensemble_cents=x,
            equal_cents=y,
            before_operations_excess_cents=delta,
            break_even_cents=max(0, delta) if delta > 0 else None,
            after_operations_excess_cents=None if total is None else delta - total,
            after_operations_excess_return=None
            if total is None
            else (delta - total) / capital,
            after_operations_net_return=None
            if total is None
            else (x - capital - total) / capital,
            ensemble_max_drawdown=a["max_drawdown"],
            equal_max_drawdown=b["max_drawdown"],
            frozen=bool(a["frozen"] or b["frozen"]),
            capacity_passed=case["passed"],
            spread_bp=case["spread_bp"],
            impact_bp=case["impact_bp"],
            participation=case["participation"],
        )
    return dict(
        symbols=len(data["protocol"]["axis"]) - 1,
        sessions=len(data["backtest"]["dates"]),
        costs=costs,
        capital_usd=result,
        promotion_allowed=False,
    )


def audit(run):
    report = jobs.sealed_report(run, readonly=True)
    days = report["backtest"]["dates"]
    with jobs.connect() as db:
        costs = coverage(db, days[0], days[-1])
    return compare(report, costs)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--append", type=Path)
    cli.add_argument("--run", action="append", default=[])
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    with jobs.connect() as db:
        if args.append:
            print("added", append(db, args.append))
        summary = annual(db, utc())
    result = dict(trailing=summary, runs={run: audit(run) for run in args.run})
    if args.output:
        with args.output.open("x", encoding="utf8") as f:
            json.dump(result, f, indent=2, sort_keys=True, allow_nan=False)
    print(
        "annual USD",
        summary["annual_cost_usd"],
        "verified months",
        summary["verified_months"],
    )
    for key, val in result["runs"].items():
        print(
            key,
            val["symbols"],
            [s["before_operations_excess_cents"] for s in val["capital_usd"].values()],
        )
