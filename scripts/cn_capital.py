"""Fetch dated share counts and quarterly EPS, never assume today's shares in history."""

import time
import csv
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import requests
import cn_open as base

root = base.root / "capital"


def download(pair):
    year, cap = pair
    file = root / f"{year}-{cap}.csv"
    if file.is_file() and year < date.today().year - 1:
        return
    key = "END_DATE" if cap else "REPORTDATE"
    rows = {}
    for page in range(1, 200):
        for retry in range(3):
            try:
                time.sleep(0.35)
                r = requests.get(
                    "https://datacenter-web.eastmoney.com/api/data/v1/get",
                    params=dict(
                        reportName="RPT_F10_EH_EQUITY" if cap else "RPT_LICO_FN_CPD",
                        columns="SECURITY_CODE,NOTICE_DATE,"
                        + key
                        + (
                            ",TOTAL_SHARES,LISTED_A_SHARES"
                            if cap
                            else ",BASIC_EPS,UPDATE_DATE"
                        ),
                        pageSize=500,
                        pageNumber=page,
                        filter=f"({key}>='{year}-01-01')({key}<'{year + 1}-01-01')",
                        sortColumns=key + ",SECURITY_CODE",
                        sortTypes="1,1",
                    ),
                    timeout=22,
                )
                r.raise_for_status()
                result = r.json()["result"]
                if not result:
                    raise ValueError(r.text[:90])
                break
            except (requests.RequestException, ValueError, KeyError):
                if retry == 2:
                    raise
                time.sleep(3)
        for item in result["data"]:
            s = item["SECURITY_CODE"]
            if (
                not re.fullmatch("(60[0135]|688|00[0123]|30[012]|920)[0-9]{3}", s)
                or not item["NOTICE_DATE"]
            ):
                continue
            stat = item[key][:10]
            pub = max(
                stat, item["NOTICE_DATE"][:10], (item.get("UPDATE_DATE") or "")[:10]
            )
            if pub > base.latest:
                continue
            values = (
                dict(SHARES=item["TOTAL_SHARES"], FLOAT=item["LISTED_A_SHARES"])
                if cap
                else dict(BASIC_EPS=item["BASIC_EPS"])
            )
            if not any(v is not None for v in values.values()):
                continue
            rows[s, stat, pub] = (
                "financial",
                s,
                pub,
                stat,
                json.dumps(values, allow_nan=False),
                "eastmoney_equity" if cap else "eastmoney_eps",
            )
        if page >= result["pages"]:
            break
    if page < result["pages"] or not rows:
        raise ValueError(pair)
    with file.with_suffix(".tmp").open("w", newline="", encoding="utf8") as f:
        csv.writer(f).writerows(rows.values())
    file.with_suffix(".tmp").replace(file)
    print(pair, len(rows), flush=True)


def run(first=2020):
    root.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(3) as pool:
        list(
            pool.map(
                download,
                [
                    (y, c)
                    for y in range(date.today().year, first - 1, -1)
                    for c in (True, False)
                ],
            )
        )


if __name__ == "__main__":
    base.calendar()
    run()
