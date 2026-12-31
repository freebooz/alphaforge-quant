"""Host-side collection for the CN shared research store."""

import concurrent.futures as cf
import csv
import json
import re
import subprocess
import zipfile
from pathlib import Path

import duckdb
from cn_daily import xc
import numpy as np
import pandas as pd
import requests
import xlrd
from cn_daily import get, sha, publish_archive, LOADER

root = Path(".dev/cn-open")
root.mkdir(exist_ok=True, parents=True)
indexes = {
    "000300": 300,
    "000905": 500,
    "000852": 1000,
    "932000": 2000,
    "000016": 50,
    "000510": 500,
    "000688": 50,
}


def index_snapshot(pair):
    code, size = pair
    url = (
        "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/cons/"
        + code
        + "cons.xls"
    )
    resp = requests.get(url, timeout=40)
    resp.raise_for_status()
    sheet = xlrd.open_workbook(file_contents=resp.content).sheet_by_index(0)
    out = []
    for n in range(1, sheet.nrows):
        day, idx, name, _, symbol, title = sheet.row_values(n)[:6]
        stamp = pd.to_datetime(day, format="%Y%m%d").date().isoformat()
        if idx != code or not re.fullmatch("[0-9]{6}", symbol) or stamp > latest:
            raise ValueError(code)
        out.append(
            (
                "index",
                symbol,
                stamp,
                code,
                json.dumps(dict(index_name=name, name=title)),
                "csindex",
            )
        )
    if (
        len(out) != size
        or len({r[1] for r in out}) != size
        or len({r[2] for r in out}) != 1
    ):
        raise ValueError(code)
    print(code, stamp, size, flush=True)
    return out


def calendar():
    global latest
    cal = xc.get_calendar("XSHG", start="2026-01-01")
    dates = cal.sessions[
        (cal.closes <= pd.Timestamp.now(tz="UTC"))
        & (cal.sessions > pd.Timestamp("2026-03-03"))
    ]
    latest = dates[-1].date().isoformat()
    return pd.DataFrame(
        dict(stamp=dates.strftime("%Y%m%d").astype(int), day=dates.strftime("%Y-%m-%d"))
    )


def prices(c, refresh):
    path = root / "hsjday.zip"
    if refresh:
        subprocess.run(["node", "scripts/cn_download.cjs"], check=True, timeout=900)
        path = root / "hsjday.part"
    blocks = []
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            match = re.fullmatch(r"(sh|sz|bj)/lday/\1([0-9]{6})\.day", name)
            if not match:
                continue
            venue, s = match.groups()
            if not re.fullmatch(
                "sh(60[0135]|688)...|sz(00[0123]|30[012])...|bj920...", venue + s
            ):
                continue
            records = np.frombuffer(
                z.read(name), dtype="<u4,<u4,<u4,<u4,<u4,<f4,<u4,<u4"
            )
            records = records[records["f0"] > 20260303]
            if len(records):
                frame = pd.DataFrame.from_records(records)
                frame["symbol"] = s
                frame["venue"] = {"sh": "XSHG", "sz": "XSHE", "bj": "XBSE"}[venue]
                blocks.append(frame)
    c.register("bars", pd.concat(blocks, ignore_index=True))
    c.execute("""create temp table checked as select symbol,venue,day,f0,f1/100 as open,f2/100 as high,f3/100 as low,f4/100 as close,f6/100 as volume,f5::double/1000 as turnover,
 day is not null and f3>0 and f3<=least(f1,f4) and f2>=greatest(f1,f4) and f6>0 and isfinite(f5) and f5>0 and count(*) over(partition by symbol,f0)=1 as ok
 from bars left join sessions on f0=stamp""")
    c.execute(
        "copy (select * from checked where not ok) to '.dev/cn-open/reject.parquet' (format parquet)"
    )
    c.execute(
        "create temp table valid as select * exclude(f0,ok) from checked where ok"
    )
    stats = c.sql(
        "select venue,count(*),count(distinct symbol),min(day),max(day),count(distinct day) from valid group by venue"
    ).fetchall()
    print(
        stats, c.sql("select count(*) from checked where not ok").fetchone(), flush=True
    )
    if (
        len(stats) != 3
        or any(
            r[5] != c.sql("select count(*) from sessions").fetchone()[0] for r in stats
        )
        or c.sql(
            "select min(n) from (select count(*) n from valid group by day,venue)"
        ).fetchone()[0]
        < 100
    ):
        raise ValueError("incomplete sessions")
    if refresh:
        path.replace(root / "hsjday.zip")
    print("hsjday SHA256", sha(root / "hsjday.zip"), flush=True)
    prev = root / "last.parquet"
    target = root / "current.parquet"
    c.execute(
        f"copy (select * from valid order by symbol,day) to '{target.as_posix()}' (format parquet, compression zstd)"
    )
    if prev.exists():
        c.read_parquet(str(prev)).create_view("prior")
        c.execute(
            "delete from valid using prior where valid.symbol=prior.symbol and valid.day=prior.day and valid.close=prior.close"
        )
    if not c.sql("select count(*) from valid").fetchone()[0]:
        return
    dest = root / "delta.parquet"
    c.execute(
        f"copy (select * from valid order by symbol,day) to '{dest.as_posix()}' (format parquet, compression zstd)"
    )
    c.execute(
        "copy (select symbol,day,venue,round(close*10000)::bigint from valid order by symbol,day) to '.dev/cn-open/prices.csv' (format csv,header false)"
    )
    rev = sha(dest)
    publish_archive(dest, rev, "tdx")
    send("prices.csv", LOADER, rev, "tdx_cn")
    target.replace(prev)


