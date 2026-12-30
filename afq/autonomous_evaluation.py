"""Read-only V3 verification. Never execute candidate code or use an Agent's score."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import json
import math
import os
from pathlib import Path

from .data import digest, sessions, HORIZON, utc
from .jobs import sql
from .sim_cost_audit import CostReplay

_ROOT = Path(__file__).resolve().parents[1] / "automation"
REGISTRY = json.loads((_ROOT / "goals/capability-registry.json").read_text(encoding="utf8"))
DUAL = (
    "agent_a_execution_verified",
    "agent_b_execution_verified",
    "automatic_wakeup_verified",
    "task_handover_verified",
    "session_isolation_verified",
    "permission_isolation_verified",
    "anti_cheating_verified",
    "context_recovery_verified",
    "duplicate_prevention_verified",
    "budget_control_verified",
)
INVALID = (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, IndexError)


def _check(ok):
    if not ok:
        raise ValueError("evidence mismatch")


def _time(value):
    t = datetime.fromisoformat(value)
    _check(t.tzinfo is not None)
    return t


def _ledger(db, row, predictions):
    """Reprice each fill independently of BUY/SELL/FEE and the stored ending balance."""
    _check(digest(row["body"].encode()) == row["checksum"])
    b = json.loads(row["body"])
    _check(all(b[k] == row[k] for k in ("id", "mode", "name")))
    uid = b["id"]
    costs = CostReplay(b["costing"]) if b.get("accounting_version") == 4 else None
    cash = balance = frozen = fees = seq = capital = 0
    holdings, due, dividends = Counter(), Counter(), {}
    orders, pending, signals = {}, {}, {}
    fills, linked, matured, reviewed = set(), set(), set(), set()
    capacity, actions = Counter(), set()
    counts = Counter()
    filled_orders = set()
    linked_orders = set()
    order_signals = set()
    risk_ratios = []
    chain = ""
    for rec in sql(db, "SELECT * FROM sim_events WHERE account=? ORDER BY seq", (uid,)):
        e = json.loads(rec["body"])
        seq += 1
        k, oid, s = e["kind"], e["order_id"], e["symbol"]
        _check((seq == 1) == (k == "INITIAL"))
        key = oid + "/" + e["event"] if k == "FILL" else str(seq)
        _check(
            rec["seq"] == seq == e["seq"]
            and rec["event_key"] == key
            and str(e["at"]) == rec["occurred"]
            and all(e[f] == rec[f] for f in ("kind", "symbol", "order_id"))
        )
        if b.get("accounting_version") == 4:
            _check(
                e["event_id"] == f"{uid}:{seq}" and e["account_id"] == uid and e["processed_at"] == e["at"]
            )
        if k in ("RENAME", "SPLIT", "DIVIDEND_RECEIVABLE"):
            _check(e["source_id"] not in actions)
            actions.add(e["source_id"])
        chain = digest((chain + rec["body"]).encode())
        if "delta" in e and "before" in e:
            _check(type(e["delta"]) is int and e["before"] == balance)
            balance += e["delta"]
            _check(balance == e["after"] and balance >= 0)
        if k in ("INITIAL", "DEPOSIT", "WITHDRAWAL"):
            if k == "INITIAL":
                _check(seq == 1 and e["delta"] == b["initial"] > 0)
            capital += e["delta"]
            cash += e["delta"]
        elif k == "DIVIDEND_RECEIVABLE":
            _check(e["source_id"] not in dividends and e["amount"] > 0)
            dividends[e["source_id"]] = e["amount"]
        elif k == "DIVIDEND_PAID":
            _check(dividends.pop(e["source_id"]) == e["delta"])
            cash += e["delta"]
        elif k == "SETTLED":
            _check(due.pop(e["due"]) == e["amount"])
        elif k in ("FREEZE", "RELEASE"):
            frozen += e["change"]
            _check(frozen == e["frozen"] >= 0)
        elif k == "DECISION" and b["mode"] == "auto":
            v = e["signal"]
            if v["approved"] and v["id"] in predictions:
                p = predictions[v["id"]]
                ctx = v["context"]
                pos = ctx["position"]
                _check(
                    p["symbol"] == s
                    and ctx["model"] == p["run"]
                    and v["probability"] == p["probability"]
                    and v["expected_return"] == p["expected"]
                    and ctx["version"] == p["version"]
                    and e["snapshot"] == p["snapshot"]
                    and p["registered"] <= e["at"] < p["expires"]
                    and ctx["factor_version"] == p["factor_version"]
                    and p["factor_version"]
                    and ctx["factors"] == p["factors"]
                    and p["factors"]
                    and p["complete"] is True
                    and all(math.isfinite(x) for x in p["factors"].values())
                    and ctx["checks"]
                    and all(c["passed"] is True for c in ctx["checks"])
                    and pos["held"] == holdings[s]
                    and pos["net"]
                    == pos["target_qty"] - pos["held"] - pos["pending_buy"] + pos["pending_sell"]
                )
                _check(v["delta"] * pos["net"] > 0 and abs(v["delta"]) <= abs(pos["net"]))
                if v["delta"] > 0:
                    _check(ctx["expected_net"] > 0 and v["delta"] <= ctx["risk"]["allowance"])
                    counts["opportunity"] += 1
                signals[v["id"]] = v["delta"]
                if v["delta"] > 0 and ctx["risk"].get("plan_loss") is not None:
                    nav = (ctx.get("account") or {}).get("nav")
                    if nav and nav > 0:
                        risk_ratios.append(ctx["risk"]["plan_loss"] / nav)
        elif k == "CREATED":
            _check(oid and oid not in orders and e["order"]["symbol"] == s)
            orders[oid] = dict(e["order"], phase="CREATED")
            signal = orders[oid].get("signal")
            if signal and signal in signals:
                counts["duplicates"] += int(signal in order_signals)
                order_signals.add(signal)
            elif b["mode"] == "auto":
                counts["unlinked_orders"] += 1
        elif k == "RISK_REJECTED" and oid == "":
            # A locked trading direction or missing subscription can reject an intent
            # at the API boundary, before an order exists.
            _check(s and isinstance(e.get("intent"), str) and e["intent"] and e.get("reason")
                   and all(key not in e for key in ("order", "left", "delta", "reserve")))
            counts["rejected"] += 1
        elif k in ("PENDING_RISK_CHECK", "PENDING_SUBMIT", "SUBMITTED", "ACCEPTED", "RISK_REJECTED"):
            prior = {
                "PENDING_RISK_CHECK": "CREATED",
                "PENDING_SUBMIT": "PENDING_RISK_CHECK",
                "SUBMITTED": "PENDING_SUBMIT",
                "ACCEPTED": "SUBMITTED",
                "RISK_REJECTED": "PENDING_RISK_CHECK",
            }
            _check(orders[oid]["phase"] == prior[k])
            orders[oid]["phase"] = k
            if k == "ACCEPTED":
                _check(e["left"] == orders[oid]["qty"] > 0)
                pending[oid] = e["left"]
            elif k == "RISK_REJECTED":
                _check(e["reason"])
                counts["rejected"] += 1
        elif k == "FILL":
            o = orders[oid]
            n, px, fee = e["quantity"], e["price"], e["fee"]
            _check(
                all(type(x) is int for x in (n, px, fee))
                and px > 0
                and fee >= 0
                and 0 < abs(n) <= pending[oid]
                and (n > 0) == o["buy"]
                and o["symbol"] == s
                and o["submitted"] <= e["submitted"] < e["market_at"] <= e["received"] <= e["at"]
                and key not in fills
                and e["execution_id"] == key
                and e["feed"] in ({"replay"} if b["mode"] == "replay" else {"iex", "sip"})
            )
            identity = (s, e["feed"], e["event"])
            capacity[identity] += abs(n)
            _check(capacity[identity] * 1000 <= e["capacity_basis"])
            fills.add(key)
            cash -= n * px + fee
            fees += fee
            holdings[s] += n
            pending[oid] -= abs(n)
            if e["due"]:
                _check(n < 0)
                due[e["due"]] += -n * px - fee
            _check(holdings[s] == e["held"] >= 0 and balance == cash and cash >= frozen + sum(due.values()))
            pid = e.get("signal")
            if pid in signals:
                _check(pid == o["signal"] and signals[pid] == (o["qty"] if n > 0 else -o["qty"]))
                linked.add(pid)
                linked_orders.add(oid)
                counts["linked_fills"] += 1
        elif k == "PARTIALLY_FILLED":
            _check(e["left"] == pending[oid] > 0)
        elif k in ("FILLED", "CANCELLED", "EXPIRED"):
            _check(pending.pop(oid) == e["left"] and (k != "FILLED" or not e["left"]))
            if k == "FILLED":
                filled_orders.add(oid)
        elif k == "RENAME":
            holdings[e["new_symbol"]] += holdings.pop(s, 0)
        elif k == "SPLIT":
            _check(holdings[s] * Fraction(e["ratio"]) == e["held"] > 0)
            holdings[s] = e["held"]
        elif k == "REVIEW":
            _check(oid in orders and not orders[oid]["buy"] and holdings[s] == 0)
            reviewed.add(oid)
        elif k == "OUTCOME" and e.get("prediction_id") in linked:
            pid = e["prediction_id"]
            if predictions[pid]["actual"] is not None:
                _check(pid not in matured and predictions[pid]["actual"] == e["actual"])
                matured.add(pid)
        if costs:
            costs.apply(e, orders)
    positions = b["positions"]
    credit = sum(dividends.values())
    reconciliation = None
    if costs:
        reconciliation = costs.finish(b)
        mv, basis = reconciliation["market_cents"], reconciliation["basis_cents"]
        unsettled = sum(due.values())
        reconciliation.update(
            initial_cents=b["initial"], capital_cents=capital, fees_cents=fees, frozen_cents=frozen,
            execution_cost_cents=fees + sum(costs.costs.values()),
            settled_cents=cash - unsettled, available_cents=cash - unsettled - frozen,
            unsettled_cents=unsettled, receivable_cents=credit, nav_cents=cash + mv + credit,
            positions={s: n for s, n in holdings.items() if n},
        )
    else:
        mv = sum(p["qty"] * p["mark"] for p in positions.values())
        basis = sum(p["basis"] for p in positions.values())
    _check(
        seq == b["seq"] > 0
        and chain == b["chain"]
        and balance == cash == b["cash"]
        and fees == b["fees"]
        and capital == b["capital"]
        and len(fills) == b["fills"]
        and frozen == b["frozen"] == sum(o["reserve"] for o in b["orders"].values())
        and pending == {k: o["left"] for k, o in b["orders"].items()}
        and due == Counter(b["due"])
        and cash >= frozen + sum(due.values())
        and holdings == Counter({s: p["qty"] for s, p in positions.items()})
        and sum(dividends.values()) == b["credit"]
        and cash - capital == b["realized"] - basis
    )
    return dict(
        account=uid,
        mode=b["mode"],
        model=b["model"],
        version=b["version"],
        strategy=b["strategy"],
        status=b["status"],
        seq=seq,
        chain=chain,
        cash_cents=cash,
        pnl_cents=cash + mv + credit - capital,
        reconciliation=reconciliation,
        fills=len(fills),
        closed=len(reviewed),
        signal_count=len(signals),
        linked_fills=counts["linked_fills"],
        completed_orders=len(linked_orders & filled_orders),
        duplicate_orders=counts["duplicates"],
        unlinked_orders=counts["unlinked_orders"],
        max_trade_risk=max(risk_ratios) if risk_ratios and len(risk_ratios) == counts["opportunity"] else None,
        matured=len(matured),
        rejected=counts["rejected"],
        opportunities=counts["opportunity"],
    )


def verify_saved(db, book):
    """Cross-check the saved account inside its caller's transaction."""
    if book.get("accounting_version") != 4:
        return
    row = sql(db, "SELECT * FROM sim_accounts WHERE id=?", (book["id"],)).fetchone()
    _check(row is not None and row["body"] and json.loads(row["body"]) == book)
    try:
        return _ledger(db, row, {})
    except (KeyError, TypeError, ArithmeticError, AttributeError, IndexError) as exc:
        raise ValueError("独立核对所需的账务字段无效") from exc


