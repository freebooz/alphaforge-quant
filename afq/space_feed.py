"""Shared daily collection. No workspace identifier is used in a provider request."""

import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import logging
import re
import time
from uuid import uuid4

import requests

from . import center_rights, jobs
from .data import utc
from .space_market import MARKETS, PATTERNS, calendar, insert

ENDPOINT = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
ROUTES = {
    "XSHG": ("sh", ""),
    "XSHE": ("sz", ""),
    "XBSE": ("bj", ""),
    "XNAS": ("us", ".OQ"),
    "XNYS": ("us", ".N"),
    "XASE": ("us", ".A"),
    "XHKG": ("hk", ""),
}


def ticker(market, exchange, symbol):
    if exchange not in MARKETS[market]["exchanges"] or not re.fullmatch(
        PATTERNS[market], symbol
    ):
        raise ValueError("证券与市场不匹配")
    prefix, suffix = ROUTES[exchange]
    return prefix + symbol + suffix


def fetch(code):
    with requests.get(
        ENDPOINT,
        params={"param": code + ",day,,,320,"},
        timeout=(4, 12),
        allow_redirects=False,
        stream=True,
    ) as response:
        response.raise_for_status()
        raw = bytearray()
        for chunk in response.iter_content(65536):
            raw.extend(chunk)
            if len(raw) > 1024 * 1024:
                raise ValueError("响应过大")
    payload = json.loads(raw)
    if payload.get("code") != 0:
        raise ValueError("上游未返回有效日线")
    return payload["data"][code]["day"]


def parse(market, rows):
    cal = calendar(market)
    now = datetime.now(timezone.utc)
    seen = set()
    result = []
    for row in rows:
        day = date.fromisoformat(row[0]).isoformat()
        if day in seen:
            raise ValueError("重复日线")
        seen.add(day)
        if not cal.is_session(day) or cal.session_close(day) > now:
            continue
        op, close, high, low, vol = map(Decimal, row[1:6])
        if not (0 < low <= min(op, close) <= max(op, close) <= high and vol >= 0):
            raise ValueError("量价校验失败")
        if vol:
            result.append((day, close))
    if not result:
        raise ValueError("缺少已收盘日线")
    return sorted(result)


def collect(key):
    market, symbol = key
    provider = "tencent_" + market.lower()
    lease = uuid4().hex
    now = time.time()
    with jobs.connect() as db:
        if not jobs.sql(
            db,
            """UPDATE ws_feeds SET due=?,lease=? WHERE market=? AND symbol=?
            AND enabled=1 AND due<=? AND EXISTS(SELECT 1 FROM ws_markets WHERE market=? AND enabled=1)
            AND EXISTS(SELECT 1 FROM runtime_system WHERE state='RUNNING')""",
            (now + 180, lease, *key, now, market),
        ).rowcount:
            return
        cfg = jobs.sql(
            db, "SELECT * FROM ws_feeds WHERE market=? AND symbol=?", key
        ).fetchone()
    delay = 900
    note = "等待自动采集、本地留存授权"
    if center_rights.rights(provider)["collect"]:
        try:
            code = ticker(market, cfg["exchange"], symbol)
            bars = parse(market, fetch(code))
            with jobs.connect() as db:
                if not jobs.sql(
                    db,
                    "UPDATE ws_feeds SET checked=? WHERE market=? AND symbol=? AND enabled=1 AND lease=?",
                    (utc(), *key, lease),
                ).rowcount:
                    return
                center_rights.require([provider], "automated", "free")
                prior = {
                    r["day"]: r["price"]
                    for r in jobs.sql(
                        db,
                        "SELECT day,price FROM ws_prices WHERE market=? AND symbol=? AND day>=?",
                        (*key, bars[0][0]),
                    )
                }
                added = conflicts = 0
                for day, close in bars:
                    if day in prior:
                        conflicts += int(prior[day] != close * 10000)
                        continue
                    added += insert(
                        db,
                        market,
                        cfg["exchange"],
                        cfg["asset"],
                        symbol,
                        day,
                        close,
                        cfg["lot"],
                        provider,
                    )
                note = f"日线至 {bars[-1][0]} · 新增 {added} · 保留原价冲突 {conflicts}"
                delay = 3600
        except (
            requests.RequestException,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            InvalidOperation,
        ) as exc:
            note = "采集失败 · " + type(exc).__name__
    with jobs.connect() as db:
        jobs.sql(
            db,
            "UPDATE ws_feeds SET checked=?,note=?,due=?,lease='' WHERE market=? AND symbol=? AND lease=?",
            (utc(), note, time.time() + delay, *key, lease),
        )


def poll():
    with jobs.connect() as db:
        keys = [
            (r["market"], r["symbol"])
            for r in jobs.sql(
                db,
                """SELECT f.* FROM ws_feeds f
            JOIN ws_markets m ON f.market=m.market WHERE f.enabled=1 AND m.enabled=1 AND f.due<=?
            ORDER BY f.due,f.market,f.symbol LIMIT 8""",
                (time.time(),),
            )
        ]
    for key in keys:
        try:
            collect(key)
        except Exception:
            logging.exception("Daily feed failed for %s", key)


async def serve(stop):
    while not stop.is_set():
        try:
            from . import cn_pro
            await asyncio.to_thread(poll)
            await asyncio.to_thread(cn_pro.poll_factors)
            await asyncio.to_thread(cn_pro.poll)
            await asyncio.wait_for(stop.wait(), 30)
        except asyncio.TimeoutError:
            pass
        except Exception:
            logging.exception("Market feed unavailable")
            await asyncio.sleep(10)
