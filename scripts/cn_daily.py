"""Refresh the MIT-labelled ellendan A-share archive for local research only."""

import concurrent.futures as cf
import datetime
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

import duckdb
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from afq import cn_calendar as xc
import pandas as pd
import requests


def sha(f):
    with f.open("rb") as h:
        return hashlib.file_digest(h, "sha256").hexdigest()


def get(row, p, repo, rev):
    key = row["lfs"]["oid"]
    f = p / (key + ".parquet")
    old = p / Path(row["path"]).name
    if old.exists() and sha(old) == key and not f.exists():
        old.rename(f)
    if f.exists() and sha(f) == key:
        return
    for i in range(4):
        try:
            tmp = f.with_suffix(".part")
            with (
                requests.get(
                    "https://huggingface.co/datasets/"
                    + repo
                    + "/resolve/"
                    + rev
                    + "/"
                    + row["path"],
                    stream=True,
                    timeout=(12, 360),
                ) as r,
                tmp.open("wb") as h,
            ):
                r.raise_for_status()
                for b in r.iter_content(262144):
                    h.write(b)
            if sha(tmp) != key:
                raise ValueError("checksum")
            tmp.replace(f)
            print(row["path"], f.stat().st_size, flush=True)
            return
        except Exception as ex:
            print(type(ex).__name__, flush=True)
            if i == 3:
                raise
            time.sleep(3)


def publish_archive(target, rev, prefix="ellendan"):
    # Store only the checked, normalized columns, shared by all CN readers.
    checksum = sha(target)
    with target.open("rb") as stream:
        subprocess.run(
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "api",
                "python",
                "-c",
                ARCHIVE,
                rev,
                checksum,
                prefix,
            ],
            stdin=stream,
            check=True,
        )


ARCHIVE = """
from afq import jobs
import sys,hashlib,shutil,tempfile
root=jobs.data_root()/'shared'/'CN'
root.mkdir(parents=True,exist_ok=True)
target=root/(sys.argv[3]+'-'+sys.argv[1][:12]+'.parquet')
with tempfile.NamedTemporaryFile(dir=root,delete=False) as out:
    shutil.copyfileobj(sys.stdin.buffer,out,1024*1024)
from pathlib import Path
tmp=Path(out.name)
with tmp.open('rb') as f:
    if hashlib.file_digest(f,'sha256').hexdigest()!=sys.argv[2]:
        tmp.unlink()
        raise ValueError('Archive checksum mismatch')
tmp.replace(target)
print('verified shared OHLCV',target.name)
"""


def ingest(p, rev, files):
    if (p / "last.json").exists() and json.loads((p / "last.json").read_text())[
        "revision"
    ] == rev:
        print(
            "No new upstream release",
            rev,
            json.loads((p / "last.json").read_text())["coverage"],
        )
        return
    con = duckdb.connect(config={"threads": 3, "memory_limit": "2300MB"})
    paths = [str(p / (r["lfs"]["oid"] + ".parquet")) for r in files]
    con.read_parquet(paths).create_view("rawbars")
    cal = xc.get_calendar("XSHG", start="2005-01-01")
    days = pd.DataFrame(
        {
            "session": cal.sessions[cal.closes <= pd.Timestamp.now(tz="UTC")].strftime(
                "%Y-%m-%d"
            )
        }
    )
    con.register("days", days)
    con.execute("""create temp table audited as
    select left(code,6) symbol,date as day,
    case when exchange='SSE' and regexp_full_match(code,'6[0-9]{5}[.]SH') then 'XSHG'
         when exchange='SZSE' and regexp_full_match(code,'[03][0-9]{5}[.]SZ') then 'XSHE' end venue,
    open,high,low,close,volume,turnover,
    case when venue is null then 'code'
         when session is null then 'session'
         when not coalesce(isfinite(open+high+low+close+volume+turnover) and low>0 and low<=least(open,close)
             and greatest(open,close)<=high and volume>0 and turnover>0
             and close=round(close,4),false) then 'price' else 'ok' end quality
    from rawbars left join days on date=session""")
    print(
        con.sql("select quality,count(*) from audited group by all").fetchall(),
        flush=True,
    )
    con.execute("""create temp table valid as select * from (
      select distinct * exclude(quality) from audited where quality='ok')
      qualify count(*) over(partition by symbol,day)=1""")
    stats = con.sql(
        "select venue,count(*),count(distinct symbol),min(day),max(day) from valid group by venue"
    ).fetchall()
    print(stats, flush=True)
    print("rows kept", con.sql("select count(*) from valid").fetchone(), flush=True)
    if (
        len(stats) != 2
        or sum(r[1] for r in stats)
        < 0.98 * con.sql("select count(*) from audited").fetchone()[0]
    ):
        raise ValueError("unexpected coverage")
    target = p / (rev + ".parquet")
    con.execute(
        f"copy (select * from valid order by symbol,day) to '{target.as_posix()}' (format parquet,compression zstd)"
    )
    con.execute(f"""copy (select * from audited where quality!='ok' or (symbol,day) in
      (select symbol,day from audited group by symbol,day having count(*)>1))
    to '{p.as_posix()}/{rev}-rejects.parquet' (format parquet)""")
    prev = p / "last.json"
    if prev.exists():
        last = json.loads(prev.read_text())["revision"]
        if last == rev:
            print("already imported", rev)
            return
        con.read_parquet(str(p / (last + ".parquet"))).create_view("prior")
        con.execute(
            "delete from valid using prior where valid.symbol=prior.symbol and valid.day=prior.day and valid.close=prior.close"
        )
    csv = p / "delta.csv"
    con.execute(f"""copy (select symbol,day,venue,cast(round(close*10000) as bigint) from valid order by symbol,day)
      to '{csv.as_posix()}' (format csv,header false)""")
    con.close()
    with csv.open("rb") as stream:
        subprocess.run(
            ["docker", "compose", "exec", "-T", "api", "python", "-c", LOADER, rev],
            stdin=stream,
            check=True,
        )
    publish_archive(target, rev)
    prev.write_text(
        json.dumps(
            dict(
                revision=rev,
                coverage=stats,
                updated=datetime.datetime.now().isoformat(),
            )
        )
    )
    csv.unlink()
    print("committed", rev, flush=True)


