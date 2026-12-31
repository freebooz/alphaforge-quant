"""Immutable market-day research partitions. No price fabrication or account writes."""

from __future__ import annotations

import csv
import io
import json
import re
import math
from datetime import date

import exchange_calendars as xc
from .cn_calendar import get_calendar
import pandas as pd

from . import jobs
from .data import atomic, digest, utc

MARKETS = {"XHKG": ("XHKG", "HKD"), "XNYS": ("XNYS", "USD"), "XSHG": ("XSHG", "CNY"), "XSHE": ("XSHG", "CNY")}
FIELDS = {
    "symbol",
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "member",
    "status",
    "available_at",
}
NUMBERS = ("open", "high", "low", "close", "volume")


def normalize(market, day, raw, received):
    if market not in MARKETS or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError("市场或交易日期无效")
    d = date.fromisoformat(day)
    calendar = get_calendar(MARKETS[market][0])
    if not calendar.is_session(d):
        raise ValueError("非交易日或缺少该年度的日历")
    close = calendar.session_close(d)
    # A fixed schema prevents loss of leading zeroes and accidental use of adjusted data.
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
        header = next(reader, [])
        if (
            len(header) != len(FIELDS)
            or set(header) != FIELDS
            or any(len(row) != len(header) for row in reader)
        ):
            raise ValueError("分区列名不全、重复或数据列数不符")
    except (UnicodeError, csv.Error) as exc:
        raise ValueError("需要格式完整的 UTF-8 CSV") from exc
    data = pd.read_csv(
        io.BytesIO(raw),
        dtype=str,
        keep_default_na=False,
        encoding="utf-8-sig",
        index_col=False,
    )
    if set(data.columns) != FIELDS or not len(data) or not data.date.eq(day).all():
        raise ValueError("请核对日线字段与分区日期")
    pattern = r"[A-Z][A-Z0-9.-]{0,11}" if market == "XNYS" else (r"[0-9]{5}" if market == "XHKG" else r"[0-9]{6}")
    if not data.symbol.str.fullmatch(pattern).all() or data.symbol.duplicated().any():
        raise ValueError("证券代码错误或当日重复")
    if (
        not data.member.isin(("0", "1")).all()
        or not data.status.isin(("open", "halt", "delisted", "prelisting")).all()
    ):
        raise ValueError("成分标志或交易状态错误")
    if not data.available_at.str.contains(r"(?:Z|[+-]\d\d:\d\d)$").all():
        raise ValueError("数据可见时间必须带时区")
    times = pd.to_datetime(data.available_at, utc=True, format="mixed")
    if (
        times.isna().any()
        or times.min() < close
        or times.max() > pd.Timestamp(received)
    ):
        raise ValueError("可见时间早于收盘或晚于接收时刻")
    data["available_at"] = times
    data["member"] = data.member.eq("1")
    trading = data.status.eq("open")
    if (data.member & data.status.isin(("delisted", "prelisting"))).any():
        raise ValueError("上市前或退市后不能是有效成分")
    if data.loc[~trading, list(NUMBERS)].ne("").any().any():
        raise ValueError("非交易行禁止填充量价")
    for field in NUMBERS:
        data[field] = pd.to_numeric(data[field].replace("", None), errors="raise")
        if not data.loc[trading, field].map(lambda x: math.isfinite(x) and x > 0).all():
            raise ValueError("交易日线的量价必须为正有限数")
    t = data.loc[trading]
    if (
        (t.high < t[["open", "low", "close"]].max(axis=1))
        | (t.low > t[["open", "high", "close"]].min(axis=1))
    ).any():
        raise ValueError("价格上下界错误")
    data["eligible"] = trading & data.member
    return data.sort_values("symbol").reset_index(drop=True)


def publish(market, day, source, raw, expected, previous=None):
    if (
        not re.fullmatch(r"[\w.·()-]{2,64}", source)
        or not 1 <= len(raw) <= 8 * 1024 * 1024
    ):
        raise ValueError("来源或内容无效")
    if not expected or len(expected) != len(set(expected)):
        raise ValueError("必须提供唯一的预期证券清单")
    received = utc()
    frame = normalize(market, day, raw, received)
    if set(frame.symbol) != set(expected):
        raise ValueError("应到与实到证券集合不一致")
    stream = f"{market}:D1:{source}"
    sha = digest(raw)
    sid = digest(json.dumps([stream, day, sha]).encode())[:24]
    folder = jobs.data_root() / "market-data" / sid
    buf = io.BytesIO()
    frame.to_parquet(buf, index=False)
    body = buf.getvalue()
    with jobs.connect() as db:
        prior = jobs.sql(
            db,
            "SELECT * FROM market_partitions WHERE stream_id=? AND day=? ORDER BY revision DESC LIMIT 1",
            (stream, day),
        ).fetchone()
        if prior and prior["digest"] == sha:
            return inspect(prior["snapshot"])["manifest"]
        if (prior["snapshot"] if prior else None) != previous:
            raise ValueError("修订需要引用准确的上一快照")
        revision = prior["revision"] + 1 if prior else 1
        manifest = dict(
            snapshot=sid,
            parent=previous,
            revision=revision,
            stream=stream,
            market=market,
            day=day,
            source=source,
            received=received,
            sha256=sha,
            parquet_sha256=digest(body),
            rows=len(frame),
            members=int(frame.member.sum()),
            tradable=int(frame.status.eq("open").sum()),
            eligible=int(frame.eligible.sum()),
            calendar=MARKETS[market][0],
            calendar_version=xc.__version__,
            currency=MARKETS[market][1],
            latest_available=frame.available_at.max().isoformat(),
            purpose="research",
            forward_eligible=False,
        )
        if not jobs.sql(
            db,
            """INSERT INTO market_partitions VALUES(?,?,?,?,?,?)
                    ON CONFLICT DO NOTHING""",
            (stream, day, revision, sha, sid, json.dumps(manifest, sort_keys=True)),
        ).rowcount:
            concurrent = jobs.sql(
                db,
                "SELECT manifest FROM market_partitions WHERE stream_id=? AND day=? AND revision=? AND digest=?",
                (stream, day, revision, sha),
            ).fetchone()
            if concurrent:
                return json.loads(concurrent["manifest"])
            raise ValueError("版本冲突或重复恢复旧数据")
        atomic(folder / "raw.csv", raw)
        atomic(folder / "bars.parquet", body)
        jobs.audit(db, stream, "partition", sid)
    return manifest


