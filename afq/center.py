"""Persistent local/Compose scheduler. A task lease covers at most one provider request."""

from __future__ import annotations
import asyncio
import json
import logging
import os
import time
from datetime import date, timedelta
from uuid import uuid4
import pandas as pd
from . import jobs, lake, public_data as pub, vendors, center_rights, resources
from .collector_io import Wait
from .data import utc, digest, sessions

log = logging.getLogger(__name__)
DAY = 86400


def config(db):
    row = jobs.sql(db, "SELECT * FROM center_config WHERE id=1").fetchone()
    return (
        dict(enabled=bool(row["enabled"]), **json.loads(row["settings"]))
        if row
        else dict(enabled=False, watch=[], maximum=False)
    )


def queue(db, key, provider, payload, priority=5, interval=0, delay=0):
    return jobs.sql(
        db,
        """INSERT INTO center_tasks(key_id,provider,payload,priority,due,interval_s,state)
    VALUES(?,?,?,?,?,?,'queued') ON CONFLICT(key_id) DO NOTHING""",
        (
            key,
            provider,
            json.dumps(payload, sort_keys=True),
            priority,
            time.time() + delay,
            interval,
        ),
    ).rowcount


def focus(db, cfg):
    row = jobs.sql(
        db, "SELECT body FROM automation WHERE id=1 AND enabled=1"
    ).fetchone()
    account = json.loads(row["body"]) if row else {}
    axis = account.get("axis", [])
    held = []
    if account.get("run"):
        state = jobs.sql(
            db, "SELECT body FROM paper_accounts WHERE run_id=?", (account["run"],)
        ).fetchone()
        if state:
            s = json.loads(state["body"])
            held = [sym for sym, n in zip(s["axis"], s["ledger"]["qty"]) if n > 0]
    return list(dict.fromkeys([*held, *axis, *cfg["watch"]]))


def dates(maximum=False):
    today = pd.Timestamp(utc()).tz_convert("America/New_York").date()
    return (
        "1900-01-01"
        if maximum
        else str((pd.Timestamp(today) - pd.DateOffset(years=50)).date())
    ), today


def reconcile_bls(db):
    """Reclassify legacy failures only with matching immutable denial receipts."""
    from . import center_official
    from .data import load
    folder=jobs.data_root()/"center/receipts"
    for r in jobs.sql(db,"SELECT key_id FROM center_tasks WHERE provider='bls' AND state='retry' AND message='KeyError' AND owner='' AND lease=0").fetchall():
        key=r["key_id"]
        try:
            receipt=load(folder/(digest(key.encode())+".json"))
            sha=receipt["sha"]
            if not isinstance(sha,str) or len(sha)!=64 or any(x not in "0123456789abcdef" for x in sha):
                continue
            blob=folder/sha
            if blob.is_symlink() or lake.checksum(blob)!=sha:
                continue
            center_official.bls_series(load(blob),key)
        except Wait as denied:
            if denied.status==429:
                jobs.sql(db,"""UPDATE center_tasks SET state='quota',message='BLS 每日请求额度已用尽，等待下一次调度'
                     WHERE key_id=? AND owner='' AND lease=0 AND state='retry' AND message='KeyError'""",(key,))
        except (OSError,KeyError,ValueError,TypeError):
            continue


