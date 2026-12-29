"""Read-only vendor API routes. Credentials are neither request parameters from users nor job payloads."""

import json
import os
import re
from urllib.parse import quote

import numpy as np
import pandas as pd
from .collector_io import receipt, Wait
from .data import utc, sessions
from .center_rights import rights

KEYS = {
    "alpaca": ("APCA_API_KEY_ID", "APCA_API_SECRET_KEY"),
    "massive": ("MASSIVE_API_KEY",),
    "twelve": ("TWELVE_DATA_API_KEY",),
    "alpha": ("ALPHAVANTAGE_API_KEY",),
    "finnhub": ("FINNHUB_API_KEY",),
    "fmp": ("FMP_API_KEY",),
    "alfred": ("FRED_API_KEY",),
}
# Local conservative request ceilings. Subscription rights must be independently confirmed.
LIMITS = {
    "bls": (2, 20),
    "bea": (1, 12),
    "alpaca": (60, 50000),
    "massive": (4, 2000),
    "twelve": (6, 700),
    "alpha": (1, 20),
    "finnhub": (20, 10000),
    "fmp": (4, 200),
    "alfred": (20, 4000),
    "sec": (1, 8),
    "fred": (8, 200),
    "fed": (1, 96),
    "cboe": (2, 32),
    "nasdaq": (1, 400),
    "treasury": (1, 12),
    "local": (5, 144),
}


def allowed():
    configured = {
        x.strip() for x in os.getenv("AFQ_FREE_SOURCES", "").lower().split(",")
    }
    return {
        name
        for name, fields in KEYS.items()
        if name in configured
        and all(os.getenv(f) for f in fields)
        and rights(name)["collect"]
    }


def symbol(s):
    if not isinstance(s, str) or not re.fullmatch(
        r"[A-Z0-9][A-Za-z0-9._/$+^-]{0,31}", s
    ):
        raise ValueError("代码无效")
    return s


def fetch(root, provider, p):
    if provider not in allowed():
        raise Wait(403, 86400)
    op = p["op"]
    name = symbol(p["symbol"]) if "symbol" in p else ""
    headers = {}
    token = os.environ[KEYS[provider][0]]
    start, end = p.get("start"), p.get("end")
    q = {}
    if provider == "alpaca":
        headers = {
            "APCA-API-KEY-ID": token,
            "APCA-API-SECRET-KEY": os.environ[KEYS[provider][1]],
        }
        base = "https://data.alpaca.markets"
        if op == "assets":
            url = "https://paper-api.alpaca.markets/v2/assets"
            q = dict(asset_class="us_equity", status=p["status"])
        elif op == "actions":
            url = base + "/v1/corporate-actions"
            q = dict(start=start, end=end, limit=1000)
        elif op == "snapshot":
            url = base + "/v2/stocks/snapshots"
            q = dict(symbols=",".join(map(symbol, p["symbols"])), feed=p["feed"])
        elif op == "bars":
            url = base + "/v2/stocks/bars"
            q = dict(
                symbols=name,
                timeframe=p["frame"],
                start=start,
                end=end,
                limit=10000,
                adjustment="raw",
                feed=p["feed"],
                sort="asc",
                asof="-",
            )
        else:
            raise ValueError("端点不支持")
        if op == "bars":
            q["end"] = str(
                pd.Timestamp(end, tz="America/New_York")
                + pd.DateOffset(days=1)
                - pd.Timedelta(seconds=1)
            ).replace(" ", "T")
        if p.get("cursor"):
            q["page_token"] = p["cursor"]
    elif provider == "massive":
        headers = {"Authorization": "Bearer " + token}
        url = (
            "https://api.massive.com/v2/aggs/ticker/"
            + quote(name, safe="")
            + "/range/1/day/"
            + start
            + "/"
            + end
        )
        q = dict(adjusted="false", sort="asc", limit=50000)
    elif provider == "twelve":
        url = "https://api.twelvedata.com/time_series"
        q = dict(
            symbol=name,
            country="United States",
            interval="1day",
            start_date=start,
            end_date=end,
            adjust="none",
            outputsize=5000,
            apikey=token,
        )
    elif provider == "alpha":
        url = "https://www.alphavantage.co/query"
        q = dict(function="LISTING_STATUS", state=p["status"], apikey=token)
    elif provider == "fmp":
        url = "https://financialmodelingprep.com/stable/income-statement"
        q = dict(symbol=name, period="quarter", limit=20, apikey=token)
    elif provider == "finnhub":
        headers = {"X-Finnhub-Token": token}
        url = "https://finnhub.io/api/v1/" + (
            "company-news" if op == "news" else "quote"
        )
        q = dict(symbol=name)
        if op == "news":
            q.update({"from": start, "to": end})
    elif provider == "alfred":
        url = "https://api.stlouisfed.org/fred/series/observations"
        q = dict(
            series_id=name,
            api_key=token,
            output_type=1,
            realtime_start="1776-07-04",
            realtime_end="9999-12-31",
            file_type="json",
            limit=10000,
            offset=int(p.get("cursor", 0)),
        )
    else:
        raise ValueError("数据源未授权")
    return receipt(root, provider + json.dumps(p, sort_keys=True), url, headers, q)


