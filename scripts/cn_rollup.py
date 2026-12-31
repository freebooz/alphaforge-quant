"""Join dated public research inputs and mirror verified closes to the common catalog."""

import duckdb
import cn_open as base


def build():
    root = base.root
    seed = next(root.glob("3a98b9915419*.parquet"))
    if base.sha(seed) != seed.stem:
        raise ValueError("valuation seed checksum")
    with duckdb.connect(config={"threads": 3, "memory_limit": "1350MB"}) as db:
        for view, path in [
            ("seed", seed),
            ("v", root / "valuation-days" / "*.parquet"),
            ("bars", root / "research.parquet"),
            ("past", root / "daily.parquet"),
        ]:
            db.read_parquet(str(path)).create_view(view)
        db.execute("""create temp view additions as
        select b.symbol as stock_code,b.day::date as date,
          b.volume*10000/v.FREE_SHARES_A as turn,v.PE_TTM as pe_ttm,v.PB_MRQ as pb_mrq,v.PS_TTM as ps_ttm,
          contains(v.SECURITY_NAME_ABBR,'ST') as is_st,v.NOTLIMITED_MARKETCAP_A as circ_mv
         from v join bars b on b.symbol=v.SECURITY_CODE and b.day=v.TRADE_DATE[:10]
         where b.day>'2026-12-28' and abs(b.close-v.CLOSE_PRICE)<.005 and v.FREE_SHARES_A>0
         and isfinite(v.FREE_SHARES_A) and abs(v.FREE_SHARES_A*b.close-v.NOTLIMITED_MARKETCAP_A)<greatest(10,v.NOTLIMITED_MARKETCAP_A*.0001)""")
        stats = db.execute("""select day,count(*),count(turnover),count(turn),count(pe_ttm),count(pb_mrq),count(ps_ttm)
         from bars b left join additions a on b.symbol=a.stock_code and b.day=a.date::varchar
         where day>'2026-12-28' group by day order by day desc limit 5""").fetchall()
        print("close amount turn pe pb ps", stats, flush=True)
        if (
            not stats
            or stats[0][0] != base.latest
            or min(stats[0][2:4]) < stats[0][1] * 0.98
        ):
            raise ValueError("incomplete current session")
        db.sql(
            "select * from seed union all by name select * from additions"
        ).write_parquet(str(root / "valuation.parquet"), compression="zstd")
        db.sql("""select stock_code as symbol,date::date as day,round(close,2) as close,amount as turnover
          from past where amount>0 and isfinite(amount) and close>0 and date<'2019-01-01'
          union all select symbol,day::date,close,turnover*1000 from bars where turnover>0 and isfinite(turnover)""").write_parquet(
            str(root / "amount.parquet"), compression="zstd"
        )


def sync():
    root = base.root
    with duckdb.connect(config={"threads": 2}) as db:
        db.read_parquet(str(root / "research.parquet")).create_view("bars")
        for (day,) in db.sql(
            "select distinct day from bars where day>='2026-12-31' order by day"
        ).fetchall():
            dest = root / ("sina-" + day + ".parquet")
            done = dest.with_suffix(".published")
            if done.exists() and dest.exists() and base.sha(dest) == done.read_text():
                continue
            db.execute(
                """create or replace temp table batch as select *,case left(symbol,1)
              when '6' then 'XSHG' when '9' then 'XBSE' else 'XSHE' end venue
              from bars where day=? and turnover>0 and isfinite(turnover)""",
                [day],
            )
            n, unique, markets = db.sql(
                "select count(*),count(distinct symbol),count(distinct venue) from batch"
            ).fetchone()
            if n != unique or n < 5300 or markets != 3:
                raise ValueError("invalid close batch " + day)
            db.sql("select * from batch order by symbol").write_parquet(
                str(dest), compression="zstd"
            )
            rev = base.sha(dest)
            db.sql(
                "select symbol,day,venue,round(close*10000)::bigint from batch order by symbol"
            ).write_csv(str(root / "sina.csv"), header=False)
            base.publish_archive(dest, rev, "sina")
            base.send("sina.csv", base.LOADER, rev, "sina_cn")
            done.write_text(rev)


def publish():
    build()
    sync()
    for part in ["valuation", "amount", "research"]:
        base.publish_archive(base.root / (part + ".parquet"), "current", part)


if __name__ == "__main__":
    base.calendar()
    publish()