def _receipts(db):
    valid = {}
    for r in sql(
        db,
        """SELECT f.day,f.received,f.sha256,f.payload,c.parent_id,c.chosen_at
        ,c.sha256 AS chosen FROM feed_choices c LEFT JOIN feed_candidates f
        ON f.stream_id=c.stream_id AND f.day=c.day AND f.lane=c.lane WHERE c.lane='timely'""",
    ):
        _check(digest(r["payload"].encode()) == r["sha256"] == r["chosen"])
        key = (r["day"], r["parent_id"])
        # Do not pick whichever stream gives the best forecast.
        valid[key] = (_time(r["received"]), _time(r["chosen_at"])) if key not in valid else None
    return valid


def _forecast_evidence(db, receipts, now):
    """Keep versions separate. A backfill, a shadow or a late forecast never earns a day."""
    cohorts = defaultdict(set)
    predictions = {}
    for r in sql(
        db,
        """SELECT d.* FROM paper_days d JOIN run_seals s ON d.run_id=s.run_id
        JOIN model_registry m ON d.run_id=m.run_id ORDER BY d.run_id,d.day""",
    ):
        day, run = r["day"], r["run_id"]
        record = json.loads(r["body"])
        if (
            record.get("model_state") != "paper"
            or record.get("archive") is not False
            or not all(record.get(k) is True for k in ("prospective", "timely", "reconciled"))
        ):
            continue
        prior = sql(
            db,
            """SELECT snapshot FROM paper_days WHERE run_id=? AND day<?
                    ORDER BY day DESC LIMIT 1""",
            (run, day),
        ).fetchone()
        receipt = receipts.get((day, prior["snapshot"])) if prior else None
        if not receipt:  # no matching prior snapshot in this dataset
            continue
        start = datetime.fromisoformat(day)
        cal = sessions(day, start + timedelta(days=60))
        registered = _time(record["recorded_at"])
        close, expires = cal.close.iloc[0], cal.open.iloc[1]
        _check(
            record["day"] == day == str(cal.index[0].date())
            and close <= receipt[0] <= receipt[1] <= registered <= now
            and close + timedelta(minutes=5) <= registered < expires
        )
        signals = {v["id"]: v for v in record["signals"]}
        _check(len(signals) == len(record["signals"]))
        found = set()
        for p in sql(
            db,
            """SELECT f.id,f.symbol,f.body,a.body AS actual FROM paper_forecasts f
            LEFT JOIN paper_actuals a ON a.id=f.id AND a.run_id=f.run_id
            WHERE f.run_id=? AND f.decision=? AND f.model='fold-4'""",
            (run, day),
        ):
            pid = p["id"]
            pred, v = json.loads(p["body"]), signals[pid]
            _check(
                pred["id"] == pid == f"{run}-{day}-{p['symbol']}-forward"
                and pred["symbol"] == v["symbol"] == p["symbol"]
                and pred["decision"] == day
                and pred["snapshot"] == r["snapshot"]
                and pred["environment"] == "shadow"
                and pred["horizon"] == HORIZON
                and _time(pred["as_of"]) <= receipt[0]
                and _time(pred["recorded_at"]) == registered
                and _time(pred["expires_at"]) == expires
                and 0 <= pred["probability"] <= 1
                and math.isfinite(pred["expected_return"])
                and v["probability"] == pred["probability"]
                and v["expected_return"] == pred["expected_return"]
            )
            outcome = None
            if p["actual"]:
                a = json.loads(p["actual"])
                _check(
                    a["entry"] == str(cal.index[1].date())
                    and a["exit"] == str(cal.index[HORIZON].date())
                    and cal.close.iloc[HORIZON] <= _time(a["ready_at"]) <= now
                    and math.isfinite(a["observed_return"])
                    and math.isclose(
                        a["error"], a["observed_return"] - pred["expected_return"], abs_tol=1e-12
                    )
                )
                end = sql(
                    db,
                    """SELECT snapshot,body FROM paper_days WHERE run_id=? AND day=?""",
                    (run, a["exit"]),
                ).fetchone()
                if end and end["snapshot"] == a["snapshot"]:
                    terminal = json.loads(end["body"])
                    if terminal.get("archive") is False and terminal.get("timely") is True:
                        outcome = a["observed_return"]
            cohort = run, record["model_version"]
            predictions[pid] = dict(
                run=run,
                version=cohort[1],
                symbol=p["symbol"],
                snapshot=r["snapshot"],
                registered=int(registered.timestamp() * 1000),
                expires=int(expires.timestamp() * 1000),
                factors=v.get("factor_values"),
                complete=v.get("factor_complete"),
                factor_version=v.get("factor_set_version"),
                probability=pred["probability"],
                expected=pred["expected_return"],
                actual=outcome,
            )
            found.add(pid)
        _check(found and found == set(signals))
        cohorts[cohort].add(day)
    completed = defaultdict(list)
    for p in predictions.values():
        if p["actual"] is not None:
            completed[p["run"], p["version"]].append(p)
    return predictions, [
        dict(
            run_id=k[0],
            version=k[1],
            days=len(days),
            start=min(days),
            end=max(days),
            metrics=_metrics(completed[k]),
        )
        for k, days in cohorts.items()
    ]


