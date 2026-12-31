"""Authenticated, read-only access to the local research inventory."""

from datetime import date, datetime
from .rooms import cached as lru_cache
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
    meta = data.load(jobs.data_root() / "history/latest.json")
    base = (jobs.data_root() / "raw/history").resolve()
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


def enrich_cn_bars(root, code, items):
    """Only attach OHLCV from the exact release that supplied the stored close."""
    sources = {row["source"] for row in items}
    for source in sources:
        match = re.fullmatch(r"(ellendan/a-share-prices|tdx_cn|sina_cn)@([0-9a-f]{12})", source)
        if not match:
            continue
        path = root / "shared" / "CN" / ({"tdx_cn":"tdx-","sina_cn":"sina-","ellendan/a-share-prices":"ellendan-"}[match[1]] + match[2] + ".parquet")
        if not path.is_file():
            continue
        with lake.engine() as con:
            rows = con.execute(
                """SELECT day,open,high,low,close,volume,turnover FROM read_parquet(?)
                WHERE symbol=? AND day BETWEEN ? AND ?""",
                [str(path), code, items[0]["date"], items[-1]["date"]],
            ).fetchall()
        by_day = {day: values for day, *values in rows}
        for item in items:
            if item["source"] != source:
                continue
            values = by_day.get(item["date"])
            if not values or values[3] != item["close"]:
                raise HTTPException(409, "共享日线与收盘价校验不一致")
            op, high, low, _, lots, thousands = values
            item.update(open=op, high=high, low=low, volume=round(lots*100),
                        turnover=round(thousands*1000, 2))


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
    if snapshot.startswith("daily-"):
        from . import daily_archive, daily_study, rooms
        room = daily_study.room_context()
        if at is not None:
            raise HTTPException(409, "研究版日线缺少历史接收时间，不能用于时点查询")
        try:
            with rooms.activate(rooms.DEFAULT), jobs.connect() as db:
                meta = daily_archive.latest(db, room.market, snapshot[6:])
                return dict(items=daily_archive.read(meta, code, start, end),
                            version=meta["provider"] + " · " + meta["revision"])
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(422, "请检查归档版本、数据权限及代码") from exc
    if snapshot=="shared":
        from . import rooms
        if not rooms.bound.get() or at is not None:
            raise HTTPException(409,"共享收盘价不支持历史可见时点回放")
        market=rooms.current.get().market
        from .shared_catalog import normalize
        code = normalize(code, market)
        with rooms.activate(rooms.DEFAULT),jobs.connect() as shared:
            items=[dict(date=r["day"],symbol=code,close=r["price"]/10000,source=r["source"])
                for r in jobs.sql(shared,"""SELECT day,price,source FROM ws_prices
                WHERE market=? AND symbol=? AND day BETWEEN ? AND ? ORDER BY day LIMIT 25001""",
                (market,code,(start or date.min).isoformat(),(end or date.max).isoformat()))]
        if len(items)>25000:
            raise HTTPException(422,"请缩短日期区间")
        if market == "CN" and items:
            with rooms.activate(rooms.DEFAULT):
                enrich_cn_bars(jobs.data_root(), code, items)
        if market == "HK" and items:
            from . import daily_archive
            try:
                with rooms.activate(rooms.DEFAULT), jobs.connect() as db:
                    for source in {row["source"] for row in items}:
                        if not source.startswith("hk_daily_v1@"):
                            continue
                        meta = daily_archive.latest(db, market, source.split("@")[1])
                        by_day = {r["date"]:r for r in daily_archive.read(meta, code, start, end)}
                        for item in items:
                            if item["source"] == source:
                                bar = by_day[item["date"]]
                                if bar["close"] != item["close"]:
                                    raise ValueError("价格冲突")
                                item.update({k:bar[k] for k in ("open","high","low","volume")})
            except (OSError, ValueError, KeyError) as exc:
                raise HTTPException(409, "港股日线与研究归档无法核对") from exc
        return dict(items=items,version=market+" · 共享日线")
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
            frame, meta = data.reopen(jobs.data_root(), snapshot)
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
        meta = data.load(jobs.data_root() / "snapshots" / snapshot / "manifest.json")
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "快照不存在") from exc
    linked = []
    for p in (jobs.data_root() / "center/lineage").glob(snapshot + "-*.json"):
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

def cn_only():
    from . import rooms
    if not rooms.bound.get() or rooms.current.get().market != "CN":
        raise HTTPException(403, "请进入中国市场")
    return rooms.activate(rooms.DEFAULT)


