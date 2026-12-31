"""Rebuild the December 2026 CN research snapshot from local pinned inputs."""
import argparse
import os
from pathlib import Path

import duckdb
from cn_daily import sha, publish_archive


def build():
    os.chdir(Path(__file__).resolve().parents[1] / ".dev/cn-open")
    raw = Path("a5520a2b21de941e3b2e9c23c69a597462bd322fb4422fae0a3d15bcf6a85e78.parquet")
    if sha(raw) != raw.stem:
        raise ValueError("Minute source checksum mismatch")
    for n, digest in {
        300: "807824F7AC06B6694115A40937B9E33ED68F3A29E6C7DC0E11B9DAD4A0A34919",
        500: "671C51798C977359D0D529B2DC718A25294965B3E077BA4DA83B831B2D148627",
        800: "2E6C2490B17526CF960ED380963CBC194C873FB8F16B2ABC5AF85B985D09563D",
        1000: "657815F6B00F124CAEE73F064F560DF07A3B6650010B2B4EB64AD9C63D7A7A61",
    }.items():
        if sha(Path(f"qlib/csi{n}.txt")) != digest.lower():
            raise ValueError(f"CSI {n} checksum mismatch")
    c=duckdb.connect(config={'threads':4,'memory_limit':'2400MB'})
    c.execute(f"""create temp table filtered as select m.*,count(*) over(partition by m.exchange,m.stock_code,m.datetime) as copies
    from '{raw}' m join 'stock_basic.parquet' b on m.stock_code=b.stock_code and lower(m.exchange)=b.exchange
    join 'trade_calendar.parquet' t on t.date=m.date and t.is_trading_day
    where m.date>=b.ipo_date::date and (b.out_date is null or m.date<b.out_date::date)
    and m.date=m.datetime::date and (m.datetime::time between '09:31:00' and '11:30:00' or m.datetime::time between '13:01:00' and '15:00:00')
    and second(m.datetime)=0 and isfinite(m.open+m.high+m.low+m.close+m.volume+m.amount)
    and m.low>0 and m.low<=least(m.open,m.close) and m.high>=greatest(m.open,m.close)
    and m.volume>0 and m.amount>0 and m.volume=floor(m.volume);
    copy (select * exclude(copies) from filtered where copies=1 order by stock_code,datetime) to 'minute_checked.parquet' (format parquet,compression zstd);
    copy (select stock_code, exchange, date, time_bucket(interval '5 minutes',datetime-interval '1 minute')+interval '5 minutes' as stamp,
    arg_min(open,datetime) as open,max(high) as high,min(low) as low,arg_max(close,datetime) as close,sum(volume) volume,sum(amount) amount
    from 'minute_checked.parquet' group by 1,2,3,4 having count(*)=5 order by stock_code,stamp) to 'five_checked.parquet' (format parquet,compression zstd);
    """)
    for p in ['minute','five']:
     print(c.sql(f"select exchange,count(*),count(distinct stock_code),min(date),max(date),count(distinct date) from '{p}_checked.parquet' group by 1").fetchall())
    q=lambda s:print(c.sql(s).fetchall(),flush=True)
    c.execute("""create temp view prices as select symbol,day from '../cn-data/02f038*10.parquet' union all select symbol,day from 'backfill1231/checked.parquet' union all select symbol,day from 'last.parquet';
    create temp table days as select distinct day from prices where day>='2010-01-01';
    copy (select stock_code as symbol,exchange,stock_name,ipo_date,out_date,min(day) first_bar,max(day) last_bar,count(day) bars
    from 'stock_basic.parquet' b left join prices p on b.stock_code=p.symbol and p.day>=b.ipo_date and p.day<=b.out_date
    where not is_listed and out_date is not null and out_date<='2026-12-30' group by all order by symbol) to 'delisted.parquet' (format parquet);
    """)
    q("select exchange,count(*),countif(bars>0),sum(bars) from 'delisted.parquet' group by 1")
    for n,k in [(300,'000300'),(500,'000905'),(800,'000906'),(1000,'000852')]:
     c.execute(f"""create or replace temp table daily as select '{k}' as idx,day,left(ticker,6) as symbol from read_csv('qlib/csi{n}.txt',delim='\t',header=false,columns={{'ticker':'varchar','startday':'varchar','endday':'varchar'}}) join days on day between startday and endday where regexp_full_match(ticker,'[0-9]{{6}}[.](SH|SZ)');
     copy (select * from daily qualify count(*) over(partition by day)={n} and count(distinct symbol) over(partition by day)={n} order by day,symbol) to 'qlib/{k}.parquet' (format parquet,compression zstd)""")
     q(f"select idx,min(day),max(day),count(distinct day),count(*),(select count(distinct day) from daily) from 'qlib/{k}.parquet' group by 1")
    c.execute("""copy (select * from read_parquet(['qlib/000300.parquet','qlib/000905.parquet','qlib/000906.parquet','qlib/000852.parquet']) order by idx,day,symbol) to 'index_sessions.parquet' (format parquet,compression zstd)""")
    c.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    root = Path.cwd()
    try:
        build()
        folder = Path.cwd()
    finally:
        os.chdir(root)
    if args.publish:
        for kind, name in (("minute", "minute_checked"), ("five", "five_checked"),
                           ("members", "index_sessions"), ("delisted", "delisted")):
            path = folder / (name + ".parquet")
            publish_archive(path, sha(path), "review-" + kind)