def bars(rows, s, feed, frame):
    x = pd.DataFrame(rows).rename(
        columns=dict(
            o="open", h="high", l="low", c="close", v="volume", vw="vwap", n="trades"
        )
    )
    if x.empty:
        return x
    if "t" in x:
        x["at"] = (
            pd.to_datetime(x.t, unit="ms", utc=True)
            if pd.api.types.is_numeric_dtype(x.t)
            else pd.to_datetime(x.t, utc=True, format="mixed")
        )
        x["date"] = x["at"].dt.tz_convert("America/New_York").dt.date
    else:
        x["date"] = pd.to_datetime(x.datetime).dt.date
    cols = ["open", "high", "low", "close", "volume"]
    x[cols] = x[cols].apply(pd.to_numeric)
    if (
        x.duplicated(["at" if "at" in x else "date"]).any()
        or not np.isfinite(x[cols]).all().all()
        or (x[cols[:4]] <= 0).any().any()
        or (x.volume < 0).any()
        or (x.high < x[["open", "low", "close"]].max(axis=1)).any()
        or (x.low > x[["open", "close"]].min(axis=1)).any()
    ):
        raise ValueError("日线或分钟线质量冲突")
    for k in ["trades", "vwap"]:
        if k in x and (not np.isfinite(x[k]).all() or (x[k] <= 0).any()):
            raise ValueError("成交统计错误")
    x["symbol"] = s
    x["feed"] = feed
    x["frame"] = frame
    return x


def ticks(items, scope):
    rows = []
    for item in items:
        kind = item["T"]
        if kind not in ("t", "q", "b", "u", "d", "s"):
            continue
        t = pd.Timestamp(item["t"])
        if t.tzinfo is None or t > pd.Timestamp(utc()):
            raise ValueError("行情时间不符")
        local = t.tz_convert("America/New_York")
        record = dict(
            symbol=symbol(item["S"]),
            at=t.tz_convert("UTC"),
            feed=scope,
            kind=kind,
            session_date=local.date(),
        )
        if kind == "s":
            record.update(
                status=str(item.get("sc", "")), reason=str(item.get("rc", ""))
            )
        elif kind == "q":
            record.update(
                bid=item["bp"], ask=item["ap"], bid_size=item["bs"], ask_size=item["as"]
            )
        elif kind == "t":
            record.update(
                price=item["p"],
                size=item["s"],
                venue=item.get("x"),
                trade_id=str(item.get("i", "")),
            )
        else:
            for k in ["o", "h", "l", "c", "v", "vw", "n"]:
                record[k] = item.get(k)
            if (
                not item["l"]
                <= min(item["o"], item["c"])
                <= max(item["o"], item["c"])
                <= item["h"]
            ):
                raise ValueError("报价异常")
        for k, v in record.items():
            if (
                k
                not in (
                    "symbol",
                    "at",
                    "feed",
                    "kind",
                    "venue",
                    "trade_id",
                    "session_date",
                    "status",
                    "reason",
                )
                and v is not None
            ):
                if not np.isfinite(v) or v < 0 or (v == 0 and kind != "q"):
                    raise ValueError("报价无效")
        rows.append(record)
    x = pd.DataFrame(rows).drop_duplicates()
    if len(x):
        cal = sessions(min(x.session_date), max(x.session_date))
        opened = pd.to_datetime(x.session_date).map(cal.open)
        closed = pd.to_datetime(x.session_date).map(cal.close)
        x["session"] = np.select(
            [opened.isna(), x["at"] < opened, x["at"] >= closed],
            ["off", "pre", "post"],
            default="regular",
        )
        x.loc[x.kind == "d", "session"] = "daily"
        x["age_seconds"] = (pd.Timestamp(utc()) - x["at"]).dt.total_seconds()
        if "price" in x:
            x["trade_amount_usd"] = x.price * x["size"]
    return x


