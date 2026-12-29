"""Causal paper risk checks and research triggers. No training or promotion here."""

import json
from math import ceil

import numpy as np

from . import jobs, competition
from .data import HORIZON
from .policy import FREEZE, TOP_K

# Fixed engineering assumptions. A strategy cannot supply alternative limits.
DAILY_STOP = 0.05
LOSS_STREAK = 5
ABNORMAL_MOVE = 0.35
HISTORY = 20
DRIFT_LIMIT = 1.0
MIN_FRESH = 5


def mark_to_market(state, nav):
    """Record the closing move once. A caller owns the persistent freeze."""
    previous = state["nav"]
    if previous <= 0 or nav <= 0:
        raise ValueError("无效净值")
    change = nav / previous - 1
    peak = max(nav, state["peak"])
    drawdown = 1 - nav / peak
    state.update(
        nav=nav,
        peak=peak,
        daily_pnl_cents=nav - previous,
        daily_return=change,
        max_drawdown=max(state.get("max_drawdown", 0.0), drawdown),
        loss_streak=state.get("loss_streak", 0) + 1 if nav < previous else 0,
    )
    if nav <= peak * (1 - FREEZE):
        return "模拟账户达到最大回撤限制"
    if nav <= previous * (1 - DAILY_STOP):
        return "单日损失达到限制"
    if state["loss_streak"] >= LOSS_STREAK:
        return "连续亏损达到限制"
    return ""


def abnormal(panel, i, field, relevant):
    """Compare split/dividend-neutral prices. Only opening data at an open."""
    previous = panel["close"].iloc[i - 1].to_numpy(dtype=float)
    price = panel[field].iloc[i].to_numpy(dtype=float)
    div = panel["dividend"].iloc[i].to_numpy(dtype=float)
    split = panel["split"].iloc[i].to_numpy(dtype=float)
    move = (price + div) * split / previous - 1
    return bool((np.asarray(relevant) & (np.abs(move) >= ABNORMAL_MOVE)).any())


def forecast_risk(rows):
    """An isolated unanimous session blocks increases; do not rebalance the classes."""
    use = [p for p in rows if p.get("eligible", True)]
    if len(use) < TOP_K:
        return "有效成分不足"
    p = np.array([v["probability"] for v in use], dtype=float)
    score = np.array(
        [v["score"] if "score" in v else v["ensemble"] for v in use], dtype=float
    )
    if not np.isfinite([p, score]).all() or min(p) < 0 or max(p) > 1:
        return "预测概率或分数无效"
    if np.ptp(score) < 1e-5 or p.std() < competition.RULES["min_probability_std"]:
        return "当日概率或排序分数近似常数"
    if (p > 0.5).all() or (p <= 0.5).all():
        return "当日预测为单一方向"
    return ""


def market_state(x, names, mask):
    """Use only decision-day or earlier valid members, never future outcomes."""

    def latest(name):
        return float(x[-1, 0, names.index(name)])

    change, vol = latest("market_return"), latest("market_vol")
    regime = "高波动" if vol >= 0.02 else "上涨" if change >= 0 else "下跌"
    shifts = {}
    idx = [names.index(f) for f in ("return_20", "vol_20", "volume_ratio", "ma_20")]
    base = x[-252 - HISTORY : -HISTORY][mask[-252 - HISTORY : -HISTORY]][:, idx]
    tail = x[-HISTORY:][mask[-HISTORY:]][:, idx]
    if len(base) and len(tail):
        std = base.std(0)
        for j, i in enumerate(idx):
            if std[j] > 1e-7:
                shifts[names[i]] = float(
                    abs(tail[:, j].mean() - base[:, j].mean()) / std[j]
                )
    return dict(
        regime=regime,
        drift=max(shifts.values(), default=None),
        shifts=shifts,
        market_return=change,
        market_vol=vol,
    )


def feedback(run, panel, names, x, y, report):
    """Score only labels already mature at this close, prior to the next signal.

    The current day's predictions are absent by construction. Do not use
    unsealed holdout evidence for feedback or for hyperparameter selection.
    """
    from .trials import protected
    from .validation import eligibility

    dates = panel["close"].index
    stop = len(dates) - HORIZON
    begin = max(0, stop - HISTORY)
    if protected(str(dates[begin].date()), str(dates[-1].date())):
        return dict(protected=True, new_labels=0, blockers=[])
    active = eligibility(panel)
    result = market_state(x, names, active)
    result.update(
        protected=False,
        new_labels=0,
        blockers=[],
        count=0,
        brier=None,
        deteriorated=False,
    )
    with jobs.connect() as db:
        rows = jobs.sql(
            db,
            """SELECT body FROM paper_forecasts WHERE run_id=? AND model='fold-4'
                AND decision>=? AND decision<=? ORDER BY decision,symbol""",
            (run, str(dates[begin].date()), str(dates[stop - 1].date())),
        ).fetchall()
    days = {str(dates[i].date()): i for i in range(begin, stop)}
    symbols = list(panel["close"].columns[:-1])
    probabilities, labels, observed = [], [], {}
    for row in rows:
        p = json.loads(row["body"])
        if (report["protocol"].get("learning") or {}).get("network") and p.get("environment")!="shadow":
            continue
        i, j = days[p["decision"]], symbols.index(p["symbol"])
        if not active[i, j]:
            continue
        result["new_labels"] += int(i == stop - 1)
        probabilities.append(p["probability"])
        labels.append(y[i, j] > 0)
        observed.setdefault(i, []).append(p["ensemble"])
    if not probabilities:
        return result
    if not np.isfinite(probabilities).all():
        raise ValueError("到期概率非有限")
    prob = np.asarray(probabilities)
    brier = float(np.mean((prob - np.asarray(labels)) ** 2))
    gap = competition.ece(competition.calibration(prob, np.asarray(labels)))
    result.update(
        count=len(labels), dates=len(observed), brier=brier, calibration_gap=gap
    )
    if len(observed) >= HISTORY:
        reference = report["diagnostics"].get("brier")
        result["deteriorated"] = reference is not None and brier > reference + 0.05
        ratio = np.mean([np.ptp(v) > 1e-5 for v in observed.values()])
        result["blockers"] = competition.diagnose(
            prob, np.asarray(labels), ratio >= competition.RULES["minimum_rank_days"]
        )
    return result


