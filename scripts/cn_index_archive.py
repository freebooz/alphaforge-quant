"""Expose actual month-end index observations in the shared CN reference catalog."""

import duckdb
import cn_open as base


def ingest():
    path = base.root / "index_sessions.parquet"
    if (
        base.sha(path)
        != "670ed3f3cf95b417e26ae09ab36f4cb5c5ff985eee2954b6f1b7ee3b03048da7"
    ):
        raise ValueError("unverified index archive")
    with duckdb.connect(config={"threads": 2, "memory_limit": "660MB"}) as db:
        db.read_parquet(str(path)).create_view("sessions")
        # Exact last observed trading day only. Never extend across missing sessions.
        db.execute("""create temp table records as
            with dates as (select max(day) as day from sessions where idx='000300' group by left(day,7))
            select idx,day,symbol from sessions join dates using(day)""")
        bad = db.sql("""select idx,day from records group by 1,2 having
           count(*)<>count(distinct symbol) or count(*)<>case idx when '000300' then 300 when '000905' then 500 when '000906' then 800 when '000852' then 1000 else 0 end""").fetchall()
        if bad:
            raise ValueError(bad[:2])
        dest = base.root / "month-end.csv"
        db.sql("""select 'index',symbol,day,idx,'{"frequency":"month-end","archive":"670ed3f3cf95"}','joshuaxql/qlib_data'
          from records order by idx,day,symbol""").write_csv(str(dest), header=False)
        print(
            db.sql(
                "select idx,count(distinct day),min(day),max(day) from records group by idx"
            ).fetchall(),
            flush=True,
        )
    send_missing(dest)


def send_missing(dest):
    # An existing snapshot has priority as a whole, never union two index universes.
    program = base.REF_LOAD.replace(
        "SELECT * FROM refs ON CONFLICT",
        """SELECT r.* FROM refs r WHERE NOT EXISTS (SELECT 1 FROM ws_cn_reference q WHERE q.kind=r.kind AND q.detail_key=r.detail_key AND q.asof_day=r.asof_day) ON CONFLICT""",
    )
    base.send(dest.name, program, base.sha(dest))


if __name__ == "__main__":
    ingest()