def plan(db, cfg):
    reconcile_bls(db)
    # A newly configured source can resume locked tasks without changing a lease,
    # a quota delay, an error retry or a quarantine decision.
    for provider in sorted(vendors.allowed()):
        jobs.sql(db, """UPDATE center_tasks SET state='queued',due=?,message=''
            WHERE provider=? AND state='locked' AND owner='' AND lease=0
            AND message='采集授权或接口配置不足'""", (time.time(), provider))
    first, today = dates(cfg["maximum"])
    for k in pub.URL:
        provider = pub.provider(k)
        if k == "bea/gdp" and not os.getenv("BEA_API_KEY"):
            continue
        if provider == "fred" and not center_rights.rights(provider)["collect"]:
            continue
        period = {"directory": 21600, "halts": 300, "fed": 1800, "treasury": 21600}.get(
            k, 43200
        )
        queue(
            db, k, provider, {}, 2 if k in ("directory", "halts", "fed") else 4, period
        )
    if center_rights.rights("treasury")["collect"]:
        for year in range(today.year - 1, max(1990, int(first[:4])) - 1, -1):
            queue(
                db,
                f"treasury/{year}",
                "treasury",
                {},
                8,
                90 * DAY,
                (today.year - year) * 60,
            )
    if center_rights.rights("cboe")["collect"]:
        for year in range(today.year, max(2009, int(first[:4])) - 1, -1):
            queue(
                db,
                "volume/" + str(year),
                "cboe",
                {},
                3 if year == today.year else 8,
                DAY if year == today.year else 30 * DAY,
                (today.year - year) * 60,
            )
    queue(db, "archive", "local", dict(start=first), 3, DAY)
    # Wake only a previously missing local input. Never bypass quota or a lease.
    if (jobs.data_root() / "history/latest.json").is_file() or center_rights.archive_download():
        jobs.sql(
            db,
            """UPDATE center_tasks SET state='queued',due=?,message=''
               WHERE key_id='archive' AND provider='local' AND owner='' AND lease=0
               AND ((state='retry' AND message='FileNotFoundError')
                 OR (state='locked' AND message='本地缺少历史归档，自动下载未启用或授权不足'))""",
            (time.time(),),
        )
    jobs.sql(
        db,
        "UPDATE center_tasks SET payload=? WHERE key_id='archive' AND owner=''",
        (json.dumps(dict(start=first)),),
    )
    # One quarterly bulk download serves all issuers. Deep backfill requires a declared SEC contact.
    q = pd.Period(today, freq="Q") - 1
    for offset in range(
        1
        if not os.getenv("AFQ_SEC_CONTACT")
        else max(1, q.ordinal - pd.Period("2009Q1").ordinal + 1)
    ):
        period = q - offset
        queue(
            db,
            "sec/" + str(period).lower(),
            "sec",
            {},
            4 if offset == 0 else 9,
            DAY * 90,
            offset * 30,
        )
    access = vendors.allowed()
    for p in access & {"alpaca", "alpha"}:
        for status in (
            ["active", "inactive"] if p == "alpaca" else ["active", "delisted"]
        ):
            queue(db, p + "/" + status, p, dict(op="assets", status=status), 2, DAY)
    if "alfred" in access:
        for name in pub.FRED:
            queue(
                db, "alfred/" + name, "alfred", dict(op="vintage", symbol=name), 5, DAY
            )
    from .sim_runtime import coverage

    tracking = coverage(db, dict(cfg, enabled=True))
    names = tracking["selected"] + tracking["uncovered"]
    if "alpaca" in access:
        for feed in feeds():
            for i in range(0, len(names), 50):
                group = names[i : i + 50]
                key = "live/" + feed + "/" + digest(json.dumps(group).encode())[:16]
                queue(
                    db,
                    key,
                    "alpaca",
                    dict(op="snapshot", symbols=group, feed=feed),
                    0,
                    30,
                )
        end = today
        queue(
            db,
            "actions/" + str(end),
            "alpaca",
            dict(op="actions", start=str(end - timedelta(days=10)), end=str(end)),
            2,
        )
    for s in names:
        if "finnhub" in access:
            queue(db, "quote/" + s, "finnhub", dict(op="quote", symbol=s), 1, 90)
            queue(
                db,
                "news/" + s + "/" + str(today),
                "finnhub",
                dict(
                    op="news",
                    symbol=s,
                    start=str(today - timedelta(days=6)),
                    end=str(today),
                ),
                3,
                3600,
            )
        if "fmp" in access:
            queue(db, "income/" + s, "fmp", dict(op="income", symbol=s), 4, DAY * 7)
    if access & {"alpaca", "massive", "twelve"}:
        queue(db, "universe", "local", {}, 3, 3600)


def feeds():
    return ["iex"] + (["delayed_sip"] if os.getenv("AFQ_DELAYED_SIP") == "1" else [])