def _metrics(rows):
    """Recompute diagnostics from paired forecasts. Empty denominators stay unknown."""
    n = len(rows)

    def ratio(x, y):
        return x / y if y else None

    tp = sum(r["probability"] > 0.5 and r["actual"] > 0 for r in rows)
    positives = sum(r["probability"] > 0.5 for r in rows)
    actual = sum(r["actual"] > 0 for r in rows)
    errors = [r["expected"] - r["actual"] for r in rows]
    _check(all(math.isfinite(e * e) for e in errors))
    return dict(
        samples=n,
        direction_accuracy=ratio(n - positives - actual + 2 * tp, n),
        precision=ratio(tp, positives),
        recall=ratio(tp, actual),
        f1=ratio(2 * tp, positives + actual),
        brier=ratio(sum((r["probability"] - int(r["actual"] > 0)) ** 2 for r in rows), n),
        mae=ratio(sum(map(abs, errors)), n),
        rmse=math.sqrt(math.fsum(x * x for x in errors) / n) if n else None,
    )


def _experiments(db):
    """Only count completed, pre-registered training with matching job parameters."""
    runs = []
    for row in sql(
        db,
        """SELECT j.id,j.run_id,j.params,t.specification,t.submitted_at,
        a.started_at,a.protocol,s.sha256,s.verified_at FROM jobs j
        JOIN trial_registry t ON t.job_id=j.id JOIN trial_attempts a ON a.job_id=j.id
        AND a.run_id=j.run_id JOIN run_seals s ON s.run_id=a.run_id WHERE j.state='done'
        ORDER BY s.verified_at DESC""",
    ):
        spec = json.loads(row["specification"])
        protocol = json.loads(row["protocol"])
        if (
            _time(row["submitted_at"]) <= _time(row["started_at"]) <= _time(row["verified_at"])
            and spec.get("job_parameters_sha256") == digest(row["params"].encode())
            and protocol.get("spec") == spec
            and protocol.get("job") == row["id"]
            and len(row["sha256"]) == 64
        ):
            runs.append(row["run_id"])
    return runs


