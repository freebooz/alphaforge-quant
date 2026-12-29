"""Read-only system review, keyed by material business evidence, never by clock ticks."""

import json
from afq.jobs import sql
from . import gate
from .contracts import encode, sha, policy_hash
from .workflow import enqueue, event, evidence, proof


def verify_snapshot(source):
    data = json.loads(source)
    items = data["items"]
    if (
        not items
        or sum(i["weight"] for i in items) != 100
        or len({i["id"] for i in items}) != len(items)
        or any(
            i["status"] not in {"PENDING", "FAILED", "PASSED"}
            or type(i["weight"]) is not int
            or i["weight"] <= 0
            or i["status"] == "PASSED"
            and not i["evidence"]
            for i in items
        )
    ):
        raise ValueError("INVALID_REVIEW")
    return dict(
        artifact_digest=sha(source),
        score=sum(i["weight"] for i in items if i["status"] == "PASSED"),
        evidence_coverage=sum(i["weight"] for i in items if i["status"] != "PENDING")
        / 100,
    )


def _ledger_review(db, state, result):
    """Freeze one incident for read-only review even if the failed fill was rolled back."""
    obs = result["observations"]
    errors, faults = sorted(obs["account_errors"]), sorted(obs["account_faults"])
    incident = dict(
        mismatches=len(errors), isolated=len(faults),
        digest=sha(encode([errors, faults, obs.get("fault_digest")])),
        action="P0 复核账务异常及隔离范围，给出修复建议和恢复前验证步骤，禁止修改账户或自动解除隔离。",
    )
    signature = sha(encode([policy_hash(), state["version"], incident]))
    if not event(db, "RISK_EVENT", "账务异常或模拟账户隔离", dedup="ledger-" + signature):
        return
    summary = dict(
        items=result["engineering"]["items"], ledger_incident=incident,
        veto_issues=result["veto_issues"], live_trading_enabled=result["live_trading_enabled"],
    )
    source = encode(summary)
    check = verify_snapshot(source)
    if any(result["engineering"][k] != check[k] for k in ("score", "evidence_coverage")):
        raise ValueError("REVIEW_SCORE_MISMATCH")
    ref = evidence(db, "REVIEW_INPUT", summary)
    task = enqueue(
        db, "SYSTEM_REVIEW", gate.REVIEW, state["version"], artifact=source,
        refs=[ref], extra={"signature": signature, "ledger_incident": incident["digest"]},
    )
    if task:
        sql(db, "UPDATE automation_tasks SET priority='P0' WHERE id=?", (task,))


def schedule_review(db, state, result):
    obs = result["observations"]
    if not state["paused"] and (obs["account_errors"] or obs["account_faults"]):
        _ledger_review(db, state, result)
    if (
        state["paused"]
        or sql(
            db,
            """SELECT 1 FROM automation_tasks WHERE status IN
        ('PENDING','READY','RUNNING','EVALUATING','CANDIDATE_READY')""",
        ).fetchone()
    ):
        return
    probe = sql(
        db,
        """SELECT result FROM automation_regressions WHERE version=?
        ORDER BY created_at DESC LIMIT 1""",
        (state["version"],),
    ).fetchone()
    if not probe or not probe["result"]:
        return
    regression = json.loads(probe["result"])
    if regression.get("exit_code") not in (0, 1):
        return
    inv = result["investment_capability"]
    days = inv["forward_trading_days"] or 0
    items = result["engineering"]["items"]
    account = sql(db, "SELECT count(*) AS n FROM sim_accounts").fetchone()["n"]
    summary = {
        "items": items,
        "menu_groups": obs["menu_groups"],
        "menu_routes": obs["menu_routes"],
        "missing_capabilities": result["missing_capabilities"],
        "dual_agent": result["dual_agent"],
        "live_trading_enabled": result["live_trading_enabled"],
        "model_admission": obs["model_admission"],
        "model_states": sorted({m["state"] for m in obs["models"]}),
        "simulation_accounts": account,
        "investment_capability": inv,
        "predictions_recorded": obs["predictions_recorded"],
        "outcomes_recorded": obs["outcomes_recorded"],
        "validation": result["pending_validation"],
        "veto_issues": result["veto_issues"],
        "invalid_evidence": result["invalid_evidence"],
        "historical_audit": obs.get("historical_audit"),
        "regression": {
            k: regression.get(k) for k in ("passed", "count", "failures", "suites")
        },
        "release_states": [
            dict(row)
            for row in sql(
                db,
                "SELECT status,reason FROM automation_releases ORDER BY created_at DESC LIMIT 6",
            )
        ],
    }
    # Do not spend a model invocation on a new build, daily tick, changed
    # session ID, or P&L fluctuation alone. A new failed gate is material.
    signature = sha(
        encode(
            [
                policy_hash(),
                [(i["id"], i["status"]) for i in items],
                summary["model_admission"],
                summary["model_states"],
                bool(account),
                summary["menu_groups"],
                summary["menu_routes"],
                summary["dual_agent"],
                summary["veto_issues"],
                summary["invalid_evidence"],
                summary["historical_audit"],
                summary["regression"]["failures"],
                summary["release_states"],
                inv["status"],
                [d for d in (1, 30, 90, 252) if days >= d],
            ]
        )
    )
    prior = sql(
        db,
        """SELECT contract, status, version, reason, result_id FROM automation_tasks
        WHERE kind='SYSTEM_REVIEW' ORDER BY created_at DESC LIMIT 1""",
    ).fetchone()
    if prior and json.loads(prior["contract"])["observation"]["signature"] == signature:
        if prior["status"] == "COMPLETED":
            result["observations"]["independent_review"] = dict(
                reference=prior["result_id"],
                version=prior["version"],
                status=prior["reason"],
            )
        if prior["reason"] != "STALE_BASELINE" or prior["version"] == state["version"]:
            return
    source = encode(summary)
    if len(source.encode()) > 32000:
        return
    check = verify_snapshot(source)
    if any(
        result["engineering"][k] != check[k] for k in ("score", "evidence_coverage")
    ):
        raise ValueError("REVIEW_SCORE_MISMATCH")
    ref = evidence(db, "REVIEW_INPUT", summary)
    enqueue(
        db,
        "SYSTEM_REVIEW",
        gate.REVIEW,
        state["version"],
        artifact=source,
        refs=[ref],
        extra={"signature": signature},
    )


def review_notes(db, result):
    review = result["observations"].get("independent_review")
    if not review:
        return []
    item = proof(db, review["reference"])["result"]
    return [
        f"Agent B 独立复核 {review['reference']} · {item['status']}",
        item["finding"],
        *item["risks"],
        *item["acceptance"],
    ]
