"""Content-addressed historical OHLCV releases, separate from point-in-time universes."""

import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path

from . import center_rights, data, history, jobs, lake, rooms

PROVIDERS = {"CN": "ellendan_cn", "HK": "hk_daily_v1", "US": "market_history"}
HK_LOTS = {"01299": 200, "01810": 200, "02388": 500, "03690": 100}
DEFAULTS = {"CN": "600000", "US": "AAPL", "HK": "01299"}
ROOT = "daily-archive"


def key(market):
    return "daily-v1:" + market + ":"


def encode(manifest):
    return json.dumps(
        manifest, sort_keys=True, ensure_ascii=False, allow_nan=False
    ).encode()


def require(market, *uses):
    center_rights.require([PROVIDERS[market]], *uses)


def latest(db, market, revision=None):
    prefix = key(market)
    if revision is not None and not re.fullmatch("[0-9a-f]{64}", revision):
        raise ValueError("归档版本格式错误")
    row = jobs.sql(
        db,
        "SELECT snapshot,imported FROM ws_imports WHERE snapshot "
        + ("= ?" if revision else "LIKE ?")
        + " ORDER BY imported DESC,snapshot DESC LIMIT 1",
        (prefix + (revision or "%"),),
    ).fetchone()
    if not row:
        if revision:
            raise ValueError("指定归档尚未登记")
        return None
    version = row["snapshot"][len(prefix) :]
    if not re.fullmatch("[0-9a-f]{64}", version):
        raise ValueError("归档登记无效")
    require(market)
    raw = (jobs.ROOT / ROOT / market / (version + ".json")).read_bytes()
    if data.digest(raw) != version:
        raise ValueError("归档清单摘要不一致")
    meta = json.loads(raw)
    if meta["market"] != market or meta["provider"] != PROVIDERS[market]:
        raise ValueError("归档来源或市场不匹配")
    return dict(meta, revision=version, imported=row["imported"])


@lru_cache(maxsize=24)
def _checked(path: Path, signature, stat_key):
    if history.checksum(path) != signature:
        raise ValueError("历史行情文件被修改，请重新核验")
    return path


def prices(meta):
    signature = meta["sha256"]
    if not re.fullmatch("[0-9a-f]{64}", signature):
        raise ValueError("归档文件标识错误")
    path = jobs.ROOT / ROOT / meta["market"] / (signature + ".parquet")
    state = path.stat()
    return _checked(
        path,
        signature,
        (state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns),
    )


def read(meta, symbol, start=None, end=None):
    market = meta["market"]
    require(market)
    if not re.fullmatch(rooms.Room("owner", market).pattern, symbol):
        raise ValueError("证券代码与当前市场不符")
    with lake.engine() as con:
        result = con.execute(
            """SELECT day,symbol,open,high,low,close,volume FROM read_parquet(?)
               WHERE symbol=? AND day BETWEEN ? AND ? ORDER BY day LIMIT 25001""",
            [
                str(prices(meta)),
                symbol,
                (start or date.min).isoformat(),
                (end or date.max).isoformat(),
            ],
        ).fetchall()
    if len(result) > 25000:
        raise ValueError("请缩小查询范围")
    # Original mainland release quotes volume in lots of 100 shares.
    factor = 100 if market == "CN" else 1
    return [
        dict(
            date=d,
            symbol=s,
            open=o,
            high=h,
            low=low,
            close=c,
            volume=v * factor,
            source=meta["provider"],
        )
        for d, s, o, h, low, c, v in result
    ]
