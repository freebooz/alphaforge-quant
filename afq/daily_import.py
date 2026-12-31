"""Operator-only ingestion. Run python -m afq.daily_import with the API volume mounted."""

import argparse
import json
import shutil
import tempfile
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path

import exchange_calendars as xc
import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq
import requests

from . import (
    data,
    daily_archive as archive,
    free_daily,
    history,
    jobs,
    lake,
    rooms,
    runtime_control,
)

HK_REPO = "eren2222/hongkong-daily-historical-stock-market-2000-2024"
HK_SHA = "d1de01b1be4f876a69ec76e66d2ea5d839baea09066a45357e582693ebc95cc0"
CN_SHA = "8bc18f90e5f2877120c776b440f4805f0b8a34f749dafffc2f920f215e607ddb"
CN_REV = "02f0387a96fc161d5eb8ccb5b0b9a262402d0310"
US_AXIS = "AAPL MSFT IBM AMZN SPY NVDA ADBE TSLA F AIG WM COST ORCL BAC".split()
FIELDS = ["symbol", "day", "open", "high", "low", "close", "volume"]


def hongkong():
    folder = jobs.ROOT / "raw" / "hk_daily_v1"
    path = folder / "hk1.zip"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        base = "https://api.kaggle.com/v1/datasets/"
        meta = requests.get(base + "view/" + HK_REPO, timeout=15)
        meta.raise_for_status()
        doc = meta.json()
        if doc["currentVersionNumber"] != 1 or doc["licenseName"] != "Apache 2.0":
            raise ValueError("港股版本或许可变更，请重新核验")
        data.save(folder / "metadata.json", doc)
        with requests.get(
            base + "download/" + HK_REPO,
            params={"datasetVersionNumber": 1},
            timeout=(8, 60),
            stream=True,
        ) as resp:
            resp.raise_for_status()
            with tempfile.TemporaryDirectory(dir=folder) as work:
                tmp = Path(work) / "source.zip"
                with tmp.open("wb") as out:
                    for chunk in resp.iter_content(262144):
                        out.write(chunk)
                        if out.tell() > 350000000:
                            raise ValueError("源文件大小异常")
                if history.checksum(tmp) != HK_SHA:
                    raise ValueError("港股版本摘要不符")
                tmp.replace(path)
    doc = data.load(folder / "metadata.json")
    if (
        doc["ref"] != HK_REPO
        or doc["licenseName"] != "Apache 2.0"
        or doc["currentVersionNumber"] != 1
        or history.checksum(path) != HK_SHA
    ):
        raise ValueError("港股凭据或数据不符")
    with zipfile.ZipFile(path) as z, z.open("HK Stock Market 2000-2024.csv") as stream:
        # Only the four verified HKD securities. Board lot assumptions per HKEX
        # ListOfSecurities.xlsx, 2026-12-31, not historical corporate-action evidence.
        tickers = {s[1:] + ".HK": s for s in archive.HK_LOTS}
        pieces = []
        for part in pd.read_csv(
            stream,
            chunksize=150000,
            usecols=["Ticker", "Date", "Open", "High", "Low", "Close", "Volume"],
        ):
            pieces.append(part[part.Ticker.isin(tickers) & (part.Date >= "2019-01-01")])
    frame = pd.concat(pieces).rename(columns=str.lower)
    frame["symbol"] = frame.ticker.map(tickers)
    frame["day"] = frame.date
    if set(frame.symbol) != set(archive.HK_LOTS):
        raise ValueError("港股代码缺失")
    # The CSV serializes traded prices as floats. Accept only sub-tick noise;
    # never substitute adjusted closes, nulls, non-session or zero-volume rows.
    cal = xc.get_calendar("XHKG", start="2018-12-01", end="2024-06-01")
    valid = frame.day.isin(cal.sessions.strftime("%Y-%m-%d")) & (frame.volume > 0)
    kept = frame.loc[valid, FIELDS].copy()
    for field in ("open", "high", "low", "close"):
        rounded = kept[field].round(3)
        if (abs(rounded - kept[field]) > 0.00004).any():
            raise ValueError("港股价格超出精度范围")
        kept[field] = rounded
    return kept, dict(
        file=HK_SHA,
        edition=1,
        license="Apache-2.0",
        excluded=int((~valid).sum()),
        board_lots=archive.HK_LOTS,
        lot_reference="HKEX ListOfSecurities 2026-12-31",
    )


