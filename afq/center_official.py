"""Fixed official routes for macro observations and US volume by participant."""

import json
import re
from datetime import date
import numpy as np
import pandas as pd

BLS = {
    "LNS14000000": "percent",
    "CES0000000001": "thousands",
    "CUSR0000SA0": "index",
    "WPU00000000": "index",
}
VOLUME = "https://cdn.cboe.com/resources/us/equities/market-statistics/historical-market-volume/market_history_{}.csv"


def url(key):
    if key.startswith("bls/") and key[4:] in BLS:
        return "https://api.bls.gov/publicAPI/v1/timeseries/data/" + key[4:]
    if (
        re.fullmatch("volume/[0-9]{4}", key)
        and 2009 <= int(key[-4:]) <= date.today().year
    ):
        return VOLUME.format(key[-4:])
    raise ValueError("未登记的官方数据路由")


def bls_series(raw, key):
    from .collector_io import Wait

    if not isinstance(raw, dict) or key[4:] not in BLS:
        raise ValueError("BLS 回执无效")
    if raw.get("status") != "REQUEST_SUCCEEDED":
        # HTTP 200 can still be a quota denial. Do not log the message (may contain a key).
        message = str(raw.get("message", "")).casefold()
        if any(
            s in message
            for s in ("daily threshold", "daily limit", "quota", "too many requests")
        ):
            raise Wait(429, 86400)
        if "registration key" in message:
            raise Wait(403, 86400)
        raise ValueError("BLS 请求被拒绝")
    result = raw.get("Results")
    series = result.get("series") if isinstance(result, dict) else None
    if (
        not isinstance(series, list)
        or len(series) != 1
        or not isinstance(series[0], dict)
        or series[0].get("seriesID") != key[4:]
    ):
        raise ValueError("BLS 序列不符")
    points = series[0].get("data")
    if (
        not isinstance(points, list)
        or not points
        or any(
            not isinstance(p, dict)
            or not all(isinstance(p.get(k), str) for k in ("year", "period", "value"))
            for p in points
        )
    ):
        raise ValueError("BLS 观测字段缺失")
    return points


def macro(path, key):
    raw = json.loads(path.read_bytes())
    if key.startswith("bls/"):
        rows = []
        missing = set()
        for point in bls_series(raw, key):
            month = point["period"]
            if month == "M13":
                continue
            if not re.fullmatch("M(0[1-9]|1[0-2])", month):
                raise ValueError("BLS 月份无效")
            observed = date(int(point["year"]), int(month[1:]), 1)
            if point["value"] == "-":
                if observed in missing:
                    raise ValueError("BLS 缺失月份重复")
                missing.add(observed)
                continue
            rows.append(
                dict(
                    symbol=key[4:],
                    date=observed,
                    value=float(point["value"]),
                    unit=BLS[key[4:]],
                )
            )
    elif key == "bea/gdp":
        rows = []
        for point in raw["BEAAPI"]["Results"]["Data"]:
            if str(point["LineNumber"]) != "1":
                continue
            period = point["TimePeriod"]
            if not re.fullmatch(r"[0-9]{4}Q[1-4]", period):
                raise ValueError("BEA 季度无效")
            rows.append(
                dict(
                    symbol="T10101-1",
                    date=pd.Period(period, freq="Q").start_time.date(),
                    value=float(point["DataValue"].replace(",", "")),
                    unit=point["CL_UNIT"],
                )
            )
    else:
        raise ValueError("未知宏观数据")
    df = pd.DataFrame(rows)
    if df.empty or df.date.duplicated().any() or not np.isfinite(df.value).all():
        raise ValueError("宏观数据缺失或冲突")
    if key.startswith("bls/") and missing:
        if missing.intersection(df.date):
            raise ValueError("BLS 缺失标记与观测值冲突")
        df.attrs["missing_months"] = [d.isoformat()[:7] for d in sorted(missing)]
    return df.sort_values("date")


def volume(path, key):
    """Do not combine a vendor total with its tapes or add any other feed."""
    raw = pd.read_csv(path)
    days = pd.to_datetime(raw.Day, format="%Y-%m-%d")
    venues = raw["Market Participant"].str.strip()
    if (
        raw.empty
        or not days.dt.year.eq(int(key[-4:])).all()
        or venues.isna().any()
        or venues.str.contains(r"(?:^total|all markets|grand total)", case=False).any()
        or venues.eq("").any()
    ):
        raise ValueError("全市场成交统计口径异常")
    df = pd.DataFrame(dict(date=days.dt.date, venue=venues))
    if df.duplicated(["date", "venue"]).any():
        raise ValueError("交易场所日汇总重复")
    for label, field in (
        ("Shares", "shares"),
        ("Notional", "notional_usd"),
        ("Trade Count", "trades"),
    ):
        tapes = raw[[f"Tape {t} {label}" for t in "ABC"]].apply(pd.to_numeric)
        total = pd.to_numeric(raw["Total " + label])
        if (
            not np.isfinite(tapes).all().all()
            or (tapes < 0).any().any()
            or not np.isfinite(total).all()
            or (total < 0).any()
            or not np.allclose(
                tapes.sum(axis=1),
                total,
                rtol=0,
                atol={"Shares": 0.000003, "Notional": 0.01, "Trade Count": 0}[label],
            )
            or (field == "trades" and ((tapes % 1) != 0).any().any())
        ):
            raise ValueError("分带统计与场所合计不符")
        df[field] = total
    df["feed"] = "us-equities-exchanges-trf-eod"
    return df
