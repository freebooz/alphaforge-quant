"""Bounded update of the pinned public archive. Never use carried bars for trading."""

from concurrent.futures import ThreadPoolExecutor

import asyncio
import io
import json
import os
import time
from urllib.parse import urlparse
from uuid import uuid4

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import feeds, jobs
from .data import digest, load, utc, validate
from .history import FEEDS, normalize_bars

PRICE = "prices.parquet"
MEMBERS = "membership_intervals.parquet"
HALTS = "no_trade_days.csv"
BLOCK = 1024**2
MAX_BLOCKS = 96
PERIOD = 6 * 3600


class Asset(io.RawIOBase):
    """Seekable HTTPS release asset. Reject mixed versions and bound network bytes."""

    def __init__(self, name, deadline):
        super().__init__()
        self.name = name
        self.deadline = deadline
        self.http = requests.Session()
        self.http.mount(
            "https://",
            HTTPAdapter(
                max_retries=Retry(
                    total=2,
                    backoff_factor=0.5,
                    allowed_methods={"GET"},
                    status_forcelist=(502, 503, 504),
                    respect_retry_after_header=False,
                )
            ),
        )
        with self.http.get(
            FEEDS[name],
            headers={"Range": "bytes=0-511", "Accept-Encoding": "identity"},
            stream=True,
            timeout=(10, 18),
        ) as r:
            self.url = r.url
            parsed = urlparse(self.url)
            if parsed.scheme != "https" or parsed.hostname not in {
                "github.com",
                "release-assets.githubusercontent.com",
                "objects.githubusercontent.com",
            }:
                raise ValueError("未知的归档地址")
            self.size = int(r.headers.get("Content-Range", "/0").split("/")[-1])
            self.version = r.headers.get("ETag")
            if (
                r.status_code != 206
                or not self.version
                or not 512 <= self.size <= 512 * BLOCK
                or r.headers["Content-Range"] != f"bytes 0-511/{self.size}"
            ):
                raise ValueError("无法锁定公开归档版本")
            self.modified = r.headers.get("Last-Modified")
        self.blocks = {}
        self.pos = 0

    def close(self):
        if hasattr(self, "http"):
            self.http.close()
        super().close()

    def tell(self):
        return self.pos

    def seekable(self):
        return True

    def readable(self):
        return True

    def seek(self, offset, whence=0):
        pos = offset + (0, self.pos, self.size)[whence]
        if pos < 0 or pos > self.size:
            raise ValueError("归档偏移越界")
        self.pos = pos
        return pos

    def block(self, start):
        if start in self.blocks:
            return self.blocks[start]
        if len(self.blocks) >= MAX_BLOCKS or time.monotonic() > self.deadline:
            raise ValueError("行情下载已达本轮预算")
        last = min(start + BLOCK, self.size) - 1
        with self.http.get(
            self.url,
            headers={"Range": f"bytes={start}-{last}", "Accept-Encoding": "identity"},
            stream=True,
            timeout=(10, 18),
            allow_redirects=False,
        ) as r:
            if (
                r.status_code != 206
                or r.headers.get("ETag") != self.version
                or r.headers.get("Content-Range") != f"bytes {start}-{last}/{self.size}"
            ):
                raise ValueError("行情归档已变更")
            b = r.raw.read(last - start + 2)
            if len(b) != last - start + 1:
                raise ValueError("行情分段不完整")
            self.blocks[start] = b
            return b

    def read(self, size=-1):
        end = self.size if size is None or size < 0 else min(self.size, self.pos + size)
        result = bytearray()
        while self.pos < end:
            offset = self.pos // BLOCK * BLOCK
            part = self.block(offset)
            take = min(end - offset, len(part))
            result.extend(part[self.pos - offset : take])
            self.pos = offset + take
        return bytes(result)

    def evidence(self):
        return dict(
            etag=self.version,
            modified=self.modified,
            size=self.size,
            parts={str(k): digest(v) for k, v in self.blocks.items()},
        )


