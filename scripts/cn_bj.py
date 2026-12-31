"""Public company disclosures and Beijing ex-date observations, research only."""

import csv
import json
import math
import re
import time
from datetime import date
from pathlib import Path

import duckdb
import requests

root = Path(".dev/cn-open")


def factors(symbol, latest):
    venue = (
        "bj" if symbol.startswith("920") else ("sh" if symbol.startswith("6") else "sz")
    )
    url = f"https://finance.sina.com.cn/realstock/company/{venue}{symbol}/hfq.js"
    resp = requests.get(url, timeout=12)
    resp.raise_for_status()
    prefix = f"var {venue}{symbol}hfq="
    if not resp.text.startswith(prefix):
        raise ValueError(symbol)
    data, _ = json.JSONDecoder().raw_decode(resp.text[len(prefix) :])
    if int(data["total"]) != len(data["data"]):
        raise ValueError(symbol)
    rows = []
    for item in data["data"]:
        stamp = date.fromisoformat(item["d"]).isoformat()
        value = float(item["f"])
        if stamp <= latest and math.isfinite(value) and value > 0:
            rows.append(
                (
                    "adjustment",
                    symbol,
                    stamp,
                    "back_factor",
                    json.dumps(dict(back_factor=value)),
                    "sina_hfq",
                )
            )
    if len(rows) != len({r[2] for r in rows}):
        raise ValueError(symbol)
    return rows


def financials(latest, conditions=None):
    rows = {}
    for condition in conditions or [
        "(TRADE_MARKET_CODE=\"069001017\")(REPORTDATE>='2025-12-31')",
        "(NOTICE_DATE>'2026-12-04')",
    ]:
        page = 1
        while True:
            resp = requests.get(
                "https://datacenter-web.eastmoney.com/api/data/v1/get",
                params=dict(
                    reportName="RPT_LICO_FN_CPD",
                    columns="ALL",
                    pageSize=500,
                    pageNumber=page,
                    sortColumns="REPORTDATE,SECURITY_CODE",
                    sortTypes="-1,1",
                    filter=condition,
                ),
                timeout=20,
            )
            resp.raise_for_status()
            result = resp.json()["result"]
            if not result:
                break
            for item in result["data"]:
                code = item["SECURITY_CODE"]
                if not re.fullmatch(
                    r"(920|60[0135]|688|00[0123]|30[012])[0-9]{3}", code
                ) or not item.get("NOTICE_DATE"):
                    continue
                stat = date.fromisoformat(item["REPORTDATE"][:10]).isoformat()
                pub = date.fromisoformat(item["NOTICE_DATE"][:10]).isoformat()
                updated = max(pub, (item.get("UPDATE_DATE") or pub)[:10])
                if not stat <= pub <= updated <= latest:
                    continue
                values = dict(
                    stat_date=stat,
                    pub_date=pub,
                    revenue=item["TOTAL_OPERATE_INCOME"],
                    parent_net_profit=item["PARENT_NETPROFIT"],
                    basic_eps=item["BASIC_EPS"],
                    weighted_roe_pct=item["WEIGHTAVG_ROE"],
                )
                if values["revenue"] is None and values["parent_net_profit"] is None:
                    continue
                rows[code, stat, updated] = (
                    "financial",
                    code,
                    updated,
                    stat,
                    json.dumps(values, allow_nan=False),
                    "eastmoney_cpd",
                )
            if page >= result["pages"]:
                break
            page += 1
            time.sleep(0.4)
    return list(rows.values())


