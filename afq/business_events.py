"""Durable state changes. PostgreSQL notifications are hints, never the source of truth."""
import json
import sqlite3

from . import jobs, runtime_control
from .data import digest, utc
from .jobs import sql


def signature(*fields):
    return digest(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode())


def record():
    with jobs.connect() as db:
        if isinstance(db, sqlite3.Connection):
            db.execute("BEGIN IMMEDIATE")
        elif not sql(db, "SELECT pg_try_advisory_xact_lock(120063) AS acquired").fetchone()["acquired"]:
            return
        view = runtime_control.overview(db)
        pipe = view["pipeline"]
        centers = {c["key"]: c for c in view["centers"]}
        last = sql(db, "SELECT seq,id FROM business_events ORDER BY seq DESC LIMIT 1").fetchone()
        seq, previous = (last["seq"], last["id"]) if last else (0, "")
        marks = {r["stage"]:r["signature"] for r in sql(db, """SELECT stage,signature FROM business_events
             WHERE seq IN (SELECT max(seq) FROM business_events GROUP BY stage)""")}
        stamp = utc()
        for stage in pipe["stages"]:
            key = stage["key"]
            center = centers.get(key, {})
            # Avoid recording changing durations, progress and observation timestamps as transitions.
            subject = center.get("task") or key
            marker = signature(subject, stage["status"], stage["value"], pipe["target"],
                               center.get("task_state"), center.get("native"),
                               stage["detail"] if key in ("backup","admission","strategy","snapshot","data") else None)
            if marks.get(key) == marker:
                continue
            seq += 1
            body = json.dumps(dict(stage, subject=subject, target=pipe["target"], mode="paper",
                                   source="runtime", prior=marks.get(key)), ensure_ascii=False, sort_keys=True)
            uid = signature(seq, previous, key, stamp, marker, body)
            sql(db, "INSERT INTO business_events VALUES(?,?,?,?,?,?,?)",
                (seq, uid, key, stamp, marker, previous, body))
            previous = uid
        if not isinstance(db, sqlite3.Connection) and (not last or seq != last["seq"]):
            sql(db, "SELECT pg_notify('afq_business',?)", (str(seq),))


def replay(db, after):
    prior = sql(db, "SELECT id FROM business_events WHERE seq=?", (after,)).fetchone() if after else None
    if after and not prior:
        raise ValueError("无效业务事件游标")
    previous = prior["id"] if prior else ""
    events = []
    for row in sql(db, "SELECT * FROM business_events WHERE seq>? ORDER BY seq LIMIT 100", (after,)):
        if (row["seq"] != after + 1 or row["previous"] != previous
                or signature(row["seq"], previous, row["stage"], row["stamp"], row["signature"], row["body"]) != row["id"]):
            raise ValueError("业务事件序列或摘要不一致")
        previous = row["id"]
        after = row["seq"]
        events.append(dict(id=previous, seq=after, stamp=row["stamp"], **json.loads(row["body"])))
    return dict(cursor=after, events=events)
