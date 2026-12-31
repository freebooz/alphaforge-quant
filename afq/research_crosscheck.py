"""Archive monthly index observations and short-window vendor bars for cross-checks only."""

import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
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

MONTHLY = {
    "HK": "b7b9bb411f5829b77f5b9c90e7824637a44c50d82452ab12abe8815aa68310d7",
    "US": "4851e8d4b85ce3947b571b94358963f7f5129bd27baef53d2f86c301642fb604",
}
LICENSE = "cf1bc88a5f7e77ec6d52da625f58beefb632300ee483a6a723af4ff415c1be55"
BARS = "f2c04dac6e4d20da2f8f4dd5b096333b16b63bdd0d1a1f5bb7b97e7025b5fb0e"


def monthly(market, files):
    digest = hashlib.sha256()
    accepted = {}
    for month, body in sorted(files.items()):
        if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", month):
            raise ValueError("无效月份")
        digest.update((month + body).encode())
        symbols = [v["Symbol"] for v in json.loads(body)]
        pattern = r"\d{4}\.HK" if market == "HK" else rooms.DEFAULT.pattern
        if (
            symbols
            and len(symbols) == len(set(symbols))
            and all(isinstance(s, str) and re.fullmatch(pattern, s) for s in symbols)
        ):
            accepted[month] = symbols
    if digest.hexdigest() != MONTHLY[market]:
        raise ValueError("月度成分摘要不符")
    return accepted


def publish(stream):
    jobs.check_mode()
    if not runtime_control.active("data"):
        raise ValueError("数据采集已暂停")
    center_rights.require(["dojo_kline", "monthly_index"], "automated")
    root = jobs.ROOT / "research-evidence" / "cross-check"
    root.mkdir(parents=True, exist_ok=True)
    doc = json.loads(stream.readline(5000000))
    if data.digest(doc["LICENSE"].encode()) != LICENSE:
        raise ValueError("月度成分许可文件不符")
    validated = {m: monthly(m, doc[m]) for m in MONTHLY}
    path = root / (BARS + ".parquet")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        part = Path(tmp) / "source.parquet"
        with part.open("wb") as f:
            shutil.copyfileobj(stream, f, 1024 * 1024)
        if history.checksum(part) != BARS:
            raise ValueError("短期行情版本不符")
        part.replace(path)
    data.save(root / "monthly.json", doc)
    results = {}
    for market, pattern in (
        ("CN", r"\d{6}\.(SS|SZ)"),
        ("US", rooms.DEFAULT.pattern),
        ("HK", r"\d{4}\.HK"),
    ):
        room = rooms.Room("owner", market)
        benchmark = {"CN": "510300.SS", "US": "SPY", "HK": "2800.HK"}[market]
        with rooms.activate(room):
            days = data.sessions("2025-01-01", "2026-12-31")
        cal = days.loc[days.close <= pd.Timestamp.now(tz="UTC")].reset_index()
        cal.columns = ["day", "open", "close"]
        with lake.engine() as con:
            con.register("calendar", cal)
            first, last, bars, divs, splits = con.execute(
                """
            SELECT min(bar_time),max(bar_time),countif(symbol=?),
              countif(dividends>0 AND isfinite(dividends)),
              countif(splits>0 AND splits<>1 AND isfinite(splits))
            FROM (SELECT symbol,bar_time,dividends,splits,count(*) OVER(PARTITION BY symbol,bar_time) AS n
                FROM read_parquet(?) WHERE regexp_full_match(symbol,?) AND kline_t='1D')
                JOIN calendar ON day=bar_time WHERE n=1""",
                [benchmark, str(path), pattern],
            ).fetchone()
        months = validated.get(market, {})
        results[market] = dict(
            first=str(first.date()),
            last=str(last.date()),
            benchmark=bars,
            dividends=divs,
            splits=splits,
            months=len(months),
            from_month=min(months, default=None),
            to_month=max(months, default=None),
            rejected=len(doc.get(market, {})) - len(months),
        )
    meta = dict(data=BARS, monthly=MONTHLY, coverage=results, forward_eligible=False)
    raw = daily_archive.encode(meta)
    version = data.digest(raw)
    data.atomic(root / (version + ".json"), raw)
    with jobs.connect() as db:
        if not runtime_control.allowed(db, "data"):
            raise ValueError("数据采集已暂停")
        jobs.sql(
            db,
            "INSERT INTO ws_imports VALUES(?,?) ON CONFLICT DO NOTHING",
            ("cross-check-v1:" + version, data.utc()),
        )
    return results


def notes(market):
    root = jobs.ROOT / "research-evidence" / "cross-check"
    if not root.is_dir():
        return []
    with rooms.activate(rooms.DEFAULT), jobs.connect() as db:
        row = jobs.sql(
            db,
            "SELECT snapshot FROM ws_imports WHERE snapshot LIKE ? ORDER BY imported DESC LIMIT 1",
            ("cross-check-v1:%",),
        ).fetchone()
    if not row:
        return []
    version = row["snapshot"].split(":")[-1]
    if not re.fullmatch("[a-f0-9]{64}", version):
        raise ValueError("交叉核验版本不符")
    center_rights.require(["dojo_kline", "monthly_index"])
    raw = (root / (version + ".json")).read_bytes()
    meta = json.loads(raw)
    if (
        data.digest(raw) != version
        or meta["data"] != BARS
        or meta["monthly"] != MONTHLY
    ):
        raise ValueError("交叉核验清单错误")
    path = root / (BARS + ".parquet")
    stat = path.stat()
    daily_archive._checked(
        path, BARS, (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    )
    out = meta["coverage"][market]
    result = [
        f"AlphaDojo 核对资料 · {out['first']} 至 {out['last']} · 基准 {out['benchmark']} 条 · 分红标记 {out['dividends']:,} 条 · 拆合股标记 {out['splits']:,} 条。复权口径和派息日尚未核实，不拼接至正式行情。"
    ]
    if out["months"]:
        count = len(monthly(market, data.load(root / "monthly.json")[market]))
        if count != out["months"]:
            raise ValueError("月度记录数不匹配")
        result.append(
            f"月度成分核对 · {out['from_month']} 至 {out['to_month']} · 可用 {count} 个月 · 排除 {out['rejected']} 个月。仅按观测月份保存，不推定逐日生效日期。"
        )
    return result


if __name__ == "__main__":
    print(json.dumps(publish(sys.stdin.buffer)))
