"""Quarterly industry observations, visible after the corresponding disclosure."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import time, re
import requests
import pandas as pd
from cn_open import root

folder = root / "sectors"


def collect(day):
    path = folder / (day + ".parquet")
    if path.exists() and (pd.Timestamp.today() - pd.Timestamp(day)).days > 150:
        return
    result = {}
    for page in range(1, 25):
        for attempt in range(3):
            try:
                time.sleep(0.45)
                response = requests.get(
                    "https://datacenter-web.eastmoney.com/api/data/v1/get",
                    params=dict(
                        reportName="RPT_DMSK_FN_INCOME",
                        columns="SECURITY_CODE,NOTICE_DATE,REPORT_DATE,INDUSTRY_CODE,INDUSTRY_NAME",
                        pageSize=500,
                        pageNumber=page,
                        sortColumns="SECURITY_CODE",
                        sortTypes="1",
                        filter=f"(REPORT_DATE='{day}')",
                    ),
                    timeout=20,
                )
                response.raise_for_status()
                block = response.json()["result"]
                if not block:
                    raise ValueError(day)
                break
            except (ValueError, requests.RequestException, KeyError):
                if attempt == 2:
                    raise
                time.sleep(2)
        for row in block["data"]:
            s = row["SECURITY_CODE"]
            if (
                not re.fullmatch("(60[0135]|688|00[0123]|30[012]|920)[0-9]{3}", s)
                or not row["NOTICE_DATE"]
                or not row["INDUSTRY_CODE"]
            ):
                continue
            stamp = row["NOTICE_DATE"][:10]
            if day <= stamp <= str(date.today()):
                result[s] = dict(
                    symbol=s,
                    stat=day,
                    pub=stamp,
                    industry=row["INDUSTRY_CODE"],
                    title=row["INDUSTRY_NAME"],
                )
        if page >= block["pages"]:
            break
    if page < block["pages"] or len(result) < 2000:
        raise ValueError((day, len(result)))
    pd.DataFrame(result.values()).to_parquet(path, index=False)
    print(day, len(result), flush=True)


def merge():
    raw = pd.concat([pd.read_parquet(f) for f in folder.glob("*.parquet")])
    raw = raw.sort_values(["symbol", "pub", "stat"]).drop_duplicates(
        ["symbol", "pub"], keep="last"
    )
    raw = raw.loc[
        pd.to_datetime(raw.stat).eq(
            pd.to_datetime(raw.stat).groupby(raw.symbol).cummax()
        )
    ]
    raw.to_parquet(root / "industry.parquet", index=False)


def refresh():
    folder.mkdir(exist_ok=True)
    days = [
        str(d.date())
        for d in pd.date_range("2018-03-31", date.today(), freq="QE")
        if (pd.Timestamp.today() - d).days > 35
    ]
    with ThreadPoolExecutor(3) as pool:
        for job in [pool.submit(collect, d) for d in reversed(days)]:
            try:
                job.result()
            except Exception as exc:
                print("gap", str(exc)[:110], flush=True)
    merge()


if __name__ == "__main__":
    refresh()
