"""Opt-in IEX market-data consumer. No account operations."""

import asyncio
import json
import logging
import os
import time
from uuid import uuid4
from . import lake, jobs, center, vendors
from .data import atomic, utc, digest
from .history import checksum


def targets():
    if os.getenv("AFQ_PUSH") != "1" or "alpaca" not in vendors.allowed():
        return []
    with jobs.connect() as db:
        cfg = center.config(db)
        from .sim_runtime import coverage

        return coverage(db, cfg)["selected"]


def publish(items, feed="iex"):
    from .sim_runtime import ingest

    frame = vendors.ticks(items, feed)
    received = utc()
    if frame.empty and not any(x["T"] == "s" for x in items):
        return
    if frame.empty:
        with jobs.connect() as db:
            ingest(db, items, uuid4().hex, received, feed)
        return
    raw = json.dumps(items, separators=(",", ":"), allow_nan=False).encode()
    root = jobs.ROOT / "center"
    sha = digest(raw)
    atomic(root / "receipts" / sha, raw)
    uid = uuid4().hex
    folder = root / "parts" / uid
    folder.mkdir(parents=True)
    lake.frames(folder, "data", frame)
    m = dict(
        id=uid,
        stream="push/" + feed,
        provider="alpaca",
        received=received,
        bytes=len(raw),
        sha=sha,
        files={"data": checksum(folder / "data.parquet")},
        rows=len(frame),
        op="stream",
        feed=feed,
        first=str(frame["at"].min()),
        last=str(frame["at"].max()),
        forward_eligible=False,
    )
    with jobs.connect() as db:
        lake.publish(db, m)
        ingest(db, items, uid, received, feed)


async def collect(names, stop, feed="iex"):
    from websockets.asyncio.client import connect

    async with connect(
        "wss://stream.data.alpaca.markets/v2/" + feed,
        max_size=2**22,
        open_timeout=10,
        close_timeout=2,
        proxy=None,
    ) as ws:

        async def expect(msg):
            reply = json.loads(await asyncio.wait_for(ws.recv(), 12))
            if not reply or reply[0].get("msg") != msg:
                raise ValueError("行情鉴权失败")

        await expect("connected")
        await ws.send(
            json.dumps(
                dict(
                    action="auth",
                    key=os.environ["APCA_API_KEY_ID"],
                    secret=os.environ["APCA_API_SECRET_KEY"],
                )
            )
        )
        await expect("authenticated")
        await ws.send(
            json.dumps(
                dict(
                    action="subscribe",
                    trades=names,
                    quotes=names,
                    bars=names,
                    updatedBars=names,
                    statuses=names,
                )
            )
        )
        while not stop.is_set() and names == await asyncio.to_thread(targets):
            batch = []
            end = time.monotonic() + 5
            while len(batch) < 10000 and time.monotonic() < end:
                try:
                    rows = json.loads(
                        await asyncio.wait_for(
                            ws.recv(), max(0.01, end - time.monotonic())
                        )
                    )
                except TimeoutError:
                    break
                if any(row["T"] == "error" for row in rows):
                    raise ValueError("订阅失败")
                received = utc()
                batch.extend(
                    dict(row, _received=received)
                    for row in rows
                    if row.get("S") in names
                )
            if batch:
                await asyncio.to_thread(publish, batch, feed)


async def serve(stop, feed="iex"):
    delay = 10
    while not stop.is_set():
        try:
            names = await asyncio.to_thread(targets)
            if names:
                await collect(names, stop, feed)
            delay = 10
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "%s stream %s", feed, type(exc).__name__
            )
            delay = min(600, delay * 2)
        await asyncio.sleep(delay)
