"""PIT samples and comparable economic evidence. No approval or account writes here."""

import numpy as np
from .data import HORIZON
from .policy import (
    CAPITAL,
    ADV,
    COST_BP,
    FEE,
    FREEZE,
    TARGET,
    TOP_K,
    TRIAL_BUDGET,
    STRATEGIES,
)
from .research import replay, diagnostic, bootstrap


def eligibility(panel):
    size = panel["close"].shape
    if "member" not in panel:
        return np.ones((size[0], size[1] - 1), dtype=bool)
    flags = panel["member"].iloc[:, :-1]
    if flags.isna().any().any():
        raise ValueError("缺少历史成分记录")
    return flags.to_numpy(dtype=bool)


def coverage(active, first, historical):
    mature = active[first : historical - HORIZON]
    return dict(
        total_cells=int(active.size),
        eligible_cells=int(active.sum()),
        excluded_cells=int((~active).sum()),
        mature_oos=int(mature.sum()),
        oos_dates=int(len(mature)),
        insufficient_days=int((mature.sum(axis=1) < TOP_K).sum()),
        changing=bool((active[1:] != active[:-1]).any()),
    )


def cost_scenarios(
    panel, predictions, start, stop, base, check=lambda: None, strategies=STRATEGIES
):
    """Every scenario starts flat and uses the same risk rules, clock and cost multipliers."""
    grid = {}
    for factor in (0, 1, 2, 3):
        rows = {}
        for name in strategies:
            if name == "cash":
                continue
            check()
            book = (
                base[name]
                if factor == 1
                else replay(
                    panel,
                    predictions,
                    start,
                    stop - 1,
                    name,
                    COST_BP * factor,
                    FEE * factor,
                    target=TARGET,
                )
            )
            rows[name] = dict(metrics=book["metrics"], frozen=book["frozen"])
        grid[str(factor)] = compare(rows)
    return grid


def compare(rows, cost_drag=0.0):
    primary, control = rows["ensemble"], rows["equal"]
    valid = all(
        rec["metrics"]["trades"] > 0
        and not rec["frozen"]
        and rec["metrics"]["max_drawdown"] < FREEZE
        for rec in (primary, control)
    )
    delta = (
        primary["metrics"]["net_return"] - control["metrics"]["net_return"]
        if valid
        else None
    )
    return dict(
        strategies=rows,
        comparable=valid,
        excess=delta,
        passed=bool(
            valid and delta > cost_drag and primary["metrics"]["net_return"] > cost_drag
        ),
    )


def execution_stress(panel, forecasts, first, stop, check, annual_cost_usd):
    """Identical shocks to both portfolios. Fixed quantities, no future re-sizing."""
    grid = {}
    drag = (
        0.0
        if annual_cost_usd is None
        else annual_cost_usd * (stop - first) / 252 / (CAPITAL / 100)
    )
    for label, options in [
        ("capacity_half", dict(participation=ADV / 2)),
        ("open_gap_100bp", dict(gap_bps=100)),
        ("one_session_late", dict(delay=1)),
    ]:
        rows = {}
        for name in ("ensemble", "equal"):
            check()
            book = replay(
                panel, forecasts, first, stop - 1, name, target=TARGET, **options
            )
            rows[name] = dict(
                metrics=book["metrics"],
                frozen=book["frozen"],
                positions=book["positions"],
            )
        grid[label] = compare(rows, drag)
    return grid, drag


def risk_adjusted_band(primary, control):
    # Planned family size is fixed before the first trial. Excess searches are exploratory.
    return bootstrap(primary, control, reps=10000, alpha=0.05 / TRIAL_BUDGET)