LOADER = """
from afq import jobs
import sys
with jobs.connect() as db:
    db.execute('CREATE TEMP TABLE staging(symbol text,day text,venue text,price bigint) ON COMMIT DROP')
    with db.cursor().copy('COPY staging FROM STDIN WITH (FORMAT CSV)') as cp:
        while block:=sys.stdin.buffer.read(1048576):
            cp.write(block)
    print('staged',db.execute('select count(*) n from staging').fetchone(),flush=True)
    n=db.execute('''INSERT INTO ws_prices(market,symbol,day,exchange,price,lot,asset,source)
        SELECT 'CN',symbol,day,venue,price,100,'股票',%s FROM staging
        ON CONFLICT(market,symbol,day) DO NOTHING''',((sys.argv[2] if len(sys.argv)>2 else 'ellendan/a-share-prices')+'@'+sys.argv[1][:12],)).rowcount
    print('added',n,flush=True)
    invalid=db.execute('''SELECT count(*) n FROM staging s LEFT JOIN ws_prices w
        ON w.market='CN' AND s.day=w.day AND s.symbol=w.symbol
        WHERE w.price IS DISTINCT FROM s.price OR s.venue<>w.exchange''').fetchone()['n']
    if invalid: raise ValueError(f'{invalid} price or exchange conflicts, rolled back')
"""


def main():
    os.chdir(Path(__file__).resolve().parents[1])

    p = Path(".dev/cn-data")
    repo = "ellendan/a-share-prices"
    p.mkdir(parents=True, exist_ok=True)
    api = "https://huggingface.co/api/datasets/" + repo
    rev = requests.get(api + "/revision/refs%2Fconvert%2Fparquet", timeout=20).json()[
        "sha"
    ]
    files = requests.get(api + "/tree/" + rev + "/main_data/train", timeout=20).json()
    readme = requests.get(
        "https://huggingface.co/datasets/" + repo + "/raw/main/README.md", timeout=20
    )
    readme.raise_for_status()
    if "license: mit" not in readme.text.split("---")[1] or not re.fullmatch(
        "[0-9a-f]{40}", rev
    ):
        raise ValueError("review dataset terms")
    (p / (rev + "-README.md")).write_bytes(readme.content)
    if not files or not all(
        re.fullmatch(r"main_data/train/[0-9]+[.]parquet", r["path"])
        and re.fullmatch("[0-9a-f]{64}", r["lfs"]["oid"])
        for r in files
    ):
        raise ValueError("unexpected file list")

    with cf.ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda row: get(row, p, repo, rev), files))
    (p / (rev + "-manifest.json")).write_text(
        json.dumps(dict(repo=repo, revision=rev, files=files))
    )

    ingest(p, rev, files)


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parents[1])
    try:
        from cn_open import run

        run()
    finally:
        main()
