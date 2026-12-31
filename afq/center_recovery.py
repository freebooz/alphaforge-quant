"""Scoped incident lifecycle. Immutable observations are never patched or promoted by the monitor."""

from __future__ import annotations

import json
import math
from datetime import date

import pandas as pd

from . import jobs, lake, center_quality
from .center_governance import event, query
from .data import digest, utc
from .jobs import sql


def bad_action(r):
    kind = r.get("action_type")
    try:
        date.fromisoformat(
            str(r.get("ex_date") or r.get("effective_date") or r.get("process_date"))[
                :10
            ]
        )
        if kind in ("forward_splits", "reverse_splits"):
            a, b = float(r["new_rate"]), float(r["old_rate"])
            return not (
                math.isfinite(a)
                and math.isfinite(b)
                and a > 0
                and b > 0
                and ((a > b) if kind == "forward_splits" else (a < b))
            )
        if kind in ("cash_dividends", "stock_dividends"):
            rate = float(r.get("rate") if r.get("rate") is not None else r.get("cash"))
            return not math.isfinite(rate) or rate <= 0
    except (KeyError, TypeError, ValueError, OverflowError):
        return True
    return False


def inspect(db, m, prior):
    if m["stream"] == "directory" and m.get("changes"):
        changes = pd.read_parquet(
            lake.partfile(jobs.data_root() / "center", m, "changes", True)
        )
        changed = changes.loc[changes.change == "changed", "symbol"].tolist()
        if changed:
            m.update(identity_conflict=True, changed_symbols=changed[:50])
    if m.get("op") not in ("assets", "actions", "bars") or not m["rows"]:
        return
    root = jobs.data_root() / "center"
    if m.get("op") == "bars":
        if (
            prior
            and prior.get("security_id")
            and prior["security_id"] != m.get("security_id")
        ):
            m["identity_conflict"] = True
        if m.get("basis", "").startswith("unadjusted") and m.get("adjusted"):
            m["invalid_adjustment"] = True
        return
    frame = pd.read_parquet(lake.partfile(root, m, verify=True))
    if m["op"] == "actions":
        rows = frame.astype(object).where(frame.notna(), None).to_dict("records")
        m["invalid_adjustment"] = sum(bad_action(r) for r in rows)
        if "id" in frame and frame.id.dropna().duplicated().any():
            m["unresolved_conflicts"] = True
        return
    if not {"symbol", "id"}.issubset(frame.columns):
        return
    previous = query(
        db,
        """SELECT security_id,symbol,venue FROM center_identities
            WHERE namespace=? AND part_id=?""",
        (m["provider"], prior["id"] if prior else ""),
    )
    by_id = {r["security_id"]: r for r in previous}
    by_symbol = {r["symbol"]: r["security_id"] for r in previous}
    changed = []
    for r in frame.to_dict("records"):
        symbol, uid = r["symbol"], str(r["id"])
        was = by_id.get(uid)
        if by_symbol.get(symbol, uid) != uid or (
            was
            and (symbol != was["symbol"] or (r.get("exchange") or "") != was["venue"])
        ):
            changed.append(symbol)
    if changed or frame.symbol.duplicated().any():
        m.update(identity_conflict=True, changed_symbols=changed[:50])


def reasons(m, verified):
    flags = {
        "摘要异常": not verified,
        "证券身份变更": m.get("identity_conflict"),
        "公司行为或复权异常": m.get("invalid_adjustment"),
        "历史缺口": m.get("gaps") or m.get("gaps_to_check") or m.get("uncovered") or m.get("missing"),
        "重复记录": m.get("duplicates"),
        "成交量异常": m.get("invalid_volume"),
        "公司行为异常": m.get("invalid_actions"),
        "缺少证券": m.get("missing_symbols"),
        "无效记录": m.get("rejected"),
        "未来数据": m.get("leakage"),
        "样本污染": m.get("contaminated"),
        "价格异常": m.get("invalid_price"),
        "多源或版本冲突": m.get("unresolved_conflicts")
        or any(
            c.get("conflicts") for c in m.get("comparisons", []) if c.get("comparable")
        ),
    }
    return [name for name, flag in flags.items() if flag]


