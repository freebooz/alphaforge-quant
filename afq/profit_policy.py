"""Versioned independent evidence rules. Strategy settings cannot override hard vetoes."""

from __future__ import annotations

from .policy import FREEZE, FORWARD_MIN
from .strategy_risk import LIMITS

VERSION = "profitability-5.0.0"
LIMIT = min(0.15, FREEZE, LIMITS.freeze)
WEIGHTS = dict(
    oos=18,
    risk_adjusted=15,
    capital=15,
    stability=12,
    paper=12,
    statistics=10,
    stress=8,
    capacity=5,
    regimes=5,
)
TITLES = (
    "数据与成交真实性",
    "预测及统计有效性",
    "历史净收益",
    "独立样本外",
    "长期稳定性",
    "本金及压力",
    "成本与容量",
    "实时模拟",
    "持续监测",
)
PASS, FAIL, GAP, RISK = "验证通过", "验证失败", "证据不足", "存在风险"
CONTROLS = {"spy", "cash", "equal"}
RULES = dict(
    min_oos=756,
    min_history=2520,
    min_trips=100,
    min_periods=30,
    sharpe=1.0,
    calmar=1.0,
    profit_factor=1.2,
    positive_years=0.6,
    observation_days=90,
    forward_sessions=max(252, FORWARD_MIN),
    max_drawdown=LIMIT,
    weights=WEIGHTS,
)
ACTIONS = {
    1: ("数据采集中心", "核验成分变动、退市结算、历史修订、逐日接收时间与用途授权"),
    2: ("因子库", "分时间段做因子剔除对照，复查截面预测贡献和换手成本"),
    3: ("交易策略中心", "检查负期望及收益集中来源，约束持仓和换手，登记新版本"),
    4: ("AI模型训练中心", "仅用研究区间重新校准并比较基线，冻结版本后申请新前瞻窗口"),
    5: ("交易策略中心", "复核亏损年份与环境切换，在未见数据检验相邻参数"),
    6: ("风险控制中心", "复核回撤、跳空及退出能力，检查风险冻结后的持仓处置"),
    7: ("历史回测中心", "补齐运营账单，核对成交参与率、价差和冲击模型"),
    8: ("模拟交易中心", "历史审查合格后登记新影子观察期，核对同版本执行差异"),
    9: ("交易策略中心", "复核近期多窗口衰减，冻结新版本后重新送审"),
}


def assess(e):
    rules = RULES
    flags = [[] for _ in TITLES]

    def flag(i, status, message):
        flags[i - 1].append((status, message))

    limit = min(e["limit"], LIMIT)
    for x in e["invalid"]:
        flag(1, FAIL, x)
    for x in e["missing"]:
        flag(1, GAP, x)
    m = e["metrics"]
    trades = e["trades"]
    s = e["statistics"]["excess"]
    full = (
        trades["count"] >= rules["min_trips"] and e["effective"] >= rules["min_periods"]
    )
    if not full:
        flag(2, GAP, "完整往返或独立交易周期不足")
    if not s or not s["adjusted"] or s["adjusted"][0] <= 0:
        flag(2, GAP, "多重试验校正后日超额下界未超过零")
    if full and (not trades["ci"] or trades["ci"][0] <= 0):
        flag(2, GAP, "交易期望置信下界未确认正值")
    if e.get("model_ok") is False:
        flag(2, RISK, "模型未稳定超过方向基线")
    if full and trades["expectation"] <= 0:
        flag(3, FAIL, "扣费后单笔交易期望非正")
    if m["net_return"] <= 0:
        flag(3, FAIL if full else GAP, "执行净收益非正")
    if e["days"] < rules["min_history"]:
        flag(3, GAP, "实际历史不足十年参考长度")
    for key in ("sharpe", "calmar", "profit_factor"):
        if m.get(key) is None or m[key] < rules[key]:
            flag(3, RISK, key + " 未达到参考标准")
    if not e["independent"]:
        flag(4, GAP, "研究区间已可见，缺少独立终检")
    if e["oos_days"] < rules["min_oos"]:
        flag(4, GAP, "滚动交易样本不足")
    if e.get("contaminated"):
        flag(4, FAIL, "独立测试集已参与选择或优化")
    if e.get("overfit"):
        flag(4, FAIL, "训练优势在样本外反转或相邻参数失效")
    if e["positive_years"] < rules["positive_years"]:
        flag(5, RISK, "盈利年度比例偏低")
    if e["concentrated"]:
        flag(5, RISK, "盈利来源集中，需独立验证策略机制")
    if e.get("bear_loss"):
        flag(5, RISK, "下跌环境损失超限，尚未验证切换机制")
    if m["max_drawdown"] >= limit or m["frozen"]:
        flag(6, FAIL, "回撤达到限制或账户已冻结")
    if e.get("stress_breach"):
        flag(6, FAIL, "压力情景触及风险限制")
    if not e.get("stress_ready"):
        flag(6, GAP, "压力证据不足")
    if not e["costs_complete"]:
        flag(7, GAP, "实际增量运营费用未核定")
    if e.get("after_operations") is not None and e["after_operations"] <= 0:
        flag(7, FAIL, "运营费后净收益非正")
    if e.get("cost_failure"):
        flag(7, FAIL, "提高成本后盈利失效")
    if not e.get("capacity"):
        flag(7, GAP, "缺乏满足成交和风险要求的资金档")
    if not e.get("paper_verified"):
        flag(8, GAP, "无同版本合格的前瞻模拟交易证据")
    if not e.get("monitored"):
        flag(9, GAP, "尚无持续监测记录")
    if e.get("decay"):
        flag(9, FAIL, "连续独立观察期衰减")
    layers = []
    for i, items in enumerate(flags, 1):
        status = next(
            (k for k in (FAIL, GAP, RISK) if any(v == k for v, _ in items)), PASS
        )
        layers.append(
            dict(
                layer="L" + str(i),
                name=TITLES[i - 1],
                status=status,
                reasons=[m for _, m in items],
                recommendation=ACTIONS[i][1] if items else None,
            )
        )
    failed = any(x["status"] == FAIL for x in layers)
    missing = any(x["status"] == GAP for x in layers)
    history = all(not a for a in flags[:7])
    # Preserve an actionable historical warning even before forward observations
    # exist. Missing historical evidence and every veto still take precedence.
    historical_warning = any(x["status"] == RISK for x in layers[:7]) and not any(
        x["status"] == GAP for x in layers[:7]
    )
    status = (
        "REJECTED"
        if failed
        else "HISTORICAL_PASSED"
        if history and not e.get("paper_verified")
        else "WATCHLIST"
        if historical_warning
        else "INSUFFICIENT_EVIDENCE"
        if missing
        else "WATCHLIST"
        if any(flags)
        else "PAPER_TRIAL"
    )
    if e["strategy"] in CONTROLS:
        status = "RESEARCH"
    if e.get("decay"):
        status = "DEGRADED"
    return dict(
        layers=layers,
        admission_status=status,
        historical_passed=history and status != "RESEARCH",
        validation_status=FAIL
        if failed
        else GAP
        if missing
        else RISK
        if any(flags)
        else PASS,
        risk_level="高"
        if failed
        else "待核定"
        if missing
        else "中"
        if any(flags)
        else "低",
        evidence_confidence="低"
        if missing or flags[0] or not full
        else "中"
        if any(flags)
        else "高",
        reasons=[v for items in flags for _, v in items],
        paper_allowed=False,
        feedback=[
            dict(layer=i, center=ACTIONS[i][0], task=ACTIONS[i][1])
            for i, a in enumerate(flags, 1)
            if a
        ],
    )


