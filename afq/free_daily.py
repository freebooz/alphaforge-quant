"""Independent US historical prices. Never turn a next-day download into a timely observation."""
import json
import math
import os
import re
import time
from uuid import uuid4

import pandas as pd
import requests

from . import center_rights, data, feeds, jobs, runtime_control

HOST = "https://getmarkethistory.com"
PROVIDER = "market_history"
FIELDS = ("open", "high", "low", "close", "volume")


def enabled(cfg):
    return (os.getenv("AFQ_FREE_DAILY") == "1" and cfg.get("source") == "AFQ-LocalDaily"
            and os.getenv("AFQ_MODE", "paper") == "paper"
            and os.getenv("AFQ_ARCHIVE_POLL", "1") == "1")


def stream(cfg):
    return PROVIDER + ":" + feeds.stream(cfg) + ":" + cfg["seed"]


def get(path, key=None, params=None):
    headers = {"Accept": "application/x-ndjson, application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    with requests.get(HOST + path, params=params, headers=headers, timeout=(5, 15),
                      allow_redirects=False, stream=True) as r:
        if r.status_code != 200:
            raise ValueError(f"日线接口 HTTP {r.status_code}")
        if r.headers.get("X-Next-Cursor"):
            raise ValueError("行情响应未完整分页")
        raw = bytearray()
        for part in r.iter_content(65536):
            raw.extend(part)
            if len(raw) > 2 * 1024**2:
                raise ValueError("行情响应超出上限")
        return bytes(raw)


def parse(raw, symbol):
    result = {}
    identity = None
    for line in raw.splitlines():
        row = json.loads(line)
        stamp = pd.Timestamp(row["timestamp"])
        if stamp.tzinfo is None or stamp.tz_convert("America/New_York").time() != pd.Timestamp("00:00").time():
            raise ValueError("日线时间未对齐纽约交易日")
        day = str(stamp.tz_convert("America/New_York").date())
        sid = row["symbol_id"]
        if (not isinstance(sid, int) or sid <= 0 or identity not in (None, sid)
                or row["symbol"] != symbol or day in result):
            raise ValueError("证券身份或日线唯一性异常")
        identity = sid
        if row["is_gap"] is not False or row["gap_fill_method"] != 0:
            raise ValueError("禁止使用供应商补值行情")
        values = [row[k] for k in FIELDS]
        if not all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in values):
            raise ValueError("量价缺失或异常")
        opened, high, low, close, volume = values
        if not (low <= opened <= high and low <= close <= high and int(volume) == volume):
            raise ValueError("日线量价关系错误")
        result[day] = {k: row[k] for k in (*FIELDS, "symbol_id", "symbol", "timestamp")}
    return result


def receipt(raw):
    sha = data.digest(raw)
    path = jobs.data_root() / "raw" / PROVIDER / sha
    if not path.exists():
        data.atomic(path, raw)
    if data.digest(path.read_bytes()) != sha:
        raise ValueError("免费行情原始凭证损坏")
    return sha


def extended(cfg, through, key):
    """At most one metered request per poll, on free-only accounts. Preserve source evidence."""
    start = str(data.sessions(pd.Timestamp(through) - pd.Timedelta(days=3400), through).index[-2200].date())
    root = jobs.data_root() / "market-history" / through
    for symbol in cfg["axis"]:
        for kind in ("bars", "actions"):
            path = root / f"{symbol}-{kind}.json"
            if path.is_file():
                saved = data.load(path)
                sha = saved["sha256"]
                if (not re.fullmatch("[a-f0-9]{64}", sha)
                        or data.digest((jobs.data_root() / "raw" / PROVIDER / sha).read_bytes()) != sha):
                    raise ValueError("历史凭证无法复核")
                continue
            balance = json.loads(get("/query/v1/balance", key))
            if (balance.get("paid_bars") != 0 or balance.get("free_bars", 0) < 3000
                    or "1h" not in balance.get("free_timeframes", [])):
                return "仅使用免费额度，当前额度或账户类型不符", 21600
            query = dict(start=start, end=through)
            if kind == "bars":
                raw = get(f"/query/v1/bars/stocks/us/{symbol}/1d", key, query)
                bars = parse(raw, symbol)
                expected = set(data.sessions(start, through).index.strftime("%Y-%m-%d"))
                if set(bars) != expected:
                    raise ValueError("长历史日线仍有缺口")
            else:
                raw = get("/query/v1/corporate-actions", key, dict(query, ticker=symbol))
                if any(json.loads(line)["symbol"] != symbol for line in raw.splitlines()):
                    raise ValueError("公司行为证券不符")
            data.save(path, dict(source=PROVIDER, symbol=symbol, kind=kind, start=start, end=through,
                                 received=data.utc(), sha256=receipt(raw)))
            return "免费账户长历史及公司行为采集中", 65
    return "已暂存长历史和公司行为，待核验时点成分及训练快照", 21600


