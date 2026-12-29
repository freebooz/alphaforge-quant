"""Read only committed, checksum-verified partitions. No arbitrary paths or SQL."""

from datetime import date, datetime, timezone
import json
import os
import time
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from . import jobs, center, lake, center_quality, vendors, data, trials

router = APIRouter(prefix="/center")


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    maximum: bool | None = None
    watch: list[str] | None = None


def safe(m):
    return {
        k: v
        for k, v in m.items()
        if k not in {"cursor", "etag", "source_files", "gaps_to_check"}
    }


@router.post("")
def configure(body: Settings):
    try:
        center.configure(**body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    with jobs.connect() as db:
        return center.config(db)


@router.get("")
def status():
    now = time.time()
    with jobs.connect() as db:

        def rows(query, args=()):
            return [dict(r) for r in jobs.sql(db, query, args).fetchall()]

        cfg = center.config(db)
        tasks = rows(
            "SELECT state,count(*) AS n,sum(downloaded) AS bytes,max(checked) AS stamp FROM center_tasks WHERE key_id NOT LIKE 'seed/%' GROUP BY state"
        )
        problems = rows("""SELECT key_id,state,attempts,message,due FROM center_tasks WHERE state IN
          ('retry','quarantine','locked','quota','resource','running') ORDER BY priority,due LIMIT 30""")
        parts = [
            safe(json.loads(x["manifest"]))
            for x in rows("""SELECT p.manifest FROM center_parts p JOIN
           (SELECT stream,max(revision) r FROM center_parts WHERE stream NOT LIKE 'bars/%' GROUP BY stream) last_rev
           ON last_rev.stream=p.stream AND last_rev.r=p.revision ORDER BY p.committed DESC LIMIT 120""")
        ]
        roots = {
            s: safe(m) if (m := lake.latest(db, s)) else None
            for s in ("archive", "directory", "halts", "SPX", "VIX", "push/iex")
        }
        impacts = rows("SELECT * FROM center_impacts ORDER BY stamp DESC LIMIT 20")
        for item in impacts:
            item["consumers"] = json.loads(item["consumers"])
        budgets = {
            x["provider"]: x["used"]
            for x in rows(
                "SELECT provider,used FROM center_budget WHERE bucket=?",
                ("86400-" + str(int(now // 86400)),),
            )
        }
        sources = [
            dict(
                provider=p,
                enabled=p not in vendors.KEYS or p in vendors.allowed(),
                minute=limits[0],
                day=limits[1],
                used=budgets.get(p, 0),
            )
            for p, limits in vendors.LIMITS.items()
        ]
        return dict(
            config=cfg,
            focus=center.focus(db, cfg),
            tasks=tasks,
            problems=problems,
            parts=parts,
            roots=roots,
            sources=sources,
            impacts=impacts,
            live_trading=False,
            push_enabled=os.getenv("AFQ_PUSH") == "1" and "alpaca" in vendors.allowed(),
            first=center.dates(cfg["maximum"])[0],
            now=data.utc(),
        )


@router.get("/checks")
def checks():
    with jobs.connect() as db:
        try:
            return center_quality.checks(db)
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(409, "交叉核验来源缺失或摘要不符") from exc


def cutoff(value):
    if value is None:
        return None
    if value.tzinfo is None:
        raise HTTPException(422, "需提供含时区的可见时刻")
    return value.astimezone(timezone.utc).isoformat()


def view(con, m, name="data", alias="dataset"):
    try:
        path = lake.partfile(jobs.ROOT / "center", m, name, True)
    except (ValueError, KeyError, OSError) as exc:
        raise HTTPException(409, "分区不可用或摘要不符") from exc
    con.from_parquet(str(path)).create_view(alias)


def records(con, query, args=()):
    return json.loads(
        con.execute(query, args)
        .df()
        .to_json(
            orient="records", date_format="iso", date_unit="ns", double_precision=15
        )
    )


@router.get("/coverage")
def coverage(
    q: str = Query("", max_length=64),
    page: int = Query(0, ge=0, le=10000000),
    at: datetime | None = None,
):
    with jobs.connect() as db:
        archive, listing = [
            lake.latest(db, k, cutoff(at)) for k in ("archive", "directory")
        ]
    if not archive and not listing:
        return dict(total=0, items=[])
    with lake.engine() as con:
        if archive:
            view(con, archive, "coverage", "bars")
        else:
            con.execute("create view bars as select '' ticker where false")
        if listing:
            view(con, listing, "data", "directory")
        else:
            con.execute(
                "create view directory as select '' symbol,'' name,'' exchange,'' etf where false"
            )
        sql = """ from bars b full join directory d on b.ticker=d.symbol
                where contains(upper(coalesce(b.ticker,d.symbol)),?) or contains(upper(d.name),?)"""
        args = (q.upper(), q.upper())
        total = con.execute("select count(*)" + sql, args).fetchone()[0]
        items = records(
            con,
            "select coalesce(b.ticker,d.symbol) code,d.name,d.exchange,d.etf,b.*"
            + sql
            + " order by (code=?) desc,code limit 30 offset ?",
            (*args, q.upper(), page * 30),
        )
        return dict(total=total, items=items)


@router.get("/detail")
def detail(
    symbol: str = Query(max_length=64),
    at: datetime | None = None,
    page: int = Query(0, ge=0, le=1000000),
):
    with jobs.connect() as db:
        archive, halts = [lake.latest(db, s, cutoff(at)) for s in ("archive", "halts")]
    out = dict(gaps=[], membership=[], events=[])
    with lake.engine() as con:
        if archive:
            view(con, archive, "gaps", "gaps")
            view(con, archive, "intervals", "members")
            out.update(
                gaps=records(
                    con,
                    "select * from gaps where ticker=? order by start_day desc limit 50 offset ?",
                    (symbol, page * 50),
                ),
                membership=records(
                    con,
                    "select * from members where ticker=? order by start",
                    (symbol,),
                ),
            )
        if halts and halts["rows"]:
            view(con, halts)
            out["events"] = records(
                con,
                'select * from dataset where symbol=? order by "at" desc',
                (symbol,),
            )
    return out


@router.get("/records")
def observations(
    stream: str = Query(max_length=256),
    at: datetime | None = None,
    symbol: str | None = None,
    page: int = Query(0, ge=0, le=10000000),
    revision: int | None = None,
):
    instant = cutoff(at)
    with jobs.connect() as db:
        m = lake.latest(db, stream, instant)
        if revision is not None and m and revision <= m["revision"]:
            row = jobs.sql(
                db,
                "SELECT manifest FROM center_parts WHERE stream=? AND revision=?",
                (stream, revision),
            ).fetchone()
            m = json.loads(row["manifest"]) if row else None
        elif revision is not None:
            m = None
    if not m or stream == "archive":
        raise HTTPException(404, "指定时点没有可见分区")
    if not m["rows"]:
        return dict(manifest=safe(m), items=[])
    with lake.engine() as con:
        view(con, m)
        cols = [c[0] for c in con.execute("describe dataset").fetchall()]
        identity = next((k for k in ("symbol", "cik") if k in cols), None)
        where = []
        args = []
        if symbol:
            if not identity:
                raise HTTPException(422, "该分区无证券标识")
            where.append(identity + "=?")
            args.append(symbol)
        if "at" in cols:
            where.append('"at"<=?')
            args.append(instant or data.utc())
        sort = [
            f'"{k}" desc'
            for k in ("at", "date", "symbol", "cik", "adsh", "tag", "ddate")
            if k in cols
        ]
        clause = (" where " + " and ".join(where) if where else "") + (
            " order by " + ",".join(sort) if sort else ""
        )
        return dict(
            manifest=safe(m),
            items=records(
                con,
                "select * from dataset" + clause + " limit 100 offset ?",
                (*args, page * 100),
            ),
        )


class Dataset(BaseModel):
    start: date
    symbols: list[str] = Field(min_length=3, max_length=32)
    archive_id: str = Field(pattern="^[0-9a-f]{32}$")


@router.post("/dataset")
def dataset(body: Dataset):
    from .history import research_inputs

    with jobs.connect() as db:
        m = lake.latest(db, "archive")
    if not m or m["id"] != body.archive_id:
        raise HTTPException(409, "请先核对当前归档版本")
    if (
        str(body.start) < m["first"]
        or str(body.start) > m["last"]
        or trials.protected(str(body.start), m["last"])
    ):
        raise HTTPException(409, "超出归档范围或涉及冻结期")
    try:
        path = research_inputs(jobs.ROOT, body.symbols, str(body.start))
        if path.parent.name != m["archive"]:
            raise ValueError("归档发生变化，请重新核验")
        _, meta = data.snapshot(jobs.ROOT, path)
        if meta["rows"] // len(meta["symbols"]) < 1437:
            raise ValueError("训练所需会话不足")
        data.save(
            jobs.ROOT
            / "center"
            / "lineage"
            / (meta["snapshot"] + "-" + m["id"] + ".json"),
            dict(
                snapshot=meta["snapshot"],
                archive=m["id"],
                sha=m["sha"],
                forward_eligible=False,
            ),
        )
        return meta
    except (ValueError, OSError, AssertionError) as exc:
        raise HTTPException(
            409, str(exc) if isinstance(exc, ValueError) else "归档校验未通过"
        ) from exc
