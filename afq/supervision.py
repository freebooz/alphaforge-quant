"""Review the contiguous shadow window independently of historical metrics."""

import json

import numpy as np
import pandas as pd

from . import jobs, trials, monitor, competition
from .signals import economic_veto
from .policy import TARGET, MIN_PERIODS, ADV, CAPITAL
from .validation import eligibility, cost_scenarios
from .data import HORIZON, reopen, sessions
from .execution import Ledger
from .forward import account, reconcile, update_book
from .policy import FORWARD_MIN, FREEZE
from .research import bootstrap, diagnostic, replay


def paper_vetoes(panel, candidate, active, forecasts, start):
    """Reject certification if replay diverges from the paper risk policy.

    Input prices, capacity, scores and expected changes stop at the decision
    close. Opening/closing account protections use only data then observed.
    """
    dates = panel["close"].index
    state = dict(nav=CAPITAL, peak=CAPITAL)
    axis = list(panel["close"].columns)
    book = Ledger(CAPITAL, len(axis))
    pending = None
    orders = {p["date"]: p for p in candidate["decisions"]}
    for i in range(start, len(dates)):
        j = i - start
        day = str(dates[i].date())
        closes = np.rint(panel["close"].iloc[i].to_numpy() * 100).astype(int).tolist()
        if i > start:
            update_book(book, panel, i, day, pending, axis, prior_nav=state["nav"])
            pending = None
            nav = book.nav(closes)
            breach = monitor.mark_to_market(state, nav)
            if breach or book.frozen_reason:
                return [day + " · " + (breach or book.frozen_reason)]
            if monitor.abnormal(panel, i, "close", np.asarray(book.qty) > 0):
                return [day + " · 持仓行情异常"]
            if nav != candidate["nav"][j]:
                return [day + " · 影子账户与逐日结算不符"]
        if day not in orders:
            continue
        intent = orders[day]
        use = active[i]
        warning = monitor.forecast_risk(
            [
                dict(
                    ensemble=forecasts["ensemble"][j, k],
                    probability=forecasts["probability"][j, k],
                )
                for k in np.flatnonzero(use)
            ]
        )
        if warning:
            return [intent["date"] + " · " + warning]
        if monitor.abnormal(panel, i, "close", np.r_[use, True]):
            return ["调仓日行情异常"]
        q = intent["quantity"]
        capacity = panel["volume"].iloc[i - 19 : i + 1].mean().to_numpy() * ADV
        if any(v and c < 1 for v, c in zip(q, capacity, strict=True)):
            return ["调仓日流动性不足"]
        reason = economic_veto(q, closes, forecasts["expected_return"][j])
        if reason:
            return [intent["date"] + " · " + reason]
        if any(q):
            pending = dict(
                order=dict(quantity=q),
                capacity=np.floor(capacity).astype(int).tolist(),
                decision=day,
                due=str(dates[i + 1].date()),
            )
    return []


def window(run, state):
    """Stop at any gap, freeze or observation that was not a timely shadow decision."""
    with jobs.connect() as db:
        slots = trials.reserved_dates(db, run)
        if not slots or state["day"] not in slots:
            return []
        tail = jobs.sql(
            db,
            """SELECT day,snapshot,body FROM paper_days WHERE run_id=?
                              ORDER BY day DESC LIMIT ?""",
            (run, len(slots)),
        ).fetchall()
    days = []
    if not tail or state["ledger"]["frozen_reason"]:
        return days
    cal = sessions(tail[-1]["day"], pd.Timestamp(state["day"]) + pd.Timedelta(days=14))
    cursor = cal.index.get_loc(pd.Timestamp(state["day"]))
    for row in tail:
        item = json.loads(row["body"])
        if (
            not item.get("qualified")
            or item.get("archive")
            or not item.get("timely")
            or not item["reconciled"]
            or not item["prospective"]
            or item.get("model_state") != "shadow"
            or item.get("risk_epoch") != state.get("risk_epoch", 0)
        ):
            break
        stamp = pd.Timestamp(item["recorded_at"])
        if (
            row["day"] != str(cal.index[cursor].date())
            or item["day"] != row["day"]
            or not cal.close.iloc[cursor] + pd.Timedelta(minutes=5)
            <= stamp
            < cal.open.iloc[cursor + 1]
        ):
            break
        days.append((item["day"], row["snapshot"], item["recorded_at"]))
        cursor -= 1
    days.reverse()
    if tuple(d[0] for d in days) != slots[: slots.index(state["day"]) + 1]:
        return []
    return days