def inspect(snapshot):
    with jobs.connect() as db:
        row = jobs.sql(
            db, "SELECT * FROM market_partitions WHERE snapshot=?", (snapshot,)
        ).fetchone()
    if not row or not re.fullmatch("[a-f0-9]{24}", snapshot):
        raise ValueError("未登记的分区")
    meta = json.loads(row["manifest"])
    if any(
        meta[k] != row[f]
        for k, f in (
            ("snapshot", "snapshot"),
            ("stream", "stream_id"),
            ("revision", "revision"),
            ("sha256", "digest"),
            ("day", "day"),
        )
    ):
        raise ValueError("分区登记与清单不一致")
    folder = jobs.data_root() / "market-data" / snapshot
    body = (folder / "bars.parquet").read_bytes()
    if (
        digest(body) != meta["parquet_sha256"]
        or digest((folder / "raw.csv").read_bytes()) != row["digest"]
    ):
        raise ValueError("行情分区校验失败")
    frame = pd.read_parquet(io.BytesIO(body))
    return dict(
        manifest=meta,
        rows=json.loads(frame.to_json(orient="records", date_format="iso")),
    )


def catalog():
    with jobs.connect() as db:
        rows = jobs.sql(
            db,
            "SELECT manifest FROM market_partitions ORDER BY day DESC,revision DESC LIMIT 100",
        ).fetchall()
    return dict(
        markets=list(MARKETS), partitions=[json.loads(r["manifest"]) for r in rows]
    )


def coverage(market, source, start, end, as_of=None):
    """Use the latest revision actually received by the cutoff for each closed session."""
    if market not in MARKETS or not re.fullmatch(r"[\w.·()-]{2,64}", source):
        raise ValueError("无效的市场或来源")
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    cutoff = pd.Timestamp(as_of or utc())
    if (
        cutoff.tz is None
        or not 0 <= (b - a).days <= 366
        or cutoff > pd.Timestamp(utc())
    ):
        raise ValueError("截止时刻须带时区且不能在未来，区间最长 366 天")
    cal = get_calendar(MARKETS[market][0])
    expected = [
        str(s.date())
        for s in cal.sessions_in_range(a, b)
        if cal.session_close(s) <= cutoff
    ]
    stream = f"{market}:D1:{source}"
    with jobs.connect() as db:
        rows = jobs.sql(
            db,
            """SELECT manifest FROM market_partitions
            WHERE stream_id=? AND day BETWEEN ? AND ? ORDER BY day,revision DESC""",
            (stream, a.isoformat(), b.isoformat()),
        ).fetchall()
    chosen = {}
    for row in rows:
        meta = json.loads(row["manifest"])
        if meta["day"] in expected and pd.Timestamp(meta["received"]) <= cutoff:
            chosen.setdefault(meta["day"], meta)
    missing = [d for d in expected if d not in chosen]
    return dict(
        stream=stream,
        cutoff=cutoff.isoformat(),
        expected=len(expected),
        received=len(chosen),
        missing=missing,
        eligible=sum(v["eligible"] for v in chosen.values()),
        revisions={d: v["snapshot"] for d, v in chosen.items()},
        basis="received_at",
    )


def archive_days(snapshot, start, end):
    """Materialize a bounded, repeatable XNYS view of an existing PIT archive."""
    from .data import reopen

    bars, meta = reopen(jobs.data_root(), snapshot)
    if not meta.get("point_in_time") or not any(
        "archive" in x for x in meta["files"].values()
    ):
        raise ValueError("只接收已校验并包含成分记录的归档快照")
    if (
        not meta["start"] <= start <= end <= meta["end"]
        or not 0 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 366
    ):
        raise ValueError("请选择快照覆盖范围内最多 366 天")
    source = "AFQ-" + snapshot
    for d, frame in bars.loc[bars.date.between(start, end)].groupby("date"):
        selected = frame.loc[
            frame.symbol != "SPY",
            ["date", "symbol", *NUMBERS, "member", "available_at"],
        ].copy()
        selected["member"] = selected.member.astype(int)
        selected["status"] = "open"
        payload = (
            selected.sort_values("symbol")
            .to_csv(index=False, lineterminator="\n", float_format="%.12g")
            .encode("utf8")
        )
        publish(
            "XNYS",
            str(d.date()),
            source,
            payload,
            [s for s in meta["symbols"] if s != "SPY"],
        )
    return coverage("XNYS", source, start, end)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="将已校验的历史快照投影为分区。只作研究，排除基准 SPY。"
    )
    parser.add_argument("snapshot")
    parser.add_argument("start")
    parser.add_argument("end")
    args = parser.parse_args()
    print(
        json.dumps(
            archive_days(args.snapshot, args.start, args.end), ensure_ascii=False
        )
    )
