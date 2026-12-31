"""Audit public quotes and publish a separate research-only cross-section archive."""

import json
import math

import pandas as pd
import duckdb
import cn_open as base
from cn_session import root


def prepare():
    sessions = base.calendar()
    last = base.latest
    allowed = set(sessions.day)
    stocks = json.loads((root / "symbols.json").read_text())
    close = pd.read_parquet(root / "close.parquet")
    if set(close.day) != {last}:
        raise ValueError("stale close")
    archive = root / ("close-" + last + ".parquet")
    close.to_parquet(archive, index=False)
    close = pd.concat(
        [
            pd.read_parquet(f)
            for f in root.glob("close-*.parquet")
            if f.stem[6:] <= last
        ],
        ignore_index=True,
    )
    rows = []
    for ticker in stocks:
        cache = root / (ticker + ".json")
        if not cache.exists():
            continue
        try:
            data = json.loads(cache.read_text())
        except ValueError:
            continue
        for item in data:
            if item["day"] >= last or item["day"] not in allowed:
                continue
            o, h, l, c, v = [
                float(item[k]) for k in ["open", "high", "low", "close", "volume"]
            ]
            if 0 < l <= min(o, c) <= max(o, c) <= h and v > 0 and math.isfinite(h + v):
                rows.append((ticker[2:], item["day"], o, h, l, c, v))
    history = pd.DataFrame(
        rows, columns="symbol day open high low close volume".split()
    ).drop_duplicates(["symbol", "day"], keep=False)
    print("history", history.symbol.nunique(), len(history), flush=True)
    if history.symbol.nunique() < len(stocks) * 0.95:
        raise ValueError("Incomplete K-line history")
    # Retain the bootstrap observations when the upstream rolling window moves.
    prior = root / "bootstrap.parquet"
    if prior.exists():
        history = pd.concat(
            [pd.read_parquet(prior), history], ignore_index=True
        ).drop_duplicates(["day", "symbol"], keep="first")
    history.to_parquet(prior.with_suffix(".tmp"), index=False)
    prior.with_suffix(".tmp").replace(prior)
    merged = pd.concat([history, close], ignore_index=True).drop_duplicates(
        ["day", "symbol"], keep="last"
    )
    merged["turnover"] = merged.turnover / 1000
    merged["volume"] = merged.volume / 100
    path = base.root / "research.parquet"
    with duckdb.connect(config={"threads": 3, "memory_limit": "1700MB"}) as db:
        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from afq.cn_amount_match import attach_amount

        db.register("recent", merged)
        attach_amount(db, base.root)
        daily = base.root / "daily.parquet"
        meta = json.loads((base.root / "source.json").read_text())
        if base.sha(daily) != next(
            f["lfs"]["oid"] for f in meta["files"] if f["path"] == "base/daily.parquet"
        ):
            raise ValueError("daily checksum")
        db.read_parquet(str(daily)).create_view("hf")
        db.execute(
            """create temp view validated as select stock_code as symbol, date::date::varchar as day,round(open,2) as open,round(high,2) as high,round(low,2) as low,round(close,2) as close,volume/100 as volume,amount/1000 as turnover from hf where date>='2019-01-01' and low>0 and volume>0 and amount>0 and least(open,close)>=low and greatest(open,close)<=high and isfinite(open+close+high+low+amount+volume)"""
        )
        conflicts = db.execute(
            "select count(*) from recent r join validated h using (day,symbol) where abs(h.close-r.close)>.005"
        ).fetchone()[0]
        print("conflicting closes excluded from new source", conflicts, flush=True)
        db.execute(
            f"""copy (select * from validated union all select symbol,day,open,high,low,close,volume,turnover from matched anti join validated using (day,symbol)) to '{path.as_posix()}' (format parquet, compression zstd)"""
        )
        db.read_parquet(str(path)).create_view("output")
        print(
            db.execute(
                "select day,count(*),count(distinct symbol) from output group by day order by day desc limit 5"
            ).fetchall(),
            flush=True,
        )
        print(
            db.execute(
                "select left(symbol,1),count(*) from output a join (select symbol from output where day=?) b using(symbol) where day=? group by 1",
                [last, sessions.day.iloc[-2]],
            ).fetchall(),
            flush=True,
        )
    return path


def publish():
    import cn_rollup

    prepare()
    cn_rollup.publish()


if __name__ == "__main__":
    publish()
