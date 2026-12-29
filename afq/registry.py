"""Review and quarantine of local research candidates. No deployment capability."""

from . import jobs
from .forward import encode, replace
from .execution import Ledger
from .policy import VERSION
from . import trials


def get(run):
    with jobs.connect() as db:
        row = jobs.sql(
            db, "SELECT * FROM model_registry WHERE run_id=?", (run,)
        ).fetchone()
        if row is None:
            raise ValueError("旧版实验未登记，保持只读")
        return dict(row)


def transition(run, version, target, actor, reason):
    before = get(run)
    if before["version"] != version:
        raise ValueError("候选版本冲突")
    old = before["state"]
    if target == "quarantined":
        if actor not in ("risk", "system") or old == "quarantined":
            raise ValueError("无法执行回退")
    else:
        if actor != "validator":
            raise ValueError("仅独立验证员可执行")
        report = jobs.sealed_report(run)
        if target != "rejected":
            if (report["protocol"].get("learning") or {}).get("network"):
                from .center_rights import snapshot
                snapshot(report["snapshot"],"training","factor","validation","backtest","paper","risk")
            if {"candidate": "validated", "validated": "shadow", "shadow": "paper"}.get(
                old
            ) != target:
                raise ValueError("当前状态不允许该转换")
            if (
                report["protocol"]["version"] != VERSION
                or not report["diagnostics"]["direction_ok"]
                or report["gate"]["status"] != "candidate"
                or report["interval"]["low"] <= 0
                or report["paper"]["strategies"]["ensemble"]["metrics"]["net_return"]
                <= report["paper"]["strategies"]["equal"]["metrics"]["net_return"]
            ):
                raise ValueError("独立复算、方向、超额置信下界或扣费后对照未通过")
            if target == "paper":
                from .supervision import review

                if report.get("competition", {}).get("blockers") != []:
                    raise ValueError("缺少通过复核的逐折退化、成本与容量证据")

                if any(
                    not report[phase]["strategies"][key]["metrics"].get("trades", 0)
                    or report[phase]["strategies"][key]["frozen"]
                    for phase in ("paper", "backtest")
                    for key in ("ensemble", "equal")
                ):
                    raise ValueError("无有效成交或历史风控未通过")
                summary = review(run, report)
                if not summary["passed"]:
                    raise ValueError(summary["reason"])
        elif old not in ("candidate", "validated", "shadow", "paper"):
            raise ValueError("候选状态不允许拒绝")
    with jobs.connect() as db:
        result = jobs.sql(
            db,
            "UPDATE model_registry SET state=?,reason=?,version=version+1 WHERE run_id=? AND version=? AND state=?",
            (target, reason, run, version, old),
        )
        if not result.rowcount:
            raise ValueError("候选已更新")
        if target in ("validated", "shadow", "paper"):
            trials.require_entry(db, run, report)
            from .profit_watch import require_promotion
            require_promotion(db,run,report,target)
        if target == "shadow":
            from .validation_protocol import binding
            trials.reserve(db, run, report["snapshot"]["end"],
                           binding=binding(db, run, version + 1, report))
        if target == "paper":
            if not summary.get("plan") or not summary.get("sealed"):
                raise ValueError("未完成独立影子终检")
        if (
            target == "paper"
            and not jobs.sql(
                db,
                "UPDATE paper_accounts SET version=version WHERE run_id=? AND version=?",
                (run, summary["account_version"]),
            ).rowcount
        ):
            raise ValueError("评估后账户发生变化，请复核")
        if target in ("quarantined", "rejected"):
            if (
                old == "shadow"
                and jobs.sql(
                    db, "SELECT 1 FROM forward_plans WHERE run_id=?", (run,)
                ).fetchone()
                and not jobs.sql(
                    db, "SELECT 1 FROM forward_verdicts WHERE run_id=?", (run,)
                ).fetchone()
            ):
                trials.finish(
                    db,
                    run,
                    dict(passed=False, reason="独立终检提前终止", target=target),
                )
            import json

            rec = jobs.sql(
                db, "SELECT * FROM paper_accounts WHERE run_id=?", (run,)
            ).fetchone()
            if rec:
                body = json.loads(rec["body"])
                ledger = Ledger.restore(body["ledger"])
                ledger.freeze(reason)
                body.update(ledger=ledger.dump(), pending=None, qualified_days=0)
                replace(db, run, rec["version"], body)
        jobs.audit(
            db,
            run,
            "model-state",
            encode(
                dict(
                    before=old,
                    after=target,
                    actor=actor,
                    reason=reason,
                    version=version,
                )
            ),
        )
    return get(run)