def status(db, cfg):
    row = jobs.sql(db, "SELECT body FROM free_daily_checks WHERE stream_id=?", (stream(cfg),)).fetchone()
    return json.loads(row["body"]) if row else None


def collect(cfg, days):
    center_rights.require([PROVIDER], "automated", "free")
    axis = cfg["axis"]
    if (not 4 <= len(axis) <= 30 or len(set(axis)) != len(axis) or "SPY" not in axis
            or not all(re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", s) for s in axis)):
        raise ValueError("免费行情要求 4 至 30 个有效证券代码")
    sid = stream(cfg)
    now = time.time()
    owner = uuid4().hex
    with jobs.connect() as db:
        if not jobs.sql(db, """INSERT INTO free_daily_checks VALUES(?,?,?,?,?)
            ON CONFLICT(stream_id) DO UPDATE SET owner=excluded.owner,next_try=excluded.next_try
            WHERE free_daily_checks.next_try<=?""", (sid, owner, now+900, data.utc(),
            json.dumps(dict(note="正在核验免费量价")), now)).rowcount:
            return
        existing = {(r["day"], r["symbol"]) for r in jobs.sql(db, """SELECT day,symbol
            FROM free_daily_prices WHERE stream_id=? AND day BETWEEN ? AND ?""", (sid, days[0], days[-1]))}
    note = "量价已齐，需分红拆股和历史成分证据"
    delay = 3600
    try:
        for symbol in axis:
            needed = [d for d in days if (d, symbol) not in existing]
            if not needed:
                continue
            raw = get(f"/api/v1/bars/stocks/us/{symbol}/1d")
            prices = parse(raw, symbol)
            sha = receipt(raw)
            stamp = data.utc()
            with jobs.connect() as db:
                lease = jobs.sql(db, "SELECT owner FROM free_daily_checks WHERE stream_id=?", (sid,)).fetchone()
                if lease["owner"] != owner:
                    return
                for day in needed:
                    if day in prices:
                        jobs.sql(db, """INSERT INTO free_daily_prices VALUES(?,?,?,?,?,?)
                            ON CONFLICT DO NOTHING""", (sid, day, symbol, stamp, sha,
                                                       json.dumps(prices[day], sort_keys=True)))
        key = os.getenv("MARKET_HISTORY_KEY", "").strip()
        if key:
            note, delay = extended(cfg, days[-1], key)
    except (ValueError, OSError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        # A transport or JSON error can include headers or part of a response.
        reason = str(exc) if type(exc) is ValueError and str(exc).startswith("日线接口 HTTP ") else type(exc).__name__
        note = "免费行情待重试 · " + reason
        delay = 1800
    with jobs.connect() as db:
        totals = {r["day"]: r["n"] for r in jobs.sql(db, """SELECT day,count(*) AS n FROM free_daily_prices
            WHERE stream_id=? AND day BETWEEN ? AND ? GROUP BY day""", (sid, days[0], days[-1]))}
        complete = [d for d in days if totals.get(d) == len(axis)]
        if len(complete) < len(days) and note.startswith("量价已齐"):
            note = "等待供应商补齐原始量价"
            delay = 1800
        next_try = time.time() + delay
        stamp = data.utc()
        info = dict(source=PROVIDER, start=days[0], through=days[-1], expected=len(axis)*len(days),
                    rows=sum(totals.values()), complete_days=len(complete), checked_at=stamp,
                    next_check=pd.Timestamp(next_try, unit="s", tz="UTC").isoformat(), note=note,
                    keyed=bool(os.getenv("MARKET_HISTORY_KEY", "").strip()), forward_eligible=False)
        body = json.dumps(info, ensure_ascii=False)
        if jobs.sql(db, """UPDATE free_daily_checks SET body=?,checked_at=?,next_try=?,owner=''
                WHERE stream_id=? AND owner=?""", (body, stamp, next_try, sid, owner)).rowcount:
            jobs.audit(db, "automation", "free-daily", body)


def poll():
    if os.getenv("AFQ_FREE_DAILY") != "1" or not runtime_control.active("data"):
        return
    with jobs.connect() as db:
        row = jobs.sql(db, "SELECT body FROM automation WHERE id=1 AND enabled=1").fetchone()
    if not row:
        return
    cfg = json.loads(row["body"])
    if not enabled(cfg):
        return
    now = pd.Timestamp(data.utc())
    due = feeds.clock(cfg["day"])[2]
    if now < feeds.clock(due)[0] + pd.Timedelta(minutes=5):
        return
    cal = data.sessions(due, now.date())
    days = cal.index[cal.close + pd.Timedelta(minutes=5) <= now].strftime("%Y-%m-%d").tolist()
    if days:
        collect(cfg, days)