CN_RESEARCH = {
    "minute": ("stock_code", "date", "datetime", "CryUshio/ashare-market-base"),
    "five": ("stock_code", "date", "stamp", "CryUshio/ashare-market-base"),
    "delisted": ("symbol", "out_date", "out_date", "CryUshio/ashare-market-base"),
    "members": ("idx", "day", "symbol", "joshuaxql/qlib_data"),
    "sample": ("symbol", "day", "stamp", "sina"),
    "quotes": ("symbol", "day", "received", "tencent"),
}


@router.get("/cn/research")
def cn_research(kind: Literal["minute", "five", "members", "delisted", "sample", "quotes"],
                code: str = Query(pattern=r"^[0-9]{6}$"), day: date | None = None,
                revision: str | None = Query(default=None, pattern=r"^[a-f0-9]{12}$")):
    """Exact-session archive lookup. Never carry a membership snapshot forward."""
    if kind != "delisted" and day is None:
        raise HTTPException(422, "请指定交易日")
    with cn_only():
        root = jobs.data_root() / "shared" / "CN"
        prefix = "review-" + kind + "-"
        files = [p for p in root.glob(prefix + "*.parquet")
                 if re.fullmatch(prefix + r"[0-9a-f]{12}", p.stem)]
        if revision is not None:
            files = [p for p in files if p.stem == prefix + revision]
        if not files:
            raise HTTPException(404, "未找到指定研究数据版本")
        path = max(files, key=lambda p: (p.stat().st_mtime_ns, p.name))
        key, column, sort, source = CN_RESEARCH[kind]
        params = [str(path), code]
        where = f"{key}=?"
        if day is not None:
            where += f" AND {column}=?"
            params.append(day.isoformat())
        with lake.engine() as con:
            con.execute("SET TimeZone='Asia/Shanghai'")
            rows = con.execute(
                f"SELECT * FROM read_parquet(?) WHERE {where} ORDER BY {sort} LIMIT 1001",
                params,
            )
            fields = [col[0] for col in rows.description]
            items = [dict(zip(fields, row)) for row in rows.fetchall()]
        if len(items) > 1000:
            raise HTTPException(409, "记录数超出单日上限")
        return dict(source=source, revision=path.stem[-12:], research_only=True,
                    timezone="Asia/Shanghai", items=items)


@router.get("/cn/factor-list")
def factor_list(factor_name: str="",factor_type: str="",asset_type: Literal["STK"]="STK"):
    from . import center_rights
    from .cn_factor_catalog import GROUPS
    with cn_only():
        items = []
        try:
            center_rights.require(["tushare_factors"], "redistribution")
        except ValueError:
            pass
        else:
            with jobs.connect() as db:
                items = [dict(json.loads(r["payload"]), updated=r["asof_day"])
                         for r in jobs.sql(db, "SELECT payload,asof_day FROM ws_cn_reference WHERE kind='factor_list' AND symbol=? AND asof_day=(SELECT max(asof_day) FROM ws_cn_reference WHERE kind='factor_list') ORDER BY detail_key", (asset_type,))]
        source = "factor_list" if items else "doc_486"
        if not items:
            items = [dict(factor_name=name, factor_type=category, asset_type="STK", factor_desc=None)
                     for category, names in GROUPS.items() for name in names]
        return dict(source=source, items=[i for i in items
                    if (not factor_name or i["factor_name"]==factor_name)
                    and (not factor_type or i["factor_type"]==factor_type)])


@router.get("/cn/reference")
def cn_reference(kind: Literal["index","financial","adjustment"],code: str=Query(pattern=r"^[0-9]{6}$"),asof:date|None=None):
    cutoff_day=(asof or date.max).isoformat()
    with cn_only(),jobs.connect() as db:
        if kind=="index":
            query="""SELECT * FROM ws_cn_reference WHERE kind='index' AND detail_key=? AND asof_day=(
                SELECT max(asof_day) FROM ws_cn_reference WHERE kind='index' AND detail_key=? AND asof_day<=?) ORDER BY symbol"""
            params=(code,code,cutoff_day)
        else:
            query="""SELECT * FROM ws_cn_reference WHERE kind=? AND symbol=? AND asof_day<=? ORDER BY asof_day,detail_key"""
            params=(kind,code,cutoff_day)
        return dict(items=[dict(symbol=r["symbol"],day=r["asof_day"],key=r["detail_key"],source=r["source"],data=json.loads(r["payload"])) for r in jobs.sql(db,query,params)])
