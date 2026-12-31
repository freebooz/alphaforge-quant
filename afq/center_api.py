"""Read only committed, checksum-verified partitions. No arbitrary paths or SQL."""

from datetime import date, datetime, timezone
import json
import os
import time
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from .browser_native import timed
from . import security_master, shared_catalog, daily_study
from . import (
    jobs,
    center,
    lake,
    center_quality,
    vendors,
    data,
    trials,
    center_governance as governance,
    center_kpis,
    equity_archive,
)

router = APIRouter(prefix="/center")
router.include_router(center_kpis.router)
router.get("/shared")(shared_catalog.summary)
router.get("/daily-study")(daily_study.status)
router.post("/daily-study")(daily_study.run)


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
        committed = rows("""SELECT COALESCE(SUM(p.rows_n),0) AS rows_n,
            COUNT(*) AS streams, MAX(p.committed) AS stamp FROM center_parts p JOIN
            (SELECT stream,MAX(revision) AS revision FROM center_parts GROUP BY stream) latest
            ON latest.stream=p.stream AND latest.revision=p.revision""")[0]
        latest_part = rows("""SELECT stream,rows_n,committed FROM center_parts
            ORDER BY committed DESC LIMIT 1""")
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
        readiness = {s["provider"]: s["ready"] for s in governance.sources()}
        readiness["local"] = (jobs.data_root() / "history/latest.json").is_file() or readiness[
            "local"
        ]
        sources = [
            dict(
                provider=p,
                enabled=readiness.get(p, False),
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
            ingestion=dict(
                committed_rows=committed["rows_n"],
                streams=committed["streams"],
                last_commit=committed["stamp"],
                latest_part=latest_part[0] if latest_part else None,
            ),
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


@router.get("/governance")
def governed(purpose: str = "factor"):
    if purpose not in governance.LIMITS:
        raise HTTPException(422, "未知业务用途")
    with jobs.connect() as db:
        return governance.dashboard(db, purpose)


@router.post("/audit")
def audit():
    with jobs.connect() as db:
        governance.tick(db, force=True)
    return {"checked": data.utc()}


@router.get("/member-gaps")
def member_gaps(version: str = Query(min_length=1, max_length=128),
                symbol: str = Query("", max_length=24, pattern=r"^[A-Za-z0-9.\-]*$"),
                page: int = Query(0, ge=0, le=100000)):
    """Read-only evidence for the selected version, never a source of trade prices."""
    from . import archive_diagnostics as diagnostics
    import duckdb

    with jobs.connect() as db:
        part = lake.latest(db, "archive")
    if not part or part["id"] != version:
        raise HTTPException(409, "历史分区已变更，请刷新数据总览")
    try:
        report = diagnostics.inspect_archive(part)
    except (OSError, ValueError, KeyError, TypeError, duckdb.Error) as exc:
        raise HTTPException(503, "成分与交易日证据未通过核验，请检查归档") from exc
    return diagnostics.page(report, symbol, page * 25)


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
        path = lake.partfile(jobs.data_root() / "center", m, name, True)
    except (ValueError, KeyError, OSError) as exc:
        raise HTTPException(409, "分区不可用或摘要不符") from exc
    con.from_parquet(str(path)).create_view(alias)


def records(con, query, args=()):
    import pandas as pd
    import pyarrow as pa

    table = con.execute(query, args).to_arrow_table()
    frame = table.to_pandas(date_as_object=False)
    # DuckDB exposes SUM(BIGINT) as decimal128(38, 0). Keep the API numeric,
    # including totals beyond float precision and nullable aggregates.
    for field in table.schema:
        if pa.types.is_decimal(field.type):
            convert = int if field.type.scale == 0 else float
            frame[field.name] = pd.Series(
                [None if n is None else convert(n) for n in frame[field.name]], dtype=object
            )
    return json.loads(frame.to_json(
        orient="records", date_format="iso", date_unit="ns", double_precision=15
    ))


@router.get("/review-series")
def review_series(series: int = Query(0, ge=0), page: int = Query(0, ge=0, le=100000)):
    try:
        result = equity_archive.sample_page(jobs.data_root(), series, page)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(409, "历史样本校验失败") from exc
    if result is None:
        raise HTTPException(404, "未找到对应的历史样本")
    return result


@router.get("/equities")
def equity_list(
    q: str = Query("", max_length=64),
    page: int = Query(0, ge=0, le=100000),
    size: int = Query(20, ge=1, le=50),
    delisted: bool = False,
):
    """This catalogue has its own identity scope and never joins live securities by ticker."""
    try:
        return equity_archive.search(jobs.data_root(), q, page, size, delisted)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "历史浏览目录缺失或校验失败") from exc


@router.get("/equities/bars")
def equity_bars(
    snapshot: str = Query(pattern="^[a-f0-9]{20}$"),
    symbol: str = Query(min_length=1, max_length=64),
    end: date | None = None,
    start: date | None = None,
):
    if start and end and start > end:
        raise HTTPException(422, "起始日不能晚于截止日")
    try:
        result = equity_archive.bars(jobs.data_root(), snapshot, symbol, end, start)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "历史日线版本已变化或分区校验失败，请刷新目录") from exc
    if result is None:
        raise HTTPException(404, "该版本没有此证券")
    return result