def configure(enabled, maximum=None, watch=None):
    with jobs.connect() as db:
        settings = config(db)
        settings.pop("enabled")
        if maximum is not None:
            settings["maximum"] = maximum
        if watch is not None:
            settings["watch"] = list(dict.fromkeys(vendors.symbol(s) for s in watch))
        jobs.sql(
            db,
            """INSERT INTO center_config VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET
            enabled=excluded.enabled,settings=excluded.settings,changed=excluded.changed""",
            (int(enabled), json.dumps(settings), utc()),
        )
        if enabled:
            plan(db, settings)
            jobs.sql(
                db,
                "UPDATE center_tasks SET payload=?,due=?,state='queued' WHERE key_id='archive' AND owner=''",
                (json.dumps(dict(start=dates(settings["maximum"])[0])), time.time()),
            )
            jobs.sql(
                db,
                "UPDATE center_tasks SET due=? WHERE key_id='universe' AND owner=''",
                (time.time(),),
            )


def historical(
    db, symbol, start, end, priority=6, frame="1Day", exclude=(), mode="backfill"
):
    added=0
    # Venue-limited IEX is never substituted for consolidated data. Store each feed separately.
    for provider, feed in (
        ("alpaca", "iex"),
        ("massive", "us-aggregate"),
        ("twelve", "us-vendor"),
    ):
        if (
            provider not in vendors.allowed()
            or provider in exclude
            or (frame != "1Day" and provider != "alpaca")
        ):
            continue
        key = f"bars/{provider}/{symbol}/{frame}/{start}/{end}" + (
            "" if mode == "backfill" else "/" + mode
        )
        added+=queue(
            db,
            key,
            provider,
            dict(
                op="bars",
                symbol=symbol,
                start=start,
                end=end,
                frame=frame,
                feed=feed,
                mode=mode,
            ),
            priority,
        )
    return added


def repair_windows(first, last, gap_start, gap_end):
    """Isolate recent gaps so a long outage cannot bury the ten-year window."""
    start = max(date.fromisoformat(first), gap_start)
    end = min(last, gap_end)
    recent = (pd.Timestamp(last) - pd.DateOffset(years=10)).date()
    # Keep existing task identifiers stable across daily scans. Only the priority
    # changes at the rolling boundary; never split an already queued request.
    windows = []
    while start <= end:
        through = min(end, start + timedelta(days=1460))
        windows.append((str(start), str(through), through < recent))
        start = through + timedelta(days=1)
    yield from reversed(windows)


