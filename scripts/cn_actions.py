"""Collect implemented distributions by ex-date and the actual 510300 research benchmark."""

import time, re
import pandas as pd
import requests
import cn_open as base


def refresh():
    base.calendar()
    folder = base.root / "actions"
    folder.mkdir(exist_ok=True)
    for year in range(2015, int(base.latest[:4]) + 1):
        dest = folder / f"{year}.parquet"
        if dest.exists() and year < int(base.latest[:4]) - 1:
            continue
        records = []
        for page in range(1, 40):
            for attempt in range(3):
                try:
                    time.sleep(0.45 + attempt)
                    r = requests.get(
                        "https://datacenter-web.eastmoney.com/api/data/v1/get",
                        params=dict(
                            reportName="RPT_SHAREBONUS_DET",
                            columns="SECURITY_CODE,BONUS_RATIO,IT_RATIO,PRETAX_BONUS_RMB,EX_DIVIDEND_DATE,NOTICE_DATE,ASSIGN_PROGRESS",
                            pageSize=500,
                            pageNumber=page,
                            source="WEB",
                            client="WEB",
                            filter=f"(EX_DIVIDEND_DATE>='{year}-01-01')(EX_DIVIDEND_DATE<'{year + 1}-01-01')",
                            sortColumns="EX_DIVIDEND_DATE,SECURITY_CODE",
                            sortTypes="1,1",
                        ),
                        timeout=18,
                    )
                    r.raise_for_status()
                    data = r.json()["result"]
                    if not data:
                        raise ValueError(r.text[:90])
                    break
                except (ValueError, KeyError, requests.RequestException):
                    if attempt == 2:
                        raise
            records.extend(data["data"])
            if page >= data["pages"]:
                break
        df = pd.DataFrame(records)
        if len(df) != data["count"]:
            raise ValueError(("actions", year, len(df)))
        df = df[df.ASSIGN_PROGRESS == "实施分配"]
        dup = df.duplicated(["SECURITY_CODE", "EX_DIVIDEND_DATE"], keep=False)
        if dup.any():
            print(
                "ambiguous distributions, exclude affected stocks",
                year,
                int(dup.sum()),
                flush=True,
            )
        print(year, len(df), flush=True)
        df.to_parquet(dest.with_suffix(".tmp"), index=False)
        dest.with_suffix(".tmp").replace(dest)


def benchmark():
    r = requests.get(
        "https://q.stock.sohu.com/hisHq",
        params=dict(
            code="cn_510300",
            start=20150101,
            end=20260303,
            stat=0,
            order="D",
            period="d",
            rt="json",
        ),
        timeout=30,
    )
    r.raise_for_status()
    raw = r.json()[0]
    if raw["code"] != "cn_510300":
        raise ValueError("benchmark mismatch")
    frame = pd.DataFrame(
        [
            (q[0], *map(float, [q[1], q[2], q[5], q[6]]), float(q[7]) * 100)
            for q in raw["hq"]
        ],
        columns="day open close low high volume".split(),
    )
    r = requests.get(
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
        params=dict(symbol="sh510300", scale=240, ma="no", datalen=3000),
        timeout=22,
    )
    r.raise_for_status()
    extra = pd.DataFrame(r.json())
    for key in ("open", "close", "low", "high", "volume"):
        extra[key] = pd.to_numeric(extra[key])
    overlap = frame.merge(extra, on="day")
    # Older secondary quotes are rounded to two decimals. Use the full precision series throughout.
    precise = overlap.loc[overlap.day >= "2020-05-14"]
    if len(precise) < 1300 or (precise.close_x - precise.close_y).abs().max() > 0.0006:
        raise ValueError("benchmark overlap")
    frame = extra.loc[(extra.day >= "2015-01-01") & (extra.day <= "2026-03-03")].copy()
    r = requests.get("https://fundf10.eastmoney.com/fhsp_510300.html", timeout=20)
    r.raise_for_status()
    text = re.sub("<[^>]+>", " ", r.content.decode("utf8"))
    amounts = re.findall(
        r"(\d{4}-\d\d-\d\d)\s+每10份派现金([0-9.]+)元\s+(\d{4}-\d\d-\d\d)", text
    )
    if len(amounts) < 10:
        raise ValueError("missing ETF distributions")
    frame["dividend"] = frame.day.map(
        {d: float(v) / 10 for d, v, pay in amounts}
    ).fillna(0)
    frame["pay_date"] = frame.day.map({d: pay for d, v, pay in amounts})
    print("510300", len(frame), frame.dividend.gt(0).sum(), flush=True)
    frame.to_parquet(base.root / "510300.parquet", index=False)


if __name__ == "__main__":
    benchmark()
    refresh()
