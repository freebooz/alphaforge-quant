"""Bounded A-share connectivity checks. Never publish observations as executable quotes."""
import argparse
from datetime import datetime
import math
from pathlib import Path
import time
from zoneinfo import ZoneInfo

import pandas as pd
import requests

SH = ZoneInfo("Asia/Shanghai")
SYMBOLS = ("sh600519", "sz000001", "bj920001")
ROOT = Path(".dev/cn-open/intraday")


def quotes(text, now):
    for line in text.splitlines():
        fields = line.split("~")
        code = fields[0][2:10]
        if code not in SYMBOLS or len(fields) <= 30 or fields[2] != code[2:]:
            continue
        stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S").replace(tzinfo=SH)
        lag = (now - stamp).total_seconds()
        value = float(fields[3])
        if math.isfinite(value) and value > 0:
            clock = stamp.strftime("%H%M")
            session = "0930" <= clock <= "1130" or "1300" <= clock <= "1500"
            yield dict(symbol=code, stamp=stamp, received=now, price=value,
                       age_seconds=lag, fresh=session and 0 <= lag <= 60)


def minutes(rows, code, now):
    df = pd.DataFrame(rows).rename(columns={"day": "stamp"})
    df["stamp"] = pd.to_datetime(df.stamp).dt.tz_localize(SH)
    df["symbol"] = code
    keys = ["open", "high", "low", "close", "volume", "amount"]
    df[keys] = df[keys].astype(float)
    t = df.stamp.dt.hour * 60 + df.stamp.dt.minute
    ok = (df.stamp < now.replace(second=0, microsecond=0)) & ~df.stamp.duplicated(False)
    ok &= (df.stamp.dt.second == 0) & (df.stamp.dt.day_of_week < 5)
    ok &= t.between(571, 690) | t.between(781, 900)
    ok &= (df[keys] > 0).all(axis=1) & (df[keys] < float("inf")).all(axis=1)
    ok &= df.low.le(df[["open", "close"]].min(axis=1)) & df.high.ge(df[["open", "close"]].max(axis=1))
    return df.loc[ok, ["symbol", "stamp", *keys]].sort_values("stamp")


def run(samples):
    folder = ROOT / datetime.now(SH).strftime("%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True)
    print(folder, flush=True)
    errors = []
    with requests.Session() as client:
        for i in range(samples):
            if i:
                time.sleep(10)
            try:
                r = client.get("https://qt.gtimg.cn/q=" + ",".join(SYMBOLS), timeout=8)
                r.raise_for_status()
                batch = list(quotes(r.content.decode("gb18030"), datetime.now(SH)))
                if {v["symbol"] for v in batch} != set(SYMBOLS):
                    raise ValueError("incomplete quote batch")
                pd.DataFrame(batch).to_parquet(folder / f"tencent-{i}.parquet", index=False)
            except (requests.RequestException, ValueError) as e:
                errors.append((i, str(e)))
        for code in SYMBOLS:
            try:
                r = client.get("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
                               params=dict(symbol=code, scale=1, ma="no", datalen=1023), timeout=10)
                r.raise_for_status()
                frame = minutes(r.json(), code, datetime.now(SH))
                if frame.empty:
                    raise ValueError("no valid minutes")
                frame.to_parquet(folder / f"sina-{code}.parquet", index=False)
                print(code, len(frame), frame.stamp.max())
            except (requests.RequestException, ValueError, KeyError) as e:
                errors.append((code, str(e)))
    if errors:
        raise RuntimeError(errors)
    for kind, pattern in (("quotes", "tencent-*"), ("sample", "sina-*")):
        df = pd.concat([pd.read_parquet(f) for f in sorted(folder.glob(pattern + ".parquet"))])
        df["symbol"] = df.symbol.str[2:]
        df["day"] = df.stamp.dt.strftime("%Y-%m-%d")
        for col in ("stamp", "received"):
            if col in df:
                df[col] = df[col].map(lambda t: t.isoformat())
        df.to_parquet(folder / (kind + ".parquet"), index=False)
    return folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, choices=range(1, 31), default=3)
    parser.add_argument("--publish", action="store_true", help="copy verified samples to local Docker research volume")
    args = parser.parse_args()
    folder = run(args.samples)
    if args.publish:
        from cn_daily import publish_archive, sha
        for kind in ("quotes", "sample"):
            path = folder / (kind + ".parquet")
            publish_archive(path, sha(path), "review-" + kind)
