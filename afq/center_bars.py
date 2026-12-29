"""Per-feed, point-in-time bar queries. Never fill missing sessions with the last quote."""

from datetime import datetime
from typing import Literal
import json
import pandas as pd
from fastapi import APIRouter, HTTPException, Query
from . import jobs, lake, vendors
from .center_api import cutoff, records

router = APIRouter(prefix="/center")


@router.get("/bars")
def bars(
    symbol: str,
    provider: Literal["alpaca", "massive", "twelve"],
    frame: Literal["1Min", "1Hour", "1Day", "1Week", "1Month"] = "1Day",
    at: datetime | None = None,
    page: int = Query(0, ge=0, le=100000),
):
    try:
        vendors.symbol(symbol)
    except ValueError as exc:
        raise HTTPException(422, "代码不符") from exc
    native = "1Day" if frame in ("1Week", "1Month") else frame
    prefix = f"bars/{provider}/{symbol}/{native}/"
    instant = cutoff(at)
    query = """select manifest from (select manifest,row_number() over(partition by stream order by revision desc) as rn
        from center_parts where stream>=? and stream<? """
    args = [prefix, prefix[:-1] + "0"]
    if instant:
        query += " and committed<=?"
        args.append(instant)
    with jobs.connect() as db:
        manifests = [
            json.loads(x["manifest"])
            for x in jobs.sql(
                db, query + ") as ranked where rn=1", tuple(args)
            ).fetchall()
        ]
    valid = [
        m
        for m in manifests
        if m["rows"] and m.get("symbol") == symbol and m["frame"] == native
    ]
    if not valid:
        return dict(items=[], partitions=0, uncovered=True)
    if len({m["feed"] for m in valid}) != 1:
        raise HTTPException(409, "行情范围不一致")
    with lake.engine() as con:
        try:
            paths = [
                str(lake.partfile(jobs.ROOT / "center", m, verify=True)) for m in valid
            ]
        except (ValueError, OSError) as exc:
            raise HTTPException(409, "行情摘要异常") from exc
        con.from_parquet(paths, filename=True, union_by_name=True).create_view("bars")
        con.register(
            "sources",
            pd.DataFrame(
                dict(
                    filename=paths,
                    revision_id=[m["id"] for m in valid],
                    known=[m["committed"] for m in valid],
                )
            ),
        )
        stamp = "date" if native == "1Day" else '"at"'
        con.execute(f"""create temp view consensus as select * exclude(filename) from bars join sources using(filename)
                   qualify row_number() over(partition by {stamp} order by known desc,revision_id desc)=1""")
        if frame in ("1Week", "1Month"):
            interval = "week" if frame == "1Week" else "month"
            sql = f"""select date_trunc('{interval}',date) bucket,min(date) first_day,max(date) last_day,count(*) observed_days,
            first(open order by date) as open,max(high) high,min(low) low,last(close order by date) as close,sum(volume) volume,
            max(known) available_at,string_agg(distinct revision_id,',' order by revision_id) versions
            from consensus group by bucket order by bucket desc"""
        else:
            sql = f"select * from consensus order by {stamp} desc"
        return dict(
            items=records(con, sql + " limit 500 offset ?", (page * 500,)),
            partitions=len(valid),
            feed=valid[0]["feed"],
            provider=provider,
            symbol=symbol,
            frame=frame,
            scope="observed only",
            basis="USD/unadjusted shares",
            forward_eligible=False,
            conflicts=sum(
                c["conflicts"] for m in valid for c in m.get("comparisons", [])
            ),
        )