def send(name, program, *args):
    with (root / name).open("rb") as stream:
        subprocess.run(
            ["docker", "compose", "exec", "-T", "api", "python", "-c", program, *args],
            stdin=stream,
            check=True,
        )


REF_LOAD = """
from afq import jobs
import sys
from afq.data import utc
with jobs.connect() as db:
    if len(sys.argv)>1:
        key="cn:references:"+sys.argv[1]
        if not db.execute("INSERT INTO ws_imports VALUES(%s,%s) ON CONFLICT DO NOTHING",(key,utc())).rowcount:
            while sys.stdin.buffer.read(1048576): pass
            print("Reference batch already committed")
            sys.exit(0)
    db.execute('CREATE TEMP TABLE refs (LIKE ws_cn_reference) ON COMMIT DROP')
    with db.cursor().copy('COPY refs FROM STDIN WITH (FORMAT CSV)') as cp:
        while block:=sys.stdin.buffer.read(1048576):
            cp.write(block)
    print('records added',db.execute('INSERT INTO ws_cn_reference SELECT * FROM refs ON CONFLICT DO NOTHING').rowcount,flush=True)
"""


def constituents():
    errors = []
    with (
        cf.ThreadPoolExecutor(3) as pool,
        (root / "index.csv").open("w", newline="", encoding="utf8") as stream,
    ):
        for future in [pool.submit(index_snapshot, pair) for pair in indexes.items()]:
            try:
                csv.writer(stream).writerows(future.result())
            except Exception as e:
                errors.append(str(e))
    if (root / "index.csv").stat().st_size:
        send("index.csv", REF_LOAD)
    if errors:
        raise ValueError(errors)