def american(start, end):
    if not start < end <= date.today():
        raise ValueError("历史区间无效")
    days = data.sessions(start, end)
    if days.empty or days.close.max() > pd.Timestamp.now(tz="UTC"):
        raise ValueError("仅接收已收盘日线")
    expected = set(days.index.strftime("%Y-%m-%d"))
    folder = jobs.ROOT / "market-history" / ("preview-" + str(end))
    receipts, rows = {}, []
    next_call = 0
    for symbol in US_AXIS:
        path = folder / (symbol + "-bars.json")
        if not path.exists():
            time.sleep(max(0, next_call - time.monotonic()))
            archive.require("US", "free", "automated")
            raw = free_daily.get(
                f"/api/v1/bars/stocks/us/{symbol}/1d",
                params=dict(start=str(start), end=str(end)),
            )
            next_call = time.monotonic() + 32
            if set(free_daily.parse(raw, symbol)) != expected:
                raise ValueError("日线不完整 " + symbol)
            data.save(
                path,
                dict(
                    symbol=symbol,
                    start=str(start),
                    end=str(end),
                    received=data.utc(),
                    source="market_history",
                    kind="bars",
                    sha256=free_daily.receipt(raw),
                ),
            )
        meta = data.load(path)
        if (
            meta["source"],
            meta["symbol"],
            meta["start"],
            meta["end"],
            meta["kind"],
        ) != ("market_history", symbol, str(start), str(end), "bars"):
            raise ValueError("请求与历史凭据不匹配")
        sha = meta["sha256"]
        if (
            not isinstance(sha, str)
            or len(sha) != 64
            or not all(c in "0123456789abcdef" for c in sha)
        ):
            raise ValueError("原始凭据无效")
        raw = (jobs.ROOT / "raw" / "market_history" / sha).read_bytes()
        if data.digest(raw) != sha:
            raise ValueError("原始凭据变更")
        bars = free_daily.parse(raw, symbol)
        if set(bars) != expected:
            raise ValueError("交易日覆盖不足 " + symbol)
        rows.extend(dict(day=day, **values) for day, values in bars.items())
        receipts[symbol] = meta
    return pd.DataFrame(rows)[FIELDS], dict(receipts=receipts)


def verify_order(path):
    """All editions are sorted at ingestion. Check boundaries without external sort."""
    previous = None
    for batch in pq.ParquetFile(path).iter_batches(columns=["symbol", "day"]):
        if not batch.num_rows:
            continue
        symbols, days = batch.columns
        first = (symbols[0].as_py(), days[0].as_py())
        if previous is not None and first <= previous:
            raise ValueError("归档批次间证券或日期重复、乱序")
        if batch.num_rows > 1:
            bad = pc.or_(
                pc.less(symbols[1:], symbols[:-1]),
                pc.and_(
                    pc.equal(symbols[1:], symbols[:-1]),
                    pc.less_equal(days[1:], days[:-1]),
                ),
            )
            if pc.any(bad).as_py():
                raise ValueError("归档证券或日期重复、乱序")
        previous = (symbols[-1].as_py(), days[-1].as_py())


def validate(path, market):
    with lake.engine() as con:
        con.read_parquet(str(path)).create_view("bars")
        row = con.execute(
            """SELECT count(*),count(distinct symbol),min(day),max(day),
              count(*) filter(where not coalesce(regexp_full_match(symbol, ?) and
                isfinite(open+high+low+close+volume) and low>0 and volume>0 and
                low<=least(open,close) and high>=greatest(open,close)
                and try_cast(day as date) is not null,false))
              FROM bars""",
            [rooms.Room("owner", market).pattern],
        ).fetchone()
        if not row[0] or row[4] or row[3] > str(date.today()):
            raise ValueError("归档量价、日期或证券代码无效")
        verify_order(path)
        return dict(rows=row[0], symbols=row[1], first=row[2], last=row[3])


