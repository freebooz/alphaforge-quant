"""Authenticated, read-only access to the local research inventory."""

from datetime import date, datetime
from functools import lru_cache
import ctypes
from bisect import bisect_left
import os
import json
from .execution import CORE
from .browser_native import timed
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from . import data, jobs, lake, security_master
from .center_api import cutoff, records, safe, view

router = APIRouter(prefix="/center/browser")


@router.get("/catalog")
def catalog(at: datetime | None = None):
    instant = cutoff(at) or data.utc()
    with jobs.connect() as db:
        parts = jobs.sql(
            db,
            """SELECT manifest FROM (
            SELECT manifest, committed, row_number() over(
              partition by stream order by revision desc) AS rank_n
            FROM center_parts WHERE committed<=? AND received<=?
            ) AS versions WHERE rank_n=1 ORDER BY committed DESC""",
            (instant, instant),
        )
        return [
            dict(
                (key, m.get(key))
                for key in (
                    "id",
                    "stream",
                    "provider",
                    "revision",
                    "first",
                    "last",
                    "rows",
                    "committed",
                    "rejected",
                )
            )
            for m in (json.loads(x["manifest"]) for x in parts)
        ]


@router.get("/versions")
def versions(
    stream: str = Query(min_length=1, max_length=256),
    at: datetime | None = None,
    page: int = Query(0, ge=0, le=100000),
):
    instant = cutoff(at) or data.utc()
    with jobs.connect() as db:
        rows = jobs.sql(
            db,
            """SELECT manifest FROM center_parts WHERE stream=?
            AND committed<=? AND received<=? ORDER BY revision DESC LIMIT 50 OFFSET ?""",
            (stream, instant, instant, page * 50),
        )
        return [safe(json.loads(r["manifest"])) for r in rows]


@router.get("/archive")
@timed
def archive_table(
    kind: Literal["gaps", "intervals", "coverage"],
    q: str = Query("", max_length=64),
    page: int = Query(0, ge=0, le=1000000),
    at: datetime | None = None,
    size: int = 50,
    sort: str = "",
):
    with jobs.connect() as db:
        m = lake.latest(db, "archive", cutoff(at))
    if not m:
        return dict(items=[], total=0)
    order = {
        "gaps": "start_day desc,ticker",
        "intervals": "ticker,start",
        "coverage": "ticker",
    }[kind]
    with lake.engine() as con:
        view(con, m, kind)
        if size not in (20, 30, 50, 100, 200, 500):
            raise HTTPException(422, "每页行数无效")
        if sort:
            fields = [c[0] for c in con.execute("describe dataset").fetchall()]
            field = sort.removeprefix("-")
            if field not in fields or not re.fullmatch("[a-z_]+", field):
                raise HTTPException(422, "排序列无效")
            order = (
                '"'
                + field
                + '" '
                + ("desc" if sort.startswith("-") else "asc")
                + " nulls last,"
                + order
            )
        clause = " from dataset where contains(upper(ticker),?)"
        args = (q.strip().upper(),)
        hints = security_master.hints(q)
        if hints:
            clause += " or ticker in (" + ",".join("?" for _ in hints) + ")"
            args = (*args, *hints)
        total = con.execute("select count(*)" + clause, args).fetchone()[0]
        items = records(
            con,
            "select *" + clause + " order by " + order + " limit ? offset ?",
            (*args, size, page * size),
        )
    for item in items:
        item["alias"] = security_master.NAMES.get(item["ticker"], (None,))[0]
    return dict(total=total, items=items, version=m["id"])


@lru_cache(maxsize=4)
def _verified(path, signature, expected):
    # The immutable source can be large. A replacement or modification invalidates the key.
    if lake.checksum(path) != expected:
        raise ValueError("归档价格摘要不符")
    return path


def archive_file(m):
    meta = data.load(jobs.ROOT / "history/latest.json")
    base = (jobs.ROOT / "raw/history").resolve()
    path = (base / meta["raw_cache"] / "prices.parquet").resolve()
    if (
        path.parent.parent != base
        or path.name != "prices.parquet"
        or m["archive"] != meta["snapshot"]
    ):
        raise ValueError("归档不匹配")
    stat = path.stat()
    signature = (
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
    )
    return _verified(path, signature, m["source_files"]["prices.parquet"]), signature


