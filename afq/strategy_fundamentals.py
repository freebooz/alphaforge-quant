"""As-of quarterly facts. A late import never changes an earlier decision."""

from datetime import date
import json
import math

from . import center_rights, jobs

FIELDS = ("revenue", "netIncome", "operatingIncome", "eps")


def ratios(reports, day, price):
    # Require consecutive quarters, common currency and comparable fiscal periods.
    if len(reports) < 5 or price <= 0:
        return {}
    periods = sorted(reports)[-5:]
    if not 0 <= (day - periods[-1]).days <= 180 or not all(
        65 <= (b - a).days <= 115 for a, b in zip(periods, periods[1:])
    ):
        return {}
    rows = [reports[p] for p in periods]
    if any(
        r.get("reportedCurrency") != "USD"
        or r.get("period") not in ("Q1", "Q2", "Q3", "Q4")
        or any(
            type(r.get(k)) not in (float, int) or not math.isfinite(r[k])
            for k in FIELDS
        )
        or r["revenue"] <= 0
        for r in rows
    ):
        return {}
    if [r["period"] for r in rows[1:]] != [
        "Q" + str(int(r["period"][1]) % 4 + 1) for r in rows[:-1]
    ]:
        return {}
    a, z = rows[0], rows[-1]
    return dict(
        revenue_growth=z["revenue"] / a["revenue"] - 1,
        income_growth=(z["netIncome"] - a["netIncome"]) / a["revenue"],
        op_margin=sum(r["operatingIncome"] for r in rows[1:])
        / sum(r["revenue"] for r in rows[1:]),
        earnings_yield=sum(r["eps"] for r in rows[1:]) / price,
        profitable_quarters=sum(int(r["netIncome"] > 0) for r in rows[1:]),
    )


def observations(symbols, clocks, panel, *extra_uses):
    from . import center_governance, lake
    from .model_events import _time
    import pyarrow.parquet as pq

    try:
        center_rights.require(
            ["fmp"], "factor", "training", "backtest", "validation", *extra_uses
        )
    except ValueError:
        return {}
    batches = {}
    with jobs.connect() as db:
        for row in jobs.sql(
            db,
            """SELECT p.*,r.checked,r.result FROM center_parts p JOIN center_reviews r ON p.id=r.part_id
                WHERE p.provider='fmp' AND p.stream LIKE 'income/%' ORDER BY p.revision,p.id""",
        ):
            symbol = row["stream"].split("/", 1)[1]
            if symbol not in symbols:
                continue
            m = json.loads(row["manifest"])
            reviewed = json.loads(row["result"])
            if (
                not reviewed.get("verified")
                or reviewed.get("asset") != "fundamentals"
                or m.get("op") != "income"
                or set(m.get("files", {})) != {"data"}
                or not 0 < row["rows_n"] <= 100
                or not all(
                    m.get(k) == row[k]
                    for k in (
                        "provider",
                        "received",
                        "committed",
                        "id",
                        "sha",
                        "stream",
                        "revision",
                    )
                )
                or any(
                    m.get(k)
                    for k in (
                        "contaminated",
                        "leakage",
                        "rejected",
                        "incomplete_page",
                        "unresolved_conflicts",
                    )
                )
                or not center_governance.integrity(m)
            ):
                continue
            received, committed, checked = map(
                _time, (row["received"], row["committed"], row["checked"])
            )
            if not received <= committed <= checked <= _time(clocks[-1]):
                continue
            table = pq.read_table(
                lake.partfile(jobs.data_root() / "center", m), use_threads=False
            )
            if table.num_rows != row["rows_n"]:
                continue
            reports = {}
            try:
                for fact in table.to_pylist():
                    filed = _time(fact["acceptedDate"])
                    period = date.fromisoformat(str(fact["date"])[:10])
                    if (
                        fact["symbol"] != symbol
                        or not period <= filed.date()
                        or filed > received
                        or period in reports
                    ):
                        raise ValueError("不可核验的财报")
                    reports[period] = fact
            except (KeyError, ValueError, TypeError):
                continue
            batches.setdefault(symbol, []).append(
                (checked, m["revision"], reports, m["sha"])
            )
    output = {}
    for symbol, editions in batches.items():
        j = symbols.index(symbol)
        for i, stamp in enumerate(clocks):
            at = _time(stamp)
            active = max(
                (b for b in editions if b[0] <= at), key=lambda b: b[1], default=None
            )
            if not active:
                continue
            checked, _, reports, sha = active
            v = ratios(reports, at.date(), panel["close"].iat[i, j])
            if not v:
                continue
            # Avoid per-share comparisons across a split with an unknown restatement basis.
            if (
                panel["split"].iloc[: i + 1, j].loc[str(sorted(reports)[-4]) :] != 1
            ).any():
                v.pop("earnings_yield")
            latest = reports[max(reports)]
            outstanding = latest.get(
                "commonStockSharesOutstanding", latest.get("sharesOutstanding")
            )
            if (
                type(outstanding) in (int, float)
                and math.isfinite(outstanding)
                and outstanding > 0
                and not (
                    panel["split"].iloc[: i + 1, j].loc[str(max(reports)) :] != 1
                ).any()
            ):
                v["market_cap"] = float(outstanding * panel["close"].iat[i, j])
            output[i, j] = (
                v,
                {
                    "sha": sha,
                    "available": checked.isoformat(),
                    "period": max(reports).isoformat(),
                },
            )
    return output
