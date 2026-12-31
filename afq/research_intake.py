"""Freeze authorized research packets without changing the timely paper feed.

Publish daily.csv first, then manifest.json in inbox/research/YYYY-MM-DD/.
The manifest binds source, sha256, membership_ref, actions_ref and an optional
fill_market_history boolean. The CSV includes explicit membership, actions,
source availability and unadjusted bars. Only whole missing OHLCV groups
can be filled, and each must have a matching archived provider response.
"""
import io
import json
import re
from .rooms import cached as lru_cache

import pandas as pd

from . import center_rights, data, free_daily, jobs, model_readiness

PURPOSES = ("automated", "training", "validation", "backtest", "factor")


def _fill(frame, cfg, through):
    provider = free_daily.PROVIDER
    price = list(free_daily.FIELDS)
    missing = frame[price].isna()
    if (missing.any(axis=1) != missing.all(axis=1)).any():
        raise ValueError("拒绝拼接不完整的单条量价")
    with jobs.connect() as db:
        rows = {(r["day"], r["symbol"]): r for r in jobs.sql(
            db, """SELECT day,symbol,sha256,body FROM free_daily_prices
                WHERE stream_id=? AND day BETWEEN ? AND ?""",
            (free_daily.stream(cfg), frame.date.min(), through))}
    proofs = set()
    preview = None

    @lru_cache(maxsize=32)
    def verified(sha, symbol):
        if not re.fullmatch("[a-f0-9]{64}", sha):
            raise ValueError("量价凭证编号无效")
        raw = (jobs.data_root() / "raw" / provider / sha).read_bytes()
        if data.digest(raw) != sha:
            raise ValueError("量价凭证摘要冲突")
        proofs.add(sha)
        return free_daily.parse(raw, symbol)

    for i in frame.index[missing.all(axis=1)]:
        day, symbol = frame.at[i, "date"], frame.at[i, "symbol"]
        row = rows.get((day, symbol))
        if row:
            bar = verified(row["sha256"], symbol).get(day)
            if not bar or bar != json.loads(row["body"]):
                raise ValueError("缓存量价与原始凭证冲突")
        else:
            path = jobs.data_root() / "market-history" / through / f"{symbol}-bars.json"
            if path.is_file():
                bar = verified(data.load(path)["sha256"], symbol).get(day)
            else:
                from . import daily_archive, rooms
                if rooms.current.get()!=rooms.DEFAULT:
                    raise ValueError(f"等待原始量价 {day} {symbol}")
                if preview is None:
                    with jobs.connect() as db:
                        archive=daily_archive.latest(db,"US")
                    preview=(archive or {}).get("evidence",{}).get("receipts",{})
                receipt=preview.get(symbol)
                if not receipt or (receipt["symbol"],receipt["source"],receipt["kind"])!=(symbol,provider,"bars") or not receipt["start"]<=day<=receipt["end"]:
                    raise ValueError(f"等待原始量价 {day} {symbol}")
                bar=verified(receipt["sha256"],symbol).get(day)
            if not bar:
                raise ValueError(f"长历史缺口 {day} {symbol}")
        frame.loc[i, price] = [bar[k] for k in price]
    return sorted(proofs)


def freeze(cfg, through):
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", through):
        raise ValueError("冻结日期无效")
    folder = jobs.data_root() / "inbox" / "research" / through
    manifest = folder / "manifest.json"
    if not manifest.is_file():
        return None
    declaration = manifest.read_bytes()
    spec = json.loads(declaration)
    if (not isinstance(spec, dict) or spec.get("source") not in ("local", "crsp")
            or type(spec.get("fill_market_history", False)) is not bool
            or not all(isinstance(spec.get(k), str) and spec[k].strip()
                       for k in ("membership_ref", "actions_ref"))):
        raise ValueError("缺少已登记来源、历史成分或公司行为凭证")
    sources = [spec["source"]]
    if spec.get("fill_market_history"):
        sources.append(free_daily.PROVIDER)
    center_rights.require(sources, *PURPOSES)
    buf = (folder / "daily.csv").read_bytes()
    if spec.get("sha256") != data.digest(buf):
        raise ValueError("研究证据包摘要不符")
    from . import rooms
    frame = pd.read_csv(io.BytesIO(buf), dtype={"symbol": str})
    required = {"date", "symbol", "member", "split", "dividend", "available_at", *free_daily.FIELDS}
    if not required.issubset(frame.columns) or frame.empty or frame.duplicated(["date","symbol"]).any():
        raise ValueError("研究证据包缺少字段或包含重复日线")
    if (not frame.symbol.isin(cfg["axis"]).all() or set(frame.symbol) != set(cfg["axis"])
            or not frame.symbol.str.fullmatch(rooms.current.get().pattern, na=False).all()
            or not frame.date.str.fullmatch(r"\d{4}-\d\d-\d\d", na=False).all()
            or frame.date.max() != through):
        raise ValueError("研究证券池或截止日不符")
    proofs = _fill(frame, cfg, through) if spec.get("fill_market_history") else []
    bars = data.validate(frame)
    if bars.date.nunique() < 2100:
        raise ValueError("研究包不足 2100 个完整交易日")
    packet = data.digest(declaration)
    root = jobs.data_root() / "research-packets" / packet
    data.atomic(root / "manifest.json", declaration)
    data.atomic(root / "daily.csv", buf)
    merged = frame.to_csv(index=False, lineterminator="\n").encode()
    path = root / data.digest(merged) / "bars.csv"
    data.atomic(path, merged)
    _, meta = data.snapshot(jobs.data_root(), path, True, dataset=dict(
        center_sources=sources, packet=packet, receipts=proofs))
    check = model_readiness.check_snapshot(jobs.data_root(), meta)
    if not check["ready"]:
        raise ValueError(check["reasons"][0])
    return meta