def review(run, report):
    version, state = account(run)
    result = dict(
        account_version=version,
        required=FORWARD_MIN,
        qualified=0,
        passed=False,
        reason="缺少连续的安全前瞻样本",
    )
    if state is None:
        return result
    reconcile(run, state, report)
    plan = trials.plan(run)
    result.update(plan=plan, sealed=False)
    if plan:
        result["required"] = json.loads(plan["policy"])["sessions"]
    prior = None
    if plan:
        with jobs.connect() as db:
            prior = jobs.sql(
                db, "SELECT evidence FROM forward_verdicts WHERE run_id=?", (run,)
            ).fetchone()
    if plan and state["day"] > plan["last_day"]:
        result["reason"] = "已超过冻结终检窗口，禁止滑动重测"
        if prior:
            result.update(sealed=True, previous_verdict=json.loads(prior["evidence"]))
        return result
    days = window(run, state)
    if plan:
        days = [d for d in days if d[0] >= plan["first_day"]]
    result["qualified"] = len(days)
    if len(days) < result["required"]:
        if prior:
            result.update(sealed=True, previous_verdict=json.loads(prior["evidence"]))
        return result
    if plan and (days[0][0] != plan["first_day"] or days[-1][0] != plan["last_day"]):
        result["reason"] = "实际日期与冻结终检不一致"
        return result
    raw, _ = reopen(jobs.data_root(), state["snapshot"])
    from .learning import inputs
    panel, names, x, y = inputs(raw,report["protocol"].get("learning"))
    axis = state["axis"]
    dates = panel["close"].index
    start = len(dates) - len(days)
    if list(panel["close"].columns) != axis or list(
        dates[start:].strftime("%Y-%m-%d")
    ) != [d[0] for d in days]:
        raise ValueError("前瞻样本时序不符")
    with jobs.connect() as db:
        rows = jobs.sql(
            db,
            """SELECT p.body AS forecast,a.body AS actual FROM paper_forecasts p
            LEFT JOIN paper_actuals a ON p.id=a.id WHERE p.run_id=? AND p.decision>=? AND p.model='fold-4'
            ORDER BY p.decision,p.symbol""",
            (run, days[0][0]),
        ).fetchall()
    if len(rows) != len(days) * (len(axis) - 1):
        raise ValueError("前瞻预测数量不完整")
    from .models import Forecast

    net = Forecast.reload(jobs.data_root() / "runs" / run / "models" / "fold-4", names, axis)
    active = eligibility(panel)
    extras = {"active": active} if "member" in panel else {}
    predictions = net.predict(x, np.arange(start, len(dates)), names, **extras)
    registered = {d[0]: [] for d in days}
    for i, row in enumerate(rows):
        t, j = divmod(i, len(axis) - 1)
        day, sid, recorded = days[t]
        p = json.loads(row["forecast"])
        registered[day].append(p)
        actual = json.loads(row["actual"]) if row["actual"] else None
        if (
            p["id"] != f"{run}-{day}-{axis[j]}-forward"
            or p["snapshot"] != sid
            or p["decision"] != day
            or p["symbol"] != axis[j]
            or p["recorded_at"] != recorded
            or (plan and bool(p.get("eligible")) != bool(active[start + t, j]))
            or any(
                not np.isclose(p[k], v[t, j], atol=1e-6, rtol=1e-5)
                for k, v in predictions.items()
            )
        ):
            raise ValueError("影子预测与冻结模型不一致")
        if t + HORIZON < len(days):
            if (
                not actual
                or actual["snapshot"] != days[t + HORIZON][1]
                or actual["exit"] != days[t + HORIZON][0]
                or actual["entry"] != days[t + 1][0]
                or not np.isclose(actual["observed_return"], y[start + t, j])
            ):
                raise ValueError("到期预测与真实行情不一致")
        elif actual:
            raise ValueError("存在提前到期样本")
    from .validation_shadow import verify
    observed = verify(run, report, panel, days, registered, plan)
    result["forward_execution"] = observed
    stats = diagnostic(
        {k: v[:-HORIZON] for k, v in predictions.items()},
        y[start:-HORIZON],
        active[start:-HORIZON],
    )
    scores = np.full(y.shape, np.nan, dtype=float)
    scores[start:] = predictions["ensemble"]
    candidate = replay(
        panel, {"ensemble": scores}, start, len(dates) - 1, "ensemble", target=TARGET
    )
    base = replay(panel, {}, start, len(dates) - 1, "equal", target=TARGET)
    band = bootstrap(candidate["nav"], base["nav"])
    grid = cost_scenarios(
        panel,
        {"ensemble": scores},
        start,
        len(dates),
        {"ensemble": candidate, "equal": base},
        strategies=("ensemble", "equal"),
    )
    vetoes = paper_vetoes(panel, candidate, active, predictions, start)
    if observed.get("minimum_excess") is None:
        vetoes.append("未预登记最低投资改善幅度")
    if report["protocol"].get("competition") == competition.PROTOCOL:
        diag = competition.evaluate(
            predictions["probability"][:-HORIZON],
            predictions["expected_return"][:-HORIZON],
            predictions["ensemble"][:-HORIZON],
            y[start:-HORIZON],
            active[start:-HORIZON],
        )
        vetoes.extend(diag["reasons"])
        if report["protocol"].get("annual_cost_usd") is None:
            vetoes.append("缺少运营成本登记")
    if prior and "paper_vetoes" not in json.loads(prior["evidence"]):
        result.update(
            sealed=True,
            previous_verdict=json.loads(prior["evidence"]),
            reason="旧版终检按原协议封存，暂不具备新风控资格",
        )
        return result
    result["paper_vetoes"] = vetoes
    from .validation import execution_stress, compare

    scenarios = {}
    drag = 0.0
    if plan and report["protocol"].get("execution_checks"):
        scenarios, drag = execution_stress(
            panel,
            {"ensemble": scores},
            start,
            len(dates),
            lambda: None,
            report["protocol"].get("annual_cost_usd"),
        )
        result["execution_checks"] = {k: v["passed"] for k, v in scenarios.items()}
        from .profit_policy import LIMIT
        for key, scenario in {**grid, **scenarios}.items():
            if any(v["metrics"]["max_drawdown"] >= LIMIT for v in scenario["strategies"].values()):
                vetoes.append(key + " · 压力回撤达到独立上限")
        result["operations_drag"] = (
            drag if report["protocol"].get("annual_cost_usd") is not None else None
        )
    # Count disjoint, mature signal horizons, not adjacent daily observations.
    last = -HORIZON
    periods = 0
    for decision in candidate["decisions"]:
        t = dates.get_loc(pd.Timestamp(decision["date"]))
        if decision["weights"] and t - last >= HORIZON and t + HORIZON < len(dates):
            periods += 1
            last = t
    result.update(
        periods=periods, cost_excess={k: g["excess"] for k, g in grid.items()}
    )
    passed = (
        plan is not None
        and observed["passed"]
        and bool(scenarios)
        and report.get("protocol", {}).get("competition") == competition.PROTOCOL
        and not vetoes
        and periods >= MIN_PERIODS
        and all(compare(grid[m]["strategies"], drag)["passed"] for m in ("1", "2", "3"))
        and all(item["passed"] for item in scenarios.values())
        and stats["direction_ok"]
        and band["low"] > drag
        and band["excess"] > 0
        and all(
            r["reconciled"]
            and not r["frozen"]
            and r["metrics"]["trades"] > 0
            and r["metrics"]["max_drawdown"] < FREEZE
            for r in (candidate, base)
        )
    )
    result.update(
        passed=bool(passed),
        diagnostics=stats,
        interval=band,
        ensemble=candidate["metrics"],
        equal=base["metrics"],
        reason="影子复核通过，仍需验证员审批"
        if passed else observed.get("reason", "前瞻方向、成交、扣费后超额或风险未通过"),
    )
    if prior:
        if json.loads(prior["evidence"]) != result:
            raise ValueError("当前终检与封存结果不一致")
        result["sealed"] = True
    return result


def finalize(run, report):
    plan = trials.plan(run)
    if not plan:
        return
    version, state = account(run)
    if not state or state["day"] < plan["last_day"]:
        return
    outcome = review(run, report)
    if outcome.get("sealed"):
        return
    with jobs.connect() as db:
        if not jobs.sql(
            db,
            "UPDATE paper_accounts SET version=version WHERE run_id=? AND version=?",
            (run, version),
        ).rowcount:
            raise ValueError("终检期间账户已更新")
        if trials.finish(db, run, outcome):
            jobs.audit(db, run, "holdout", "passed" if outcome["passed"] else "blocked")
