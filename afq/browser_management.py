"""Inventory, repair requests and version checks. Uses the existing scheduler and data grants."""

from datetime import date, timedelta, datetime
from .rooms import cached as lru_cache
import json
import time
import re

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from . import (
    browser_native as native,
    center,
    center_governance,
    center_rights,
    data,
    equity_archive,
    jobs,
    lake,
    vendors,
)
from .center_api import view, records
from .data_browser import archive_file, _history

router = APIRouter(prefix="/center/browser")


@lru_cache(maxsize=4)
def storage(root, bucket):
    return {
        name: native.storage(root / name)
        for name in (
            "raw",
            "center/receipts",
            "center/parts",
            "snapshots",
            "market-data",
            "browse-us",
            "browse-samples",
        )
        if (root / name).is_dir()
    }


@router.get("/monitor")
def monitor():
    from .resources import status
    readings=status(jobs.data_root())
    cache = _history.cache_info()
    return dict(
        native.read(),
        **{k:readings.get(k) for k in ("temperature","milliwatts","gpu_utilization","gpu_free_mb","gpu_total_mb","memory_mb","cpu_utilization","free_bytes")},
        hits=cache.hits,
        misses=cache.misses,
        entries=cache.currsize,
        capacity=cache.maxsize,
        stamp=time.time(),
    )