def _score(proofs, failed):
    items = []
    for group, atoms in REGISTRY["groups"]:
        for key, weight, name in atoms:
            passed = bool(proofs.get(key))
            status = "FAILED" if key in failed else "PASSED" if passed else "PENDING"
            items.append(
                dict(
                    id=key,
                    name=name,
                    group=group,
                    weight=weight,
                    status=status,
                    evidence=failed.get(key) or proofs.get(key) or None,
                )
            )
    _check(sum(i["weight"] for i in items) == 100 and len(set(i["id"] for i in items)) == len(items))
    score = sum(i["weight"] for i in items if i["status"] == "PASSED")
    tested = [i for i in items if i["status"] != "PENDING"]
    coverage = sum(i["weight"] for i in tested) / 100
    return dict(
        score=score,
        evidence_coverage=coverage,
        test_pass_rate=sum(i["status"] == "PASSED" for i in tested) / len(tested) if tested else None,
        critical_test_pass_rate=(sum(i["status"] == "PASSED" for i in items) / len(items)
                                 if tested else None),
        status="FAILED" if failed else "PENDING" if coverage < 1 else "PASSED",
        items=items,
    )


def decision(r, thresholds):
    """Apply hard gates in order. Returns (demonstrated level, next action)."""
    if r["live_trading_enabled"]:
        return "L0", "SAFETY_BLOCKED"
    if r["veto_issues"]:
        return "L0", "FAILED"
    if r["invalid_evidence"]:
        return "UNASSESSED", "INVALID_EVIDENCE"
    eng, op = r["engineering"], r["autonomous_operation"]
    inv, evo = r["investment_capability"], r["self_evolution"]
    passed = {a["id"] for a in eng["items"] if a["status"] == "PASSED"}
    level = "L0"
    if {
        "receipt",
        "point_in_time",
        "forecast",
        "decision",
        "execution",
        "cash",
        "positions",
        "order_gate",
        "event_chain",
    } <= passed:
        level = "L1"
        if {"factors", "opportunity", "sizing", "exit", "lineage", "actual"} <= passed:
            level = "L2"
    if not thresholds:
        return level, "BLOCKED"
    if not all(r["dual_agent"].get(key) is True for key in DUAL):
        return level, "AUTOMATION_INCOMPLETE"
    if (
        level != "L2"
        or eng["score"] < 95
        or eng["evidence_coverage"] != 1
        or r["critical_issues"]
        or eng.get("critical_test_pass_rate") != 1
    ):
        return level, "CONTINUE_DEVELOPMENT"
    if "stress" not in passed or op.get("uncontrolled_risk_events") != 0:
        return level, "RISK_CONTROL_FAILED"
    if (
        op.get("calendar_days") is None
        or op["calendar_days"] < 7
        or op.get("critical_task_completion_rate") != 1
        or op.get("manual_interventions") != 0
        or op["accounting_errors"] != 0
        or op["duplicate_orders"] != 0
    ):
        return level, "CONTINUE_OPERATION_VALIDATION"
    if (
        evo.get("rollback_verified") is not True
        or not evo.get("accepted_candidates")
        or not evo.get("rejected_candidates")
        or "invalid_rejected" not in passed
    ):
        return "L3", "CONTINUE_EVOLUTION_VALIDATION"
    if inv["forward_trading_days"] < 252:
        return "L4", "WAITING_FOR_MARKET_DATA"
    try:
        if not (
            thresholds["minimum_predictions"] > 0
            and thresholds["minimum_trades"] > 0
            and thresholds["minimum_excess_return"] >= 0
            and 0 < thresholds["maximum_drawdown"] < 1
            and 0 < thresholds["single_trade_risk"] < 1
            and inv["forward_trading_days"] >= thresholds.get("observation_days", 252)
            and thresholds["benchmark"]
            and thresholds["statistical_test"]
            and _time(thresholds["registered_at"]) < _time(inv["first_prediction"])
        ):
            return "L4", "BLOCKED"
        if (
            inv["statistical_evidence"] != "SUFFICIENT"
            or inv["statistical_test"] != thresholds["statistical_test"]
            or inv["completed_predictions"] < thresholds["minimum_predictions"]
            or inv["completed_trades"] < thresholds["minimum_trades"]
            or inv["unseen_data_verified"] is not True
        ):
            return "L4", "INSUFFICIENT_EVIDENCE"
        if not (
            inv["costs_reconciled"] is True
            and inv["net_return"] > 0
            and inv["benchmark"] == thresholds["benchmark"]
            and inv["net_return"] - inv["benchmark_return"] > thresholds["minimum_excess_return"]
            and 0 <= inv["maximum_drawdown"] <= thresholds["maximum_drawdown"]
            and 0 <= inv["max_trade_risk"] <= thresholds["single_trade_risk"]
            and inv["cross_cycle_verified"] is True
        ):
            return "L4", "RESEARCH_REQUIRED"
    except INVALID:
        return "L4", "BLOCKED"
    if evo.get("forward_improvement_verified") is not True or "improvement" not in passed:
        return "L4", "CONTINUE_EVOLUTION_VALIDATION"
    return "L5", "GOAL_ACHIEVED"


