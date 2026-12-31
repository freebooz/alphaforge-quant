"""Opt-in queue anomaly research. Neither generated text nor reviews are commands."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from . import jobs, runtime_control, ai_service
from .jobs import sql
from .data import utc


def evaluation(db, provider, settings):
    args = (provider, settings.model, settings.prompt)
    rows = sql(
        db,
        """SELECT r.verdict, a.cost FROM ai_requests a LEFT JOIN ai_reviews r
        ON a.id=r.request_id WHERE a.provider=? AND a.model=? AND a.prompt=?
        AND a.purpose<>'probe' ORDER BY a.started DESC LIMIT 50""",
        args,
    ).fetchall()
    votes = [r["verdict"] for r in rows if r["verdict"]]
    rejected = votes[:5] == ["reject"] * 5
    failures = sql(
        db,
        """SELECT state FROM ai_requests WHERE provider=? AND model=? AND prompt=?
        AND started>=? AND finished IS NOT NULL ORDER BY finished DESC LIMIT 3""",
        (*args, (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()),
    ).fetchall()
    cooldown = len(failures) == 3 and all(r["state"] != "COMPLETED" for r in failures)
    return dict(
        samples=len(rows),
        accepted=votes.count("accept"),
        reviewed=len(votes),
        cost=sum(r["cost"] or 0 for r in rows),
        reason="连续五项驳回，暂停自动诊断"
        if rejected
        else "连续三次调用失败，冷却 15 分钟"
        if cooldown
        else "",
    )


def counters(center):
    return dict(
        center=center["key"],
        running=int(center["running"]),
        waiting=int(center["waiting"]),
        failed=bool(center.get("failed")),
    )


def anomaly(data):
    return data["failed"] or data["waiting"] >= 3


def guard(db, provider, settings, evidence):
    center = evidence["center"]
    if (
        not settings.automatic
        or not anomaly(evidence)
        or not runtime_control.allowed(db, center)
        or not runtime_control.allowed(db, "evolution")
        or evaluation(db, provider, settings)["reason"]
        or sql(
            db,
            "SELECT 1 FROM ai_requests WHERE actor='auto' AND purpose=? AND started>=? LIMIT 1",
            (center, utc()[:10]),
        ).fetchone()
    ):
        raise HTTPException(409, "未达到自动研究准入条件")


def cycle():
    from .ai_api import Command, run

    with jobs.connect() as db:
        routes = []
        for row in sql(
            db, "SELECT * FROM ai_services WHERE enabled=1 AND health='VERIFIED'"
        ):
            cfg = ai_service.Settings.model_validate_json(row["config"])
            if cfg.automatic and not evaluation(db, row["provider"], cfg)["reason"]:
                routes.append(
                    (cfg.priority, row["provider"], row["revision"], cfg.grants)
                )
        if not routes or not runtime_control.allowed(db, "evolution"):
            return
        centers = [
            c["key"]
            for c in runtime_control.overview(db)["centers"]
            if c["permitted"] and anomaly(counters(c))
        ]
    for center in centers:
        for _, p, rev, grants in sorted(routes):
            if center not in grants:
                continue
            try:
                # Only admission failures can fall through. Never repeat an ambiguous payment.
                return run(
                    "auto",
                    Command(provider=p, revision=rev, purpose=center, confirm=True),
                    False,
                )
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise


async def serve(stop):
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except asyncio.TimeoutError:
            try:
                await asyncio.to_thread(cycle)
                from . import rooms
                await asyncio.to_thread(rooms.each, cycle)
            except Exception as exc:
                logging.warning("AI 诊断暂停 %s", type(exc).__name__)
