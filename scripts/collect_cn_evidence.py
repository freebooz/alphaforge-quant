"""Collect immutable raw research evidence from the serial BaoStock client."""

import argparse
import datetime as dt
import json
from pathlib import Path
import socket
import time

import baostock as bs

AXIS = "510300 600036 600028 600104 600660 600111 600031 600585 600519 000776".split()
AXIS += "600066 600600 600436 600011 600153 600023 600008 000423 000686 600809".split()
START = "2016-01-04"
END = "2026-09-30"


def store(path, query, *args, **kwargs):
    if path.exists():
        return
    time.sleep(0.4)
    result = query(*args, **kwargs)
    records = []
    while result.error_code == "0" and result.next():
        records.append(dict(zip(result.fields, result.get_row_data(), strict=True)))
    if result.error_code != "0":
        raise RuntimeError(result.error_code + " " + result.error_msg)
    body = dict(
        method=query.__name__,
        args=args,
        kwargs=kwargs,
        rows=records,
        received=dt.datetime.now(dt.timezone.utc).isoformat(),
    )
    temp = path.with_suffix(".part")
    temp.write_text(json.dumps(body, sort_keys=True), encoding="utf8")
    temp.replace(path)
    print(path.name, len(records), flush=True)


def collect(root):
    root.mkdir(parents=True, exist_ok=True)
    socket.setdefaulttimeout(20)
    if bs.login().error_code != "0":
        raise RuntimeError("BaoStock 登录失败")
    try:
        for symbol in AXIS:
            code = ("sz." if symbol.startswith("0") else "sh.") + symbol
            store(
                root / (symbol + "-bars.json"),
                bs.query_history_k_data_plus,
                code,
                "date,code,open,high,low,close,volume,tradestatus,adjustflag",
                start_date=START,
                end_date=END,
                frequency="d",
                adjustflag="3",
            )
            store(
                root / (symbol + "-adjust.json"),
                bs.query_adjust_factor,
                code,
                START,
                END,
            )
            store(
                root / (symbol + "-prior.json"),
                bs.query_adjust_factor,
                code,
                "2005-01-01",
                "2016-01-03",
            )
            for year in range(2016, 2027):
                store(
                    root / f"{symbol}-{year}.json",
                    bs.query_dividend_data,
                    code,
                    str(year),
                    "operate",
                )
    finally:
        bs.logout()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(".dev/formal-input/CN"))
    collect(parser.parse_args().output)
