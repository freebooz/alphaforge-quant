"""Backfill missing CSI 300 sessions; check overlapping closes before combining."""

import pandas as pd
import requests
from cn_open import root, sha, publish_archive


def build():
    path = next(root.glob("80a12f3160b8*.parquet"))
    original = pd.read_parquet(path)
    old = original[original.index_code == "000300"].set_index("date").sort_index()
    response = requests.get(
        "https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode=000300&startDate=20190101&endDate=20210630",
        timeout=20,
    )
    response.raise_for_status()
    data = pd.DataFrame(response.json()["data"])
    if set(data.indexCode) != {"000300"}:
        raise ValueError("unexpected benchmark")
    data["date"] = pd.to_datetime(data.tradeDate, format="%Y%m%d")
    series = (
        data.loc[data.tradingVol > 0]
        .set_index("date")
        .rename(columns={"tradingVol": "volume", "tradingValue": "amount"})[
            ["open", "high", "low", "close", "volume", "amount"]
        ]
        .sort_index()
    )
    series["amount"] *= 100000000
    overlap = series.index.intersection(old.index)
    error = (series.loc[overlap, "close"] - old.loc[overlap, "close"]).abs().max()
    print("overlap", len(overlap), "max close error", error)
    if (
        len(overlap) < 20
        or error > 0.02
        or series.index.has_duplicates
        or not (
            (series.low > 0)
            & (series.low <= series.close)
            & (series.close <= series.high)
            & (series.volume > 0)
        ).all()
    ):
        raise ValueError("price mismatch")
    extra = series.loc[series.index < old.index.min()].reset_index()
    extra["index_code"] = "000300"
    target = root / "benchmark.parquet"
    pd.concat([original, extra], ignore_index=True).to_parquet(target, index=False)
    print("added", len(extra), sha(target))
    return target


if __name__ == "__main__":
    target = build()
    publish_archive(target, sha(target), "index_daily")
