"""Separate observed XNYS batches from explicitly historical backfills."""

from __future__ import annotations
from .rooms import current as room_context
import io
import json
import re
import pandas as pd

from . import jobs
from .data import COLS, atomic, digest, reopen, sessions, snapshot, utc, validate

MAX_BYTES = 65536


def clock(day):
    start = pd.Timestamp(day)
    cal = sessions(start, start + pd.Timedelta(days=14))
    if cal.index[0] != start:
        raise ValueError("该日期不是交易日")
    return cal.close.iloc[0], cal.open.iloc[1], str(cal.index[1].date())


def decode(payload, day, base):
    if len(payload) > MAX_BYTES or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError("日线批次过大或日期无效")
    try:
        raw = pd.read_csv(
            io.BytesIO(payload), encoding="utf-8-sig", keep_default_na=False, dtype={"symbol": str}
        )
        columns = {"date", "symbol", *COLS, "available_at"}
        if set(raw.columns) != set(base.columns) or not columns <= set(raw.columns):
            raise ValueError("列名必须与基准快照相同，需包含带时区的 available_at")
        if not raw.date.eq(day).all() or sorted(raw.symbol) != sorted(
            base.symbol.unique()
        ):
            raise ValueError("每日必须按登记标的各提交一条行情，日期须一致")
        return validate(raw)
    except (KeyError, TypeError, OverflowError, AttributeError, UnicodeError) as exc:
        raise ValueError("无效的日线文件或字段类型") from exc


def stream(config):
    return room_context.get().exchange+":D1:" + config["source"]


def publish(payload, day, source, *, archive=None):
    """Preserve both receipts. The first verified version within each lane is immutable."""
    lane = "archive" if archive is not None else "timely"
    checksum = digest(payload)
    with jobs.connect() as db:
        # Serialize ingestion and day selection even when the API and poller race.
        jobs.sql(db, "UPDATE automation SET version=version WHERE id=1")
        reg = jobs.sql(db, "SELECT enabled,body FROM automation WHERE id=1").fetchone()
        if not reg or not reg["enabled"]:
            raise ValueError("自动运行未启用")
        config = json.loads(reg["body"])
        if not source or source != config["source"]:
            raise ValueError("行情来源与登记不一致")
        sid = stream(config)
        prior = jobs.sql(
            db,
            "SELECT sha256 FROM feed_candidates WHERE stream_id=? AND day=? AND lane=?",
            (sid, day, lane),
        ).fetchone()
        if prior:
            if prior["sha256"] != checksum:
                raise ValueError("同日同类行情内容冲突，禁止覆盖")
            return dict(day=day, lane=lane, duplicate=True)
        if day <= config["day"]:
            raise ValueError("禁止覆盖已登记交易日")
        base, _ = reopen(jobs.data_root(), config["snapshot"])
        batch = decode(payload, day, base)
        received = utc()
        if pd.Timestamp(received) < batch.available_at.max():
            raise ValueError("行情尚不可见")
        jobs.sql(
            db,
            "INSERT INTO feed_candidates VALUES(?,?,?,?,?,?,?,?)",
            (
                sid,
                day,
                lane,
                source,
                received,
                checksum,
                payload.decode("utf8"),
                json.dumps(archive, sort_keys=True) if archive is not None else None,
            ),
        )
        jobs.audit(db, "automation", "feed", f"{sid} {day} {lane} {checksum}")
    return dict(day=day, lane=lane, duplicate=False)


