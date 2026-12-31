"""Build a disconnected research cohort. Never register this as operator-owned data."""

from pathlib import Path
import duckdb
import pandas as pd
import cn_open as base


def build():
    root = base.root
    etf = pd.read_parquet(root / "510300.parquet")
    etf = etf.loc[etf.day >= "2016-01-04"].copy()
    etf["symbol"] = "510300"
    etf["member"] = True
    etf["split"] = 1.0
    with duckdb.connect(config={"threads": 2, "memory_limit": "800MB"}) as db:
        db.register("bench", etf)
        db.read_parquet(
            str(next(Path(".dev/cn-data").glob("02f0387a96fc*310.parquet")))
        ).create_view("seed")
        db.read_parquet(str(root / "daily.parquet")).create_view("daily")
        db.execute("""create temp view bars as select symbol,day,open,close,low,high,volume from seed
         union all select stock_code,date::date::varchar,round(open,2),round(close,2),round(low,2),round(high,2),volume/100
         from daily where date in ('2025-05-27','2025-11-18') and volume>0""")
        db.read_parquet(str(root / "actions" / "*.parquet")).create_view("events")
        db.read_parquet(str(root / "qlib" / "000300.parquet")).create_view("members")
        if db.sql("""select count(*) from bench anti join
            (select day from members group by day having count(distinct symbol)=300) using(day)""").fetchone()[
            0
        ]:
            raise ValueError("membership gaps")
        db.execute("""create temp table actions as select SECURITY_CODE as symbol,EX_DIVIDEND_DATE[:10] as day,
           coalesce(PRETAX_BONUS_RMB,0)/10 as dividend, coalesce(BONUS_RATIO,0)+coalesce(IT_RATIO,0) as bonus,
           NOTICE_DATE[:10] as announced from events where EX_DIVIDEND_DATE[:10] between '2016-01-04' and '2026-03-03'""")
        sample = db.sql("""with rejected as (
            select symbol from actions group by symbol,day having count(*)<>1 or max(bonus)>0
                or bool_or(announced>day or announced is null)),
        cohort as (select b.symbol from bars b join bench e using(day)
            where b.symbol in (select symbol from members where day='2016-01-04')
            and b.symbol not in (select symbol from rejected)
            group by b.symbol having count(distinct b.day)=(select count(*) from bench)
            order by b.symbol limit 48)
        select b.day,b.symbol,b.open,b.high,b.low,b.close,b.volume*100 as volume,1. as split,
            coalesce(a.dividend,0) as dividend,m.symbol is not null as member
            from bars b join cohort c using(symbol) join (select day from bench) e using(day)
            left join members m on m.day=b.day and m.symbol=b.symbol
            left join actions a on a.day=b.day and a.symbol=b.symbol""").df()
    if sample.symbol.nunique() < 5:
        raise ValueError("too few complete histories")
    panel = pd.concat([sample, etf.drop(columns="pay_date")], ignore_index=True).rename(
        columns={"day": "date"}
    )
    panel["date"] = pd.to_datetime(panel.date)
    if panel.duplicated(["date", "symbol"]).any():
        raise ValueError("duplicate quote")
    print(
        panel.shape,
        panel.date.nunique(),
        sample.symbol.nunique(),
        sample.member.sum(),
        panel.dividend.gt(0).sum(),
        flush=True,
    )
    panel.to_parquet(root / "study.parquet", index=False)


if __name__ == "__main__":
    build()
