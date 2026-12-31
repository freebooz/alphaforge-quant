"""Independent checks of existing sealed ledgers. Never submits orders or reuses raw prices."""

from __future__ import annotations

from datetime import date, timedelta
import json
from uuid import uuid4

from . import backtest_jobs, jobs, profit_policy, profit_watch
from .data import utc
from .independent_ledger import verify_report
from .jobs import sql
from .strategy_rules import encode
from .validation_protocol import (
    STAGES,
    admission_error,
    reviewed_at,
    minimum_excess,
    EXPIRY_DAYS,
    REVIEW_DAYS,
)


def audit_record(row):
    report = backtest_jobs.get(row["seal"])
    if (
        report["backtest_id"] != row["run_id"]
        or report["configuration_fingerprint"] != row["fingerprint"]
    ):
        raise ValueError("任务与历史证据指纹不一致")
    return verify_report(report, backtest_jobs.get) | dict(
        seal=row["seal"],
        rule=profit_policy.VERSION,
        historical_code=report["plan"]["code"],
        causality=report.get("causality"),
    )


def weekly():
    """Review the latest audit weekly and catch up on unseen older audits one at a time."""
    now = utc()
    today = date.fromisoformat(now[:10])
    week = (today - timedelta(days=today.weekday())).isoformat()
    with jobs.connect() as db:
        records = sql(
            db,
            """SELECT e.*,h.config, EXISTS(SELECT 1 FROM validation_reviews r
                    WHERE r.run_id=e.run_id AND r.phase='HISTORICAL_RESEARCH') AS seen
               FROM historical_evidence e JOIN historical_runs h ON h.id=e.run_id
               ORDER BY e.created DESC""",
        ).fetchall()
        audits = [r for r in records if json.loads(r["config"]).get("mode") == "audit"]
        if not audits:
            return False
        row = audits[0]
        if (
            row["seen"]
            and sql(
                db,
                """SELECT 1 FROM validation_reviews
                WHERE run_id=? AND phase='HISTORICAL_RESEARCH' AND day=?""",
                (row["run_id"], week),
            ).fetchone()
        ):
            row = next((r for r in audits[1:] if not r["seen"]), None)
            if not row:
                return False
    run = row["run_id"]
    try:
        data = audit_record(row)
        issues = {
            k: "、".join(v["invalid_reasons"])
            for k, v in data["strategies"].items()
            if v["invalid_reasons"]
        }
    except (OSError, KeyError, ValueError, TypeError, EOFError) as error:
        data = dict(
            backtest_id=run,
            seal=row["seal"],
            error=str(error)[:240],
            paper_allowed=False,
        )
        issues = {"audit": "复算失败 · " + data["error"]}
    state = "INVALID_EVIDENCE" if issues else "RESEARCH_ONLY"
    with jobs.connect() as db:
        if sql(
            db,
            """INSERT INTO validation_reviews SELECT ?,?,?,?,?,?
               WHERE NOT EXISTS (SELECT 1 FROM validation_reviews
               WHERE run_id=? AND day=? AND phase='HISTORICAL_RESEARCH')
               ON CONFLICT DO NOTHING""",
            (run, week, "HISTORICAL_RESEARCH", state, encode(data), now, run, week),
        ).rowcount:
            for key, reason in issues.items():
                sql(
                    db,
                    "INSERT INTO profit_feedback VALUES(?,?,?,?,?,?)",
                    (
                        uuid4().hex,
                        run,
                        key,
                        "历史回测中心",
                        reason + "，核查原始事件后重新验证",
                        now,
                    ),
                )
            jobs.audit(db, run, "weekly-ledger-review", state)
            return True
    return False


def historical_review(db, run=None):
    row = sql(
        db,
        """SELECT r.body,r.created,r.state FROM validation_reviews r
        JOIN historical_evidence e ON e.run_id=r.run_id
        WHERE phase='HISTORICAL_RESEARCH' """
        + ("AND r.run_id=? " if run else "")
        + "ORDER BY e.created DESC,r.created DESC LIMIT 1",
        (run,) if run else (),
    ).fetchone()
    if row:
        return json.loads(row["body"]) | dict(
            created=row["created"], state=row["state"]
        )