@router.get("/assets")
def assets():
    root = jobs.data_root()
    sizes = storage(root, int(time.time() // 300))
    rows = []
    with jobs.connect() as db:
        archive = lake.latest(db, "archive")
        listing = lake.latest(db, "directory")
        markets = jobs.sql(
            db,
            """select manifest from (select manifest,row_number() over(partition by stream_id,day order by revision desc) as seq from market_partitions) q where seq=1""",
        ).fetchall()
        latest = jobs.sql(
            db,
            """select manifest from (select manifest,row_number() over(partition by stream order by revision desc) as seq from center_parts) q where seq=1""",
        ).fetchall()
        mapped = jobs.sql(
            db,
            "select count(*) as n from (select distinct namespace,security_id from center_identities) ids",
        ).fetchone()["n"]
    for name, m, route in (
        ("历史行情归档", archive, "market?tab=us"),
        ("当前证券名录", listing, "market?tab=all"),
    ):
        row = dict(name=name, route=route, state="未接入")
        if m:
            row.update(
                rows=m["rows"],
                first=m.get("first"),
                last=m.get("last"),
                instruments=m.get("securities", m["rows"]),
                version=m["id"],
                updated=m["committed"],
                bytes=m.get("bytes"),
            )
            try:
                if m is archive:
                    archive_file(m)
                    row.update(
                        full=m["full"], expected=m["expected"], missing=m["missing"]
                    )
                for k in m["files"]:
                    lake.partfile(root / "center", m, k, True)
                row["state"] = "摘要已核验"
            except (KeyError, TypeError, ValueError, OSError):
                row["state"] = "来源或分区校验失败"
        rows.append(row)
    for folder, name, route in (
        ("browse-us", "独立历史浏览库", "market?tab=us"),
        ("browse-samples", "历史样本库", "market?tab=cn"),
    ):
        row = dict(name=name, route=route, state="未接入", bytes=sizes.get(folder))
        try:
            if folder == "browse-us":
                doc = equity_archive.inventory(root)
                if doc:
                    s = doc["summary"]
                    row.update(
                        s,
                        state="索引已核验",
                        version=s["snapshot"],
                        updated=s.get("imported"),
                    )
            else:
                samples = equity_archive.sample_page(root, 0, 0)
                if samples and samples["series"]:
                    row.update(
                        state="索引已核验",
                        rows=sum(r["count"] for r in samples["series"]),
                        instruments=len({r["symbol"] for r in samples["series"]}),
                    )
        except (KeyError, ValueError, OSError, TypeError):
            row["state"] = "索引校验失败"
        rows.append(row)
    for k, name in (
        ("XSHG", "上交所日线"),
        ("XSHE", "深交所日线"),
        ("XNYS", "纽交所日线"),
    ):
        parts = [
            x for x in (json.loads(r["manifest"]) for r in markets) if x["market"] == k
        ]
        if parts:
            days = [p["day"] for p in parts]
            rows.append(
                dict(
                    name=name,
                    route="market?tab=cn" if k != "XNYS" else "quality?tab=checks",
                    rows=sum(x["rows"] for x in parts),
                    first=min(days),
                    last=max(days),
                    state="最新登记版本",
                )
            )
    group = {}
    for r in latest:
        m = json.loads(r["manifest"])
        if m["stream"] in ("archive", "directory"):
            continue
        item = group.setdefault(
            m["provider"],
            dict(
                name=m["provider"],
                route="browser?tab=all&q=" + m["provider"],
                state="最新提交版本",
                rows=0,
                updated="",
            ),
        )
        item["rows"] += m["rows"]
        item["updated"] = max(m["committed"], item["updated"])
        for field, op in (("first", min), ("last", max)):
            if m.get(field):
                item[field] = op(m[field], item.get(field, m[field]))
    rows.extend(group.values())
    snaps = []
    for p in (root / "snapshots").glob("*/manifest.json"):
        if not re.fullmatch("[0-9a-f]{20}", p.parent.name):
            continue
        try:
            snaps.append(data.load(p))
        except (OSError, ValueError):
            continue
    rows.append(
        dict(
            name="研究快照",
            route="snapshots",
            state=f"{len(snaps)} 个版本",
            bytes=sizes.get("snapshots"),
            rows=sum(s["rows"] for s in snaps),
        )
    )
    return dict(items=rows, sizes=sizes, identities=mapped, at=data.utc())


@router.get("/changes")
@native.timed
def changes(
    before: str = Query(pattern="^[a-f0-9]{20}$"),
    after: str = Query(pattern="^[a-f0-9]{20}$"),
    page: int = Query(0, ge=0),
    symbol: str = Query("", max_length=64),
):
    try:
        left, _ = data.reopen(jobs.data_root(), before)
        right, _ = data.reopen(jobs.data_root(), after)
    except (KeyError, ValueError, OSError) as exc:
        raise HTTPException(409, "快照读取失败或摘要不匹配") from exc
    with lake.engine() as con:
        for name, frame in (("old_bars", left), ("new_bars", right)):
            if frame.duplicated(["symbol", "date"]).any():
                raise HTTPException(409, "快照存在重复证券日期")
            con.register(name, frame)
        fields = [
            k
            for k in (
                "open",
                "high",
                "low",
                "close",
                "volume",
                "split",
                "dividend",
                "member",
                "available_at",
                "pay_date",
            )
            if k in left or k in right
        ]
        values = []
        for k in fields:
            a = f'a."{k}"' if k in left else "null"
            b = f'b."{k}"' if k in right else "null"
            values.append(
                f"struct_pack(col:='{k}',prev:=cast({a} as varchar),curr:=cast({b} as varchar),diff:=({a} is distinct from {b}))"
            )
        where = "where symbol=?" if symbol else ""
        args = [symbol.strip().upper()] if symbol else []
        con.execute(
            f"""create temp table delta as
            with joined as (select coalesce(a.symbol,b.symbol) as symbol,coalesce(a.date,b.date) as day,
              case when a.symbol is null then '新增' when b.symbol is null then '移除' else '修订' end as change,
              unnest([{",".join(values)}]) val
              from old_bars a full join new_bars b on a.symbol=b.symbol and a.date=b.date)
            select symbol,day,change,val.col as field,val.prev as previous,val.curr as current_value from joined
            {where + " and" if where else "where"} val.diff""",
            args,
        )
        total = con.execute("select count(*) from delta").fetchone()[0]
        items = records(
            con,
            "select * from delta order by day desc,symbol,field limit 100 offset ?",
            (page * 100,),
        )
    return dict(items=items, total=total)


class Gap(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern="^[a-f0-9]{32}$")
    ticker: str = Field(pattern="^[A-Z][A-Z0-9.\\-]{0,15}$")
    start: date
    end: date


@router.post("/repair")
def repair(body: Gap):
    from .runtime_control import allowed

    if body.start > body.end or body.end > date.today():
        raise HTTPException(422, "请检查补采日期范围")
    with jobs.connect() as db:
        if not allowed(db, "data", lock=True) or not center.config(db)["enabled"]:
            raise HTTPException(409, "采集任务未启用，请在控制面板核对")
        m = lake.latest(db, "archive")
        if not m or m["id"] != body.version:
            raise HTTPException(409, "归档版本已变化，请刷新缺口列表")
        with lake.engine() as con:
            view(con, m, "gaps")
            if not con.execute(
                "select 1 from dataset where ticker=? and start_day=? and end_day=?",
                (body.ticker, body.start, body.end),
            ).fetchone():
                raise HTTPException(409, "未找到匹配的归档缺口")
        sources = vendors.allowed().intersection({"alpaca", "massive", "twelve"})
        if not sources:
            raise HTTPException(
                409, "尚无已授权且已配置的日线补采来源，请检查额度与授权"
            )
        try:
            vendors.symbol(body.ticker)
        except ValueError as exc:
            raise HTTPException(422, "该历史代码需先核验证券身份") from exc
        count = 0
        start = body.start
        while start <= body.end:
            end = min(start + timedelta(days=365), body.end)
            count += center.historical(
                db, body.ticker, str(start), str(end), priority=5, mode="repair"
            )
            start = end + timedelta(days=1)
        center_governance.event(
            db,
            "repair_requested",
            m["id"],
            dict(body.model_dump(mode="json"), queued=count, sources=sorted(sources)),
        )
    return dict(queued=count)


class Retry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=256)
    checked: datetime


@router.post("/retry")
def retry(body: Retry):
    from .runtime_control import allowed

    with jobs.connect() as db:
        if not allowed(db, "data", lock=True) or not center.config(db)["enabled"]:
            raise HTTPException(409, "采集未启用")
        task = jobs.sql(
            db, "select * from center_tasks where key_id=?", (body.key,)
        ).fetchone()
        if (
            not task
            or task["state"] not in ("retry", "quarantine")
            or task["owner"]
            or not task["checked"]
            or datetime.fromisoformat(task["checked"]) != body.checked
        ):
            raise HTTPException(409, "任务状态已变化或不允许重试")
        if not center_rights.rights(task["provider"])["collect"]:
            raise HTTPException(403, "来源采集授权不足")
        n = jobs.sql(
            db,
            """update center_tasks set state='queued',message='已请求复核' where key_id=? and state=? and checked=? and owner='' and lease<=?""",
            (body.key, task["state"], task["checked"], time.time()),
        ).rowcount
        if not n:
            raise HTTPException(409, "任务正在运行，请刷新")
        center_governance.event(
            db, "retry_requested", body.key, dict(checked=task["checked"])
        )
    return dict(queued=n, due=task["due"])
