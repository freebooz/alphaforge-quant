"""Backfill dated CN references. Monthly snapshots become visible at month end only."""

import csv
import json
import re
import calendar
import time
from datetime import date
from concurrent.futures import ThreadPoolExecutor
import requests
import cn_open as base
from cn_bj import financials

root = base.root


def monthly(key):
    code, n, y, m = key
    day = date(y, m, calendar.monthrange(y, m)[1]).isoformat()
    # The monthly mirror repeats stale membership after these rebalance windows.
    if (
        day
        >= {"000300": "2026-04-30", "000905": "2024-06-01", "000852": "2026-06-01"}[
            code
        ]
    ):
        return []
    if day > base.latest:
        return []
    url = (
        f"https://yfiua.github.io/index-constituents/{y}/{m:02}/constituents-csi{n}.csv"
    )
    cache = root / f"{code}-{day}.csv"
    if not cache.exists():
        r = requests.get(url, timeout=18)
        r.raise_for_status()
        content = r.content
    else:
        content = cache.read_bytes()
    rows = []
    for item in csv.DictReader(content.decode("utf-8-sig").splitlines()):
        match = re.fullmatch(r"([0-9]{6})(?:\.(?:SH|SS|SZ|BJ))?", item["Symbol"])
        if not match:
            raise ValueError(item["Symbol"])
        rows.append(
            (
                "index",
                match[1],
                day,
                code,
                json.dumps(dict(name=item["Name"], period="monthly", url=url)),
                "yfiua",
            )
        )
    if len(rows) != n or len(set(r[1] for r in rows)) != n:
        raise ValueError(len(rows))
    cache.write_bytes(content)
    return rows


def archive():
    keys = [
        (code, n, y, m)
        for code, n, start in [
            ("000300", 300, 202307),
            ("000905", 500, 202402),
            ("000852", 1000, 202504),
        ]
        for y in range(2023, 2027)
        for m in range(1, 13)
        if y * 100 + m >= start
    ]
    with (
        ThreadPoolExecutor(4) as pool,
        (root / "monthly.csv").open("w", encoding="utf8", newline="") as f,
    ):
        for k, job in [(k, pool.submit(monthly, k)) for k in keys]:
            try:
                csv.writer(f).writerows(job.result())
            except Exception as exc:
                print(k, str(exc)[:80], flush=True)


def reports():
    with (root / "hist-fin.csv").open("w", encoding="utf8", newline="") as f:
        for y in range(2021, 2027):
            rows = financials(
                base.latest,
                [
                    f"(TRADE_MARKET_CODE=\"069001017\")(REPORTDATE>='{y}-01-01')(REPORTDATE<'{y + 1}-01-01')"
                ],
            )
            print(y, len(rows), flush=True)
            csv.writer(f).writerows(rows)
            time.sleep(0.4)


def dated():
    import xlrd

    repo = "shansb/cn-market-data-archive"
    tree = requests.get(
        f"https://api.github.com/repos/{repo}/git/trees/main?recursive=1", timeout=20
    ).json()
    seen = set()
    with (root / "dated.csv").open("w", newline="", encoding="utf8") as stream:
        for entry in tree["tree"]:
            path = entry["path"]
            if not re.search(r"/archive/[0-9]{8}\.xlsx$", path):
                continue
            r = requests.get(
                f"https://raw.githubusercontent.com/{repo}/{tree['sha']}/{path}",
                timeout=20,
            )
            r.raise_for_status()
            sheet = xlrd.open_workbook(file_contents=r.content).sheet_by_index(0)
            rows = []
            for i in range(1, sheet.nrows):
                stamp, code, name, _, symbol, title = sheet.row_values(i)[:6]
                day = date.fromisoformat(stamp).isoformat()
                if not re.fullmatch("[0-9]{6}", symbol) or day > base.latest:
                    raise ValueError(symbol)
                rows.append(
                    (
                        "index",
                        symbol,
                        day,
                        code,
                        json.dumps(dict(name=title, index_name=name)),
                        repo,
                    )
                )
            if (
                len(rows) != {**base.indexes, "000688": 50}[code]
                or len({row[1] for row in rows}) != len(rows)
                or len({row[2:4] for row in rows}) != 1
            ):
                raise ValueError(path)
            if (code, day) not in seen:
                csv.writer(stream).writerows(rows)
                seen.add((code, day))
            print(code, day, flush=True)


if __name__ == "__main__":
    base.calendar()
    archive()
    dated()
    reports()
    for filename in ("monthly.csv", "dated.csv", "hist-fin.csv"):
        base.send(filename, base.REF_LOAD, base.sha(root / filename))
