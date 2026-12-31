"""Collector-side observations. Writes share the batch commit, never a dashboard GET."""

from __future__ import annotations

import json
import time
from uuid import uuid4

import numpy as np
import pandas as pd

from . import jobs, lake
from .data import digest, utc
from .jobs import sql


def millis():
    return time.time_ns() // 1_000_000


def record(
    db,
    provider,
    stream,
    kind,
    state,
    *,
    counts=None,
    received=None,
    rejected=None,
    downloaded=None,
    elapsed=None,
    detail=None,
):
    sql(
        db,
        """INSERT INTO center_ingestion_events
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            uuid4().hex,
            millis(),
            provider,
            stream,
            kind,
            state,
            elapsed,
            downloaded,
            *(counts or (None, None, None)),
            rejected,
            received,
            json.dumps(detail or {}, allow_nan=False),
        ),
    )


def _rows(m, df):
    # The business key includes the source, venue and frame. A rolling request
    # or a repair for the same observation must not inflate the ingestion rate.
    op = m.get("op")
    family = "tick" if op in ("stream", "snapshot") else op
    scope = [
        m["provider"],
        m.get("feed"),
        m.get("frame"),
        family if family in ("tick", "bars", "actions", "news") else m["stream"],
    ]
    df = df.drop(
        columns=["age_seconds", "previous_close", "change_fraction"], errors="ignore"
    )
    if m["stream"] == "directory":
        df = df.drop(columns=["at"], errors="ignore")
    for row in df.to_dict("records"):
        body = {
            k: str(v)
            for k, v in row.items()
            if v is not None and str(v) not in ("nan", "NaT", "<NA>")
        }
        if family == "tick":
            kind = body.get("kind")
            key = [
                body.get("symbol"),
                body.get("at"),
                "b" if kind == "u" else kind,
                body.get("venue"),
                body.get("trade_id"),
            ]
        elif op == "actions" and not body.get("id"):
            key = [
                body.get(x)
                for x in (
                    "symbol",
                    "old_symbol",
                    "action_type",
                    "ex_date",
                    "effective_date",
                    "process_date",
                )
            ]
        elif body.get("id"):
            key = [body["id"]]
        else:
            key = [
                (k, body[k])
                for k in (
                    "symbol",
                    "date",
                    "at",
                    "maturity",
                    "realtime_start",
                    "period",
                    "series",
                    "ticker",
                    "ipoDate",
                    "halt_date",
                    "halt_time",
                )
                if k in body
            ]
            if not key:
                key = sorted(body.items())
        yield (
            digest(json.dumps([scope, key]).encode()),
            digest(json.dumps(body, sort_keys=True).encode()),
        )


def changes(db, m, prior, frame=None):
    n = int(m.get("full", m["rows"]))
    if not n:
        return 0, 0, 0
    if prior and m["sha"] == prior["sha"]:
        return 0, 0, n
    if m["stream"] == "archive" or m["provider"] == "sec":
        # Large replacements need row-level lineage. Never count a replacement as all new.
        return None if prior else (n, 0, 0)
    root = jobs.data_root() / "center"
    try:
        new = frame if frame is not None else pd.read_parquet(lake.partfile(root, m))
        if len(new) != n:
            return None
        old = {}
        if prior and prior.get("files", {}).get("data") and m.get("op") != "stream":
            old = dict(
                _rows(prior, pd.read_parquet(lake.partfile(root, prior, verify=True)))
            )
    except (KeyError, ValueError, OSError):
        return None
    current = dict(_rows(m, new))
    overlap = m.get("op") in ("stream", "snapshot", "bars", "actions", "news")
    add = rev = 0
    now = millis()
    keys = list(current)
    for pos in range(0, len(keys), 200):
        batch = keys[pos : pos + 200]
        if overlap:
            marks = ",".join("?" for _ in batch)
            old.update(
                {
                    r["key_id"]: r["content"]
                    for r in sql(
                        db,
                        "SELECT key_id,content FROM center_observation_keys WHERE key_id IN ("
                        + marks
                        + ")",
                        tuple(batch),
                    ).fetchall()
                }
            )
        add += sum(k not in old for k in batch)
        rev += sum(k in old and old[k] != current[k] for k in batch)
        if overlap:
            category = "tick" if m.get("op") in ("stream", "snapshot") else "historical"
            args = tuple(v for k in batch for v in (k, current[k], category, now))
            sql(
                db,
                "INSERT INTO center_observation_keys VALUES "
                + ",".join("(?,?,?,?)" for _ in batch)
                + " ON CONFLICT(key_id) DO UPDATE SET content=excluded.content,stamp=excluded.stamp",
                args,
            )
    return add, rev, n - add - rev


def batch(db, m, prior, *, frame=None, verified=True):
    blocked = (
        not verified
        or any(
            m.get(k)
            for k in (
                "invalid_adjustment",
                "identity_conflict",
                "invalid_price",
                "leakage",
                "contaminated",
                "unresolved_conflicts",
            )
        )
        or any(
            c.get("conflicts") for c in m.get("comparisons", []) if c.get("comparable")
        )
    )
    rejected = int(m.get("rejected", 0))
    if blocked:
        rejected += m["rows"]
    count = (0, 0, 0) if blocked else changes(db, m, prior, frame)
    record(
        db,
        m["provider"],
        m["stream"],
        "batch",
        "quarantine" if blocked else "committed",
        counts=count,
        received=m["rows"] + int(m.get("rejected", 0)),
        rejected=rejected,
        detail={"id": m["id"], "measured": count is not None},
    )


def percentiles(values):
    return np.percentile(values, [50, 95, 99]).round(2).tolist() if values else []


def feed_state(db, feed):
    row = sql(
        db, "SELECT stamp,body FROM center_feed_state WHERE feed=?", (feed,)
    ).fetchone()
    return dict(json.loads(row["body"]), stamp=row["stamp"]) if row else {}


def feed_update(db, feed, action, payload=None, committed=None):
    """The socket owner serializes updates. A reconnect invalidates every prior acknowledgement."""
    now = millis()
    b = feed_state(db, feed)
    day = utc()[:10]
    if b.get("day") != day:
        b.update(day=day, reconnects=0, errors=0)
    if action == "open":
        b.update(
            connected=True,
            started=now,
            sent=None,
            end_to_end=[],
            confirmed=[],
            channels={},
            symbols={},
            halted=[],
            latencies=[],
            commits=[],
            last=None,
            reconnects=b["reconnects"] + int("started" in b),
        )
        b.pop("down", None)
    elif action in ("closed", "failed"):
        b.update(
            connected=False,
            sent=None,
            latencies=[], commits=[], end_to_end=[],
            confirmed=[],
            channels={},
            symbols={},
            halted=[],
            errors=b["errors"] + int(action == "failed"),
        )
        b.setdefault("down", now)
    elif action == "sent":
        b["sent"] = sorted(set(payload))
    elif action == "ack":
        channels = {
            name: sorted(set(payload.get(name, [])))
            for name in ("trades", "quotes", "bars", "updatedBars", "statuses")
        }
        # Both channels are needed to monitor a bid/ask and an execution price.
        b.update(
            channels=channels,
            confirmed=sorted(set(channels["trades"]) & set(channels["quotes"])),
        )
    elif action == "ticks":
        held = set(b.get("halted", []))
        times = b.setdefault("symbols", {})
        latencies = b.setdefault("latencies", [])
        commits = b.setdefault("commits", [])
        end_to_end = b.setdefault("end_to_end", [])
        commit_ms = int(pd.Timestamp(committed).value // 1_000_000)
        for item in payload:
            symbol = item["S"]
            kind = item["T"]
            if kind == "s":
                if item.get("sc") in ("H", "T1", "T2"):
                    held.add(symbol)
                    times.pop(symbol, None)
                elif item.get("sc") in ("T3", "R", "T"):
                    held.discard(symbol)
                continue
            if kind not in ("q", "t") or symbol in held:
                continue
            if kind == "q" and not 0 < item["bp"] <= item["ap"]:
                continue
            if kind == "t" and (item["p"] <= 0 or item["s"] <= 0):
                continue
            at = int(pd.Timestamp(item["t"]).value // 1_000_000)
            rx = int(pd.Timestamp(item.get("_received", committed)).value // 1_000_000)
            if not 0 < at <= rx <= commit_ms <= now:
                continue
            prev = times.setdefault(symbol, {})
            if at >= prev.get(kind, 0):
                prev[kind] = at
                if kind == "q":
                    prev.update(bid=item["bp"], ask=item["ap"])
                else:
                    prev["trade"] = item["p"]
            if rx >= prev.get("received", 0):
                prev.update(delay=rx-at, write_ms=commit_ms-rx, committed=commit_ms)
            end_to_end.append([rx, commit_ms-at])
            prev["received"] = max(rx, prev.get("received", 0))
            b["last"] = max(rx, b.get("last") or 0)
            latencies.append([rx, rx - at])
            commits.append([rx, commit_ms-rx])
        b.update(
            halted=sorted(held), latencies=latencies[-1024:], commits=commits[-1024:],
            end_to_end=end_to_end[-1024:]
        )
    b.pop("stamp", None)
    sql(
        db,
        """INSERT INTO center_feed_state VALUES(?,?,?) ON CONFLICT(feed)
        DO UPDATE SET stamp=excluded.stamp,body=excluded.body""",
        (feed, now, json.dumps(b)),
    )


def socket_event(feed, action, payload=None):
    with jobs.connect() as db:
        feed_update(db, feed, action, payload)
