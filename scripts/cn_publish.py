"""Publish verified research inputs without overwriting existing data."""

from pathlib import Path
import json
import csv
import cn_open as m


def batch(folder):
    for year in sorted({f.name[:4] for f in (m.root / folder).glob("*.csv")}):
        target = m.root / f"{folder}-{year}.csv"
        with target.open("w", encoding="utf8", newline="") as out:
            w = csv.writer(out)
            for f in sorted((m.root / folder).glob(year + "*.csv")):
                with f.open(encoding="utf8") as stream:
                    for row in csv.reader(stream):
                        if len(row) != 6 or not json.loads(row[4]) or row[2] < row[3]:
                            raise ValueError(f)
                        w.writerow(row)
        print(target, flush=True)
        m.send(target.name, m.REF_LOAD, m.sha(target))


def sidecars():
    meta = json.loads((m.root / "source.json").read_text())
    for file in ("valuation", "index_daily", "dividends"):
        item = next(
            r for r in meta["files"] if r["path"] == "base/" + file + ".parquet"
        )
        key = item["lfs"]["oid"]
        source = m.root / (key + ".parquet")
        if not source.exists() or m.sha(source) != key:
            raise ValueError(file)
        m.publish_archive(source, key, file)


if __name__ == "__main__":
    sidecars()
    batch("statements")
    batch("capital")


def build():
    import sys
    import pandas as pd

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from afq.cn_accounts import derive

    def read(paths):
        return pd.concat(
            [
                pd.read_csv(
                    f,
                    header=None,
                    names=["kind", "symbol", "pub", "stat", "payload", "source"],
                    dtype=str,
                )
                for f in paths
            ],
            ignore_index=True,
        )

    def expand(df):
        return pd.concat(
            [
                df[["symbol", "pub", "stat"]].reset_index(drop=True),
                pd.DataFrame([json.loads(v) for v in df.payload]),
            ],
            axis=1,
        )

    cap = expand(read(sorted((m.root / "capital").glob("*True.csv"))))
    cap = cap.loc[cap.SHARES > 0].sort_values(["symbol", "pub", "stat"])
    cap["stat"] = pd.to_datetime(cap.stat)
    cap = cap[cap.stat.ge(cap.groupby("symbol").stat.cummax())].drop_duplicates(
        ["symbol", "pub"], keep="last"
    )
    cap.to_parquet(m.root / "capital.parquet", index=False)
    dfs = []
    raw = read(
        list((m.root / "statements").glob("*.csv"))
        + list((m.root / "capital").glob("*False.csv"))
    )
    for _, group in raw.groupby("source"):
        frame = expand(group)
        dfs.append(frame.set_index(["symbol", "stat"]))
    visibility = pd.concat([x.pop("pub") for x in dfs], axis=1).fillna("").max(axis=1)
    raw = pd.concat(dfs, axis=1).assign(pub=visibility).reset_index()
    raw["CURRENT_RATIO"] = raw.CURRENT_RATIO / 100
    raw.rename(
        columns=dict(
            TOTAL_CURRENT_ASSETS="CURRENT_ASSETS",
            TOTAL_CURRENT_LIAB="CURRENT_LIABILITIES",
            DEFER_TAX_ASSET="DEFERRED_TAX",
            LONG_RECE="LONG_RECEIVABLE",
            STAFF_SALARY_PAYABLE="SALARY_PAYABLE",
            DEDUCT_PARENT_NETPROFIT="DEDUCTED_PROFIT",
        ),
        inplace=True,
    )
    if "FE_INTEREST_EXPENSE" in raw:
        raw["INTEREST_EXPENSE"] = raw.FE_INTEREST_EXPENSE.fillna(raw.INTEREST_EXPENSE)
    if "FA_IR_DEPR" in raw:
        raw["EBITDA"] = (
            raw.TOTAL_PROFIT + raw.INTEREST_EXPENSE + raw.FA_IR_DEPR + raw.IA_AMORTIZE
        )
    raw["stat"] = pd.to_datetime(raw.stat)
    cap["pub"] = pd.to_datetime(cap.pub)
    joined = pd.merge_asof(
        raw.sort_values("stat"),
        cap[["pub", "symbol", "SHARES"]]
        .rename(columns={"pub": "capital_day"})
        .sort_values("capital_day"),
        left_on="stat",
        right_on="capital_day",
        by="symbol",
    )
    out = derive(joined)
    print(
        "computed",
        len(out),
        "available",
        out.notna().any().sum() - 3,
        "empty",
        out.columns[out.isna().all()].tolist(),
        flush=True,
    )
    out["period"] = out.period.astype(str)
    out.to_parquet(m.root / "accounting.parquet", index=False)


def update_indexes():
    from cn_session import fetch
    import pandas as pd

    m.calendar()
    original = m.root / "benchmark.parquet"
    target = m.root / "benchmark-extended.parquet"
    base = pd.read_parquet(target if target.exists() else original)
    additions = []
    for code in ["000001", "000300"]:
        rows = fetch(
            "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
            dict(symbol="sh" + code, scale=240, ma="no", datalen=60),
        )
        data = pd.DataFrame(rows).rename(columns={"day": "date"})
        data["date"] = pd.to_datetime(data.date)
        for field in ("open", "close", "high", "low", "volume"):
            data[field] = pd.to_numeric(data[field])
        data["index_code"] = code
        prior = base[base.index_code == code]
        overlap = prior.merge(data, on="date")
        if (
            overlap.empty
            or (overlap.close_x - overlap.close_y).abs().max() > 0.001
            or (overlap.volume_x / overlap.volume_y - 1).abs().max() > 0.001
        ):
            raise ValueError("Index cross-check failed " + code)
        valid = (
            (data.low > 0)
            & (data.low <= data[["open", "close"]].min(axis=1))
            & (data.high >= data[["open", "close"]].max(axis=1))
            & (data.volume > 0)
        )
        if not valid.all() or data.date.duplicated().any():
            raise ValueError(code)
        additions.append(
            data[(data.date > prior.date.max()) & (data.date <= pd.Timestamp(m.latest))]
        )
    merged = pd.concat([base, *additions], ignore_index=True)
    merged.to_parquet(target, index=False)
    print("index updates", len(merged) - len(base), flush=True)
    return target


def publish_build():
    build()
    if (
        m.sha(m.root / "benchmark.parquet")
        != "caa400e751f12df2df24a2e4c1d6e4ca514d23a8d3f08c269b8e56193ebc0c61"
    ):
        raise ValueError("benchmark checksum")
    m.publish_archive(update_indexes(), "current", "benchmark")
    daily = m.root / "daily.parquet"
    meta = json.loads((m.root / "source.json").read_text())
    if m.sha(daily) != next(
        f["lfs"]["oid"] for f in meta["files"] if f["path"] == "base/daily.parquet"
    ):
        raise ValueError("daily checksum")
    with m.duckdb.connect(config={"threads": 3}) as db:
        db.execute(
            "copy (select stock_code as symbol,date::date as day,round(close,2) as close,amount as turnover from read_parquet(?) where amount>0 and isfinite(amount) and close>0) to '"
            + (m.root / "amount.parquet").as_posix()
            + "' (format parquet,compression zstd)",
            [str(daily)],
        )
    for part in ("capital", "accounting", "amount", "industry"):
        m.publish_archive(m.root / (part + ".parquet"), "current", part)
