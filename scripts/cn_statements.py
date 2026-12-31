"""Incremental quarterly CN accounting observations for local research."""

import time
import json
import re
import csv
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import pandas as pd
import requests
import cn_open as base

folder = base.root / "statements"
fields = {
    "BALANCE": "TOTAL_ASSETS FIXED_ASSET MONETARYFUNDS ACCOUNTS_RECE INVENTORY TOTAL_LIABILITIES ACCOUNTS_PAYABLE ADVANCE_RECEIVABLES TOTAL_EQUITY CURRENT_RATIO DEBT_ASSET_RATIO",
    "INCOME": "PARENT_NETPROFIT TOTAL_OPERATE_INCOME TOTAL_OPERATE_COST OPERATE_COST SALE_EXPENSE MANAGE_EXPENSE FINANCE_EXPENSE OPERATE_PROFIT TOTAL_PROFIT INCOME_TAX OPERATE_TAX_ADD",
    "CASHFLOW": "NETCASH_OPERATE NETCASH_INVEST CONSTRUCT_LONG_ASSET NETCASH_FINANCE END_CCE",
}

fields.update(
    GBALANCE="TOTAL_CURRENT_ASSETS TOTAL_CURRENT_LIAB DEFER_TAX_ASSET LONG_RECE STAFF_SALARY_PAYABLE",
    GINCOME="FE_INTEREST_EXPENSE INTEREST_EXPENSE DEDUCT_PARENT_NETPROFIT BASIC_EPS",
    GCASHFLOW="FA_IR_DEPR IA_AMORTIZE LPE_AMORTIZE",
)


def quarter(pair):
    day, statement = pair
    path = folder / f"{day}-{statement}.csv"
    if path.exists() and (date.today() - date.fromisoformat(day)).days > 200:
        return path
    records = {}
    extra = statement.startswith("G")
    prefix = "RPT_F10_FINANCE_" if extra else "RPT_DMSK_FN_"
    condition = '(SECURITY_TYPE_CODE="058001001")' if extra else ""
    columns = (
        "SECURITY_CODE,NOTICE_DATE,UPDATE_DATE,REPORT_DATE,"
        + fields[statement].replace(" ", ",")
        if extra
        else "ALL"
    )
    for page in range(1, 30):
        for attempt in range(3):
            try:
                time.sleep(0.25)
                resp = requests.get(
                    "https://datacenter-web.eastmoney.com/api/data/v1/get",
                    params=dict(
                        reportName=prefix + statement,
                        columns=columns,
                        pageSize=500,
                        pageNumber=page,
                        sortColumns="SECURITY_CODE",
                        sortTypes="1",
                        filter=condition + f"(REPORT_DATE='{day}')",
                    ),
                    timeout=25,
                )
                resp.raise_for_status()
                result = resp.json()["result"]
                if not result:
                    raise ValueError(day)
                break
            except (requests.RequestException, ValueError, KeyError):
                if attempt == 2:
                    raise
                time.sleep(4)
        for r in result["data"]:
            s = r["SECURITY_CODE"]
            if (
                not re.fullmatch("(60[0135]|688|00[0123]|30[012]|920)[0-9]{3}", s)
                or not r["NOTICE_DATE"]
            ):
                continue
            pub = date.fromisoformat(r["NOTICE_DATE"][:10]).isoformat()
            pub = max(pub, (r.get("UPDATE_DATE") or "")[:10])
            if not day <= pub <= base.latest or r["REPORT_DATE"][:10] != day:
                continue
            payload = {
                k: float(r[k])
                for k in fields[statement].split()
                if r.get(k) is not None and math.isfinite(float(r[k]))
            }
            if statement == "GINCOME":
                payload.pop("BASIC_EPS", None)
            if payload:
                records[s] = (
                    "financial",
                    s,
                    pub,
                    day,
                    json.dumps(payload),
                    "eastmoney_" + statement.lower(),
                )
        if page >= result["pages"]:
            break
    if len(records) < (100 if extra else 2500) or page < result["pages"]:
        raise ValueError((day, statement, len(records)))
    with path.with_suffix(".tmp").open("w", newline="", encoding="utf8") as f:
        csv.writer(f).writerows(records.values())
    path.with_suffix(".tmp").replace(path)
    print(path.name, len(records), flush=True)
    return path


def refresh(start="2021-03-31"):
    folder.mkdir(exist_ok=True)
    dates = pd.date_range(start, base.latest, freq="QE")
    with ThreadPoolExecutor(3) as pool:
        jobs = [
            pool.submit(quarter, (str(d.date()), key))
            for d in reversed(dates)
            for key in fields
            if key != "GCASHFLOW" or d.month == 12
        ]
        for j in jobs:
            try:
                j.result()
            except Exception as e:
                print("Incomplete", str(e)[:90], flush=True)


def publish():
    for path in sorted(folder.glob("*.csv")):
        base.send(str(path.relative_to(base.root)), base.REF_LOAD, base.sha(path))


if __name__ == "__main__":
    base.calendar()
    refresh()
    publish()
