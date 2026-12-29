"""Long-horizon research archive. Never trade an index close or a carried price."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import os
import shutil
from uuid import uuid4
import time

import duckdb
import numpy as np
import pandas as pd
import requests
from .data import atomic, digest, load, save, sessions, utc, SYMBOLS

RELEASE = "https://github.com/Johnbrick123/sp500-data/releases/download/data/"
FEEDS = {
    f: RELEASE + f
    for f in [
        "prices.parquet",
        "membership_intervals.parquet",
        "no_trade_days.csv",
        "exit_gaps.csv",
        "recycled_tickers.csv",
    ]
}
FEEDS["daily_prices.parquet"] = (
    "https://raw.githubusercontent.com/HerdingAI/stock-price-returns/main/output/daily_prices.parquet"
)
FEEDS["SPX.csv"] = (
    "https://cdn.cboe.com/api/global/us_indices/daily_prices/SPX_History.csv"
)


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def pull(cache, name, url):
    """Resume a large download only if the server returns the same object version."""
    from .center_rights import archive_download
    if not archive_download():
        raise ValueError("历史归档下载未获授权")
    size_limit = 512 * 1024**2
    step = 1024**2
    with requests.get(
        url, headers={"Range": "bytes=0-511"}, stream=True, timeout=(12, 60)
    ) as r:
        r.raise_for_status()
        last_modified = r.headers.get("Last-Modified")
        partial = r.status_code == 206
        version = r.headers.get("ETag")
        link = r.url
        if not link.startswith("https://"):
            raise ValueError("仅支持 HTTPS 数据源")
        if not partial:
            buf = bytearray()
            for part in r.iter_content(step):
                buf.extend(part)
                if len(buf) > size_limit:
                    raise ValueError("文件过大")
            atomic(cache / name, buf)
        else:
            size = int(r.headers["Content-Range"].split("/")[-1])
            if not 0 < size <= size_limit:
                raise ValueError("无效的文件大小")
    if partial:
        if size > step and not version:
            raise ValueError("无法锁定远端文件版本")
        part_dir = cache / "parts" / name / digest(str(version).encode())[:16]

        def fetch(i):
            target = part_dir / str(i)
            end = min(i + step, size) - 1
            if version and target.is_file() and target.stat().st_size == end - i + 1:
                return target
            for attempt in range(4):
                try:
                    resp = requests.get(
                        link, headers={"Range": f"bytes={i}-{end}"}, timeout=(10, 70)
                    )
                    if (
                        resp.status_code != 206
                        or resp.headers.get("Content-Range")
                        != f"bytes {i}-{end}/{size}"
                        or resp.headers.get("ETag") != version
                        or len(resp.content) != end - i + 1
                    ):
                        raise ValueError("分段下载时数据发生变化")
                    atomic(target, resp.content)
                    return target
                except (requests.RequestException, ValueError):
                    if attempt == 3:
                        raise RuntimeError(f"分段下载未完成 {name} {i}") from None
                    time.sleep(2**attempt)

        with ThreadPoolExecutor(4) as pool:
            parts = list(pool.map(fetch, range(0, size, step)))
        with TemporaryDirectory(dir=cache) as temp:
            full = Path(temp) / name
            with full.open("wb") as output:
                for part in parts:
                    output.write(part.read_bytes())
            os.replace(full, cache / name)
    record = dict(
        name=name,
        url=url,
        sha256=checksum(cache / name),
        bytes=(cache / name).stat().st_size,
        ingested_at=utc(),
        last_modified=last_modified,
    )
    save(cache / (name + ".json"), record)


def acquire(root, end, offline, refresh=()):
    base = root / "raw" / "history"
    pointer = base / (end + ".json")
    source = base / (load(pointer)["cache"] if pointer.exists() else end)
    if source.resolve().parent != base.resolve():
        raise ValueError("无效原始数据版本")
    if refresh and (offline or set(refresh) - set(FEEDS)):
        raise ValueError("刷新需要联网且必须指定已登记的数据源")
    cache = base / (end + "-" + uuid4().hex) if refresh else source
    cache.mkdir(parents=True, exist_ok=True)
    meta = {}
    for name, url in FEEDS.items():
        info = cache / (name + ".json")
        if (
            refresh
            and name not in refresh
            and (source / name).is_file()
            and (source / info.name).is_file()
        ):
            shutil.copyfile(source / name, cache / name)
            shutil.copyfile(source / info.name, info)
        if not info.is_file() or not (cache / name).is_file():
            if offline:
                raise FileNotFoundError(f"缺少离线归档 {name}")
            print("下载", name, flush=True)
            pull(cache, name, url)
        rec = load(info)
        if rec["url"] != url or rec["sha256"] != checksum(cache / name):
            raise ValueError("原始文件校验失败 " + name)
        meta[name] = rec
    return cache, meta


def index_series(spx, second, expected):
    if spx.index.has_duplicates or second.index.has_duplicates:
        raise ValueError("指数重复日期")
    values = spx.reindex(expected)
    auxiliary = second.reindex(expected)
    both = values.notna() & auxiliary.notna()
    if not both.any() or ((values[both] - auxiliary[both]).abs() > 0.05).mean() > 0.01:
        raise ValueError("指数交叉核验异常")
    patch = values.isna()
    frame = pd.DataFrame(
        {
            "date": expected,
            "symbol": "SPX",
            "close": values.fillna(auxiliary).to_numpy(),
            "source": np.where(patch, "HerdingAI ^GSPC", "Cboe SPX"),
        }
    )
    if not np.isfinite(frame.close).all() or (frame.close <= 0).any():
        raise ValueError("缺少指数交易日或异常价格")
    return frame, dict(
        rows=len(frame),
        start=str(expected[0].date()),
        end=str(expected[-1].date()),
        non_sessions=spx.index.difference(expected).strftime("%Y-%m-%d").tolist(),
        secondary=expected[patch].strftime("%Y-%m-%d").tolist(),
        checked=int(both.sum()),
        differences_gt_005=int(((values[both] - auxiliary[both]).abs() > 0.05).sum()),
    )


def build_index(cache, out, expected):
    base = pd.read_csv(cache / "SPX.csv")
    base.index = pd.to_datetime(base.DATE, format="%m/%d/%Y")
    prices = base.SPX.sort_index().loc[expected[0] : expected[-1]]
    other = pd.read_parquet(cache / "daily_prices.parquet", columns=["^GSPC"])["^GSPC"]
    frame, meta = index_series(prices, other, expected)
    frame.to_csv(out / "SPX.csv", index=False)
    comparison = pd.concat(
        [prices.rename("primary"), other.rename("secondary")], axis=1
    )
    comparison = comparison.loc[expected[0] : expected[-1]].copy()
    comparison["session"] = comparison.index.isin(expected)
    exceptions = (
        ~comparison.session
        | comparison.primary.isna()
        | ((comparison.primary - comparison.secondary).abs() > 0.05)
    )
    comparison[exceptions].to_csv(out / "index-review.csv", index_label="date")
    return meta


def vendor_panel(db, expected, selected):
    """Only corporate action ratios after the cutoff may undo vendor adjustment."""
    db.register("selected", pd.DataFrame({"ticker": list(selected)}))
    frame = db.execute("""SELECT b.*, (b.ticker='SPY' OR EXISTS(
         SELECT 1 FROM membership m WHERE m.ticker=b.ticker AND b.date>=m.start
         AND (m."end" IS NULL OR b.date<m."end"))) AS member
         FROM observations b SEMI JOIN selected USING(ticker)
         ORDER BY ticker,date""").df()
    frame["tail_scale"] = 1.0
    if "stock_splits" in frame:
        tails = db.execute(
            """SELECT ticker,stock_splits FROM bars SEMI JOIN selected USING(ticker)
         WHERE date>? AND (stock_splits IS NULL OR stock_splits NOT IN (0,1))""",
            [expected[-1].to_pydatetime()],
        ).fetchall()
        for symbol, ratio in tails:
            factor = (
                ratio
                if ratio and np.isfinite(ratio) and ratio >= 1 and ratio == int(ratio)
                else np.nan
            )
            frame.loc[frame.ticker == symbol, "tail_scale"] *= factor
    return frame


def equities(cache, out, expected, selected=SYMBOLS):
    with duckdb.connect(config={"threads": 2, "memory_limit": "1500MB"}) as db:
        db.from_parquet(str(cache / "prices.parquet")).create_view("bars")
        db.from_parquet(str(cache / "membership_intervals.parquet")).create_view(
            "membership"
        )
        db.read_csv(str(cache / "no_trade_days.csv")).create_view("halted")
        db.register("calendar", pd.DataFrame({"day": expected}))
        db.execute("""CREATE VIEW observations AS SELECT b.*, h.kind AS halt_reason,
           (b.source<>'carried-patch' AND h.kind IS NULL AND b.close>0 AND isfinite(b.close)) AS actual_price,
           (b.open>0 AND b.low>0 AND b.volume>0 AND isfinite(b.volume) AND isfinite(b.high)
            AND b.high>=greatest(b.open,b.close) AND b.low<=least(b.open,b.close)) IS TRUE AS valid_bar
           FROM bars b INNER JOIN calendar c ON b.date=c.day
           LEFT JOIN halted h ON h.ticker=b.ticker AND h.date=b.date""")
        db.execute("""CREATE VIEW members AS SELECT b.*,m.start AS member_from,m."end" AS member_until
            FROM observations b JOIN membership m ON b.ticker=m.ticker
            AND b.date>=m.start AND (m."end" IS NULL OR b.date<m."end")""")
        last = db.execute("SELECT MAX(date) FROM members").fetchone()[0]
        if last is None:
            raise ValueError("没有历史成分股")
        target = out / "members.parquet"
        db.execute(
            "COPY members TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(target)]
        )
        db.from_parquet(str(target)).create_view("panel")
        stats = db.execute("""SELECT count(*),count(DISTINCT ticker),count(DISTINCT date),sum(actual_price),
             sum(actual_price AND valid_bar),MIN(date),MAX(date),
             count(*) FILTER(WHERE close<=0 OR NOT isfinite(close) OR close IS NULL)
             FROM panel""").fetchone()
        rows, tickers, days, trades, full, start, end, bad = stats
        dup = db.execute("""SELECT count(*) FROM (SELECT date,ticker FROM panel
                                               GROUP BY date,ticker HAVING count(*)>1)""").fetchone()[
            0
        ]
        if bad or dup:
            raise ValueError(f"成分日行情异常 {bad} 或重复 {dup}")
        counts = db.execute("""WITH required AS (
            SELECT day AS date,count(*) AS expected FROM calendar JOIN membership
            ON day>=start AND (day<"end" OR "end" IS NULL) GROUP BY day),
            observed AS (SELECT date,count(*) AS rows,sum(actual_price) AS observed,
              sum(actual_price AND valid_bar) AS ohlcv FROM panel GROUP BY date)
            SELECT date,expected,coalesce(rows,0) AS records,coalesce(observed,0) AS observed,
              coalesce(ohlcv,0) AS ohlcv FROM required LEFT JOIN observed USING(date) ORDER BY date""").df()
        counts.to_csv(out / "coverage-by-date.csv", index=False)
        if (
            len(counts) != len(expected)
            or (counts.expected < 450).any()
            or (counts.expected > 550).any()
        ):
            raise ValueError("成分区间与交易日历不一致")
        db.execute(
            """COPY (SELECT ticker,min(date) AS first_day,max(date) AS last_day,
            count(*) AS records,sum(actual_price) AS actual_prices,
            sum(actual_price AND valid_bar) AS complete_bars FROM panel GROUP BY ticker ORDER BY ticker)
            TO ? (HEADER, FORMAT CSV)""",
            [str(out / "coverage-by-ticker.csv")],
        )
        vendor_panel(db, expected, selected).to_parquet(
            out / "universe.parquet", index=False, compression="zstd"
        )
        focus = db.execute("""SELECT ticker,CAST(MIN(date) AS DATE),CAST(MAX(date) AS DATE),
               count(*),sum(actual_price AND valid_bar) FROM observations
               SEMI JOIN selected USING(ticker) GROUP BY ticker ORDER BY ticker""").fetchall()
        return dict(
            rows=rows,
            tickers=tickers,
            days=days,
            observed=trades,
            full_ohlcv=full,
            excluded=rows - trades,
            missing=int((counts.expected - counts.records).sum()),
            missing_days=counts.loc[counts.records < counts.expected, "date"]
            .dt.strftime("%Y-%m-%d")
            .tolist(),
            start=str(start.date()),
            end=str(end.date()),
            duplicate_keys=dup,
            universe={
                s: dict(start=str(a), end=str(b), rows=n, full_ohlcv=v)
                for s, a, b, n, v in focus
            },
        )


def normalize_bars(frame):
    """Invert split-only back-adjustment. Do not trade charts or adjusted closes."""
    part = frame.sort_values("date").copy()
    if set(part.source) != {"yahoo"} or not (part.actual_price & part.valid_bar).all():
        raise ValueError("存在混合口径或非交易行情")
    ratios = part.stock_splits.replace(0.0, 1.0).astype(float)
    if (
        not np.isfinite(ratios).all()
        or (ratios < 1).any()
        or (ratios != ratios.round()).any()
    ):
        raise ValueError("存在非整数拆股或分拆，需单独核定")
    # Raw prices on ex-date are already in the new share units.
    tail = part.get("tail_scale", pd.Series(1.0, index=part.index))
    if (
        not np.isfinite(tail).all()
        or tail.nunique() != 1
        or (tail < 1).any()
        or (tail != tail.round()).any()
    ):
        raise ValueError("无法还原截断后的拆分调整")
    scale = ratios.iloc[::-1].cumprod().iloc[::-1] / ratios * tail
    for k in ["open", "high", "low", "close"]:
        part[k] = (part[k] * scale).round(4)
    part["volume"] = (part.volume / scale).round()
    part["dividend"] = (part.dividends * scale).round(4)
    part["split"] = ratios
    part["symbol"] = part.ticker
    return part[
        [
            "date",
            "symbol",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "split",
            "dividend",
            *(["member"] if "member" in part else []),
        ]
    ]


def research_inputs(root, universe=None, start=None):
    from .data import validate

    current = root / "history" / "latest.json"
    if not current.is_file():
        raise ValueError("请先运行 history 建立长期行情归档")
    report = load(current)
    key = report["snapshot"]
    if len(key) != 20 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("历史编号错误")
    path = root / "history" / key / "universe.parquet"
    if checksum(path) != report["checksums"]["universe.parquet"]:
        raise ValueError("标的池归档校验失败")
    since = date.fromisoformat(start or "2010-01-04")
    calendar = sessions(since, report["members"]["end"]).index
    if calendar.empty:
        raise ValueError("没有可用的研究日期")
    if universe:
        # Rebuild from vendor bars, never from the subset of today's index members.
        import re

        stocks = sorted(set(universe) - {"SPY"})
        if not 3 <= len(stocks) <= 31 or not all(
            re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", s) for s in stocks
        ):
            raise ValueError("研究池需要 3 到 31 个不同的有效证券代码")
        selected = stocks + ["SPY"]
        archive = root / "raw" / "history"
        cache = archive / report["raw_cache"]
        if cache.resolve().parent != archive.resolve():
            raise ValueError("无效的行情缓存")
        for name in (
            "prices.parquet",
            "membership_intervals.parquet",
            "no_trade_days.csv",
            "recycled_tickers.csv",
        ):
            if checksum(cache / name) != report["sources"][name]["sha256"]:
                raise ValueError("原始行情校验失败 " + name)
        recycled = pd.read_csv(cache / "recycled_tickers.csv")
        if "ticker" not in recycled or recycled.ticker.isin(selected).any():
            raise ValueError("复用代码需先核定证券身份")
        with duckdb.connect(config={"threads": 2, "memory_limit": "1024MB"}) as db:
            db.from_parquet(str(cache / "prices.parquet")).create_view("bars")
            db.from_parquet(str(cache / "membership_intervals.parquet")).create_view(
                "membership"
            )
            db.read_csv(str(cache / "no_trade_days.csv")).create_view("halted")
            db.register("calendar", pd.DataFrame({"day": calendar}))
            db.execute("""CREATE VIEW observations AS SELECT b.*,
                (b.source='yahoo' AND h.kind IS NULL AND b.close>0) AS actual_price,
                (b.open>0 AND b.low>0 AND b.volume>0 AND b.high>=greatest(b.open,b.close)) AS valid_bar
                FROM bars b JOIN calendar c ON b.date=c.day
                LEFT JOIN halted h ON b.ticker=h.ticker AND b.date=h.date""")
            frame = vendor_panel(db, calendar, selected)
    else:
        selected = report["universe"]
        frame = pd.read_parquet(path)
        frame = frame.loc[frame.date >= str(since)]
    if "tail_scale" not in frame:
        raise ValueError("请先用 history --offline 升级行情归档，保留旧快照")
    pieces = []
    for sym in selected:
        series = frame.loc[frame.ticker == sym]
        if (
            series.empty
            or series.date.min() != calendar[0]
            or str(series.date.max().date()) != report["members"]["end"]
        ):
            raise ValueError(f"{sym} 的首尾交易日不全")
        pieces.append(normalize_bars(series))
    result = validate(pd.concat(pieces, ignore_index=True))
    filename = "ohlcv-v2.parquet"
    if universe or start:
        from .data import digest

        filename = (
            "pool-"
            + digest((str(since) + "|" + ",".join(selected)).encode())[:24]
            + ".parquet"
        )
    dataset = root / "research-inputs" / key / filename
    if not dataset.is_file():
        atomic(dataset, result.to_parquet(index=False))
    else:
        pd.testing.assert_frame_equal(pd.read_parquet(dataset), result)
    return dataset


def history(root, as_of=None, offline=False, refresh=(), universe=None):
    import re

    # Exclude IBM by default due to a non-integer corporate action.
    stocks = sorted(
        set(universe if universe is not None else SYMBOLS)
        - {"SPY"}
        - ({"IBM"} if universe is None else set())
    )
    if not 3 <= len(stocks) <= 31 or not all(
        re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", s) for s in stocks
    ):
        raise ValueError("请登记 3 至 31 个有效股票代码")
    selected = stocks + ["SPY"]
    cutoff = (
        date.fromisoformat(as_of)
        if as_of
        else (pd.Timestamp.now(tz="America/New_York") - pd.Timedelta(days=1)).date()
    )
    if cutoff >= pd.Timestamp.now(tz="America/New_York").date():
        raise ValueError("请选择已结束的历史日期")
    start = (pd.Timestamp(cutoff) - pd.DateOffset(years=50)).date() + timedelta(days=1)
    expected = sessions(start, cutoff).index
    cache, meta = acquire(root, str(cutoff), offline, refresh)
    key = digest(
        (
            "archive-v2:"
            + ",".join(selected)
            + ":"
            + str(cutoff)
            + ":"
            + ":".join(f["sha256"] for f in meta.values())
        ).encode()
    )[:20]
    folder = root / "history"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / key
    if not dest.exists():
        with TemporaryDirectory(dir=folder) as tmp:
            source = Path(tmp)
            out = source / "release"
            out.mkdir()
            idx = build_index(cache, out, expected)
            summary = equities(cache, out, expected, selected)
            report = dict(
                snapshot=key,
                requested_start=str(start),
                universe=selected,
                raw_cache=cache.name,
                requested_end=str(cutoff),
                calendar="XNYS",
                expected_sessions=len(expected),
                index=idx,
                members=summary,
                created=utc(),
                price_basis="按源存储。混合价格口径，限研究，禁止直接撮合。",
                sources=meta,
                checksums={f.name: checksum(f) for f in out.iterdir() if f.is_file()},
            )
            save(out / "manifest.json", report)
            os.replace(out, dest)
    report = load(dest / "manifest.json")
    for name, sha in report["checksums"].items():
        if Path(name).name != name or checksum(dest / name) != sha:
            raise ValueError("历史归档校验失败")
    if refresh:
        save(cache.parent / (str(cutoff) + ".json"), dict(cache=report["raw_cache"]))
    save(folder / "latest.json", report)
    return report
