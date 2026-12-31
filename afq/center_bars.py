"""Per-feed, point-in-time bar queries. Never fill missing sessions with the last quote."""

from datetime import datetime
from typing import Literal
import json
import pandas as pd
from fastapi import APIRouter, HTTPException, Query
from . import jobs, lake, vendors, data
from .center_api import cutoff, records

router = APIRouter(prefix="/center")


def visible(frame, instant):
    if frame == "1Day":
        session = (
            pd.Timestamp(instant)
            .tz_convert("America/New_York")
            .tz_localize(None)
            .normalize()
        )
        cal = data.sessions(session - pd.Timedelta(days=14), session)
        closed = cal.loc[cal.close <= pd.Timestamp(instant)]
        if closed.empty:
            return "false", ()
        return "date<=?", (closed.index[-1].date(),)
    delta = {"1Min": pd.Timedelta(minutes=1), "1Hour": pd.Timedelta(hours=1)}[frame]
    return '"at"<=cast(? as timestamptz)', (
        (pd.Timestamp(instant) - delta).isoformat(),
    )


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
    instant = cutoff(at) or data.utc()
    query = """select manifest from (select manifest,row_number() over(partition by stream order by revision desc) as rn
        from center_parts where stream>=? and stream<? """
    args = [prefix, prefix[:-1] + "0"]
    if instant:
        query += " and committed<=? and received<=?"
        args.extend([instant, instant])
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
                str(lake.partfile(jobs.data_root() / "center", m, verify=True)) for m in valid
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
                    known=pd.to_datetime(
                        [m["committed"] for m in valid], utc=True, format="mixed"
                    ),
                    receipt_time=pd.to_datetime(
                        [m["received"] for m in valid], utc=True, format="mixed"
                    ),
                )
            ),
        )
        stamp = "date" if native == "1Day" else '"at"'
        condition, limits = visible(native, instant)
        times = ["known", "receipt_time"]
        args = list(limits)
        for col in con.table("bars").columns:
            if col in (
                "published_at",
                "event_time",
                "revised_at",
                "received_at",
                "available_at",
            ):
                condition += f' and ("{col}" is null or cast("{col}" as timestamptz)<=cast(? as timestamptz))'
                args.append(instant)
                times.append(f'cast("{col}" as timestamptz)')
        con.execute(
            f"""create temp table eligible as select * exclude(filename),
                   greatest({",".join(times)}) as usable_at
                   from bars join sources using(filename) where {condition}""",
            args,
        )
        con.execute(f"""create temp table unresolved as select {stamp} from eligible group by {stamp}
          having count(distinct (open,high,low,close,volume))>1""")
        n_conflicts = con.execute("select count(*) from unresolved").fetchone()[0]
        con.execute(f"""create temp view consensus as select * from eligible anti join unresolved using({stamp})
                   qualify row_number() over(partition by {stamp} order by usable_at,revision_id)=1""")
        if frame in ("1Week", "1Month"):
            interval = "week" if frame == "1Week" else "month"
            sql = f"""select date_trunc('{interval}',date) bucket,min(date) first_day,max(date) last_day,count(*) observed_days,
            first(open order by date) as open,max(high) high,min(low) low,last(close order by date) as close,sum(volume) volume,
            max(usable_at) available_at,string_agg(distinct revision_id,',' order by revision_id) versions
            from consensus group by bucket order by bucket desc"""
        else:
            sql = f"select * from consensus order by {stamp} desc"
        items = records(con, sql + " limit 500 offset ?", (page * 500,))
        for row in items:
            if "revision_id" in row:
                row.update(
                    source_id=provider,
                    data_version=row["revision_id"],
                    available_at=row["usable_at"],
                    quality_status="audit_only",
                    event_time=row.get("at") or row["date"],
                )
                row.setdefault("received_at", row["receipt_time"])
                row.setdefault("published_at", None)
                row.setdefault("revised_at", None)
            else:
                start = pd.Timestamp(row["bucket"])
                end = (
                    start
                    + (
                        pd.DateOffset(weeks=1)
                        if interval == "week"
                        else pd.DateOffset(months=1)
                    )
                    - pd.Timedelta(days=1)
                )
                row["expected_days"] = len(data.sessions(start, end))
                row["partial"] = row["expected_days"] != row["observed_days"]
        return dict(
            items=items,
            unresolved=n_conflicts,
            uncovered=not items,
            partitions=len(valid),
            feed=valid[0]["feed"],
            provider=provider,
            symbol=symbol,
            frame=frame,
            scope="observed only",
            basis="USD/unadjusted shares",
            forward_eligible=False,
            conflicts=n_conflicts
            + sum(
                c["conflicts"]
                for m in valid
                for c in m.get("comparisons", [])
                if c.get("provider") != provider
            ),
        )
