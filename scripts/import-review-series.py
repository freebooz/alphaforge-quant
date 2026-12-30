"""Offline, create-only import from two reviewed V4 PostgreSQL COPY exports.

Run in the project image with the recovery directory mounted read-only.
Neither PostgreSQL nor any broker is contacted. Do not import the ledger.
"""
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo
import math
import os
import struct
import sys

from afq import data, equity_archive, history


def records(raw, width):
    # Only support the two fixed V4 layouts. COPY signature, no flags or extension.
    if not raw.startswith(b"PGCOPY\n\xff\r\n\0" + bytes(8)):
        raise ValueError("不支持的备份头")
    pos = 19
    while pos < len(raw):
        size = struct.unpack_from("!h", raw, pos)[0]
        pos += 2
        if size == -1 and pos == len(raw):
            return
        if size != width:
            raise ValueError("记录字段不符")
        fields = []
        for _ in range(width):
            n = struct.unpack_from("!i", raw, pos)[0]
            pos += 4
            if n < -1 or n > len(raw) - pos:
                raise ValueError("记录长度不符")
            fields.append(raw[pos:pos+n] if n >= 0 else None)
            pos += max(n, 0)
        yield fields
    raise ValueError("缺少备份结束标志")


def read(source):
    meta = data.load(source / "manifest.json")
    if source.name != meta["id"]:
        raise ValueError("备份版本不符")
    groups = defaultdict(dict)
    sources = {}
    for name, width in (("dc_cn_bars", 16), ("dc_minute_bars", 12)):
        filename = name + ".bin"
        sources[filename] = meta["db"][filename]
        raw = equity_archive.checked(source / filename, sources[filename])
        count = 0
        for row in records(raw, width):
            if width == 16:
                code, freq, basis, feed, stamp, _ = (x.decode() for x in row[:6])
                key = ("CN", code, freq, basis, feed)
                fmt = "%Y-%m-%d" if freq == "1d" else "%Y-%m-%d %H:%M"
                datetime.strptime(stamp, fmt)
                offset = 6
            else:
                market, feed, code = (x.decode() for x in row[:3])
                if market != "US" or feed != "trial":
                    raise ValueError("只允许恢复美股历史试用样本")
                key = (market, code, "1m", "vendor", feed)
                ts = struct.unpack("!q", row[3])[0]
                local = datetime.fromtimestamp(ts, ZoneInfo("America/New_York"))
                if ts % 60 or local.date().isoformat() != row[4].decode():
                    raise ValueError("分钟线日期不符")
                stamp = local.strftime("%Y-%m-%d %H:%M")
                offset = 5
            prices = [struct.unpack("!d", x)[0] for x in row[offset:offset+4]]
            vol = struct.unpack("!q", row[offset+4])[0]
            op, hi, lo, close = prices
            if not (all(math.isfinite(p) for p in prices) and 0 < lo <= op <= hi
                    and lo <= close <= hi and vol >= 0 and stamp not in groups[key]):
                raise ValueError("量价越界或时间重复")
            groups[key][stamp] = [stamp, *prices, vol]
            count += 1
        if count != meta["counts"][name]:
            raise ValueError("记录数不符")
    result = []
    for key, rows in sorted(groups.items()):
        market, symbol, freq, basis, feed = key
        times = sorted(rows, reverse=True)
        result.append(dict(market=market, symbol=symbol, freq=freq, basis=basis, feed=feed,
                           first=times[-1], last=times[0], count=len(times),
                           bars=[rows[t] for t in times]))
    return dict(version=meta["id"], sources=sources, series=result)


def publish(source, root):
    target = root / "browse-samples"
    if target.exists():
        raise FileExistsError("已有历史样本库")
    detail = read(source)
    with TemporaryDirectory(dir=root) as tmp:
        out = Path(tmp) / "release"
        data.save(out / "series.json", detail)
        sha = history.checksum(out / "series.json")
        data.save(out / "receipt.json", dict(sha256=sha, version=detail["version"]))
        out.rename(target)
    print("series", len(detail["series"]), "rows", sum(s["count"] for s in detail["series"]))


if __name__ == "__main__":
    publish(Path(sys.argv[1]), Path(os.environ["AFQ_DATA_DIR"]))