def remember(db, stream, part, problems, evidence, *, close=False):
    ref = digest(json.dumps([stream, part]).encode())
    now = utc()
    if problems:
        reason = "、".join(problems)
        state = (
            "repair"
            if set(problems) <= {"摘要异常", "历史缺口", "缺少证券"}
            else "quarantine"
        )
        sql(
            db,
            """INSERT INTO center_incidents VALUES(?,?,?,?,?,NULL,?,?,?)
            ON CONFLICT(id) DO UPDATE SET changed=excluded.changed,state=excluded.state,
            resolved=NULL,reason=excluded.reason,evidence=excluded.evidence
            WHERE center_incidents.resolved IS NOT NULL OR center_incidents.reason<>excluded.reason""",
            (
                ref,
                stream,
                part,
                now,
                now,
                state,
                reason,
                json.dumps(evidence, ensure_ascii=False),
            ),
        )
        links = query(
            db,
            "SELECT consumer,target FROM center_dependencies WHERE part_id=?",
            (part,),
        )
        for link in links:
            event(db, "revalidation", part, dict(link, incident=ref, reason=reason))
    elif close:
        for old in query(
            db,
            "SELECT part_id,id FROM center_incidents WHERE stream=? AND resolved IS NULL",
            (stream,),
        ):
            sql(
                db,
                "UPDATE center_incidents SET changed=?,resolved=?,state='resolved' WHERE id=?",
                (now, now, old["id"]),
            )
            sql(
                db,
                """UPDATE center_demands SET changed=?,state='resolved'
                    WHERE target=? AND origin='audit'""",
                (now, old["part_id"]),
            )
            event(
                db, "recovery_verified", part, dict(previous=old["part_id"], **evidence)
            )


def observe(db, m, verified, recheck=False):
    problems = reasons(m, verified)
    stream, part = m["stream"], m["id"]
    if problems:
        remember(
            db, stream, part, problems, {"rows": m["rows"], "symbol": m.get("symbol")}
        )
        if (
            recheck
            and m.get("gaps_to_check")
            and m.get("symbol")
            and not stream.endswith("/repair")
        ):
            from .center import historical

            for a, b in m["gaps_to_check"][:32]:
                historical(db, m["symbol"], a, b, 5, mode="repair")
        return
    if not recheck or stream.startswith(("push/", "live/", "quote/")):
        return
    # Second pass uses committed files, not the writer's in-memory frame.
    comparisons = []
    if m.get("frame") == "1Day" and m.get("symbol") and m["rows"]:
        data = pd.read_parquet(lake.partfile(jobs.data_root() / "center", m, verify=True))
        try:
            comparisons = center_quality.price_checks(db, stream, data, m)
        except (ValueError, OSError, KeyError):
            remember(db, stream, part, ["交叉核验来源不可读"], {})
            event(db, "independent_blocked", part, {"verified": False})
            return
        if any(c.get("conflicts") for c in comparisons if c.get("comparable")):
            remember(db, stream, part, ["多源或版本冲突"], {"comparisons": comparisons})
            event(db, "independent_blocked", part, {"conflicts": True})
            return
    independent = bool(m["rows"]) and any(
        c.get("independent")
        and c.get("compared") == m["rows"]
        and not c.get("conflicts")
        for c in comparisons
    )
    event(
        db,
        "independent_pass" if independent else "independent_blocked",
        part,
        {"verified": verified, "independent": independent, "comparisons": comparisons},
    )
    if (
        stream.endswith("/repair")
        and m.get("requested")
        and m.get("symbol")
        and m.get("expected") == m["rows"]
    ):
        # A side partition must never replace the parent. Re-fetch the original
        # range under its own quota and schedule, then verify that new revision.
        prefix = f"bars/{m['provider']}/{m['symbol']}/1Day/"
        for r in query(
            db,
            """SELECT DISTINCT p.stream,p.manifest FROM center_incidents i
              JOIN center_parts p ON p.id=i.part_id WHERE i.resolved IS NULL
              AND i.reason='历史缺口' AND p.stream>=? AND p.stream<?""",
            (prefix, prefix[:-1] + "0"),
        ):
            parent = json.loads(r["manifest"])
            if parent["stream"].endswith("/repair"):
                continue
            if any(
                m["requested"][0] <= a <= b <= m["requested"][1]
                for a, b in parent.get("gaps_to_check", [])
            ):
                sql(
                    db,
                    """UPDATE center_tasks SET state='queued',due=0
                           WHERE key_id=? AND owner='' AND state='done'""",
                    (r["stream"],),
                )
    pending = query(
        db,
        "SELECT part_id,reason FROM center_incidents WHERE stream=? AND resolved IS NULL",
        (stream,),
    )
    if not pending or not m["rows"] or m.get("incomplete_page"):
        return
    # A checksum recovery can be confirmed from the original raw receipt.
    # Changes in identity, pricing or adjustments need separate corroboration.
    if all(r["reason"] == "摘要异常" for r in pending) or (
        independent
        and all(
            r["reason"] in ("历史缺口", "摘要异常", "多源或版本冲突") for r in pending
        )
    ):
        remember(
            db,
            stream,
            part,
            [],
            {"verified": True, "independent": independent},
            close=True,
        )


def crosscheck(db):
    try:
        comparisons = center_quality.checks(db)
    except (ValueError, OSError, KeyError):
        remember(db, "crosscheck", "sources", ["交叉核验来源不可读"], {})
        return
    if comparisons:
        remember(db, "crosscheck", "sources", [], {"readable": True}, close=True)
    for c in comparisons:
        ref = "crosscheck/" + c["pair"]
        key = digest(json.dumps(c["versions"]).encode())
        event(db, "crosscheck", key, c)
        if c["compared"]:
            remember(
                db, ref, key, ["多源冲突"] if c["conflicts"] else [], c, close=True
            )