def expand(db, cfg, p):
    first, today = dates(cfg["maximum"])
    from .sim_runtime import coverage

    tracking = coverage(db, cfg)
    instruments = set(tracking["selected"] + tracking["uncovered"])
    exits = set()
    priority_gaps = {}
    archive_revision = None
    focus_names = set(instruments)
    for stream in (
        "directory",
        "archive",
        "alpha/delisted",
        "alpaca/inactive",
        "alpaca/active",
        "alpha/active",
    ):
        m = lake.latest(db, stream)
        if not m:
            continue
        col = "ticker" if stream == "archive" else "symbol"
        path = lake.partfile(
            jobs.data_root() / "center", m, "coverage" if stream == "archive" else "data", True
        )
        if stream == "archive":
            archive_revision = m["id"]
            gaps = pd.read_parquet(lake.partfile(jobs.data_root() / "center", m, "gaps", True))
            for symbol, group in gaps.groupby("ticker"):
                priority_gaps[symbol] = group
        if stream == "alpha/delisted":
            delisted = pd.read_parquet(path, columns=["symbol", "delistingDate"])
            for symbol, last in delisted.itertuples(index=False, name=None):
                try:
                    last = date.fromisoformat(last)
                    if first <= str(last) < str(today):
                        exits.add((vendors.symbol(symbol), last))
                except (ValueError, TypeError):
                    continue
        # Historical archive labels may be synthetic relisting aliases, never strip suffixes.
        for name in pd.read_parquet(path, columns=[col])[col].dropna().unique():
            try:
                instruments.add(vendors.symbol(name))
            except ValueError:
                continue
    focused = focus_names
    end = (
        sessions(today - timedelta(days=14), today - timedelta(days=1)).index[-1].date()
    )
    order = {s: i for i, s in enumerate(tracking["selected"] + tracking["uncovered"])}
    names = sorted(instruments, key=lambda x: (order.get(x, len(order)), x))
    # Bounded transactions. Restart a scan if the directory or priority set changed.
    fingerprint = digest(
        json.dumps([names, str(end), first, sorted(vendors.allowed()), archive_revision]).encode()
    )
    position = p.get("position", 0) if p.get("fingerprint") == fingerprint else 0
    batch = names[position : position + 128]
    for symbol, last in sorted(exits):
        if symbol in batch:
            historical(
                db, symbol, max(first, str(last - timedelta(days=365))), str(last), 5
            )
    for name in batch:
        if name in priority_gaps:
            # Auxiliary observations cannot establish identity or replace the archive.
            for gap in priority_gaps[name].itertuples():
                for a, through, old in repair_windows(first, end, gap.start_day.date(), gap.end_day.date()):
                    priority = (7 if old else 4) if name in focused else (9 if old else 6)
                    historical(db, name, a, through, priority, mode="repair")
        if name in focused:
            historical(db, name, str(end), str(end), 2, "1Min")
            historical(db, name, str(end - timedelta(days=30)), str(end), 4, "1Hour")
        seed = "seed/" + name
        known = jobs.sql(
            db, "SELECT payload FROM center_tasks WHERE key_id=?", (seed,)
        ).fetchone()
        previous = json.loads(known["payload"]) if known else {}
        providers = sorted(vendors.allowed() & {"alpaca", "massive", "twelve"})
        if previous.get("providers") != providers or (
            cfg["maximum"] and not previous.get("maximum")
        ):
            historical(
                db,
                name,
                str(end - timedelta(days=365)),
                str(end),
                3 if name in focused else 6,
            )
        elif previous["end"] < str(end):
            historical(
                db,
                name,
                min(previous["end"], str(end - timedelta(days=5))),
                str(end),
                3 if name in focused else 6,
                mode="refresh",
            )
        jobs.sql(
            db,
            """INSERT INTO center_tasks(key_id,provider,payload,priority,due,interval_s,state)
            VALUES(?,'local',?,10,0,0,'done') ON CONFLICT(key_id) DO UPDATE SET payload=excluded.payload""",
            (
                seed,
                json.dumps(
                    dict(end=str(end), providers=providers, maximum=cfg["maximum"])
                ),
            ),
        )
    position += len(batch)
    return (
        position,
        len(names),
        dict(position=position, fingerprint=fingerprint)
        if position < len(names)
        else {},
    )