def candidates(db):
    """Shared disclosure boundary for the workbench and KPI snapshots."""
    registry = []
    from .forward import stop_status

    stop = stop_status(db)
    for r in sql(
        db,
        """SELECT m.*,p.first_day,p.last_day,p.policy,v.evidence,v.reviewed_at,
            (SELECT sha256 FROM run_seals s WHERE s.run_id=m.run_id) AS model_seal,
            (SELECT body FROM validation_reviews a WHERE a.run_id=m.run_id
             AND phase='REALTIME_PAPER' AND a.state='NORMAL' ORDER BY day DESC LIMIT 1) AS receipt,
            (SELECT created FROM validation_reviews a WHERE a.run_id=m.run_id
             AND phase='REALTIME_PAPER' AND a.state='NORMAL' ORDER BY day DESC LIMIT 1) AS renewal,
            (SELECT seal FROM validation_shadow s WHERE s.run_id=m.run_id AND s.day=p.last_day) AS head,
            (SELECT max(day) FROM validation_shadow s WHERE s.run_id=m.run_id) AS latest_day,
            (SELECT count(*) FROM validation_shadow s WHERE s.run_id=m.run_id) AS n
            FROM model_registry m LEFT JOIN forward_plans p ON p.run_id=m.run_id
            LEFT JOIN forward_verdicts v ON v.run_id=m.run_id ORDER BY m.run_id""",
    ):
        run = r["run_id"]
        review = json.loads(r["evidence"] or "{}")
        proof = review.get("forward_execution") or {}
        plan = json.loads(r["policy"] or "{}")
        required = plan.get("sessions")
        released = bool(
            r["reviewed_at"]
            and required == STAGES[-1]
            and r["n"] == required
            and review.get("qualified") == required == proof.get("sessions")
            and proof.get("environment") == "REALTIME_SHADOW"
            and r["head"]
            and proof.get("head") == r["head"]
            and plan.get("binding")
            and proof.get("binding") == plan["binding"]
            and plan["binding"].get("run") == run
            and r["model_seal"]
            and plan["binding"].get("seal") == r["model_seal"]
            and plan["binding"].get("version")
            == r["version"] - (1 if r["state"] == "paper" else 0)
        )
        if not released:
            proof = {}
        reason = r["reason"]
        watch = profit_watch.current(db, run)
        stage = {
            "rejected": "REJECTED",
            "quarantined": "SUSPENDED",
            "candidate": "RESEARCH_ONLY",
            "validated": "BACKTEST_APPROVED",
            "shadow": "SHADOW_APPROVED",
        }.get(r["state"], "INSUFFICIENT_EVIDENCE")
        expiry = None
        if r["state"] == "paper":
            error = admission_error(db, run, r["version"])
            if not error:
                expiry = (
                    reviewed_at(r, r["version"]) + timedelta(days=EXPIRY_DAYS)
                ).isoformat()
            account = sql(
                db, "SELECT body FROM paper_accounts WHERE run_id=?", (run,)
            ).fetchone()
            if not error:
                error = (
                    (stop["reason"] or "全局风控已停止")
                    if stop["frozen"]
                    else (
                        json.loads(account["body"])["ledger"].get("frozen_reason")
                        if account
                        else "缺少模型来源账户"
                    )
                )
            stage = "SUSPENDED" if error else "PAPER_APPROVED"
            reason = error or reason
            if not error and not profit_watch.full_weight(db, run, r["version"]):
                stage = "WARNING" if watch == "WATCHLIST" else "LIMITED_PAPER"
                reason = "模拟目标权重减半，需连续 30 个交易日及通过账户复核"
            if watch in profit_watch.BLOCK:
                stage = "RESTRICTED" if watch == "DEGRADED" else watch
                reason = "前瞻监测限制新增风险"
        elif r["state"] == "shadow" and review and not released:
            stage, reason = "INVALID_EVIDENCE", "终检证据与登记或封存记录不匹配"
        elif r["state"] == "shadow" and review:
            stage = (
                "AWAITING_APPROVAL"
                if review.get("passed") and proof.get("passed")
                else "REJECTED"
            )
            reason = review.get("reason", "独立终检未通过")
        latest_watch = sql(
            db,
            "SELECT body FROM profit_watch WHERE run_id=? ORDER BY day DESC LIMIT 1",
            (run,),
        ).fetchone()
        measured = json.loads(latest_watch["body"]) if latest_watch else {}
        registry.append(
            dict(
                run=run,
                version=r["version"],
                registered_version=(plan.get("binding") or {}).get("version"),
                expires_at=expiry,
                state=stage,
                reason=reason,
                watch=watch,
                first=r["first_day"],
                last=r["last_day"],
                sessions=r["n"],
                required=required,
                pending=next((v for v in STAGES if r["n"] < v), None),
                released=released,
                latest_day=r["latest_day"],
                reviewed_at=r["reviewed_at"] if released else None,
                minimum_excess=proof.get("minimum_excess"),
                executable=stage in {"PAPER_APPROVED", "LIMITED_PAPER", "WARNING"},
                observed=proof.get("ensemble"),
                excess=proof.get("interval"),
                economic_net=proof.get("after_operations"),
                periods=proof.get("periods"),
                paper=measured
                if measured.get("source") == "REALTIME_PAPER"
                and measured.get("version") == r["version"]
                else None,
            )
        )
    return registry


