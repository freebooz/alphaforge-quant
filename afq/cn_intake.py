"""Evidence-bound mainland file intake. Output remains isolated from US data and trading."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from . import cn_adapter
from .docproof import reviewed, local, label, proof
from .data import digest, utc

# Both venues independently published the same statutory closures in 2026.
NOTICES = {
    "XSHG": "https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml",
    "XSHE": "https://investor.szse.cn/disclosure/notice/general/t20251222_618087.html",
}
CLOSED_2026 = (
    (101, 103),
    (215, 223),
    (404, 406),
    (501, 505),
    (619, 621),
    (925, 927),
    (1001, 1007),
)
REQUIRED = {
    "local_retention",
    "historical_research",
    "cross_validation",
    "unadjusted_daily_equities",
}


def calendar_2026(market):
    if market not in NOTICES:
        raise ValueError("不支持的交易所")
    result = []
    day = date(2026, 1, 1)
    while day.year == 2026:
        code = day.month * 100 + day.day
        if day.weekday() < 5 and not any(lo <= code <= hi for lo, hi in CLOSED_2026):
            result.append(day.isoformat())
        day += timedelta(days=1)
    return result


def intake(path: Path, output: Path):
    raw = path.read_bytes()
    cfg = json.loads(raw)
    reviewed(cfg)
    base = path.parent
    market = cfg["market"]
    cal = calendar_2026(market)
    days = cfg["sessions"]
    if (
        not days
        or not set(days) <= set(cal)
        or not all(isinstance(a, list) and a for a in days.values())
    ):
        raise ValueError("不在所选市场已核对的 2026 年交易日内")
    if cfg["independent_origins"] is not True:
        raise ValueError("缺少独立上游来源复核")
    review_hash = proof(base, cfg["independence_review"])
    now = datetime.fromisoformat(utc()).astimezone(ZoneInfo("Asia/Shanghai")).date()
    feeds = []
    seen = {k: set() for k in ("publisher", "origin", "name", "license")}
    files = set()
    for vendor in cfg["sources"]:
        license_hash = proof(base, vendor["license"])
        for key in seen:
            value = license_hash if key == "license" else label(vendor[key]).casefold()
            if value in seen[key] or value == review_hash:
                raise ValueError("来源、上游或许可凭据重复")
            seen[key].add(value)
        if (
            market not in vendor["markets"]
            or not isinstance(vendor["markets"], list)
            or not REQUIRED.issubset(vendor["rights"])
            or not date.fromisoformat(vendor["use_from"])
            <= now
            <= date.fromisoformat(vendor["use_until"])
            or not date.fromisoformat(vendor["history_from"])
            <= date.fromisoformat(min(days))
            or date.fromisoformat(vendor["history_until"])
            < date.fromisoformat(max(days))
        ):
            raise ValueError("许可范围或期限不足")
        directory = local(base, vendor["folder"])
        source = cn_adapter.files(vendor["name"], license_hash, directory)
        hashes = vendor["daily_sha256"]
        if set(hashes) != set(days):
            raise ValueError("授权清单未覆盖所有日期")
        for day in days:
            daily = local(directory, day + ".csv")
            info = daily.stat()
            ident = (info.st_dev, info.st_ino)
            if ident in files:
                raise ValueError("禁止重复使用同一物理文件")
            files.add(ident)
            if digest(source.fetch(day)) != hashes[day]:
                raise ValueError("供应商原件与清单不一致")

        def read(day, source=source, hashes=hashes):
            body = source.fetch(day)
            if digest(body) != hashes[day]:
                raise ValueError("采集时原件发生改变")
            return body

        feeds.append(
            cn_adapter.Source(source.name, source.license_ref, read, directory)
        )
    # The contract digest binds the symbol sets, all files, upstream declarations,
    # rights, reviewer and evidence. Never copy agreements or personal details to the API.
    snapshots = cn_adapter.collect(
        output,
        market,
        market + "-" + NOTICES[market],
        cal,
        days,
        feeds,
        "reviewed-2026-" + digest(raw),
        retries=0,
    )
    for item in snapshots:
        for vendor, payload in zip(cfg["sources"], item["proofs"], strict=True):
            if payload["sha256"] != vendor["daily_sha256"][item["day"]]:
                raise ValueError("隔离文件已偏离许可清单")
    return snapshots


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("contract", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = intake(args.contract, args.output)
    print("授权文件核对日数", len(result), "仅限隔离研究，禁止交易")
