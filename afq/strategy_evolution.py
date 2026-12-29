"""Portfolio health and evidence-gated evolution of isolated virtual strategies."""

import math
import numpy as np
from .policy import CAPITAL, FORWARD_MIN
from .strategy_risk import LIMITS
from .strategy_rules import Rule
from .strategy_rotation import compare

MIN_GAIN = 0.005
WINDOWS = (20, 60, 120, 250)


def metrics(history):
    result = {}
    for n in WINDOWS:
        if len(history) < n:
            continue
        rows = history[-n:]
        r = np.asarray([day["daily_return"] for day in rows])
        curve = np.r_[1.0, (1 + r).cumprod()]
        net = float(curve[-1] - 1)
        benchmark = math.prod(1 + day["benchmark"] for day in rows) - 1
        gains = sum(day["gains"] for day in rows)
        losses = sum(day["losses"] for day in rows)
        sells = sum(day["sells"] for day in rows)
        result[str(n)] = dict(
            net=net,
            excess=net - benchmark,
            drawdown=float((1 - curve / np.maximum.accumulate(curve)).max()),
            sharpe=float(r.mean() / r.std() * np.sqrt(252))
            if r.std() > 1e-10
            else None,
            win_rate=sum(day["wins"] for day in rows) / sells if sells else None,
            factor=gains / losses if losses else None,
            cost=sum(day["fees"] for day in rows),
            sells=sells,
            exposure=sum(day["exposure"] for day in rows) / n,
        )
    return result


def sample(book, market):
    sales = [f["pnl"] for f in book["fills"] if f.get("pnl") is not None]
    return dict(
        daily_return=book["daily_return"],
        benchmark=market,
        exposure=book["exposure"],
        fees=book["fees"],
        sells=len(sales),
        wins=sum(p > 0 for p in sales),
        gains=sum(max(0, p) for p in sales),
        losses=sum(max(0, -p) for p in sales),
    )


def diagnose(history, book):
    windows = metrics(history)
    short = windows.get("20")
    medium = windows.get("60")
    if book["frozen"] or book["drawdown"] >= LIMITS.freeze:
        return "suspended", "账户回撤冻结", windows
    if not book["risk"]:
        return "suspended", "风险矩阵缺失", windows
    if (
        medium
        and medium["net"] < -0.03
        and medium["excess"] < -0.02
        and medium["sells"] >= 5
    ):
        return "suspended", "60 日净收益与相对表现持续下降", windows
    if book["drawdown"] >= LIMITS.reduce:
        return "suspended", "达到组合降仓线", windows
    if short and short["net"] < -0.01 and short["excess"] < -0.01:
        return "warning", "20 日相对收益与净收益均为负，减半预算", windows
    if medium and medium["cost"] > CAPITAL * 0.005 and medium["net"] <= 0:
        return "warning", "交易成本拖累，减半预算", windows
    return "normal", "未触发退化条件", windows


def proposal(state):
    """Pre-register only after a sustained diagnosis, never after a single losing trade."""
    if (
        state["mode"] != "observe"
        or not state["auto"]
        or state.get("paused")
        or state.get("pair")
        or state.get("request")
        or state.get("switch")
        or state["sessions"] < state["next_research"]
        or state["failures"] >= 3
        or state["sessions"] < 60
    ):
        return None
    cost = state["windows"]["60"]["cost"] > CAPITAL * 0.005
    if state["weak"] < 5 and state["sessions"] - state["last_research"] < 126:
        return None
    objective = (
        "low_turnover" if cost else "defensive" if state["weak"] >= 5 else "balanced"
    )
    hypothesis = {
        "low_turnover": "交易成本偏高，延长调仓间隔能否改善扣费净收益",
        "defensive": "持续退化，提高波动与回撤惩罚能否控制下行风险",
        "balanced": "新增完整观察期后，组合规则能否在等风险下持续提高净收益",
    }[objective]
    return dict(
        objective=objective,
        hypothesis=hypothesis,
        rule=state["active"]["rule"],
        exclude=state["excluded"][-128:],
        day=state["day"],
        minimum_gain=MIN_GAIN,
        incumbent=state["active"]["id"],
        sessions=FORWARD_MIN,
    )


def paired(day, key):
    b = day[key]
    return dict(
        day=day["day"],
        snapshot=day["snapshot"],
        version=b["version"],
        prospective=day["prospective"],
        daily_return=b["daily_return"],
        exposure=b["exposure"],
        regime=day["regime"][0],
        risk=b["risk"],
        frozen=b["frozen"],
        nav=b["nav"],
        events=[dict(quantity=f["quantity"]) for f in b["fills"] if f.get("quantity")],
    )


