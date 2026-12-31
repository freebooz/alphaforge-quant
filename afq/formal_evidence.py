"""Partial inputs to research. Never expand an observation to unobserved dates."""

import csv
from datetime import date
import io
import json
import re
import tempfile
import zipfile

import exchange_calendars as xc
import pandas as pd

from . import (
    center_rights,
    daily_archive,
    data,
    history,
    jobs,
    lake,
    rooms,
    runtime_control,
)

US_HASHES = {
    "LICENSE": "63cbd75acedfefbb0066276292d896d9f94916e85d33c1064d1e1cf4c835475e",
    "sp_500_historical_components.csv": "02f37a12c11f82218fce422ecf7d95fae1074bd96e664c262a5ea42c120d5fe9",
}
PROVIDER = {"US": "sp500_components", "HK": "hk_daily_v1"}


def components(files, folder):
    for name, sha in US_HASHES.items():
        raw = files[name].replace(b"\r\n", b"\n")
        if data.digest(raw) != sha:
            raise ValueError("历史成分版本或许可文件不符")
        data.atomic(folder / sha, raw)
    rows = {}
    conflicts = set()
    csv_raw = files["sp_500_historical_components.csv"]
    for row in csv.DictReader(io.StringIO(csv_raw.decode())):
        day = date.fromisoformat(row["date"])
        tickers = row["tickers"].split(",")
        names = tuple(sorted(set(tickers)))
        if (
            len(names) != len(tickers)
            or len(names) < 490
            or len(names) > 520
            or not all(re.fullmatch(rooms.DEFAULT.pattern, s) for s in names)
            or rows.setdefault(day, names) != names
        ):
            conflicts.add(day)
    sessions = set(data.sessions(min(rows), max(rows)).index.date)
    days = sorted(sessions.intersection(rows) - conflicts)
    sessions = {d for d in sessions if days[0] <= d <= days[-1]}
    frame = pd.DataFrame({"day": days, "tickers": [list(rows[d]) for d in days]})
    return frame, dict(
        first=str(days[0]),
        last=str(days[-1]),
        days=len(days),
        missing=len(sessions) - len(days),
        rejected_dates=len(conflicts),
        rows=sum(len(rows[d]) for d in days),
        sources=US_HASHES,
    )


def hk_prices(folder):
    from .daily_import import HK_SHA

    src = jobs.ROOT / "raw" / "hk_daily_v1" / "hk1.zip"
    if history.checksum(src) != HK_SHA:
        raise ValueError("港股原始文件版本不符")
    sessions = xc.get_calendar("XHKG", start="2000-01-01", end="2024-06-01").sessions
    calendar = pd.DataFrame({"day": sessions.strftime("%Y-%m-%d")})
    with tempfile.TemporaryDirectory(dir=folder) as tmp, lake.engine() as con:
        con.execute("SET temp_directory=?", [tmp])
        con.register("calendar", calendar)
        with (
            zipfile.ZipFile(src) as z,
            z.open("HK Stock Market 2000-2024.csv") as stream,
        ):
            for part in pd.read_csv(
                stream,
                chunksize=100000,
                usecols=["Date", "Ticker", "Open", "High", "Low", "Close", "Volume"],
            ):
                con.register("batch", part)
                con.execute(
                    "CREATE TABLE IF NOT EXISTS prices AS SELECT * FROM batch LIMIT 0"
                )
                con.execute("INSERT INTO prices SELECT * FROM batch")
        con.execute(r"""CREATE TABLE valid AS
            SELECT day, '0'||left(Ticker,4) AS symbol, Open,High,Low,Close,Volume
            FROM (SELECT *,count(*) OVER(PARTITION BY Date,Ticker) AS n FROM prices)
            JOIN calendar ON Date=day WHERE n=1 AND regexp_full_match(Ticker,'[0-9]{4}\.HK')
            AND isfinite(High) AND isfinite(Low) AND isfinite(Open) AND isfinite(Close)
            AND Low>0 AND Low<=least(Open,Close) AND High>=greatest(Open,Close)
            AND isfinite(Volume) AND Volume>0 AND Volume=floor(Volume)""")
        first, last, rows, symbols, days, benchmark = (
            con.execute("""SELECT min(day),max(day),count(*),
            count(distinct symbol),count(distinct day),count(*) FILTER(WHERE symbol='02800') FROM valid""").fetchone()
        )
        total = con.execute("SELECT count(*) FROM prices").fetchone()[0]
        frame = (
            con.execute("SELECT * FROM valid ORDER BY symbol,day")
            .df()
            .rename(columns=str.lower)
        )
        return frame, dict(
            first=first,
            last=last,
            rows=rows,
            days=days,
            symbols=symbols,
            excluded=total - rows,
            benchmark=benchmark,
            sources={"hk1.zip": HK_SHA},
        )


