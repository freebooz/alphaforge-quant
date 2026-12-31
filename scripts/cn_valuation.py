"""Incremental end-of-day valuation inputs for the public CN research archive."""

import time
import requests
import pandas as pd
import cn_open as base

folder = base.root / "valuation-days"


def collect(day):
    folder.mkdir(exist_ok=True)
    path = folder / (day + ".parquet")
    if path.exists():
        return
    data = []
    for page in range(1, 25):
        for attempt in range(3):
            try:
                time.sleep(0.4 + attempt)
                res = requests.get(
                    "https://datacenter-web.eastmoney.com/api/data/v1/get",
                    params=dict(
                        reportName="RPT_VALUEANALYSIS_DET",
                        columns="ALL",
                        filter=f"(TRADE_DATE='{day}')",
                        pageSize=500,
                        pageNumber=page,
                        sortColumns="SECURITY_CODE",
                        sortTypes=1,
                        source="WEB",
                        client="WEB",
                    ),
                    timeout=20,
                )
                res.raise_for_status()
                block = res.json()["result"]
                if not block or not block["data"]:
                    raise ValueError("valuation unavailable " + day)
                break
            except (requests.RequestException, ValueError, KeyError):
                if attempt == 2:
                    raise
        data.extend(block["data"])
        if page >= block["pages"]:
            break
    frame = pd.DataFrame(data)
    if (
        len(frame) != block["count"]
        or len(frame) < 5300
        or frame.SECURITY_CODE.duplicated().any()
        or set(frame.TRADE_DATE.str[:10]) != {day}
    ):
        raise ValueError("incomplete valuation " + day)
    frame = frame[
        frame.SECURITY_CODE.str.fullmatch(r"(?:60[0135]|688|00[0123]|30[012]|920)\d{3}")
    ]
    print(day, len(frame), flush=True)
    frame.to_parquet(path.with_suffix(".tmp"), index=False)
    path.with_suffix(".tmp").replace(path)


def refresh():
    for day in base.calendar().day:
        if day > "2026-12-28":
            collect(day)


if __name__ == "__main__":
    refresh()