def share(db, frame, market, revision):
    # Never splice overlapping US histories with differing vendor closes.
    if market == "CN":
        return {}
    source = archive.PROVIDERS[market] + "@" + revision
    conflicts = {}
    for symbol, group in frame.groupby("symbol"):
        old = {
            r["day"]: r["price"]
            for r in jobs.sql(
                db,
                "SELECT day,price FROM ws_prices WHERE market=? AND symbol=?",
                (market, symbol),
            )
        }
        differences = sum(
            1
            for r in group.itertuples()
            if r.day in old and old[r.day] != round(r.close * 10000)
        )
        if market == "US":
            # Internal-use agreement. No publishing to other workspace users.
            if differences:
                conflicts[symbol] = differences
            continue
        if differences:
            raise ValueError("港股共享行情有价格冲突")
        values = []
        for r in group.itertuples():
            price = round(r.close * 10000)
            if abs(price - r.close * 10000) > 0.00001:
                raise ValueError("价格超过共享表精度")
            values.append(
                [
                    market,
                    symbol,
                    r.day,
                    "XHKG",
                    "股票",
                    price,
                    archive.HK_LOTS[symbol],
                    source,
                ]
            )
        if values:
            db.execute(
                """INSERT INTO ws_prices
                SELECT a->>0,a->>1,a->>2,a->>3,a->>4,(a->>5)::bigint,(a->>6)::integer,a->>7
                FROM jsonb_array_elements(%s::jsonb) a
                ON CONFLICT (market,symbol,day) DO NOTHING""",
                (json.dumps(values),),
            )
            check = jobs.sql(
                db,
                """SELECT day,price,lot,exchange,asset FROM ws_prices
                WHERE market=? AND symbol=?""",
                (market, symbol),
            )
            current = {
                r["day"]: (r["price"], r["lot"], r["exchange"], r["asset"])
                for r in check
            }
            if any(current.get(v[2]) != (v[5], v[6], v[3], v[4]) for v in values):
                raise ValueError("港股登记与共享行情不一致")
    return conflicts


def publish(market, start=None, end=None):
    jobs.check_mode()
    archive.require(market, "local", "retention", "free", "automated")
    if not runtime_control.active("data"):
        raise ValueError("数据采集已暂停")
    folder = jobs.ROOT / archive.ROOT / market
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as work:
        path = Path(work) / "bars.parquet"
        if market == "CN":
            raw = jobs.ROOT / "shared" / "CN" / ("ellendan-" + CN_REV[:12] + ".parquet")
            if history.checksum(raw) != CN_SHA:
                raise ValueError("A 股归档版本不匹配")
            shutil.copyfile(raw, path)
            evidence = dict(revision=CN_REV, license="MIT")
            frame = None
        else:
            frame, evidence = hongkong() if market == "HK" else american(start, end)
            frame.sort_values(["symbol", "day"]).to_parquet(path, index=False)
        sha = history.checksum(path)
        if market == "CN" and sha != CN_SHA:
            raise ValueError("A 股原件发生变更")
        meta = dict(
            market=market,
            provider=archive.PROVIDERS[market],
            sha256=sha,
            evidence=evidence,
            default=archive.DEFAULTS[market],
            forward_eligible=False,
            point_in_time=False,
            **validate(path, market),
        )
        revision = data.digest(archive.encode(meta))
        dest = folder / (sha + ".parquet")
        if not dest.exists():
            path.replace(dest)
        archive.prices(meta)
        data.atomic(folder / (revision + ".json"), archive.encode(meta))
        with jobs.connect() as db:
            if not runtime_control.allowed(db, "data"):
                raise ValueError("数据采集已暂停")
            archive.require(market, "free", "automated")
            conflicts = share(db, frame, market, revision)
            jobs.sql(
                db,
                "INSERT INTO ws_imports VALUES(?,?) ON CONFLICT DO NOTHING",
                (archive.key(market) + revision, data.utc()),
            )
        print(
            market,
            revision,
            meta["rows"],
            meta["first"],
            meta["last"],
            "conflicts",
            conflicts,
        )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("market", choices=archive.PROVIDERS)
    cli.add_argument(
        "--end", type=date.fromisoformat, default=date.today() - timedelta(days=1)
    )
    cli.add_argument("--start", type=date.fromisoformat)
    args = cli.parse_args()
    publish(args.market, args.start or args.end - timedelta(days=727), args.end)