def verdict(pair, expenses):
    """The interval is sealed once. Billing delays can never extend a losing test."""
    base, child = pair["left"], pair["right"]
    if len(base) != FORWARD_MIN or len(child) != FORWARD_MIN:
        return "observing", "等待完整配对窗口", None
    if not pair["admitted"] or not pair["base_verified"]:
        return "rejected", "历史独立验证未通过", None
    previous = pair["registered"]
    navs = [CAPITAL, CAPITAL]
    seen = set()
    for a, b in zip(base, child, strict=True):
        if not (
            a["day"] == b["day"] > previous
            and a["snapshot"] == b["snapshot"]
            and a["regime"] == b["regime"]
            and a["version"] == pair["base"]["id"]
            and b["version"] == pair["candidate"]["id"]
            and a["prospective"]
            and b["prospective"]
            and not a["frozen"]
            and not b["frozen"]
        ):
            return "rejected", "前瞻时点、版本、风险或行情不一致", None
        if not a["snapshot"] or a["snapshot"] in seen:
            return "rejected", "前瞻快照重复或缺失", None
        seen.add(a["snapshot"])
        for idx, point in enumerate((a, b)):
            if (
                not math.isfinite(point["daily_return"])
                or not 0 <= point["exposure"] <= 1
                or not point["risk"]
                or any(
                    not 0 <= point["risk"][k] <= limit
                    for k, limit in (
                        ("beta", LIMITS.beta),
                        ("volatility", LIMITS.volatility),
                        ("stress", LIMITS.stress_volatility),
                    )
                )
                or point["nav"] <= 0
                or not math.isclose(
                    navs[idx] * (1 + point["daily_return"]),
                    point["nav"],
                    rel_tol=0,
                    abs_tol=1.0e-5,
                )
            ):
                return "rejected", "账户净值、收益与敞口核对失败", None
            navs[idx] = point["nav"]
        previous = a["day"]
    from .data import sessions

    dates = [
        str(d.date())
        for d in sessions(pair["registered"], previous).index
        if str(d.date()) > pair["registered"]
    ]
    if dates != [d["day"] for d in base]:
        return "rejected", "连续前瞻交易日存在缺口", None
    try:
        result = compare(base, child, pair["attempts"])
    except ValueError as exc:
        return "rejected", str(exc), None
    gain = (child[-1]["nav"] - base[-1]["nav"]) / CAPITAL
    regimes = {}
    for a, b in zip(base, child, strict=True):
        line = regimes.setdefault(a["regime"], dict(days=0, excess=0.0))
        line["days"] += 1
        line["excess"] += b["daily_return"] - a["daily_return"]
    result.update(gain=gain, regimes=regimes)
    if (
        sum(
            k != "未知" and v["days"] >= 10 and v["excess"] > 0
            for k, v in regimes.items()
        )
        < 2
    ):
        return "rejected", "不同市场状态下的正增益证据不足", result
    if (
        not result["passed"]
        or gain < MIN_GAIN
        or sum(x["exposure"] for x in child) > sum(x["exposure"] for x in base) + 1e-9
        or any(
            sum(x["risk"][k] for x in child) > sum(x["risk"][k] for x in base) + 1e-9
            for k in ("volatility", "stress", "beta")
        )
    ):
        return "rejected", "扣费改善不足、回撤增加或风险敞口扩大", result
    if (
        not expenses["complete"]
        or not isinstance(expenses.get("incremental_cents"), int)
        or expenses["incremental_cents"] < 0
    ):
        return "awaiting_cost", "等待完整观察期运营成本凭证", result
    result["opex"] = expenses
    if child[-1]["nav"] - expenses["incremental_cents"] <= CAPITAL:
        return "rejected", "扣除运营费用后无净盈利", result
    return "approved", "同窗前瞻增益、风险和成本独立验证通过", result


def reject(state, version):
    state["failures"] += 1
    state["excluded"] = (state["excluded"] + [version])[-128:]
    state["next_research"] = state["sessions"] + min(126, 20 * 2 ** state["failures"])
    state["pair"] = None
    for key in ("candidate", "base"):
        state["books"].pop(key, None)