def groups(file, axis, day):
    """Use row-group boundaries solely to prune reads, never to fill gaps."""
    indices = []
    names = file.schema.names
    latest = None
    for i in range(file.num_row_groups):
        g = file.metadata.row_group(i)
        t = g.column(names.index("ticker")).statistics
        d = g.column(names.index("date")).statistics
        if not d or not d.has_min_max or not t or not t.has_min_max:
            raise ValueError("缺少归档分组边界")
        last = pd.Timestamp(d.max)
        latest = max(latest, last) if latest is not None else last
        if last >= day and any(t.min <= s <= t.max for s in axis):
            indices.append(i)
    return indices, str(latest.date()) if latest is not None else None


def select(prices, intervals, halts, day, axis):
    target = pd.Timestamp(day)
    rows = prices[prices.ticker.isin(axis) & (prices.date >= target)].copy()
    expected = rows.loc[rows.date == target]
    if expected.ticker.duplicated().any():
        raise ValueError("公开归档存在重复记录")
    if set(expected.ticker) != set(axis):
        return None
    if (halts.date.eq(day) & halts.ticker.isin(axis)).any():
        raise ValueError("登记标的存在停牌或缺失记录")
    intervals = intervals[intervals.ticker.isin(axis)]
    if intervals.empty or intervals.start.isna().any():
        raise ValueError("成分区间缺失")
    intervals = intervals[
        (pd.to_datetime(intervals.start) <= target)
        & (intervals.end.isna() | (pd.to_datetime(intervals.end) > target))
    ]
    if intervals.ticker.duplicated().any():
        raise ValueError("成分有效期重叠")
    rows["member"] = rows.ticker.isin(set(intervals.ticker) | {"SPY"})
    rows["actual_price"] = rows.source.eq("yahoo")
    rows["valid_bar"] = np.isfinite(
        rows[["open", "high", "low", "close", "volume"]]
    ).all(axis=1)
    if rows[["stock_splits", "dividends"]].isna().any().any():
        raise ValueError("无法确认公司行动")
    result = pd.concat(
        [normalize_bars(rows[rows.ticker == s]) for s in axis], ignore_index=True
    )
    out = validate(result[result.date == target])
    return out.to_csv(index=False, lineterminator="\n").encode()