@router.get("/coverage")
@timed
def coverage(
    q: str = Query("", max_length=64),
    page: int = Query(0, ge=0, le=10000000),
    at: datetime | None = None,
    etf: bool = False,
    size:int=30, sort:str="", shared:bool=False,
):
    if size not in (20,30,50,100,200,500):
        raise HTTPException(422,"每页行数无效")
    if shared:
        if at is not None:
            raise HTTPException(409,"共享日线不支持历史可见时点回放")
        return shared_catalog.coverage(q, page, size, etf, sort)
    with jobs.connect() as db:
        archive, listing = [
            lake.latest(db, k, cutoff(at)) for k in ("archive", "directory")
        ]
    if not archive and not listing:
        from . import rooms
        if not rooms.bound.get() or at is not None:
            return dict(total=0,items=[])
        return shared_catalog.coverage(q, page, size, etf, sort)
    with lake.engine() as con:
        if archive:
            view(con, archive, "coverage", "bars")
        else:
            con.execute("create view bars as select '' ticker where false")
        if listing:
            view(con, listing, "data", "directory")
        else:
            con.execute(
                "create view directory as select '' as symbol,'' as name,'' as exchange,'' as etf where false"
            )
        sql = """ from bars b full join directory d on false
                where contains(upper(coalesce(b.ticker,d.symbol)),?) or contains(upper(d.name),?)"""
        if etf:
            if not listing:
                return dict(total=0, items=[])
            sql = " from bars b full join directory d on false where d.etf='Y' and (contains(upper(d.symbol),?) or contains(upper(d.name),?))"
        field=sort.removeprefix("-")
        order=""
        if sort:
            if field not in ("code","identity_status","name","exchange","etf","first_day","last_day","complete_days","completeness") or (not archive and field in ("first_day","last_day","complete_days","completeness")):
                raise HTTPException(422,"排序字段不可用")
            order='"'+field+'" '+('desc' if sort.startswith('-') else 'asc')+' nulls last,'
        hints=security_master.hints(q)
        args = (q.upper(), q.upper())
        if hints:
            binds=",".join("?" for _ in hints)
            sql=sql.replace(" where "," where (",1)+") or "+("d.etf='Y' and " if etf else "")+f"coalesce(b.ticker,d.symbol) in ({binds})"
            args=(*args,*hints)
        total=con.execute("select count(*)"+sql,args).fetchone()[0]
        items = records(
            con,
            """select coalesce(b.ticker,d.symbol) code,d.name,d.exchange,d.etf,b.*,
            case when b.ticker is null then '名录 · 待关联' else '历史 · 待关联' end identity_status"""
            + sql
            + " order by "+order+"(code=?) desc,(code=?) desc,code,identity_status limit ? offset ?",
            (*args, q.upper(),hints[0] if hints else "",size,page * size),
        )
        return dict(total=total, items=security_master.annotate(items,archive,listing))