def choose(config, day):
    """Do not consume a backfill while a genuine before-open observation is possible."""
    close, opened, _ = clock(day)
    sid = stream(config)
    with jobs.connect() as db:
        jobs.sql(db, "UPDATE automation SET version=version WHERE id=1")
        stamp = utc()
        now = pd.Timestamp(stamp)
        if now < close + pd.Timedelta(minutes=5):
            return None
        rows = {
            r["lane"]: r
            for r in jobs.sql(
                db,
                "SELECT * FROM feed_candidates WHERE stream_id=? AND day=?",
                (sid, day),
            )
        }
        choice = jobs.sql(
            db, "SELECT * FROM feed_choices WHERE stream_id=? AND day=?", (sid, day)
        ).fetchone()
        if choice:
            row = rows.get(choice["lane"])
            if (
                not row
                or choice["sha256"] != row["sha256"]
                or choice["parent_id"] != config["snapshot"]
            ):
                raise ValueError("已冻结的行情选择与父快照不一致")
        else:
            row = rows.get("timely")
            if not row:
                if now < opened:
                    return None
                row = rows.get("archive")
            if not row:
                return None
            jobs.sql(
                db,
                "INSERT INTO feed_choices VALUES(?,?,?,?,?,?)",
                (sid, day, row["lane"], row["sha256"], config["snapshot"], stamp),
            )
            jobs.audit(
                db,
                "automation",
                "selected",
                f"{sid} {day} {row['lane']} {row['sha256']}",
            )
        if (
            digest(row["payload"].encode("utf8")) != row["sha256"]
            or row["source"] != config["source"]
        ):
            raise ValueError("当日行情证据不一致")
        return dict(row)


def inventory(config, day):
    sid = stream(config)
    with jobs.connect() as db:
        records = [
            dict(r)
            for r in jobs.sql(
                db,
                "SELECT lane,received,sha256 FROM feed_candidates WHERE stream_id=? AND day=? ORDER BY lane",
                (sid, day),
            )
        ]
        choice = jobs.sql(
            db, "SELECT lane FROM feed_choices WHERE stream_id=? AND day=?", (sid, day)
        ).fetchone()
    return dict(
        stream=sid,
        receipts=records,
        selected=choice["lane"] if choice else None,
        cutoff=clock(day)[1].isoformat(),
        awaiting_timely=bool(
            records
            and not choice
            and all(r["lane"] == "archive" for r in records)
            and pd.Timestamp(utc()) < clock(day)[1]
        ),
    )


def next_batch(config):
    _, _, day = clock(config["day"])
    root = jobs.data_root() / "inbox"
    root.mkdir(exist_ok=True)
    path = root / (day + ".csv")
    if path.is_file():
        if (
            path.is_symlink()
            or path.resolve().parent != root.resolve()
            or path.stat().st_size > MAX_BYTES
        ):
            raise ValueError("收件目录文件无效")
        publish(path.read_bytes(), day, config["source"])
    row = choose(config, day)
    if not row:
        return None
    raw = row["payload"].encode("utf-8")
    base, _ = reopen(jobs.data_root(), config["snapshot"])
    batch = decode(raw, day, base)
    feed = {
        k: row[k] for k in ("day", "received", "sha256", "source", "lane", "stream_id")
    }
    feed["parent"] = config["snapshot"]
    if row["proof"] is not None:
        feed["archive"] = json.loads(row["proof"])
    # Content-addressed inputs make a restarted append deterministic.
    target = jobs.data_root() / "daily" / feed["parent"] / (feed["sha256"] + ".parquet")
    assembled = pd.concat([base, batch], ignore_index=True)
    if not target.exists():
        atomic(target, assembled.to_parquet(index=False))
    try:
        pd.testing.assert_frame_equal(
            pd.read_parquet(target), assembled, check_dtype=False, check_exact=True
        )
    except AssertionError as exc:
        raise ValueError("缓存日线与登记数据不一致") from exc
    _, meta = snapshot(jobs.data_root(), target, True, feed=feed)
    return meta


def timely(meta, parent, stamp, close, next_open):
    feed = meta.get("feed")
    if (
        not feed
        or "archive" in feed
        or feed["parent"] != parent
        or feed["day"] != meta["end"]
    ):
        return False
    with jobs.connect() as db:
        saved = jobs.sql(
            db,
            """SELECT f.* FROM feed_candidates f JOIN feed_choices c
            ON f.stream_id=c.stream_id AND f.day=c.day AND f.lane=c.lane AND f.sha256=c.sha256
            WHERE f.stream_id=? AND f.day=? AND f.lane='timely' AND c.parent_id=?""",
            (feed.get("stream_id"), feed["day"], parent),
        ).fetchone()
    return bool(
        saved
        and all(saved[k] == feed[k] for k in ("source", "received", "sha256"))
        and digest(saved["payload"].encode("utf8")) == saved["sha256"]
        and close
        <= pd.Timestamp(feed["received"])
        <= pd.Timestamp(meta["created"])
        <= stamp
        < next_open
    )
