"""Supplement sparse index history at the provider's actual observation dates."""

import csv, json, re, sys, time
import pandas as pd
import cn_open as base
from cn_index_archive import send_missing


def collect(backfill=False):
    import baostock as bs

    base.calendar()
    path = base.root / "weekly"
    path.mkdir(exist_ok=True)
    dates = pd.date_range(
        "2026-10-01" if backfill else pd.Timestamp(base.latest) - pd.Timedelta(days=21),
        base.latest,
        freq="W-MON",
    )
    jobs = [
        (idx, size, fn, d)
        for d in reversed(dates)
        for idx, size, fn in [
            ("000016", 50, bs.query_sz50_stocks),
            ("000300", 300, bs.query_hs300_stocks),
            ("000905", 500, bs.query_zz500_stocks),
        ]
    ]
    if backfill:
        jobs.extend(
            ("000016", 50, bs.query_sz50_stocks, d)
            for d in reversed(
                pd.date_range("2015-01-01", "2026-09-30", freq="WOM-4MON")
            )
        )
    if bs.login().error_code != "0":
        raise ValueError("weekly source unavailable")
    try:
        for idx, size, query, day in jobs:
            name = path / f"{idx}-{day.date()}.csv"
            if name.is_file():
                continue
            time.sleep(0.35)
            result = query(date=str(day.date()))
            if result.error_code != "0":
                raise ValueError(result.error_msg)
            data = result.get_data()
            if data.empty:
                continue
            if (
                len(data) != size
                or data.updateDate.nunique() != 1
                or not data.code.str.fullmatch(r"(sh|sz)\.\d{6}").all()
                or data.code.str[3:].nunique() != size
            ):
                print("incomplete", idx, day, len(data), flush=True)
                continue
            stamp = str(data.updateDate.iloc[0])
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp) or stamp > str(day.date()):
                continue
            target = path / f"{idx}-{stamp}.csv"
            with target.with_suffix(".tmp").open("w", newline="", encoding="utf8") as f:
                csv.writer(f).writerows(
                    (
                        "index",
                        s[3:],
                        stamp,
                        idx,
                        json.dumps(dict(name=n, frequency="weekly")),
                        "baostock",
                    )
                    for s, n in zip(data.code, data.code_name)
                )
            target.with_suffix(".tmp").replace(target)
            print(idx, stamp, size, flush=True)
    finally:
        bs.logout()


def ingest():
    dest = base.root / "weekly.csv"
    files = sorted((base.root / "weekly").glob("*.csv"))
    if not files:
        raise ValueError("weekly snapshot missing")
    with dest.open("wb") as out:
        for path in files:
            out.write(path.read_bytes())
    send_missing(dest)


def refresh():
    collect()
    ingest()


if __name__ == "__main__":
    collect("--backfill" in sys.argv)
    ingest()