def publish(market, files):
    jobs.check_mode()
    if not runtime_control.active("data"):
        raise ValueError("数据采集已暂停")
    if market == "CN":
        from . import formal_cn

        with rooms.activate(rooms.Room("owner", "CN")):
            return formal_cn.ingest(files)
    source = PROVIDER[market]
    center_rights.require([source], "automated")
    folder = jobs.ROOT / "research-evidence" / market
    folder.mkdir(parents=True, exist_ok=True)
    frame, meta = components(files, folder) if market == "US" else hk_prices(folder)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        from pathlib import Path

        path = Path(tmp) / "inputs.parquet"
        frame.to_parquet(path, index=False)
        sha = history.checksum(path)
        path.replace(folder / (sha + ".parquet"))
    meta.update(market=market, provider=source, sha256=sha, forward_eligible=False)
    body = daily_archive.encode(meta)
    version = data.digest(body)
    data.atomic(folder / (version + ".json"), body)
    with jobs.connect() as db:
        if not runtime_control.allowed(db, "data"):
            raise ValueError("数据采集已暂停")
        jobs.sql(
            db,
            "INSERT INTO ws_imports VALUES(?,?) ON CONFLICT DO NOTHING",
            (f"evidence-v1:{market}:" + version, data.utc()),
        )
    return meta


def latest(market):
    source = PROVIDER[market]
    prefix = f"evidence-v1:{market}:"
    with rooms.activate(rooms.DEFAULT), jobs.connect() as db:
        row = jobs.sql(
            db,
            "SELECT snapshot FROM ws_imports WHERE snapshot LIKE ? ORDER BY imported DESC LIMIT 1",
            (prefix + "%",),
        ).fetchone()
    if not row:
        return None
    center_rights.require([source])
    version = row["snapshot"][len(prefix) :]
    if not re.fullmatch("[a-f0-9]{64}", version):
        raise ValueError("研究登记无效")
    folder = jobs.ROOT / "research-evidence" / market
    body = (folder / (version + ".json")).read_bytes()
    meta = json.loads(body)
    if (
        data.digest(body) != version
        or meta["provider"] != source
        or meta["market"] != market
        or not re.fullmatch("[a-f0-9]{64}", meta["sha256"])
    ):
        raise ValueError("研究归档来源或摘要异常")
    path = folder / (meta["sha256"] + ".parquet")
    stat = path.stat()
    daily_archive._checked(
        path,
        meta["sha256"],
        (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns),
    )
    return meta


def notes():
    from . import research_crosscheck

    market = rooms.current.get().market
    try:
        extra = research_crosscheck.notes(market)
        if market == "CN":
            return extra
        meta = latest(market)
        if not meta:
            return extra
        span = f"{meta['first']} 至 {meta['last']}"
        if market == "HK":
            return [
                f"港股历史量价候选 · {span} · {meta['symbols']:,} 个代码 · {meta['rows']:,} 条 · 02800 共 {meta['benchmark']} 条",
                *extra,
                "缺少基准完整行情、逐日成分与公司行动，未进入训练或持续模拟。",
            ]
        return [
            f"标普 500 社区成分记录 · {span} · {meta['days']:,} 个交易日 · 区间内缺 {meta['missing']:,} 日",
            *extra,
            "仅保留有记录的日期。长历史行情及拆股、分红须另行核验，未进入训练或持续模拟。",
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return ["研究证据无法核验，已停止使用。"]
