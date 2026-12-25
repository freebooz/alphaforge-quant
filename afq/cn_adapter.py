"""Licensed A-share file adapters and research-only checks, entirely outside order routing."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime, time
import io
import json
from pathlib import Path
import re
from typing import Callable
from uuid import uuid4
from zoneinfo import ZoneInfo

import pandas as pd

from .data import atomic, digest, load, save, utc
from .history import checksum

BOARDS = {
    ("XSHG", "main"): r"60[0135]\d{3}",
    ("XSHG", "star"): r"688\d{3}",
    ("XSHE", "main"): r"00[0123]\d{3}",
    ("XSHE", "chinext"): r"30[01]\d{3}",
}
PRICES = ("reference_fen", "open_fen", "high_fen", "low_fen", "close_fen")
FIELDS = (
    "date",
    "symbol",
    "board",
    "member",
    "status",
    "st",
    "listing_session",
    "action",
    "action_ref",
    *PRICES,
    "volume",
    "available_at",
)


@dataclass(frozen=True)
class Source:
    name: str
    license_ref: str
    fetch: Callable[[str], bytes]
    location: Path | None = None


def files(name: str, license_ref: str, folder: Path):
    def read(day):
        path = folder / f"{day}.csv"
        if (
            path.resolve().parent != folder.resolve()
            or path.stat().st_size > 8 * 1024**2
        ):
            raise ValueError("授予的数据目录或单日文件大小不符")
        return path.read_bytes()

    return Source(name, license_ref, read, folder.resolve())


def schedule(market, board, day, st):
    """Partial A-share limit-order mechanics. No B shares, funds, or special listings."""
    if (market, board) not in BOARDS or type(st) is not bool:
        raise ValueError("缺少适用的市场或板块规则")
    if (
        date.fromisoformat(day).isoformat() != day
        or not "2023-08-28" <= day <= "2026-12-31"
    ):
        raise ValueError("该日不在已录入规则覆盖范围内")
    recent = day >= "2026-07-06"
    pct = 20 if board != "main" else (5 if st and not recent else 10)
    return dict(
        market=market,
        board=board,
        version="2026-07-06" if recent else "2023-08-28",
        price_limit_pct=pct,
        minimum=200 if board == "star" else 100,
        step=1 if board == "star" else 100,
        sell_lag=1,
        transfer_ppm=10,
        stamp_sell_ppm=500,
        max_limit_order={"main": 1_000_000, "star": 100_000, "chinext": 300_000}[board],
    )


def price_band(reference_fen, pct):
    if type(reference_fen) is not int or reference_fen <= 0:
        raise ValueError("缺少交易所除权除息后适用参考价")
    # Half-up to one fen, with a minimum one-tick move.
    lower = min(reference_fen - 1, (reference_fen * (100 - pct) + 50) // 100)
    upper = max(reference_fen + 1, (reference_fen * (100 + pct) + 50) // 100)
    return max(1, lower), upper


def check_limit(
    row, quantity, price_fen, *, held, bought_today, commission_ppm, minimum_fen
):
    """Conservative, hypothetical limit-order filter. Never constructs a trade."""
    rules = schedule(row["market"], row["board"], row["date"], row["st"])
    if (
        not re.fullmatch(BOARDS[(row["market"], row["board"])], row["symbol"], re.ASCII)
        or row["rule"] != rules["version"]
        or type(row["member"]) is not bool
    ):
        raise ValueError("证券代码、规则版本或资格不一致")
    amounts = (quantity, price_fen, held, bought_today, commission_ppm, minimum_fen)
    if (
        not all(type(v) is int for v in amounts)
        or not quantity
        or price_fen <= 0
        or min(held, bought_today, commission_ppm, minimum_fen) < 0
        or bought_today > held
    ):
        raise ValueError("数量、价格、在手持仓或佣金参数无效")
    if (
        row["status"] != "open"
        or row["listing_session"] <= 5
        or row["action"] not in ("none", "ex")
    ):
        raise ValueError("非正常交易日或公司行动未核实")
    if row["action"] == "ex" and not row["action_ref"]:
        raise ValueError("除权除息缺少凭据")
    if quantity > 0 and (row["st"] or not row["member"]):
        raise ValueError("研究风控禁止新增风险警示或非成分股")
    if quantity < 0 and -quantity > held - bought_today:
        raise ValueError("T+1 可卖数量不足")
    if abs(quantity) > rules["max_limit_order"]:
        raise ValueError("超过单笔限价数量")
    if abs(quantity) < rules["minimum"] or abs(quantity) % rules["step"]:
        if quantity > 0 or -quantity != held - bought_today:
            raise ValueError("申报单位不符或零股未一次卖出")
    lo, hi = price_band(row["reference_fen"], rules["price_limit_pct"])
    if (
        not lo <= price_fen <= hi
        or (quantity > 0 and price_fen == hi)
        or (quantity < 0 and price_fen == lo)
    ):
        raise ValueError("超出涨跌幅或封板成交缺乏证据")
    value = abs(quantity) * price_fen

    def fee(rate):
        return (value * rate + 500_000) // 1_000_000

    return dict(
        rules=rules,
        hypothetical=True,
        executable=False,
        transfer_fen=fee(rules["transfer_ppm"]),
        stamp_fen=fee(rules["stamp_sell_ppm"]) if quantity < 0 else 0,
        commission_fen=max(minimum_fen, fee(commission_ppm)),
    )


def normalize(market, day, raw, received, symbols):
    if not 0 < len(raw) <= 8 * 1024**2:
        raise ValueError("文件过大或无内容")
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    if tuple(rows.fieldnames or ()) != FIELDS:
        raise ValueError("授权日线字段或顺序有误")
    close = datetime.combine(
        date.fromisoformat(day), time(15), ZoneInfo("Asia/Shanghai")
    )
    parsed = {}
    for raw_row in rows:
        r = dict(raw_row)
        code = r["symbol"]
        board = r["board"]
        if (
            None in r
            or None in r.values()
            or r["date"] != day
            or code in parsed
            or (market, board) not in BOARDS
            or not re.fullmatch(BOARDS[(market, board)], code, re.ASCII)
        ):
            raise ValueError("市场、板块、证券代码、交易日或唯一键不符")
        at = datetime.fromisoformat(r["available_at"])
        if at.tzinfo is None or not close <= at <= datetime.fromisoformat(received):
            raise ValueError("未收盘或可见时间超出接收时点")
        for k in ("member", "st"):
            if r[k] not in ("0", "1"):
                raise ValueError("缺少成分或风险警示标记")
            r[k] = r[k] == "1"
        rules = schedule(market, board, day, r["st"])
        r.update(market=market, rule=rules["version"])
        if r["status"] not in ("open", "halt", "prelisting", "delisted"):
            raise ValueError("交易状态不明")
        if r["status"] in ("prelisting", "delisted") and r["member"]:
            raise ValueError("非上市期间不能是有效成员")
        if r["action"] not in ("none", "ex", "pending") or (
            r["action"] == "ex" and not r["action_ref"]
        ):
            raise ValueError("公司行动不完整")
        if not re.fullmatch(r"[0-9]{1,6}", r["listing_session"]):
            raise ValueError("须提供上市交易日序号")
        r["listing_session"] = int(r["listing_session"])
        if (r["status"] == "prelisting") != (r["listing_session"] == 0):
            raise ValueError("上市交易日序号与状态冲突")
        for k in (*PRICES, "volume"):
            if r["status"] == "open":
                if not re.fullmatch(r"[1-9][0-9]{0,14}", r[k]):
                    raise ValueError("量价必须以正整数股或分记录")
                r[k] = int(r[k])
            elif r[k]:
                raise ValueError("无交易记录不得补造量价")
            else:
                r[k] = None
        if r["status"] == "open":
            ref, opening, high, low, closing = (r[k] for k in PRICES)
            if high < max(opening, closing) or low > min(opening, closing):
                raise ValueError("最高或最低价不符")
            if r["listing_session"] > 5 and r["action"] != "pending":
                lo, hi = price_band(ref, rules["price_limit_pct"])
                if low < lo or high > hi:
                    raise ValueError("日线超出适用涨跌幅")
        parsed[code] = r
    if not symbols or len(symbols) != len(set(symbols)) or set(parsed) != set(symbols):
        raise ValueError("应到证券与实到不一致")
    return [parsed[k] for k in sorted(parsed)]


def _get(source, day, retries):
    for attempt in range(1, retries + 2):
        try:
            return source.fetch(day), attempt
        except (TimeoutError, ConnectionError, FileNotFoundError):
            if attempt > retries:
                raise


def collect(
    folder: Path,
    market,
    calendar_ref,
    calendar_sessions,
    sessions,
    sources,
    version,
    *,
    retries=2,
):
    """One immutable directory per completed date. A new version is required for revisions."""
    if (
        market not in ("XSHG", "XSHE")
        or not calendar_ref
        or not version
        or not sessions
    ):
        raise ValueError("需要独立市场日历、版本和逐日证券清单")
    first, last = min(sessions), max(sessions)
    if (
        not calendar_ref.startswith(market + "-")
        or calendar_sessions != sorted(set(calendar_sessions))
        or [d for d in calendar_sessions if first <= d <= last] != sorted(sessions)
        or any(
            date.fromisoformat(d).isoformat() != d
            or date.fromisoformat(d).weekday() > 4
            for d in calendar_sessions
        )
    ):
        raise ValueError("交易日未覆盖所选市场日历或区间断档")
    locations = [s.location for s in sources if s.location is not None]
    if (
        not 0 <= retries <= 5
        or len(sources) < 2
        or len(set(locations)) != len(locations)
        or len(set(s.name for s in sources)) != len(sources)
        or any(not s.name.strip() or not s.license_ref.strip() for s in sources)
    ):
        raise ValueError("至少需要两个独立来源及各自的授权引用")
    inputs = [dict(source=s.name, license_ref=s.license_ref) for s in sources]
    contract = dict(
        market=market,
        calendar=calendar_ref,
        calendar_sha256=digest(json.dumps(calendar_sessions).encode("ascii")),
        version=version,
        sources=inputs,
        currency="CNY",
        timezone="Asia/Shanghai",
        basis="unadjusted-regular-session",
    )
    stream = digest(json.dumps(contract, sort_keys=True).encode("utf8"))[:24]
    root = folder / "cn-research" / market / stream
    root.mkdir(parents=True, exist_ok=True)
    snapshots = []
    for day, symbols in sorted(sessions.items()):
        dest = root / day
        expected = sorted(symbols)
        if dest.exists():
            manifest = load(dest / "manifest.json")
            if (
                manifest["contract"] != contract
                or manifest["symbols"] != expected
                or manifest["day"] != day
                or manifest["forward_eligible"] is not False
                or checksum(dest / "bars.parquet") != manifest["parquet_sha256"]
                or len(manifest["proofs"]) != len(sources)
                or any(
                    checksum(dest / f"{i}.csv") != proof["sha256"]
                    for i, proof in enumerate(manifest["proofs"])
                )
            ):
                raise ValueError("断点校验失败，禁止覆盖旧版")
            snapshots.append(manifest)
            continue
        pending = root / ("pending-" + uuid4().hex)
        pending.mkdir()
        try:
            proofs = []
            data = None
            visible = {}
            for i, source in enumerate(sources):
                started = utc()
                payload, count = _get(source, day, retries)
                received = utc()
                atomic(pending / f"{i}.csv", payload)
                proofs.append(
                    dict(
                        source=source.name,
                        sha256=digest(payload),
                        started=started,
                        received=received,
                        attempts=count,
                    )
                )
                rows = normalize(market, day, payload, received, expected)
                for r in rows:
                    at = pd.Timestamp(r.pop("available_at")).tz_convert("UTC")
                    visible[r["symbol"]] = max(visible.get(r["symbol"], at), at)
                if data is not None and data != rows:
                    raise ValueError("多源核验冲突")
                data = rows
            table = pd.DataFrame(data)
            table["available_at"] = table.symbol.map(visible)
            table["received"] = max(item["received"] for item in proofs)
            for key in (*PRICES, "volume"):
                table[key] = table[key].astype("Int64")
            table.to_parquet(pending / "bars.parquet", index=False)
            manifest = dict(
                day=day,
                contract=contract,
                symbols=expected,
                proofs=proofs,
                as_of=table["received"].iloc[0],
                forward_eligible=False,
                parquet_sha256=checksum(pending / "bars.parquet"),
            )
            save(pending / "manifest.json", manifest)
            pending.rename(dest)
            snapshots.append(manifest)
        except Exception as exc:
            save(
                pending / "quarantine.json",
                dict(
                    day=day, contract=contract, error=type(exc).__name__, proofs=proofs
                ),
            )
            raise
    return snapshots


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="沪深双源授权文件隔离核验")
    parser.add_argument("contract", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cfg = load(args.contract)
    feeds = [
        files(v["name"], v["license_ref"], args.contract.parent / v["folder"])
        for v in cfg.pop("sources")
    ]
    results = collect(args.output, sources=feeds, **cfg)
    print(f"核验 {len(results)} 个交易日，仅供研究")
