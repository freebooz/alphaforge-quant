"""Optional Tushare Pro daily import for the shared CN price history."""

import logging
import os
import re
import time
from decimal import Decimal

import pandas as pd
import requests

from . import center_rights, jobs
from .data import utc
from .space_market import calendar

SOURCE = "tushare_cn"
FIELDS = "ts_code,trade_date,open,high,low,close,vol,amount"
_next = 0.0


def decode(payload, day):
    if payload.get("code") != 0:
        raise ValueError("Tushare API error " + str(payload.get("code")))
    data = payload["data"]
    if data["fields"] != FIELDS.split(",") or not 0 < len(data["items"]) < 6000:
        raise ValueError("Tushare empty, truncated or unexpected schema")
    rows = []
    seen = set()
    for code, stamp, op, hi, lo, price, volume, amount in data["items"]:
        if not re.fullmatch(
            r"(?:6[0-9]{5}\.SH|[03][0-9]{5}\.SZ|[489][0-9]{5}\.BJ)", code
        ):
            raise ValueError("Invalid CN code")
        symbol, venue = code.split(".")
        if stamp != day.replace("-", "") or symbol in seen:
            raise ValueError("Unexpected day or duplicate symbol")
        seen.add(symbol)
        o, h, low, c, v, a = [
            Decimal(str(x)) for x in (op, hi, lo, price, volume, amount)
        ]
        if not all(x.is_finite() for x in (o, h, low, c, v, a)) or not (
            0 < low <= min(o, c) <= max(o, c) <= h
            and v > 0
            and a > 0
            and c * 10000 == int(c * 10000)
        ):
            raise ValueError("Invalid OHLCV")
        rows.append(
            (
                symbol,
                day,
                {"SH": "XSHG", "SZ": "XSHE", "BJ": "XBSE"}[venue],
                int(c * 10000),
            )
        )
    return rows


def fetch(day, token):
    with requests.post(
        "https://api.tushare.pro",
        json={
            "api_name": "daily",
            "token": token,
            "fields": FIELDS,
            "params": {"trade_date": day.replace("-", "")},
        },
        timeout=(5, 30),
        allow_redirects=False,
    ) as response:
        response.raise_for_status()
        return decode(response.json(), day)


def publish(db, day, rows):
    if not rows or any(r[1] != day for r in rows):
        raise ValueError("Invalid batch day")
    key = "tushare_cn:daily:" + day
    if not jobs.sql(
        db, "INSERT INTO ws_imports VALUES(?,?) ON CONFLICT DO NOTHING", (key, utc())
    ).rowcount:
        return
    old = {
        r["symbol"]: r
        for r in jobs.sql(
            db,
            "SELECT symbol,exchange,price FROM ws_prices WHERE market='CN' AND day=?",
            (day,),
        )
    }
    fresh = []
    for symbol, stamp, exchange, price in rows:
        if symbol in old:
            if old[symbol]["price"] != price or old[symbol]["exchange"] != exchange:
                raise ValueError("Conflicting CN price " + symbol + " " + day)
        else:
            fresh.append((symbol, stamp, exchange, price))
    if fresh:
        sql = """INSERT INTO ws_prices(market,symbol,day,exchange,price,lot,asset,source)
            VALUES('CN',?,?,?,?,100,'股票','tushare_cn')"""
        if hasattr(db, "pgconn"):
            with db.cursor() as cur:
                cur.executemany(sql.replace("?", "%s"), fresh)
        else:
            db.executemany(sql, fresh)