@router.get("/detail")
def detail(
    symbol: str = Query(max_length=64),
    at: datetime | None = None,
    page: int = Query(0, ge=0, le=1000000),
):
    with jobs.connect() as db:
        archive, halts = [lake.latest(db, s, cutoff(at)) for s in ("archive", "halts")]
        identities = governance.query(
            db,
            "SELECT namespace,security_id,venue,status,part_id,known FROM center_identities WHERE symbol=? AND known<=? ORDER BY known DESC LIMIT 100",
            (symbol, cutoff(at) or data.utc()),
        )
        history=governance.query(db,"""SELECT distinct i.namespace,i.security_id,i.symbol,i.venue,i.status,i.known
            FROM center_identities i WHERE i.known<=? AND EXISTS
            (SELECT 1 FROM center_identities a WHERE a.namespace=i.namespace AND a.security_id=i.security_id AND a.symbol=? AND a.known<=?)
            ORDER BY i.known DESC LIMIT 200""",(cutoff(at) or data.utc(),symbol,cutoff(at) or data.utc()))
    out = dict(gaps=[], membership=[], events=[], identities=identities,history=history,aliases=security_master.NAMES.get(symbol,()))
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
                'select * from dataset where symbol=? and "at"<=? order by "at" desc',
                (symbol, cutoff(at) or data.utc()),
            )
    return out


@router.get("/records")
@timed
def observations(
    stream: str = Query(max_length=256),
    at: datetime | None = None,
    symbol: str | None = None,
    page: int = Query(0, ge=0, le=10000000),
    revision: int | None = None,
    q: str = "",
    start: date | None = None,
    end: date | None = None,
    sort: str = "",
    size: int = 100,
):
    if size not in (20,50,100,200,500) or len(q)>128 or len(sort)>160 or (start and end and start>end):
        raise HTTPException(422,"请核对筛选范围及每页行数")
    instant = cutoff(at) or data.utc()
    with jobs.connect() as db:
        m = lake.latest(db, stream, instant)
        if revision is not None and m and revision <= m["revision"]:
            row = jobs.sql(
                db,
                "SELECT manifest FROM center_parts WHERE stream=? AND revision=? AND committed<=? AND received<=?",
                (stream, revision, instant, instant),
            ).fetchone()
            m = json.loads(row["manifest"]) if row else None
        elif revision is not None:
            m = None
    if not m or stream == "archive":
        raise HTTPException(404, "指定时点没有可见分区")
    if not m["rows"]:
        return dict(manifest=safe(m), items=[],total=0,fields=[])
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
        for field in (
            "at",
            "event_time",
            "received_at",
            "published_at",
            "available_at",
            "revised_at",
        ):
            if field in cols:
                where.append(
                    f'("{field}" is null or cast("{field}" as timestamptz)<=cast(? as timestamptz))'
                )
                args.append(instant)
        if "date" in cols:
            where.append("try_cast(date as date)<=cast(? as date)")
            args.append(instant[:10])
        if {"realtime_start", "realtime_end"} <= set(cols):
            # A vintage date carries no release hour. Use it only after that day.
            from zoneinfo import ZoneInfo

            vintage_day = (
                datetime.fromisoformat(instant)
                .astimezone(ZoneInfo("America/New_York"))
                .date()
            )
            where.append(
                "try_cast(realtime_start as date)<cast(? as date) and try_cast(realtime_end as date)>=cast(? as date)"
            )
            args.extend([vintage_day, vintage_day])
        if m.get("frame") or m.get("op") == "volume":
            from .center_bars import visible

            condition, limits = visible(m.get("frame", "1Day"), instant)
            where.append(condition)
            args.extend(limits)
        def col(k):
            return '"' + k.replace('"','""') + '"'

        date_key = next((k for k in ("date","ddate","event_time","at","published_at","available_at") if k in cols),None)
        if start or end:
            if not date_key:
                raise HTTPException(422,"当前数据流没有可筛选的观测日期")
            for boundary,op in ((start,">="),(end,"<=")):
                if boundary:
                    where.append(f"try_cast({col(date_key)} as date){op}?")
                    args.append(boundary)
        if q.strip():
            where.append("("+" or ".join("contains(upper(cast("+col(k)+" as varchar)),?)" for k in cols)+")")
            args.extend([q.strip().upper()]*len(cols))
        order={}
        if sort:
            for token in sort.split(","):
                k=token.removeprefix("-")
                if k not in cols or k in order or len(order)>=3:
                    raise HTTPException(422,"排序字段无效，最多选择三列")
                order[k]="desc" if token.startswith("-") else "asc"
        for k in ("at","date","symbol","cik","adsh","tag","ddate"):
            if k in cols:
                order.setdefault(k,"desc")
        # Break ties deterministically for paged scans (e.g. many facts for one issuer).
        for k in cols:
            order.setdefault(k,"asc")
        clause=" from dataset"+(" where "+" and ".join(where) if where else "")
        total=con.execute("select count(*)"+clause,args).fetchone()[0]
        clause+=" order by "+",".join(col(k)+" "+direction+" nulls last" for k,direction in order.items())
        items=records(con,"select *"+clause+" limit ? offset ?",(*args,size,page*size))
        import pandas as pd

        for item in items:
            item.setdefault(
                "event_time", item.get("at") or item.get("date") or item.get("ddate")
            )
            item.setdefault(
                "published_at",
                item.get("at") if m["provider"] in ("sec", "fed") else None,
            )
            item.setdefault("revised_at", None)
            item.setdefault("received_at", m["received"])
            observed = [
                m["received"],
                m["committed"],
                *(
                    item.get(k)
                    for k in (
                        "at",
                        "published_at",
                        "revised_at",
                        "received_at",
                        "available_at",
                    )
                ),
            ]
            item.update(
                source_id=m["provider"],
                data_version=m["id"],
                quality_status="audit_only",
                available_at=max(
                    pd.to_datetime(x, utc=True) for x in observed if x
                ).isoformat(),
            )
        return dict(manifest=safe(m), items=items,total=total,fields=cols,date_field=date_key)


