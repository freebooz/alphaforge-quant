"""Point-in-time coverage diagnostics. No price output, imputation or grants."""
from functools import lru_cache
from pathlib import Path
import re
import threading

import pandas as pd

from . import center, data, history, jobs, lake


def member_gaps(con):
    """Compare only observed membership windows, never project today's constituents back."""
    duplicates = con.execute("""
        SELECT count(*) FROM (
            SELECT ticker, date FROM panel JOIN wanted USING(date)
            GROUP BY ticker,date HAVING count(*)>1
        )
    """).fetchone()[0]
    if duplicates:
        raise ValueError("历史成分存在重复证券交易日")
    con.execute("""
        CREATE TEMP VIEW expected AS
        SELECT w.date, m.ticker FROM wanted w JOIN membership m
        ON w.date>=m.start AND (m."end" IS NULL OR w.date<m."end")
    """)
    if con.execute("""
        SELECT 1 FROM expected GROUP BY date,ticker HAVING count(*)>1 LIMIT 1
    """).fetchone():
        raise ValueError("历史成分区间重叠")
    if con.execute("""
        SELECT 1 FROM expected e FULL JOIN (SELECT ticker,date FROM panel JOIN wanted USING(date)) p
        USING(ticker,date) WHERE e.ticker IS NULL LIMIT 1
    """).fetchone():
        raise ValueError("发现成分区间外记录")
    result = con.execute("""
        SELECT e.ticker, CAST(e.date AS DATE),
        CASE WHEN p.ticker IS NULL THEN '缺少记录'
             WHEN p.halt_reason IS NOT NULL THEN '停牌或无交易待核'
             WHEN p.source='carried-patch' THEN '沿用价格不可用'
             WHEN p.actual_price IS NOT TRUE THEN '价格待核'
             WHEN NOT (p.open>0 AND p.high>=greatest(p.open,p.close) AND
                 p.low>0 AND p.low<=least(p.open,p.close) AND isfinite(p.open)
                 AND isfinite(p.high) AND isfinite(p.low)) IS TRUE THEN '开高低异常'
             WHEN NOT (p.volume>0 AND isfinite(p.volume)) IS TRUE THEN '成交量异常'
             ELSE '量价不完整' END
        FROM expected e LEFT JOIN panel p USING(ticker,date)
        WHERE (p.actual_price AND p.valid_bar) IS NOT TRUE
        ORDER BY e.date DESC,e.ticker
    """).fetchall()
    return [dict(symbol=t, day=d.isoformat(), reason=r) for t,d,r in result]


_lock = threading.Lock()


def inspect_archive(part, root=None):
    if not part or part.get("stream") != "archive":
        raise ValueError("尚未登记历史归档")
    root = Path(root or jobs.data_root())
    sid, cache = part["archive"], part["raw_cache"]
    if not re.fullmatch("[a-f0-9]{20}", sid) or not re.fullmatch(r"[\w.-]+", cache):
        raise ValueError("归档标识无效")
    folder = root / "history" / sid
    base = root / "raw" / "history"
    if (base / cache).resolve().parent != base.resolve() or folder.resolve().parent != (root / "history").resolve():
        raise ValueError("归档目录无效")
    manifest = data.load(folder / "manifest.json")
    if manifest["snapshot"] != sid or manifest["raw_cache"] != cache:
        raise ValueError("归档与成分快照版本不一致")
    files = (base/cache/"membership_intervals.parquet", folder/"members.parquet", folder/"coverage-by-date.csv")
    hashes = (part["source_files"][files[0].name], *(manifest["checksums"][f.name] for f in files[1:]))
    if any(p.is_symlink() for p in files):
        raise ValueError("数据文件路径无效")
    signature = tuple((p.stat().st_size,p.stat().st_mtime_ns) for p in files)
    with _lock:
        return _scan(files, hashes, signature, sid, str(center.dates()[1]))


@lru_cache(maxsize=2)
def _scan(files, hashes, signature, sid, today):
    for path, digest in zip(files, hashes, strict=True):
        if history.checksum(path) != digest:
            raise ValueError("历史文件校验失败")
    start = pd.Timestamp(today) - pd.DateOffset(years=10)
    calendar = data.sessions(start, pd.Timestamp(today)-pd.Timedelta(days=1)).index
    counts = pd.read_csv(files[2],parse_dates=["date"]).set_index("date").reindex(calendar)
    unknown = counts.index[counts.expected.isna()]
    known = counts.drop(index=unknown)
    if known.empty or known[["ohlcv","records","observed"]].isna().any().any():
        raise ValueError("覆盖统计缺失")
    with lake.engine() as con:
        con.from_parquet(str(files[0])).create_view("membership")
        con.from_parquet(str(files[1])).create_view("panel")
        con.register("wanted", pd.DataFrame({"date":known.index}))
        gaps = member_gaps(con)
        totals = dict(con.execute("SELECT date,count(*) FROM expected GROUP BY date").fetchall())
        totals = {pd.Timestamp(d):n for d,n in totals.items()}
        if any(totals.get(d) != n for d,n in known.expected.items()):
            raise ValueError("逐日成分数量与归档不一致")
    from collections import Counter
    by_day = Counter(r["day"] for r in gaps)
    if any(by_day[str(d.date())] != n for d,n in (known.expected-known.ohlcv).items()):
        raise ValueError("逐日缺口与归档不一致")
    if signature != tuple((p.stat().st_size,p.stat().st_mtime_ns) for p in files):
        raise ValueError("扫描期间归档发生变化")
    return dict(snapshot=sid, start=str(calendar[0].date()), due=str(calendar[-1].date()),
                missing_dates=unknown.strftime("%Y-%m-%d").tolist(), expected=int(known.expected.sum()),
                complete=int(known.ohlcv.sum()), gaps=gaps)


def page(report, symbol="", offset=0, size=25):
    rows = [r for r in report["gaps"] if not symbol or r["symbol"] == symbol.strip().upper()]
    return dict(**{k:v for k,v in report.items() if k!="gaps"}, total=len(rows),
                items=rows[offset:offset+size])
