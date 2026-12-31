"""Closed daily strategy grammar. No dynamic code or arbitrary factor names."""

from __future__ import annotations

import json
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .data import digest

VERSION = "daily-strategy-5.0.0"
NAMES = {
    "hold": "买入持有",
    "ma": "均线趋势",
    "momentum": "中期动量",
    "revert": "均值回归",
    "multi": "多因子选股",
    "ai": "AI 预测",
    "adaptive": "AI 动态风控",
    "cross": "双均线",
    "macd": "MACD 趋势",
    "breakout": "通道突破",
    "pullback": "趋势回调",
    "relative": "相对强度",
    "accel": "动量加速",
    "rsi": "RSI 反转",
    "quiet": "低波动",
    "resonance": "多周期共振",
    "volume": "相对放量突破",
    "gap": "跳空修复",
    "rotation": "行业相对轮动",
    "event": "事件与量价确认",
    "value": "盈利收益率与估值",
    "growth": "营收与盈利改善",
    "quality": "经营利润率与盈利质量",
}
BASELINES = tuple(NAMES)[:7]
AI = {"ai", "adaptive"}
FUNDAMENTAL = {"value", "growth", "quality"}
REVERSE = {"revert", "rsi", "gap"}
REGIMES = (
    "强势上涨",
    "上涨",
    "震荡",
    "下跌",
    "强势下跌",
    "高波动",
    "低波动",
    "极端恐慌",
    "流动性紧张",
    "转换期",
    "未知",
)
NO_BUY = {"强势下跌", "极端恐慌", "流动性紧张", "未知"}