def collect(latest):
    codes = duckdb.sql(
        "select distinct symbol from '.dev/cn-open/last.parquet' where venue='XBSE' order by symbol"
    ).fetchall()
    missing = []
    failed = []
    with (root / "bj.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        for n, (code,) in enumerate(codes):
            try:
                rows = factors(code, latest)
                writer.writerows(rows)
                if not rows:
                    missing.append(code)
            except (ValueError, KeyError, requests.RequestException):
                failed.append(code)
            time.sleep(0.25)
            if n % 50 == 0:
                print("BJ", n, len(missing), flush=True)
    print("No verified events", missing, flush=True)
    with (root / "disclosures.csv").open("w", newline="", encoding="utf8") as f:
        csv.writer(f).writerows(financials(latest))
    print("Fetch errors", failed, flush=True)
    return failed


if __name__ == "__main__":
    import cn_open

    cn_open.calendar()
    collect(cn_open.latest)


def recent(latest):
    expected = set()
    page = 1
    while True:
        r = requests.get(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            params=dict(
                reportName="RPT_SHAREBONUS_DET",
                columns="SECURITY_CODE,EX_DIVIDEND_DATE",
                sortColumns="EX_DIVIDEND_DATE,SECURITY_CODE",
                sortTypes="1,1",
                pageSize=500,
                pageNumber=page,
                filter=f"(EX_DIVIDEND_DATE>'2026-11-27')(EX_DIVIDEND_DATE<='{latest}')",
            ),
            timeout=20,
        )
        r.raise_for_status()
        data = r.json()["result"]
        for item in data["data"]:
            symbol = item["SECURITY_CODE"]
            if re.fullmatch(r"(60[0135]|688|00[0123]|30[012])[0-9]{3}", symbol):
                expected.add((symbol, item["EX_DIVIDEND_DATE"][:10]))
        if page >= data["pages"]:
            break
        page += 1
    found = set()
    with (root / "recent.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        for code in sorted({s for s, _ in expected}):
            try:
                for row in factors(code, latest):
                    if (code, row[2]) in expected:
                        writer.writerow(row)
                        found.add((code, row[2]))
            except (ValueError, KeyError, requests.RequestException):
                pass
            time.sleep(0.3)
    print(
        "Ex-dates matched", len(found), "missing", sorted(expected - found), flush=True
    )
    return expected - found


def gaps(latest):
    codes = {
        r[0]
        for r in duckdb.sql(
            "select distinct symbol from '.dev/cn-open/last.parquet'"
        ).fetchall()
    }
    financial = set()
    adjusted = set()
    for path in ("refs.csv", "bj.csv", "recent.csv", "disclosures.csv"):
        with (root / path).open(encoding="utf8") as stream:
            for kind, s, *_ in csv.reader(stream):
                (financial if kind == "financial" else adjusted).add(s)
    missing = sorted(codes - financial)
    filters = [
        "(SECURITY_CODE in ("
        + ",".join('"' + s + '"' for s in missing[i : i + 20])
        + "))"
        for i in range(0, len(missing), 20)
    ]
    with (root / "gaps.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        if filters:
            rows = financials(latest, filters)
            writer.writerows(rows)
            financial.update(r[1] for r in rows)
        for symbol in sorted(codes - financial):
            rows = income(symbol, latest)
            if rows:
                writer.writerows(rows)
                financial.add(symbol)
            time.sleep(0.3)
        for symbol in sorted(codes - adjusted):
            rows = factors(symbol, latest)
            if rows:
                writer.writerows(rows)
                adjusted.add(symbol)
            time.sleep(0.3)
    print(
        "Missing financials",
        sorted(codes - financial),
        "Missing adjustments",
        sorted(codes - adjusted),
        flush=True,
    )


def income(symbol, latest):
    venue = (
        "bj" if symbol.startswith("920") else ("sh" if symbol.startswith("6") else "sz")
    )
    response = requests.get(
        "https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022",
        params=dict(paperCode=venue + symbol, source="lrb", type="0", page=1, num=12),
        timeout=15,
    )
    response.raise_for_status()
    data = response.json()["result"]
    if data["status"]["code"] != 0:
        raise ValueError(symbol)
    rows = []
    for stamp, item in data["data"]["report_list"].items():
        if item["rCurrency"] != "CNY" or not item.get("publish_date"):
            continue
        stat = date.fromisoformat(stamp).isoformat()
        pub = date.fromisoformat(item["publish_date"]).isoformat()
        if not stat <= pub <= latest:
            continue
        raw = {r["item_field"]: r["item_value"] for r in item["data"]}
        fields = {
            "revenue": "BIZTOTINCO",
            "net_profit": "NETPROFIT",
            "parent_net_profit": "PARENETP",
            "basic_eps": "BASICEPS",
        }
        values = {
            k: float(raw[key]) for k, key in fields.items() if raw.get(key) is not None
        }
        if "net_profit" not in values:
            continue
        rows.append(
            (
                "financial",
                symbol,
                pub,
                stat,
                json.dumps(
                    dict(stat_date=stat, pub_date=pub, **values), allow_nan=False
                ),
                "sina_lrb",
            )
        )
    return rows