@lru_cache(maxsize=16)
def _history(path, signature, version, code, first, last):
    with lake.engine() as con:
        con.from_parquet(str(path)).create_view("prices")
        items = records(
            con,
            """select date,ticker as symbol,open,high,low,close,volume,
            adj_close,dividends as dividend,stock_splits as split,source
            from prices where ticker=? and date between cast(? as date) and cast(? as date)
            order by date""",
            (code, first, last),
        )
    days = (ctypes.c_int64 * len(items))(
        *(date.fromisoformat(row["date"][:10]).toordinal() for row in items)
    )
    return days, items


def _bound(days, key):
    if CORE is None or (
        not hasattr(CORE, "afq_date_bound") and os.getenv("AFQ_REQUIRE_RUST") != "1"
    ):
        return bisect_left(days, key)
    fn = CORE.afq_date_bound
    fn.argtypes = (ctypes.POINTER(ctypes.c_int64), ctypes.c_size_t, ctypes.c_int64)
    fn.restype = ctypes.c_size_t
    return fn(days, len(days), key)


@router.get("/series")
@timed
def series(
    symbol: str = Query(min_length=1, max_length=64),
    snapshot: str = "archive",
    start: date | None = None,
    end: date | None = None,
    at: datetime | None = None,
):
    """Return a single security, never combining the directory with historical tickers."""
    if start and end and start > end:
        raise HTTPException(422, "起始日不能晚于截止日")
    code = symbol.strip().upper()
    if snapshot != "archive" and not re.fullmatch("[a-f0-9]{20}", snapshot):
        raise HTTPException(422, "无效的快照")
    try:
        if snapshot == "archive":
            with jobs.connect() as db:
                m = lake.latest(db, "archive", cutoff(at))
            if not m:
                raise HTTPException(404, "尚无已提交的历史归档")
            path, signature = archive_file(m)
            version = m["id"]
            days, rows = _history(path, signature, version, code, m["first"], m["last"])
            lo = _bound(days, (start or date.min).toordinal())
            hi = _bound(days, (end or date.max).toordinal() + 1)
            items = rows[lo:hi]
        else:
            frame, meta = data.reopen(jobs.ROOT, snapshot)
            if code not in meta["symbols"]:
                raise HTTPException(404, "标的不在此快照中")
            frame = frame.loc[frame.symbol == code].sort_values("date")
            days = frame.date.dt.date
            mask = days.between(start or date.min, end or date.max)
            items = json.loads(
                frame.loc[mask]
                .head(25001)
                .to_json(orient="records", date_format="iso", double_precision=15)
            )
            version = snapshot
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise HTTPException(409, "数据版本或摘要未通过校验，请刷新目录") from exc
    if len(items) > 25000:
        raise HTTPException(422, "请缩短日期区间")
    return dict(items=items, version=version)


@router.get("/lineage")
def lineage(snapshot: str = Query(pattern="^[a-f0-9]{20}$")):
    try:
        meta = data.load(jobs.ROOT / "snapshots" / snapshot / "manifest.json")
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "快照不存在") from exc
    linked = []
    for p in (jobs.ROOT / "center/lineage").glob(snapshot + "-*.json"):
        if p.is_symlink() or not re.fullmatch(
            snapshot + "-[a-f0-9]{32,64}.json", p.name
        ):
            continue
        linked.append(p.stem.split("-")[1])
    impacts = []
    with jobs.connect() as db:
        for row in jobs.sql(
            db,
            "SELECT part_id FROM center_dependencies WHERE consumer='dataset' AND target=?",
            (snapshot,),
        ):
            if row["part_id"] not in linked:
                linked.append(row["part_id"])
        for part in linked:
            impacts.extend(
                dict(r)
                for r in jobs.sql(
                    db,
                    "SELECT part_id,consumer,target,first_day,last_day FROM center_dependencies WHERE part_id=? ORDER BY consumer,target",
                    (part,),
                )
            )
    return dict(
        dependencies=impacts,
        parent=meta.get("dataset", {}).get("parent") or meta.get("parent"),
        origin=meta.get("source"),
        parts=linked,
    )