def encode(obj):
    return json.dumps(
        obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Rule(Strict):
    legs: list[str] = Field(min_length=1, max_length=4)
    mode: Literal["any", "all"] = "any"
    stop: int = Field(450, ge=100, le=800)
    profit: int = Field(1000, ge=200, le=4000)
    trail: int = Field(600, ge=100, le=1500)
    days: int = Field(30, ge=5, le=126)
    interval: int = Field(5, ge=1, le=21)
    threshold: int = Field(54, ge=50, le=85)
    edge: int = Field(25, ge=0, le=500)
    weight: int = Field(850, ge=100, le=1000)
    allocation: Literal[
        "equal",
        "risk",
        "inverse_vol",
        "mean_variance",
        "risk_parity",
        "min_variance",
        "target_vol",
        "factor_score",
        "ai_return",
        "market_cap",
        "max_diversification",
        "hrp",
        "black_litterman",
        "cvar",
    ] = "risk"
    regimes: list[str] = Field(default_factory=list, max_length=7)
    dynamic: bool = False
    staged: bool = False

    @model_validator(mode="after")
    def legal(self):
        ids = set(self.legs)
        if (
            len(ids) != len(self.legs)
            or ids - set(NAMES)
            or ("hold" in ids and len(ids) > 1)
        ):
            raise ValueError("仅允许不同的登记构件，持有基准单列")
        if self.profit <= self.stop or self.interval > self.days:
            raise ValueError("止盈须高于计划止损，调仓间隔不能长于持有期")
        if set(self.regimes) - set(REGIMES) or NO_BUY.intersection(self.regimes):
            raise ValueError("市场条件无效或始终禁止买入")
        if self.mode == "all" and (
            ("breakout" in ids or "volume" in ids)
            and ids & {"revert", "pullback", "rsi"}
            or "ma" in ids
            and ids & {"revert", "pullback"}
        ):
            raise ValueError("入场条件互斥")
        self.legs = sorted(ids)
        self.regimes = sorted(set(self.regimes))
        if len(ids) == 1:
            self.mode = "any"
        if not ids & AI:
            self.threshold = 54
        if "adaptive" in ids:
            self.dynamic = True
        return self

    def key(self):
        return digest(encode([VERSION, self.model_dump()]).encode())[:20]


def preset(name):
    return Rule(
        legs=[name],
        dynamic=name == "adaptive",
        staged=name == "adaptive",
        interval=1 if name == "hold" else 5,
        trail=1500 if name == "hold" else 600,
        allocation="equal" if name == "hold" else "risk",
    )


class Plan(Strict):
    cn_factors: list[str] = Field(default_factory=list,max_length=202)
    cn_bundle: dict | None = None
    snapshot: str = Field(pattern=r"^[a-f0-9]{20}$")
    device: Literal["auto", "cuda"] = "auto"
    method: Literal["evolution", "random", "grid", "bayesian"] = "evolution"
    population: int = Field(4, ge=2, le=16)
    generations: int = Field(2, ge=1, le=8)
    patience: int = Field(2, ge=1, le=8)
    retry_once: bool = False
    seconds: int = Field(300, ge=20, le=1800)
    horizon: Literal[5, 10, 20] = 20
    pool: list[str] = Field(
        default_factory=lambda: [
            "ma",
            "momentum",
            "multi",
            "revert",
            "adaptive",
            "quiet",
        ],
        min_length=2,
        max_length=len(NAMES) - 1,
    )
    champions: list[str] = Field(default_factory=list, max_length=6)
    seed: int = Field(29, ge=0, le=2**31 - 1)
    objective: Literal["balanced", "defensive", "low_turnover"] = "balanced"

    @model_validator(mode="after")
    def valid(self):
        if (
            self.generations * self.population * (1 + int(self.retry_once)) > 48
            or len(set(self.pool)) != len(self.pool)
            or set(self.pool) - set(NAMES)
            or "hold" in self.pool
        ):
            raise ValueError("构件池无效或超过每轮 48 次搜索预算")
        if len(set(self.champions)) != len(self.champions):
            raise ValueError("重复策略")
        return self


def regime(change, vol, breadth, liquidity, previous):
    from math import isfinite

    if (
        not all(map(isfinite, (change, vol, breadth, liquidity, previous)))
        or not 0 <= breadth <= 1
    ):
        return ["未知"]
    state = (
        "强势上涨"
        if change >= 0.05
        else "上涨"
        if change >= 0.012
        else "强势下跌"
        if change <= -0.05
        else "下跌"
        if change <= -0.012
        else "震荡"
    )
    tags = [state]
    if vol >= 0.02:
        tags.append("高波动")
    if vol < 0.007:
        tags.append("低波动")
    if change < -0.08 or vol > 0.035 and breadth < 0.2:
        tags.append("极端恐慌")
    if liquidity < 0.4:
        tags.append("流动性紧张")
    if (
        change * previous < 0
        and abs(change - previous) > 0.02
        or change > 0.025
        and breadth < 0.35
        or change < -0.025
        and breadth > 0.65
    ):
        tags.append("转换期")
    return tags


def baseline_matches(v, threshold):
    # A leg is only a hypothesis. All entries pass independent eligibility, cost and risk gates.
    return {
        "hold": True,
        "ma": v["ma_20"] > 0,
        "momentum": v["return_20"] > 0.015,
        "revert": v["ma_20"] < -0.025 and v["return_1"] > 0 and v["return_60"] > -0.15,
        "multi": v["factor"] > 0.58 and v["return_20"] > 0,
        "ai": v["prob"] >= threshold / 100 and v["mu"] > 0,
        "adaptive": v["prob"] >= threshold / 100
        and v["mu"] > 0
        and v["return_5"] > 0
        and v["tail"] < 0.12,
    }


def matched(v, threshold):
    return {
        **baseline_matches(v, threshold),
        "value": v.get("earnings_yield", 0) >= 0.055
        and v.get("profitable_quarters", 0) >= 3
        and v.get("revenue_growth", -1) > -0.1,
        "growth": v.get("revenue_growth", 0) > 0.1
        and v.get("income_growth", 0) > 0
        and v.get("op_margin", 0) > 0,
        "quality": v.get("op_margin", 0) > 0.15
        and v.get("profitable_quarters", 0) == 4
        and v.get("income_growth", -1) >= 0,
        "cross": v["ma_5"] < v["ma_20"] and v["slope"] > 0,
        "macd": v["macd_relative"] > 0 and v["return_5"] > 0,
        "breakout": v["channel"] >= 0.999 and v["ma_20"] > 0,
        "pullback": v["ma_60"] > 0 and -0.025 < v["ma_20"] < 0 and v["return_1"] > 0,
        "relative": v["return_20"] > max(0, v["market_return"]),
        "accel": v["acceleration"] > 0 and v["return_20"] > 0,
        "rsi": v["rsi14"] < 0.38 and v["return_1"] > 0 and v["return_60"] > -0.15,
        "quiet": v["vol_20"] < 0.015 and v["return_20"] > 0,
        "resonance": min(v["return_5"], v["return_20"], v["return_60"]) > 0,
        "volume": v["volume_ratio"] > 1.25 and v["channel"] >= 0.999 and v["ma_20"] > 0,
        "rotation": v.get("industry_edge", 0) > 0
        and v["return_20"] > 0
        and v["factor"] >= 0.5,
        "event": v.get("event_signal", 0) > 0
        and v["return_5"] > 0
        and v["volume_ratio"] >= 1,
        "gap": v["gap_reversal"] > 0.02
        and v["return_1"] > 0
        and v["return_60"] > -0.15,
    }