def path_monitor(run, report, days):
    """Compare two disjoint blocks of matured primary forecasts with the frozen OOS scores."""
    plan = report["protocol"].get("learning")
    if not plan or len(days) < 2 * HISTORY:
        return {}
    from .trials import protected

    first = (
        str(days[-2 * HISTORY - max(plan["periods"])].date())
        if len(days) >= 2 * HISTORY + max(plan["periods"])
        else str(days[0].date())
    )
    if protected(first, str(days[-1].date())):
        return {}
    dates = {str(day.date()): i for i, day in enumerate(days[-2 * HISTORY :])}
    groups = {h: [[], []] for h in plan["periods"]}
    with jobs.connect() as db:
        rows = jobs.sql(
            db,
            """SELECT a.horizon,a.body,p.body AS pending FROM path_actuals a JOIN path_pending p
          ON p.id=a.id AND p.horizon=a.horizon WHERE a.run_id=? AND p.due_index>=?
          AND p.due_index<? AND a.id NOT LIKE ? ORDER BY a.id""",
            (run, len(days) - 2 * HISTORY, len(days), "%-incremental"),
        ).fetchall()
    for row in rows:
        if plan.get("network") and json.loads(row["pending"]).get("environment")!="shadow":
            continue
        value = json.loads(row["body"])
        if plan.get("network") and value["recorded_at"] < value["ready_at"]:
            raise ValueError("预测到期记录早于可见时刻")
        groups[row["horizon"]][dates[value["exit"]] // HISTORY].append(value)
    diagnostics = {}
    for h, blocks in groups.items():
        reference = report["competition"]["horizons"][str(h)]
        stats = []
        for block in blocks:
            if not block:
                continue
            brier = float(np.mean([v["brier"] for v in block]))
            mae = float(np.mean([abs(v["error"]) for v in block]))
            n_dates = len({v["exit"] for v in block})
            stats.append(
                dict(
                    count=len(block),
                    causes={key:sum(x.get("cause")==key for x in block) for key in sorted({v["cause"] for v in block if v.get("cause")})},
                    dates=n_dates,
                    brier=brier,
                    mae=mae,
                    alert=bool(
                        len(block) >= competition.RULES["min_sample"]
                        and n_dates >= HISTORY
                        and (
                            brier > reference["brier"] + 0.05
                            or mae > 1.5 * reference["mae"]
                        )
                    ),
                )
            )
        if stats:
            diagnostics[str(h)] = dict(
                windows=stats,
                declining=len(stats) == 2 and all(v["alert"] for v in stats),
            )
    return diagnostics


def update_monitor(cfg, state):
    """Accumulate new labels in the plan, independently of job retries."""
    now = state.get("feedback", {})
    last = cfg.get("monitor", {})
    values = dict(
        now,
        matured=last.get("matured", 0) + now.get("new_labels", 0),
        loss_streak=state.get("loss_streak", 0),
    )
    cfg["monitor"] = values
    return values


def triggers(cfg, next_day):
    """Bound automatic research to one submission per fresh data watermark."""
    if cfg["snapshot"] == cfg.get("submitted_snapshot"):
        return []
    delta = cfg["count"] - cfg["submitted"]
    m = cfg.get("monitor", {})
    if delta < MIN_FRESH or m.get("protected"):
        return []
    reasons = []
    threshold = ceil(0.75 * cfg["every"] * (len(cfg["axis"]) - 1))
    if cfg["day"][:7] != next_day[:7]:
        reasons.append("月末定时训练")
    if delta >= cfg["every"]:
        reasons.append("新增交易日达到阈值")
    if m.get("matured", 0) >= threshold:
        reasons.append("新增成熟标签达到阈值")
    if m.get("blockers") or m.get("deteriorated"):
        reasons.append("到期预测能力下降")
    for horizon, health in m.get("paths", {}).items():
        if health["declining"]:
            reasons.append(f"{horizon} 日预测连续两个窗口恶化")
    if (m.get("drift") or 0) >= DRIFT_LIMIT:
        reasons.append("特征分布漂移")
    if m.get("regime") and cfg.get("base_regime") and m["regime"] != cfg["base_regime"]:
        reasons.append("市场状态变化")
    if m.get("loss_streak", 0) >= 3:
        reasons.append("模拟净值连续下降")
    return reasons