def references(c, refresh):
    repo = "CryUshio/ashare-market-base"
    api = "https://huggingface.co/api/datasets/" + repo
    if refresh:
        rev = requests.get(api, timeout=20).json()["sha"]
        if not re.fullmatch("[a-f0-9]{40}", rev):
            raise ValueError("revision")
        files = requests.get(api + "/tree/" + rev + "/base", timeout=20).json()
    else:
        meta = json.loads((root / "source.json").read_text())
        rev, files = meta["rev"], meta["files"]
    for name in ("adj_factor", "fundamentals"):
        entry = next(f for f in files if f["path"] == "base/" + name + ".parquet")
        if not re.fullmatch("[a-f0-9]{64}", entry["lfs"]["oid"]):
            raise ValueError("digest")
        get(entry, root, repo, rev)
        c.read_parquet(str(root / (entry["lfs"]["oid"] + ".parquet"))).create_view(name)
    c.execute("""create temp table refs as
 select 'adjustment' kind,stock_code,ex_date::date::varchar as stamp,'back_factor' detail,to_json(struct_pack(back_factor:=back_factor)) payload
 from adj_factor where isfinite(back_factor) and back_factor>0
 union all
 select 'financial',stock_code,pub_date,stat_date,to_json(f) from fundamentals f
 where try_cast(stat_date as date)<=try_cast(pub_date as date) and (isfinite(net_profit) or isfinite(revenue))""")
    c.execute(
        """create temp table clean as select distinct * from refs where regexp_full_match(stock_code,'(60[0135]|688|00[0123]|30[012]|920)[0-9]{3}')
 and try_cast(stamp as date)<=? and not regexp_matches(payload::varchar,':(NaN|-?Infinity)[,}]')
 qualify count(*) over(partition by kind,stock_code,stamp,detail)=1""",
        [latest],
    )
    print(
        c.sql("select kind,count(*),max(stamp) from clean group by kind").fetchall(),
        flush=True,
    )
    c.execute(
        """copy (select *, 'CryUshio/ashare-market-base' from clean order by kind,stock_code,stamp,detail) to '.dev/cn-open/refs.csv' (format csv, header false)"""
    )
    send("refs.csv", REF_LOAD, sha(root / "refs.csv"))


def events():
    import cn_bj

    missing = cn_bj.recent(latest)
    if (root / "recent.csv").stat().st_size:
        send("recent.csv", REF_LOAD)
    if missing:
        raise ValueError(f"Unmatched ex dates: {len(missing)}")


def disclosures():
    import cn_bj

    missing = cn_bj.collect(latest)
    for name in ("bj.csv", "disclosures.csv"):
        if (root / name).stat().st_size:
            send(name, REF_LOAD)
    if missing:
        raise ValueError(f"Unverified Beijing responses: {len(missing)}")


def fill_gaps():
    import cn_bj

    cn_bj.gaps(latest)
    if (root / "gaps.csv").stat().st_size:
        send("gaps.csv", REF_LOAD)


def statements():
    import cn_statements
    import cn_capital
    import cn_publish
    import datetime

    # Refresh only open reporting windows after the initial backfill.
    day = datetime.date.fromisoformat(latest)
    cn_statements.refresh(str(day - datetime.timedelta(days=210)))
    cn_capital.run(first=day.year - 1)
    cn_publish.batch("statements")
    cn_publish.batch("capital")
    import cn_industry

    cn_industry.refresh()
    cn_publish.publish_build()


def freeze_inputs():
    subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "api",
            "python",
            "-c",
            "from afq.cn_snapshot import publish;publish()",
        ],
        check=True,
    )


def research_close():
    import cn_session
    import cn_free_panel

    if str(pd.Timestamp.now(tz="Asia/Shanghai").date()) != latest:
        return
    stocks = cn_session.listing()
    cn_session.close(stocks)
    import cn_valuation, cn_amount

    prior = calendar().day.iloc[-2]
    if (
        not (cn_session.root / "bootstrap.parquet").exists()
        or not (cn_session.root / ("close-" + prior + ".parquet")).exists()
    ):
        cn_session.history(stocks)
    cn_valuation.refresh()
    cn_amount.refresh()
    cn_free_panel.publish()
    freeze_inputs()


def weekly_members():
    import cn_weekly

    cn_weekly.refresh()


def run(refresh=True):
    failures = []
    with duckdb.connect(config={"threads": 3, "memory_limit": "1700MB"}) as c:
        c.register("sessions", calendar())
        for task in (
            research_close,
            lambda: prices(c, refresh),
            constituents,
            weekly_members,
            lambda: references(c, refresh),
            disclosures,
            events,
            fill_gaps,
            statements,
        ):
            try:
                task()
            except Exception as exc:
                print(type(exc).__name__, str(exc)[:250], flush=True)
                failures.append(task.__name__)
    if "statements" not in failures and "research_close" not in failures:
        freeze_inputs()
    if failures:
        raise RuntimeError(failures)


if __name__ == "__main__":
    run()