def transition(state, record, expenses):
    """Retire safely. Never migrate a position, cash balance or order between accounts."""
    b = record["managed"]
    history = state["history"]
    history.append(sample(b, record["daily_market"]))
    del history[:-250]
    status, reason, windows = diagnose(history, b)
    state.update(windows=windows, weak=state["weak"] + 1 if status != "normal" else 0)
    actions = []
    paused = state.get("paused")
    if paused:
        status, reason = "suspended", "人工停止新增，保留退出和保护"
        if record.get("cancelled"):
            actions.append(
                dict(
                    event="cancel",
                    reason="停止新增，撤销待买入",
                    symbols=record["cancelled"],
                )
            )
    if state["health"] != status and not state.get("switch"):
        actions.append(dict(event=status, reason=reason))
    state.update(health=status, reason=reason)
    pair = state.get("pair")
    if pair and paused:
        actions.append(
            dict(
                event="rejected",
                reason="人工暂停中断独立对照",
                version=pair["candidate"]["id"],
            )
        )
        reject(state, pair["candidate"]["id"])
    elif pair:
        if len(pair["left"]) < FORWARD_MIN:
            pair["left"].append(paired(record, "base"))
            pair["right"].append(paired(record, "candidate"))
        if len(pair["left"]) == FORWARD_MIN:
            outcome, why, result = verdict(
                pair, expenses(pair["left"][0]["day"], pair["left"][-1]["day"])
            )
            if outcome == "approved" and (
                status != "normal"
                or state["mode"] != "observe"
                or pair["base"]["id"] != state["active"]["id"]
            ):
                outcome, why = "rejected", "在用版本、组合健康或前瞻模式未通过检查"
            if pair.get("outcome") != outcome:
                actions.append(
                    dict(
                        event=outcome,
                        reason=why,
                        version=pair["candidate"]["id"],
                        comparison=result,
                    )
                )
            pair["outcome"] = outcome
            if outcome == "approved" and state["mode"] == "observe" and not b["frozen"]:
                state["switch"] = dict(
                    target=pair["candidate"], reason=why, rollback=False
                )
                state["pair"] = None
            elif outcome == "rejected":
                reject(state, pair["candidate"]["id"])
    if (
        state.get("switch")
        and not state["switch"]["rollback"]
        and (paused or status == "suspended")
    ):
        rejected = state.pop("switch")["target"]["id"]
        reject(state, rejected)
        actions.append(
            dict(event="rejected", reason="切换前组合暂停，取消升级", version=rejected)
        )
    if (
        state.get("backup")
        and status == "suspended"
        and not paused
        and not state.get("switch")
    ):
        state["switch"] = dict(target=state["backup"], reason=reason, rollback=True)
        if state.get("pair"):
            reject(state, state["pair"]["candidate"]["id"])
    change = state.get("switch")
    if change or status == "suspended" or (status == "warning" and b["scale"] > 0.5):
        # Clear already frozen buys before their execution window. Keep sells and guards.
        account = state["books"]["managed"]
        cancelled = [v["symbol"] for v in account["pending"] if v["quantity"] > 0]
        account["pending"] = [v for v in account["pending"] if v["quantity"] < 0]
        for row in b["rows"]:
            if row["quantity"] > 0:
                row.update(
                    action="等待",
                    reason="换版取消新增" if change else reason,
                    target=row["held"],
                    quantity=0,
                    target_weight=row["current_weight"],
                    change=0.0,
                    estimated_cost=0,
                    expected_gain=None,
                    net_estimate=None,
                )
                b["target_risk"] = None
        b["orders"] = len(account["pending"])
        if cancelled:
            actions.append(
                dict(
                    event="cancel",
                    reason="换版前撤销新增" if change else reason,
                    symbols=cancelled,
                )
            )
    if change:
        state.update(health="retiring", reason="旧版本仅退出，等待持仓、委托及结算清零")
        if not (
            any(account["book"]["qty"])
            or account["pending"]
            or account["guards"]
            or account["unsettled"]
            or b["receivable"]
        ):
            old = state["active"]
            target = change["target"]
            if (
                Rule(**target["rule"]).key() != target["id"]
                or target["id"] == old["id"]
            ):
                raise ValueError("版本切换核验失败")
            state.update(
                active=target,
                backup=None if change["rollback"] else old,
                health="suspended" if b["frozen"] else "normal",
                history=[],
                weak=0,
                reason=change["reason"],
                switch=None,
                last_research=state["sessions"],
                next_research=state["sessions"] + 60,
                failures=0,
            )
            if change["rollback"]:
                state["excluded"].append(old["id"])
            for key in ("candidate", "base"):
                state["books"].pop(key, None)
            actions.append(
                dict(
                    event="rollback" if change["rollback"] else "promote",
                    reason=change["reason"],
                    old=old["id"],
                    version=target["id"],
                )
            )
    record.update(
        health=state["health"], reason=state["reason"], windows=windows, actions=actions
    )