@router.get("/volume")
def market_volume(day: date, at: datetime | None = None):
    instant = cutoff(at) or data.utc()
    with jobs.connect() as db:
        m = lake.latest(db, f"volume/{day.year}", instant)
    from .center_bars import visible

    condition, limits = visible("1Day", instant)
    if (
        not m
        or m.get("feed") != "us-equities-exchanges-trf-eod"
        or m["provider"] != "cboe"
    ):
        raise HTTPException(404, "该日没有可见的场所汇总版本")
    with lake.engine() as con:
        view(con, m)
        items = records(
            con,
            "select venue,shares,notional_usd,trades from dataset where date=? and "
            + condition
            + " order by venue",
            (day, *limits),
        )
    if not items or len({r["venue"] for r in items}) != len(items):
        raise HTTPException(409, "该日未收盘、无记录或存在重复场所")
    return dict(
        day=day,
        items=items,
        feed=m["feed"],
        version=m["id"],
        received=m["received"],
        complete=None,
        scope="仅该日文件中所列场所及 TRF · 日终",
        totals={
            k: sum(r[k] for r in items) for k in ("shares", "trades", "notional_usd")
        },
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
        from .center_rights import archive

        archive("training", "factor")
        governance.require_partition(m, ("training", "factor"))
        path = research_inputs(jobs.data_root(), body.symbols, str(body.start))
        if path.parent.name != m["archive"]:
            raise ValueError("归档发生变化，请重新核验")
        _, meta = data.snapshot(jobs.data_root(), path)
        if meta["rows"] // len(meta["symbols"]) < 1437:
            raise ValueError("训练所需会话不足")
        data.save(
            jobs.data_root()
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
        with jobs.connect() as db:
            jobs.sql(
                db,
                "INSERT INTO center_dependencies VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (
                    m["id"],
                    "dataset",
                    meta["snapshot"],
                    meta["start"],
                    meta["end"],
                    json.dumps(meta["symbols"]),
                    data.utc(),
                ),
            )
        return meta
    except (ValueError, OSError, AssertionError) as exc:
        raise HTTPException(
            409, str(exc) if isinstance(exc, ValueError) else "归档校验未通过"
        ) from exc