def budget(db, provider, now):
    limit = vendors.LIMITS[provider]
    for size, cap in zip((60, DAY), limit):
        bucket = str(size) + "-" + str(int(now // size))
        row = jobs.sql(
            db,
            "SELECT used FROM center_budget WHERE provider=? AND bucket=?",
            (provider, bucket),
        ).fetchone()
        if row and row["used"] >= cap:
            return (now // size + 1) * size + 1
    for size in (60, DAY):
        jobs.sql(
            db,
            """INSERT INTO center_budget VALUES(?,?,1) ON CONFLICT(provider,bucket)
                     DO UPDATE SET used=center_budget.used+1""",
            (provider, str(size) + "-" + str(int(now // size))),
        )
    return None


def claim(fast=False):
    from .runtime_control import allowed, finish_drain
    now = time.time()
    with jobs.connect() as db:
        if not fast:
            finish_drain(db)
            if not allowed(db, "data", lock=True):
                return
        if not jobs.sql(
            db, "UPDATE center_config SET enabled=enabled WHERE id=1 AND enabled=1"
        ).rowcount:
            return
        where = "priority<=1" if fast else "priority>1"
        rows = jobs.sql(
            db,
            "SELECT * FROM center_tasks WHERE "
            + where
            + " AND due<=? AND lease<=? AND state<>'done' ORDER BY priority,due LIMIT 32",
            (now, now),
        ).fetchall()
        for item in rows:
            task = dict(item)
            provider = task["provider"]
            key = task["key_id"]
            if (key == "archive" and not (jobs.data_root() / "history/latest.json").is_file()
                    and not center_rights.archive_download()):
                jobs.sql(
                    db,
                    "UPDATE center_tasks SET state='locked',owner='',lease=0,due=?,message=?,checked=? WHERE key_id=?",
                    (now + 3600, "本地缺少历史归档，自动下载未启用或授权不足", utc(), key),
                )
                continue
            if (
                (provider != "local" and not center_rights.rights(provider)["collect"])
                or (provider in vendors.KEYS and provider not in vendors.allowed())
                or (provider == "bea" and not os.getenv("BEA_API_KEY"))
            ):
                jobs.sql(
                    db,
                    "UPDATE center_tasks SET state='locked',owner='',lease=0,due=?,message=?,checked=? WHERE key_id=?",
                    (now + 3600, "采集授权或接口配置不足", utc(), key),
                )
                continue
            if key.startswith("news/") and not key.endswith(str(dates()[1])):
                jobs.sql(
                    db,
                    "UPDATE center_tasks SET state='done',owner='' WHERE key_id=?",
                    (key,),
                )
                continue
            if fast:
                cfg = config(db)
                from .sim_runtime import coverage

                tracking = coverage(db, cfg)
                live = tracking["selected"] + tracking["uncovered"]
                p = json.loads(task["payload"])
                if (p.get("symbol") and p["symbol"] not in live) or (
                    p.get("symbols")
                    and (not set(p["symbols"]) <= set(live) or p["feed"] not in feeds())
                ):
                    jobs.sql(
                        db,
                        "UPDATE center_tasks SET state='paused',owner='',due=? WHERE key_id=?",
                        (now + 600, key),
                    )
                    continue
            if not fast and (
                resources.budget_free_bytes(jobs.data_root()) < 1024**3
                or (
                    provider in ("local", "sec")
                    and jobs.sql(
                        db, "SELECT 1 FROM jobs WHERE state='running' LIMIT 1"
                    ).fetchone()
                )
            ):
                jobs.sql(
                    db,
                    "UPDATE center_tasks SET state='resource',owner='',due=? WHERE key_id=?",
                    (now + 120, key),
                )
                continue
            due = budget(db, provider, now)
            if due:
                jobs.sql(
                    db,
                    "UPDATE center_tasks SET state='quota',owner='',due=? WHERE provider=? AND lease<=? AND due<? AND state<>'done'",
                    (due, provider, now, due),
                )
                continue
            owner = uuid4().hex
            jobs.sql(
                db,
                "UPDATE center_tasks SET state='running',owner=?,lease=? WHERE key_id=?",
                (owner, now + 900, key),
            )
            task["owner"] = owner
            return task


def follow(db, t, p, m):
    if m.get("cursor"):
        cursor = m["cursor"]
        key = t["key_id"].split("#")[0] + "#" + digest(str(cursor).encode())[:24]
        queue(db, key, t["provider"], dict(p, cursor=cursor), t["priority"])
    elif (
        p.get("op") == "bars"
        and p["frame"] == "1Day"
        and (m["rows"] or m.get("uncovered"))
        and p.get("mode", "backfill") == "backfill"
    ):
        first, _ = dates(config(db)["maximum"])
        end = date.fromisoformat(p["start"]) - timedelta(days=1)
        if str(end) >= first:
            start = max(first, str(end - timedelta(days=365 * 4)))
            key = f"bars/{t['provider']}/{p['symbol']}/1Day/{start}/{end}"
            queue(
                db,
                key,
                t["provider"],
                dict(p, start=start, end=str(end), cursor=None),
                7 if m["rows"] else 8,
            )

    if m.get("gaps_to_check") and p.get("mode") != "repair":
        for a, b in m["gaps_to_check"]:
            historical(db, p["symbol"], a, b, 5, mode="repair")


def execute(task):
    from .center_metrics import record, millis
    from .collector_io import measure_requests
    requests_seen = []
    started = millis()
    key = task["key_id"]
    p = json.loads(task["payload"])
    provider = task["provider"]
    root = jobs.data_root() / "center"
    m = None
    used = 0
    try:
        with jobs.connect() as db:
            prior = lake.latest(db, key)
            if key == "universe":
                position, count, resume = expand(db, config(db), p)
                jobs.sql(
                    db,
                    "UPDATE center_tasks SET payload=? WHERE key_id=? AND owner=?",
                    (json.dumps(resume), key, task["owner"]),
                )
        if key != "universe":
            if key == "archive" and not (jobs.data_root() / "history/latest.json").is_file():
                if not center_rights.archive_download():
                    raise FileNotFoundError("缺少授权历史归档")
                from .history import history

                history(jobs.data_root())
            with measure_requests() as requests_seen:
                m, used = lake.process(root, key, provider, p, prior)
        state = "ok" if task["interval_s"] else "done"
        msg = f"{m['rows']} 条" if m else f"{position}/{count} 个代码"
        attempts = 0
        delay = 1 if key == "universe" and resume else task["interval_s"]
        if (
            m
            and p.get("mode") == "repair"
            and (m.get("gaps_to_check") or m.get("uncovered"))
        ):
            attempts = task["attempts"] + 1
            state = "retry" if attempts < 3 else "quarantine"
            delay = DAY if attempts >= 3 else 60 * 2**attempts
            msg = "补采后仍缺失，待复核"
    except Exception as exc:
        attempts = task["attempts"] + 1
        delay = min(21600, 30 * 2 ** min(attempts, 10))
        state = "retry"
        msg = type(exc).__name__
        if isinstance(exc, Wait):
            msg = "HTTP " + str(exc.status)
            delay = max(delay, exc.seconds)
            if exc.status in (401, 403):
                state = "locked"
                delay = max(delay, DAY)
            if exc.status == 429:
                state = "quota"
                msg = "BLS 每日请求额度已用尽，等待下一次调度" if provider=="bls" else "HTTP 429 · 来源限流，等待额度恢复"
        elif isinstance(exc, KeyError):
            msg="数据源返回字段缺失，请检查字段映射"
            state="quarantine"
        elif isinstance(exc, ValueError):
            state = "quarantine"
            msg = str(exc) if provider=="bls" and str(exc).startswith("BLS ") else "数据结构或内容未通过核验，请检查来源回执"
        log.warning("collection %s %s", key, msg)
    with jobs.connect() as db:
        if not jobs.sql(
            db,
            """UPDATE center_tasks SET owner='',lease=0,state=?,attempts=?,message=?,due=?,checked=?,downloaded=downloaded+?
            WHERE key_id=? AND owner=?""",
            (
                state,
                attempts,
                msg,
                time.time() + delay,
                utc(),
                used,
                key,
                task["owner"],
            ),
        ).rowcount:
            return
        if state == "quota":
            jobs.sql(
                db,
                "UPDATE center_tasks SET due=?,state='quota' WHERE provider=? AND owner='' AND due<? AND state<>'done'",
                (time.time() + delay, provider, time.time() + delay),
            )
        for status, ms in requests_seen:
            record(db, provider, key, "http", status, elapsed=ms)
        record(db, provider, key, "task", state, elapsed=max(0, millis() - started),
               downloaded=used, detail={"attempt": attempts, "message": msg,
               "mode": p.get("mode"), "repair": bool(p.get("mode") == "repair" or (m and m.get("rebuilt_from")))})
        if m:
            lake.publish(db, m)
            if (
                p.get("op") == "actions"
                and not m.get("invalid_adjustment")
                and not m.get("identity_conflict")
                and m.get("rows")
                and "data" in m.get("files", {})
                and all(
                    center_rights.rights(provider)["uses"][u] for u in ("risk", "paper")
                )
            ):
                from .sim_actions import index

                data = pd.read_parquet(lake.partfile(root, m, verify=True))
                index(
                    db,
                    data.astype(object).where(data.notna(), None).to_dict("records"),
                    m["received"],
                )
            follow(db, task, p, m)
        if attempts and p.get("op") == "bars" and p["frame"] == "1Day":
            historical(
                db,
                p["symbol"],
                p["start"],
                p["end"],
                task["priority"],
                exclude=[provider],
                mode=p.get("mode", "backfill"),
            )
    return state


async def serve(stop, fast=False):
    refresh = 0
    while not stop.is_set():
        delay = 3
        try:
            if not fast and time.time() > refresh:
                await asyncio.to_thread(replan)
                refresh = time.time() + 600
            task = await asyncio.to_thread(claim, fast)
            if task:
                await asyncio.to_thread(execute, task)
                delay = 0.3
        except Exception as exc:
            log.warning("center %s", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass


def replan():
    from .runtime_control import allowed
    with jobs.connect() as db:
        if not allowed(db, "data", lock=True):
            return
        cfg = config(db)
        if cfg["enabled"]:
            plan(db, cfg)
            from .center_governance import tick

            tick(db)