def prefetch(source, file, ids):
    offsets = set()
    for idx in ids:
        row = file.metadata.row_group(idx)
        for j in range(row.num_columns):
            col = row.column(j)
            start = (
                col.dictionary_page_offset
                if col.has_dictionary_page
                else col.data_page_offset
            )
            end = start + col.total_compressed_size
            if start < 0 or end > source.size:
                raise ValueError("归档分组偏移无效")
            offsets.update(range(start // BLOCK * BLOCK, end, BLOCK))
    if len(offsets.union(source.blocks)) > MAX_BLOCKS:
        raise ValueError("归档分组超过下载预算")
    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(source.block, sorted(offsets)):
            pass


def collect(day, axis):
    from .center_rights import archive_download
    if not archive_download():
        raise ValueError("历史归档下载未获授权")
    deadline = time.monotonic() + 160
    with Asset(PRICE, deadline) as price:
        f = pq.ParquetFile(price)
        ids, last = groups(f, axis, pd.Timestamp(day))
        if not ids:
            return None, dict(latest=last, assets={PRICE: price.evidence()})
        if sum(f.metadata.row_group(i).num_rows for i in ids) > 3_500_000:
            raise ValueError("归档分组超出单机限额")
        prefetch(price, f, ids)
        df = f.read_row_groups(ids, use_threads=False).to_pandas()
        with Asset(MEMBERS, deadline) as member, Asset(HALTS, deadline) as stop:
            if max(member.size, stop.size) > 4 * BLOCK:
                raise ValueError("归档说明文件异常")
            intervals = pq.ParquetFile(member).read(use_threads=False).to_pandas()
            halted = pd.read_csv(io.BytesIO(stop.read()))
            payload = select(df, intervals, halted, day, axis)
            proof = dict(
                latest=last,
                assets={a.name: a.evidence() for a in (price, member, stop)},
            )
    return payload, proof


def current(db):
    row = jobs.sql(db, "SELECT body FROM market_checks WHERE id=1").fetchone()
    return json.loads(row["body"]) if row else None


def request_retry():
    """Allow an operator check after an error without bypassing an active download."""
    with jobs.connect() as db:
        record = jobs.sql(
            db, "SELECT owner,body FROM market_checks WHERE id=1"
        ).fetchone()
        if not record:
            return False
        status = json.loads(record["body"])
        if not status.get("note", "").startswith("归档检查失败") or (
            pd.Timestamp(utc()) - pd.Timestamp(status["checked_at"])
            < pd.Timedelta(minutes=1)
        ):
            return False
        return bool(
            jobs.sql(
                db,
                """UPDATE market_checks SET next_try=0
               WHERE id=1 AND owner=? AND next_try>0 AND body=?
               AND EXISTS (SELECT 1 FROM automation WHERE id=1 AND enabled=1)""",
                (record["owner"], record["body"]),
            ).rowcount
        )


def archive_plan(cfg):
    if cfg["source"] != "AFQ-LocalDaily":
        return False
    meta = load(jobs.data_root() / "snapshots" / cfg["seed"] / "manifest.json")
    return any("archive" in f for f in meta["files"].values())


def poll():
    from .runtime_control import active
    from .center_rights import archive_download
    if (
        os.getenv("AFQ_MODE", "paper") != "paper"
        or os.getenv("AFQ_ARCHIVE_POLL", "1") != "1"
        or not archive_download()
        or not active("data")
    ):
        return
    now = time.time()
    owner = uuid4().hex
    with jobs.connect() as db:
        row = jobs.sql(
            db, "SELECT body FROM automation WHERE id=1 AND enabled=1"
        ).fetchone()
        if not row:
            return
        cfg = json.loads(row["body"])
        # Only archive-derived local plans subscribe to this fixed source.
        if not archive_plan(cfg):
            return
        day = feeds.clock(cfg["day"])[2]
        if (
            pd.Timestamp(utc()) < feeds.clock(day)[0] + pd.Timedelta(minutes=5)
            or (jobs.data_root() / "inbox" / (day + ".csv")).exists()
            or jobs.sql(
                db,
                "SELECT 1 FROM feed_candidates WHERE stream_id=? AND day=?",
                (feeds.stream(cfg), day),
            ).fetchone()
        ):
            return
        if not jobs.sql(
            db,
            """INSERT INTO market_checks VALUES(1,?,?,?)
            ON CONFLICT(id) DO UPDATE SET owner=excluded.owner,next_try=excluded.next_try,body=excluded.body
            WHERE market_checks.next_try<=?""",
            (
                owner,
                now + 360,
                json.dumps(dict(day=day, note="正在核验公开归档", checked_at=utc())),
                now,
            ),
        ).rowcount:
            return
    delay = PERIOD
    info = dict(day=day)
    try:
        payload, proof = collect(day, cfg["axis"])
        info["latest"] = proof["latest"]
        if payload:
            if (jobs.data_root() / "inbox" / (day + ".csv")).exists():
                raise ValueError("本地日线优先")
            feeds.publish(payload, day, cfg["source"], archive=proof)
            info["note"] = "已登记公开归档补录，仅作历史研究"
            delay = 90
        else:
            info["note"] = "上游尚未提供完整日线"
    except Exception as exc:
        # Provider redirects can include credentials. Never log the URL.
        info["note"] = "归档检查失败 · " + (
            str(exc)[:80] if type(exc) is ValueError else type(exc).__name__
        )
        delay = 1800
    info["checked_at"] = utc()
    info["next_check"] = pd.Timestamp(
        time.time() + delay, unit="s", tz="UTC"
    ).isoformat()
    with jobs.connect() as db:
        if jobs.sql(
            db,
            "UPDATE market_checks SET body=?,next_try=? WHERE id=1 AND owner=?",
            (json.dumps(info, ensure_ascii=False), time.time() + delay, owner),
        ).rowcount:
            jobs.audit(
                db, "automation", "archive-check", json.dumps(info, ensure_ascii=False)
            )


async def serve(stop):
    from . import free_daily
    while not stop.is_set():
        try:
            await asyncio.to_thread(free_daily.poll)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).error("daily prices unavailable %s", type(exc).__name__)
        try:
            await asyncio.to_thread(poll)
        except Exception as exc:
            import logging

            logging.getLogger(__name__).error(
                "archive unavailable %s", type(exc).__name__
            )
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except TimeoutError:
            pass
