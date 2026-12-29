"""Independent negative gates. A research replay cannot manufacture forward credit."""

from . import research, validation
from .strategy_risk import LIMITS


def evaluate(row, benchmark, attempts, expenses):
    base = row["validation"]
    final = row["shadow"]
    bm = benchmark["validation"]
    terminal = benchmark["shadow"]
    metrics = base["metrics"]
    band = research.bootstrap(
        base["nav"],
        bm["nav"],
        alpha=0.05 / max(1, attempts),
        reps=max(2000, 100 * min(attempts, 100)),
    )
    reasons = []
    if not validation.compare({"ensemble": base, "equal": bm})["passed"]:
        reasons.append("验证段未取得正收益及正增益，或对照不可比")
    if not validation.compare({"ensemble": final, "equal": terminal})["passed"]:
        reasons.append("历史模拟未保持增益")
    if band["low"] <= 0:
        reasons.append("区块重采样校正下界非正")
    if any(
        a["metrics"]["max_drawdown"] >= LIMITS.freeze or a["frozen"]
        for a in [base, final]
    ):
        reasons.append("触及账户回撤限制")
    if min(metrics["closed"], final["metrics"]["closed"]) < 30:
        reasons.append("卖出成交样本不足 30")
    if min(row["folds"]) <= 0:
        reasons.append("分段收益不稳定")
    if metrics["without_best_three"] <= 0:
        reasons.append("扣除前三笔正贡献后无盈利")
    for key, title in [
        ("stress", "三倍交易成本及半容量"),
        ("capacity", "五倍资金及四分之一容量"),
        ("neighbor", "相邻止损参数"),
    ]:
        if key not in row or key not in benchmark:
            reasons.append(title + "未验证")
            continue
        test = row[key]
        if (
            test["net_return"] <= max(0, benchmark[key]["net_return"])
            or test["max_drawdown"] >= LIMITS.freeze
        ):
            reasons.append(title + "未通过")
    simulation = final.get("simulation")
    if (
        not simulation
        or simulation.get("mode") != "replay"
        or simulation.get("forward_days") != 0
    ):
        reasons.append("缺少独立模拟回放或验证类型不符")
    else:
        if (
            simulation["net"] <= 0
            or simulation["drawdown"] >= LIMITS.freeze
            or simulation["fills"] < 30
        ):
            reasons.append("模拟交易引擎扣费收益、回撤或成交样本未通过")
        if simulation["status"] != "NORMAL" or simulation["pending"]:
            reasons.append("模拟交易账户受限或仍有在途委托")
    research_passed = not reasons
    if not expenses["complete"]:
        reasons.append("运营费用凭据不全")
    # This adapter receives archive replays only. No client-supplied permissions.
    reasons.extend(["预选股票池及归档可用时间未独立核验", "无独立前瞻与模拟准入凭据"])
    gate = research.gate(band["excess"], band["low"], metrics["max_drawdown"], 0, True)
    verdict = validation.apply_verdict(gate, dict(passed=not reasons, blockers=reasons))
    return dict(
        interval=band,
        research_passed=research_passed,
        blockers=reasons,
        verdict=verdict,
        passed=not reasons and verdict["status"] == "review_required",
        forward_days=0,
        after_operations=(
            metrics["final_usd"] - expenses["incremental_cents"] / 100
            if expenses["complete"]
            else None
        ),
    )