def overview(db):
    """Return progress, never unblinded interim outcomes for open holdouts."""
    counts = dict(factor=0, strategy=0, model=0, portfolio=0)
    for r in sql(db, "SELECT topic,body FROM profit_triggers"):
        data = json.loads(r["body"])
        counts[r["topic"]] = counts.get(r["topic"], 0) + (data.get("count") or 0)
    registry = candidates(db)
    archive = None
    latest = jobs.data_root() / "history" / "latest.json"
    if latest.exists():
        from .center_rights import archive as check_rights
        from .backtest_data import catalog

        try:
            from .center_governance import windows
            meta, daily, today, last = catalog(jobs.data_root())
            window = windows(jobs.data_root(), meta["snapshot"], str(today))[-1]
            member = meta["members"]
            expected = int(daily.expected.sum())
            archive = dict(
                dataset=meta["snapshot"],
                index=[meta["index"]["start"], meta["index"]["end"]],
                index_checked=meta["index"].get("checked"),
                index_divergent=meta["index"].get("differences_gt_005"),
                full=[daily[daily.ohlcv > 0].index[0], last],
                rolling=window,
                expected=expected,
                missing=member["missing"],
                excluded=member.get("excluded"),
                observed=member["observed"],
                full_ohlcv=member["full_ohlcv"],
                tickers=member["tickers"],
                delisting=None,
                corporate_actions=None,
            )
            check_rights("training", "factor", "backtest", "validation")
        except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
            archive = dict(archive or {}, limitation=str(error)[:180])
    return dict(
        archive=archive,
        minimum_excess=minimum_excess(),
        expiry_days=EXPIRY_DAYS,
        review_days=REVIEW_DAYS,
        reviewed=counts,
        candidates=registry,
        milestones=STAGES,
        audit=historical_review(db),
        approved=sum(x["state"] == "PAPER_APPROVED" for x in registry),
        limited=sum(x["state"] in {"LIMITED_PAPER", "WARNING"} for x in registry),
        shadow=sum(x["state"] == "SHADOW_APPROVED" for x in registry),
        rejected=sum(x["state"] == "REJECTED" for x in registry),
        alerts=sum(
            x["state"] in {"SUSPENDED", "RESTRICTED", "RETIRED"}
            or x["watch"] == "WATCHLIST"
            for x in registry
        ),
    )