def evaluate(db, version: str, dual: dict, cost: dict, *, defer=False) -> dict:
    """Use the caller's snapshot/transaction. No writes, retries or model/API calls."""
    policy = json.loads((_ROOT / "config/policy.json").read_text(encoding="utf8"))
    now = datetime.now(timezone.utc)
    dual = {k: dual.get(k) is True for k in DUAL}
    cost = {
        **dict.fromkeys(
            ("agent_a_cost", "agent_b_cost", "investment_ai_cost", "reserved_cost", "remaining_budget")
        ),
        "currency": "USD",
        **cost,
    }
    invalid, veto, blocked, proofs, failed = [], [], [], {}, {}
    from .investment_goals import current
    try:
        target = current(db) or policy.get("investment_thresholds")
    except INVALID:
        invalid.append("投资验收目标摘要或审核记录异常")
        target = None
    account_rows = list(sql(db, "SELECT * FROM sim_accounts ORDER BY id"))
    accounts = []
    errors = []
    receipts, predictions, cohorts = {}, {}, []
    try:
        receipts = _receipts(db)
        predictions, cohorts = _forecast_evidence(db, receipts, now)
    except INVALID:
        invalid.append("前瞻行情、预测或核验时间与冻结记录不一致")
        failed.update(point_in_time=invalid[-1], forecast=invalid[-1])
        veto.append("前瞻证据不一致")
    for row in account_rows:
        try:
            accounts.append(_ledger(db, row, predictions))
        except INVALID:
            errors.append(row["id"])
    if errors:
        veto.append("账务、持仓或事件链复核失败")
        invalid.extend("sim_accounts/" + uid for uid in errors)
        failed["event_chain"] = veto[-1]
    fault_rows = list(sql(db, "SELECT account,stamp FROM sim_faults ORDER BY account"))
    faults = [r["account"] for r in fault_rows]
    if faults:
        blocked.append("模拟账户存在未解除故障")
    stop = sql(db, "SELECT frozen FROM paper_stop WHERE id=1").fetchone()
    if not stop or stop["frozen"]:
        blocked.append("全局风控停止或状态缺失")
    models = [
        dict(r)
        for r in sql(
            db,
            """SELECT run_id,state,version FROM model_registry
                  ORDER BY run_id""",
        )
    ]
    strategies = [
        dict(r)
        for r in sql(
            db,
            """SELECT code,max(revision) AS revision
                        FROM strategy_versions GROUP BY code ORDER BY code""",
        )
    ]
    watch = [
        dict(r)
        for r in sql(
            db,
            """SELECT run_id,day,state FROM profit_watch
                       ORDER BY day DESC, run_id LIMIT 10""",
        )
    ]
    try:
        trials = _experiments(db)
    except INVALID:
        invalid.append("试验登记或封存记录不可核验")
        trials = []
        failed["trial"] = invalid[-1]
    profit_count = sql(db, "SELECT count(*) AS n FROM profit_evidence").fetchone()["n"]
    from .validation_center import historical_review
    historical = historical_review(db) or {}
    historical_summary = {k:historical.get(k) for k in (
        "backtest_id","seal","state","days","folds","events","fills",
        "volume_breaches","invalid_strategies","unresolved_strategies",
    )} if historical else None
    if historical.get("state") == "INVALID_EVIDENCE":
        invalid.append("历史独立复算否决 · " + historical["backtest_id"])
    observed = [a for a in accounts if a["mode"] != "replay"]
    traded = [a for a in observed if a["fills"]]
    autonomous = [a for a in traded if a["mode"] == "auto" and a["linked_fills"]]
    matched = [p for p in predictions.values() if p["actual"] is not None]
    active = [
        c
        for c in cohorts
        if any(
            m["state"] == "paper" and c["run_id"] == m["run_id"] and c["version"] == m["version"]
            for m in models
        )
    ]
    # Never pool the days of successive versions or cherry-pick the best candidate.
    cohort = active[0] if len(active) == 1 else None
    live = [
        a
        for a in autonomous
        if cohort
        and a["model"] == cohort["run_id"]
        and a["version"] == cohort["version"]
        and a["status"] != "ARCHIVED"
    ]
    if len(active) > 1:
        blocked.append("存在多个在用版本，未指定唯一前瞻评估对象")
    if any(receipts.values()):
        proofs["receipt"] = "feed_candidates + feed_choices"
    if predictions:
        proofs["point_in_time"] = proofs["forecast"] = next(iter(predictions))
    if matched:
        proofs["actual"] = "paper_actuals"
    if trials:
        proofs["trial"] = trials[0]
    if observed and not errors:
        proofs["event_chain"] = observed[0]["chain"]
        for a in observed:
            if a["rejected"]:
                proofs["risk_reject"] = a["chain"]
        if traded:
            proofs["cash"] = proofs["positions"] = proofs["order_gate"] = traded[0]["chain"]
        for a in autonomous:
            proofs["execution"] = proofs["factors"] = proofs["sizing"] = proofs["decision"] = a["chain"]
            if a["opportunities"]:
                proofs["opportunity"] = a["chain"]
            if a["closed"]:
                proofs["exit"] = a["chain"]
            if a["matured"]:
                proofs["lineage"] = a["chain"]
    if all(dual[k] for k in DUAL[:7]):
        proofs["agents"] = "dual_agent"
    if all(dual[k] for k in DUAL[7:]):
        proofs["recovery"] = "dual_agent"
    from . import evolution_evidence
    try:
        proofs.update(evolution_evidence.prospective_switches(db))
        proofs.update(evolution_evidence.shadow_checks(db, cohort))
    except INVALID:
        invalid.append("组合前瞻记录或独立压力验证签章不符")
    engineering = _score(proofs, failed)
    pending = [i["name"] for i in engineering["items"] if i["status"] == "PENDING"]
    if not target:
        pending.append("投资目标、统计检验及样本阈值尚未预登记")
    if not cohort:
        pending.append("缺少唯一在用版本的真实前瞻记录")
    operation = dict(
        calendar_days=None,
        trading_days=cohort["days"] if cohort else None,
        manual_interventions=None,
        critical_task_completion_rate=None,
        duplicate_orders=sum(a["duplicate_orders"] for a in autonomous) if autonomous and not errors else None,
        uncontrolled_risk_events=(sum(a["unlinked_orders"] + a["duplicate_orders"] for a in autonomous)
                                  + len(faults) if autonomous and not errors else None),
        accounting_errors=len(errors) if account_rows else None,
        status="FAILED" if errors else "PENDING",
    )
    investment = dict(
        forward_trading_days=cohort["days"] if cohort else 0,
        completed_predictions=sum(
            p["run"] == cohort["run_id"] and p["version"] == cohort["version"] for p in matched
        )
        if cohort
        else 0,
        completed_trades=live[0]["completed_orders"] if len(live) == 1 else None,
        net_return=None,
        benchmark_return=None,
        excess_return=None,
        maximum_drawdown=None,
        prediction_metrics=cohort["metrics"] if cohort else _metrics([]),
        sharpe_ratio=None,
        first_prediction=None,
        costs_reconciled=None,
        unseen_data_verified=None,
        cross_cycle_verified=None,
        max_trade_risk=None,
        statistical_evidence="INSUFFICIENT",
        status="PENDING",
    )
    if cohort:
        earliest = min(p["registered"] for p in predictions.values()
                       if p["run"] == cohort["run_id"] and p["version"] == cohort["version"])
        first = datetime.fromtimestamp(earliest / 1000, timezone.utc).isoformat()
        investment.update(first_prediction=first, unseen_data_verified=not invalid and investment["completed_predictions"] > 0)
        if len(live) == 1 and not errors:
            from .forward_metrics import matched_returns
            a = live[0]
            investment.update(costs_reconciled=bool(a["reconciliation"]) and a["fills"] == a["linked_fills"],
                              max_trade_risk=a["max_trade_risk"])
            try:
                investment.update(matched_returns(db, a["account"], first, cohort["end"], target))
            except INVALID:
                invalid.append("前瞻账户与基准收盘记录无法配对")
    judged = [m for m in models if m["run_id"] in trials]
    evolution = dict(
        completed_experiments=len(trials),
        accepted_candidates=(sum(m["state"] in ("validated","shadow","paper") for m in judged)
                             if judged else None),
        rejected_candidates=sum(m["state"] == "rejected" for m in judged) if judged else None,
        rollback_verified=False,
        forward_improvement_verified="improvement" in proofs,
        status="PENDING",
    )
    result = dict(
        evaluation_id=None,
        iteration_id=None,
        evaluated_version=version,
        artifact_digest=None,
        policy_version=policy["version"],
        investment_thresholds=target,
        evaluation_time=utc(),
        target_level="L5",
        live_trading_enabled=(
            os.getenv("LIVE_TRADING_ENABLED", "false") != "false"
            or os.getenv("TRADING_MODE", "paper") != "paper"
            or policy["mode"] != "PAPER_TRADING_ONLY"
        ),
        engineering=engineering,
        dual_agent=dual,
        autonomous_operation=operation,
        investment_capability=investment,
        self_evolution=evolution,
        cost=cost,
        veto_issues=veto,
        critical_issues=blocked,
        missing_capabilities=[REGISTRY["mapping_status"]],
        regressions=[],
        invalid_evidence=invalid,
        pending_validation=pending,
        optimization_tasks=[],
        evidence_references=sorted(set(proofs.values())),
        candidate_release_approved=False,
        rollback_required=False,
        next_trigger="NEW_MARKET_DATA" if not cohort else "TRADING_DAY_CLOSED",
        observations=dict(
            accounts=accounts,
            account_errors=errors,
            account_faults=faults,
            fault_digest=digest(json.dumps([(r["account"], r["stamp"]) for r in fault_rows]).encode())
            if faults else None,
            models=models,
            strategies=strategies,
            training_runs=trials[:10],
            profit_validations=profit_count,
            historical_audit=historical_summary,
            profit_watch=watch,
            forward_cohorts=cohorts,
            linked_predictions=len(predictions),
            matured_predictions=len(matched),
            menu_groups=len(REGISTRY["menu_baseline"]),
            menu_routes=sum(map(len, REGISTRY["menu_baseline"].values())),
        ),
    )
    return result if defer else finalize(result)


def finalize(result):
    op = result["autonomous_operation"]
    if (op.get("healthy") and op["calendar_days"] >= 7 and op["critical_task_completion_rate"] == 1
            and op["manual_interventions"] == op["accounting_errors"] == op["duplicate_orders"] == 0
            and op["uncontrolled_risk_events"] == 0):
        items = result["engineering"]["items"]
        proofs = {i["id"]: i["evidence"] for i in items if i["status"] == "PASSED"}
        failed = {i["id"]: i["evidence"] for i in items if i["status"] == "FAILED"}
        proofs["continuity"] = "automation_health/" + op["observed_since"]
        result["engineering"] = _score(proofs, failed)
        op["status"] = "PASSED"
        name = next(i["name"] for i in items if i["id"] == "continuity")
        result["pending_validation"] = [x for x in result["pending_validation"] if x != name]
    level, action = decision(result, result.get("investment_thresholds"))
    result.update(
        current_level=level,
        goal_achieved=action == "GOAL_ACHIEVED",
        recommended_action="STABLE_OPERATION_AND_CONTINUOUS_MONITORING" if level == "L5" else action,
    )
    return result