def economics(
    panel,
    pred,
    first,
    stop,
    tests,
    paper,
    active,
    y,
    check=lambda: None,
    *,
    execution_checks=False,
    annual_cost_usd=None,
):
    grid = cost_scenarios(
        panel, pred, first, stop, tests, check, strategies=tuple(tests)
    )
    primary = tests["ensemble"]
    equal = tests["equal"]
    band = risk_adjusted_band(primary["nav"], equal["nav"])
    folds = []
    for i in range(3):
        left = max(0, i * 252 - 1)
        right = (i + 1) * 252 - 1
        a, b = [z["nav"][right] / z["nav"][left] - 1 for z in (primary, equal)]
        folds.append(dict(model=a, equal=b, excess=a - b))
    dates = panel["close"].index
    month = np.array(
        [
            i
            for i in range(first, stop - HORIZON)
            if dates[i].month != dates[i + 1].month
        ],
        dtype=int,
    )
    sample = active[month].sum(axis=1) >= TOP_K
    month = month[sample]
    monthly = None
    if len(month):
        monthly = diagnostic(
            {k: v[month] for k, v in pred.items()}, y[month], active[month]
        )["rank_ic"]

    def ret(key):
        return paper[key]["metrics"]["net_return"]

    comp = dict(
        full=ret("ensemble"),
        incremental=ret("incremental"),
        equal=ret("equal"),
        difference=ret("incremental") - ret("ensemble"),
        auto_promoted=False,
    )
    reasons = []
    for m in ("1", "2", "3"):
        if not grid[m]["passed"]:
            reasons.append(m + " 倍成本下净增益、有效成交或风险未通过")
    if sum(t["excess"] > 0 for t in folds) < 2:
        reasons.append("三个样本外窗口少于两个领先等权")
    if band["low"] <= 0:
        reasons.append("研究族校正后置信下界未超过零")
    if not monthly or monthly["ensemble"] is None or monthly["ensemble"] <= 0:
        reasons.append("月末排名无正向证据")
    if any(
        paper[k]["frozen"] or not paper[k]["metrics"]["trades"]
        for k in ("ensemble", "equal")
    ) or ret("ensemble") <= max(0, ret("equal")):
        reasons.append("历史模拟缺少可比较的正净增益")
    detail = {}
    if execution_checks:
        scenarios, drag = execution_stress(
            panel, pred, first, stop, check, annual_cost_usd
        )
        for key, title in (
            ("capacity_half", "容量减半"),
            ("open_gap_100bp", "开盘价上移 1%"),
            ("one_session_late", "延迟一交易日"),
        ):
            if not scenarios[key]["passed"]:
                reasons.append(title + "时无法确认对照增益或风险不合格")
        base_excess = grid["1"]["excess"]
        costed = annual_cost_usd is not None
        if costed and (
            band["low"] <= drag
            or any(
                not compare(grid[k]["strategies"], drag)["passed"]
                for k in ("1", "2", "3")
            )
            or ret("ensemble")
            <= max(ret("equal"), 0)
            + drag * len(paper["ensemble"]["nav"]) / (stop - first)
        ):
            reasons.append("扣除登记的增量运营费用后未满足净增益或区间要求")
        detail = dict(
            execution=scenarios,
            annual_cost_usd=annual_cost_usd,
            after_operations_excess=base_excess - drag
            if costed and base_excess is not None
            else None,
            after_operations_return=primary["metrics"]["net_return"] - drag
            if costed
            else None,
        )
    return dict(
        **detail,
        costs=grid,
        adjusted_interval=band,
        folds=folds,
        monthly_rank_ic=monthly,
        mature_decisions=len(month),
        evolution=comp,
        blockers=reasons,
        passed=not reasons,
        operational_costs_included=annual_cost_usd is not None,
        max_incremental_usd=round(
            primary["metrics"]["final_usd"] - equal["metrics"]["final_usd"], 2
        ),
    )


def apply_verdict(gate, audit):
    if audit["passed"] or gate["status"] in ("quarantined", "rejected"):
        return gate
    return dict(status="rejected", reason="盈利验证未通过 · " + audit["blockers"][0])