def normalize(path, provider, p):
    op = p["op"]
    meta = dict(basis="reported", feed=p.get("feed", provider), op=op)
    if provider == "alpha" and not path.read_bytes().lstrip().startswith(b"{"):
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        if df.empty or not {
            "symbol",
            "name",
            "ipoDate",
            "delistingDate",
            "status",
        } <= set(df):
            raise ValueError("名录格式")
        return df, meta
    obj = json.loads(path.read_bytes())
    if isinstance(obj, dict):
        if obj.get("Note") or obj.get("Information") or obj.get("code") == 429:
            raise Wait(429, 3600)
        if obj.get("error") or obj.get("status") in (
            "ERROR",
            "error",
            "NOT_AUTHORIZED",
        ):
            raise ValueError("供应商返回错误")
        if obj.get("next_page_token"):
            meta["cursor"] = obj["next_page_token"]
    if op == "bars":
        meta.update(
            basis="unadjusted USD/shares",
            frame=p["frame"],
            symbol=p["symbol"],
            requested=[p["start"], p["end"]],
            session="provider-defined",
            currency="USD",
        )
        if provider == "alpaca":
            items = (obj.get("bars") or {}).get(p["symbol"], [])
        elif provider == "massive":
            if obj.get("adjusted") is not False or obj.get("ticker") != p["symbol"]:
                raise ValueError("复权或证券不符")
            items = obj.get("results", [])
        else:
            if obj["meta"]["symbol"] != p["symbol"]:
                raise ValueError("代码不符")
            items = obj["values"]
        df = bars(items, p["symbol"], meta["feed"], p["frame"])
        if p["frame"] == "1Day":
            cal = sessions(p["start"], p["end"]).index
            idx = pd.DatetimeIndex(df.date if len(df) else [])
            if idx.duplicated().any() or not idx.isin(cal).all():
                raise ValueError("交易日不符")
            gaps = []
            current = None
            for day in cal if not (meta.get("cursor") or p.get("cursor")) else []:
                if day in idx:
                    current = None
                else:
                    if not gaps or current is None:
                        current = [str(day.date()), str(day.date())]
                        gaps.append(current)
                    current[1] = str(day.date())
            meta["gaps_to_check"] = gaps
            meta["expected"] = len(cal)
            meta["incomplete_page"] = bool(meta.get("cursor") or p.get("cursor"))
        if df.empty:
            return pd.DataFrame(columns=["symbol", "date", "close", "volume"]), dict(
                meta, empty_ok=True, uncovered=True
            )
        if (
            df.date.min().isoformat() < p["start"]
            or df.date.max().isoformat() > p["end"]
            or str(df.date.max()) > utc()[:10]
        ):
            raise ValueError("时间超出请求")
        meta.update(basis="unadjusted USD/shares", frame=p["frame"], symbol=p["symbol"])
    elif op == "snapshot":
        data = []
        for s, r in obj.items():
            if s not in p["symbols"]:
                raise ValueError("未请求证券")
            for key, kind in [
                ("latestTrade", "t"),
                ("latestQuote", "q"),
                ("minuteBar", "b"),
                ("dailyBar", "d"),
            ]:
                if r.get(key):
                    data.append(dict(r[key], T=kind, S=s))
        df = ticks(data, p["feed"])
        if not df.empty:
            df["previous_close"] = df.symbol.map(
                {s: (r.get("prevDailyBar") or {}).get("c") for s, r in obj.items()}
            )
            if "price" in df:
                df["change_fraction"] = (
                    df.price / df.previous_close.where(df.previous_close > 0) - 1
                )
            meta["missing_symbols"] = sorted(set(p["symbols"]) - set(df.symbol))
    elif op == "actions":
        df = pd.DataFrame(
            [
                dict(row, action_type=kind)
                for kind, rows in obj["corporate_actions"].items()
                for row in rows
            ]
        )
        meta["empty_ok"] = True
    elif op == "vintage":
        df = pd.DataFrame(obj["observations"])
        if int(obj["offset"]) + len(df) < int(obj["count"]):
            meta["cursor"] = int(obj["offset"]) + len(df)
        df["symbol"] = p["symbol"]
    elif op == "quote":
        if not obj["t"] or obj["c"] <= 0:
            raise ValueError("无有效最新价")
        df = pd.DataFrame(
            [
                dict(
                    obj,
                    symbol=p["symbol"],
                    at=pd.Timestamp(obj["t"], unit="s", tz="UTC"),
                )
            ]
        )
    else:
        df = pd.DataFrame(obj)
        if op == "news":
            meta["empty_ok"] = True
            if not df.empty:
                df["at"] = pd.to_datetime(df.datetime, unit="s", utc=True)
                df["symbol"] = p["symbol"]
        if op == "assets" and not {"id", "symbol", "status"} <= set(df):
            raise ValueError("稳定 ID 缺失")
        if op == "income" and (df.empty or not df.symbol.eq(p["symbol"]).all()):
            raise ValueError("财报证券不符")
    return df, meta