def poll():
    global _next
    token = os.getenv("TUSHARE_TOKEN", "").strip()
    if not token or time.monotonic() < _next:
        return
    _next = time.monotonic() + 900
    try:
        center_rights.require([SOURCE], "automated", "redistribution")
        now = pd.Timestamp.now(tz="Asia/Shanghai")
        start = os.getenv("AFQ_TUSHARE_START") or "2026-03-03"
        days = calendar("CN").sessions_in_range(start, now.date())
        with jobs.connect() as db:
            done = {
                r["snapshot"]
                for r in jobs.sql(
                    db,
                    "SELECT snapshot FROM ws_imports WHERE snapshot LIKE 'tushare_cn:daily:%'",
                )
            }
        pending = [
            str(d.date())
            for d in reversed(days)
            if (d.date() < now.date() or now.hour >= 18)
            and "tushare_cn:daily:" + str(d.date()) not in done
        ]
        for day in pending[:5]:
            with jobs.connect() as db:
                if not jobs.sql(
                    db,
                    """SELECT 1 FROM ws_markets WHERE market='CN' AND enabled=1
                    AND EXISTS(SELECT 1 FROM runtime_system WHERE state='RUNNING')""",
                ).fetchone():
                    return
            rows = fetch(day, token)
            center_rights.require([SOURCE], "automated", "redistribution")
            with jobs.connect() as db:
                publish(db, day, rows)
            time.sleep(1.3)
        if len(pending) > 5:
            _next = time.monotonic() + 20
    except Exception as exc:
        logging.warning("Tushare CN update deferred (%s)", type(exc).__name__)


FACTOR_FIELDS = "factor_name,asset_type,factor_type,factor_desc"
FACTOR_SOURCE = "tushare_factors"
_factor_next = 0.0


def decode_factors(payload):
    data = payload.get("data") or {}
    if (
        payload.get("code") != 0
        or data.get("fields") != FACTOR_FIELDS.split(",")
        or not data.get("items")
    ):
        raise ValueError("Unexpected factor_list response")
    result = {}
    for name, asset, category, description in data["items"]:
        if (
            asset != "STK"
            or not all(
                isinstance(x, str) and x.strip() for x in (name, category, description)
            )
            or name in result
        ):
            raise ValueError("Invalid or duplicate stock factor")
        result[name] = dict(
            factor_name=name,
            asset_type=asset,
            factor_type=category,
            factor_desc=description,
        )
    return result


def poll_factors():
    import json

    global _factor_next
    token = os.getenv("TUSHARE_TOKEN", "").strip()
    if not token or time.monotonic() < _factor_next:
        return
    _factor_next = time.monotonic() + 900
    try:
        center_rights.require([FACTOR_SOURCE], "automated", "redistribution")
        day = str(pd.Timestamp.now(tz="Asia/Shanghai").date())
        key = "tushare:factor_list:" + day
        with jobs.connect() as db:
            if (
                jobs.sql(
                    db, "SELECT 1 FROM ws_imports WHERE snapshot=?", (key,)
                ).fetchone()
                or not jobs.sql(
                    db,
                    "SELECT 1 FROM ws_markets WHERE market='CN' AND enabled=1 AND EXISTS(SELECT 1 FROM runtime_system WHERE state='RUNNING')",
                ).fetchone()
            ):
                return
        with requests.post(
            "https://api.tushare.pro",
            json=dict(
                api_name="factor_list",
                token=token,
                fields=FACTOR_FIELDS,
                params={"asset_type": "STK"},
            ),
            timeout=(5, 30),
            allow_redirects=False,
        ) as response:
            response.raise_for_status()
            rows = decode_factors(response.json())
        center_rights.require([FACTOR_SOURCE], "automated", "redistribution")
        with jobs.connect() as db:
            if jobs.sql(
                db,
                "INSERT INTO ws_imports VALUES(?,?) ON CONFLICT DO NOTHING",
                (key, utc()),
            ).rowcount:
                for name, item in rows.items():
                    jobs.sql(
                        db,
                        "INSERT INTO ws_cn_reference VALUES('factor_list','STK',?,?,?,?)",
                        (
                            day,
                            name,
                            json.dumps(item, ensure_ascii=False),
                            FACTOR_SOURCE,
                        ),
                    )
    except Exception as exc:
        logging.warning("factor_list update deferred (%s)", type(exc).__name__)
