"""One immutable daily price series per market and instrument, independent of users."""

from datetime import datetime, timezone
from decimal import Decimal
import re
from . import cn_calendar as xc
import pandas as pd
from . import jobs, partitions
from .data import utc

MARKETS = {
    "CN": dict(
        name="中国市场 · A股",
        currency="CNY",
        zone="Asia/Shanghai",
        exchanges=["XSHG", "XSHE", "XBSE"],
        assets=["股票", "ETF", "可转债"],
    ),
    "US": dict(
        name="美国市场 · 美股",
        currency="USD",
        zone="America/New_York",
        exchanges=["XNYS", "XNAS", "XASE"],
        assets=["股票", "ETF"],
    ),
    "HK": dict(
        name="中国香港 · 港股",
        currency="HKD",
        zone="Asia/Hong_Kong",
        exchanges=["XHKG"],
        assets=["股票", "ETF"],
    ),
}
RESERVED = {
    "证券市场": "日本 JP · 英国 UK · 欧洲 EU · 新加坡 SG · 加拿大 CA · 澳大利亚 AU · 韩国 KR · 印度 IN",
    "期货市场": "中国期货 CN_FUTURES · 国际期货 GLOBAL_FUTURES",
    "外汇市场": "全球外汇 FOREX",
    "数字资产市场": "数字资产 CRYPTO",
}
PATTERNS = {"CN": r"[0-9]{6}", "HK": r"[0-9]{5}", "US": r"[A-Z][A-Z0-9.-]{0,11}"}


def calendar(market):
    return xc.get_calendar(MARKETS[market]["exchanges"][0])


def describe(db, market):
    now = pd.Timestamp.now(tz="UTC").floor("min")
    try:
        trading = "交易中" if calendar(market).is_open_on_minute(now) else "休市"
    except ValueError:
        trading = "日历待更新"
    latest = jobs.sql(
        db, "SELECT MAX(day) AS day FROM ws_prices WHERE market=?", (market,)
    ).fetchone()
    return dict(code=market, **MARKETS[market], trading=trading, latest=latest["day"])


def insert(db, market, exchange, asset, symbol, day, close, lot, source):
    if (
        exchange not in MARKETS[market]["exchanges"]
        or asset not in MARKETS[market]["assets"]
        or not re.fullmatch(PATTERNS[market], symbol)
    ):
        raise ValueError("请检查市场、交易所、证券类型与代码")
    value = Decimal(str(close)) * 10000
    if not value.is_finite() or not 0 < value <= 10**12 or value != int(value):
        raise ValueError("价格需为正数，最多四位小数")
    changed = jobs.sql(
        db,
        """INSERT INTO ws_prices VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(market,symbol,day) DO NOTHING""",
        (market, symbol, day, exchange, asset, int(value), lot, source),
    ).rowcount
    if not changed:
        old = jobs.sql(
            db,
            "SELECT * FROM ws_prices WHERE market=? AND symbol=? AND day=?",
            (market, symbol, day),
        ).fetchone()
        if (old["price"], old["lot"], old["exchange"], old["asset"]) != (
            int(value),
            lot,
            exchange,
            asset,
        ):
            raise ValueError("已有不同的日线，禁止覆盖")
    return changed


def upload(db, market, body):
    cal = calendar(market)
    count = 0
    for bar in body.bars:
        day = bar.day.isoformat()
        if not cal.is_session(day) or cal.session_close(day) > datetime.now(
            timezone.utc
        ):
            raise ValueError("仅允许已收盘交易日")
        count += insert(
            db,
            market,
            body.exchange,
            body.asset,
            body.symbol,
            day,
            bar.close,
            body.lot,
            body.source,
        )
    return count


def bridge():
    # Only promote verified, unambiguous original US partitions. Never guess HK board lots.
    with jobs.connect() as db:
        pending = jobs.sql(
            db,
            """SELECT snapshot FROM market_partitions p WHERE
            stream_id LIKE 'XNYS:D1:%' AND revision=1 AND NOT EXISTS
            (SELECT 1 FROM ws_imports i WHERE i.snapshot=p.snapshot)
            ORDER BY day LIMIT 32""",
        ).fetchall()
    for row in pending:
        sid = row["snapshot"]
        try:
            part = partitions.inspect(sid)
            with jobs.connect() as db:
                for bar in part["rows"]:
                    if bar["eligible"]:
                        insert(
                            db,
                            "US",
                            "XNYS",
                            "股票",
                            bar["symbol"],
                            part["manifest"]["day"],
                            round(bar["close"], 4),
                            1,
                            sid,
                        )
                jobs.sql(
                    db,
                    "INSERT INTO ws_imports VALUES(?,?) ON CONFLICT DO NOTHING",
                    (sid, utc()),
                )
        except (ValueError, OSError, KeyError):
            import logging

            logging.exception("Skipped market partition %s", sid)