def score(e):
    m = e["metrics"]

    def unit(value):
        return min(1.0, max(0.0, value)) if value is not None else None

    good = e["statistics"]["excess"]
    parts = dict(
        oos=unit(m["cagr"] / 0.10 if m["cagr"] is not None and e["oos_days"] else None),
        risk_adjusted=unit(m["sharpe"] / 2 if m.get("sharpe") is not None else None),
        capital=unit(1 - m["max_drawdown"] / e["limit"]),
        stability=unit(e["positive_years"]),
        paper=e.get("paper_score") if e.get("paper_verified") else None,
        statistics=unit(
            1 - good["p_adjusted"]
            if good and good["p_adjusted"] is not None and good["mean"] > 0
            else 0
            if good and good["p_adjusted"] is not None
            else None
        ),
        stress=e.get("stress_fraction"),
        capacity=e.get("capacity_fraction"),
        regimes=e.get("regime_fraction"),
    )
    total = sum(WEIGHTS[k] * v for k, v in parts.items() if v is not None)
    missing = [k for k, v in parts.items() if v is None]
    grade = None
    if not missing and not e["missing"] and not e["invalid"] and e["independent"]:
        grade = next(
            g
            for threshold, g in [
                (90, "S"),
                (80, "A"),
                (70, "B"),
                (60, "C"),
                (40, "D"),
                (0, "F"),
            ]
            if total >= threshold
        )
    return dict(
        profitability_score=round(total, 2),
        grade=grade,
        components=parts,
        unverified=missing,
        available_points=100 - sum(WEIGHTS[k] for k in missing),
    )


def drift(returns, hard=False, previous=None):
    """Three disjoint sixty-session losses are needed for retirement."""
    import numpy as np

    if previous == "RETIRED":
        return previous
    if hard:
        return "SUSPENDED"
    v = np.asarray(returns, float)
    if len(v) < 30:
        return "INSUFFICIENT_EVIDENCE"

    def negative(x):
        return np.prod(1 + x) < 1

    if len(v) >= 180 and all(negative(a) for a in np.split(v[-180:], 3)):
        return "RETIRED"
    if len(v) >= 120 and all(negative(a) for a in np.split(v[-120:], 2)):
        return "SUSPENDED"
    if len(v) >= 60 and all(negative(a) for a in np.split(v[-60:], 2)):
        return "DEGRADED"
    return "WATCHLIST" if negative(v[-30:]) else "NORMAL"
