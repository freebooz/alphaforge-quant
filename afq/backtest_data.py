"""Pinned data and walk-forward predictions for historical daily experiments."""

from __future__ import annotations

from .rooms import current as room_context
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
import re

import exchange_calendars as xc
import numpy as np
import pandas as pd
from pydantic import Field, model_validator

from . import center, dynamic, dynamic_data as dd, strategy_rules as rules
from .data import HORIZON, digest, load, sessions
from .history import checksum

ENGINE = "history-daily-5.0.0"
NAMES = dict(
    cash="现金",
    spy="基准持有（含风控）",
    equal="等权组合",
    **{
        k: rules.NAMES[k]
        for k in ("ma", "momentum", "revert", "multi", "ai", "adaptive")
    },
    blend="多模型组合",
)
AI = {"ai", "adaptive", "blend"}
RANGES = {
    "1m": 1,
    "3m": 3,
    "6m": 6,
    **{f"{n}y": n * 12 for n in (1, 3, 5, 10, 15, 20, 30, 40, 50)},
}
STRESS = (
    "zero",
    "high",
    "double",
    "extreme",
    "thin",
    "delay",
    "spread",
    "capital",
    "tight",
    "best",
)


class Config(rules.Strict):
    period: str = "50y"
    start: str | None = None
    end: str | None = None
    frame: Literal["1Day"] = "1Day"
    strategies: list[str] = Field(
        default_factory=lambda: list(NAMES), min_length=1, max_length=10
    )
    capital: int = Field(100000, ge=1000, le=100000000)
    pool: Literal[30, 100, 300, 0] = 100
    top: int = Field(10, ge=1, le=30)
    symbol: str = Field("", max_length=15)
    settlement: Literal["historical", "0", "1", "2", "3", "5"] = "historical"
    execution: Literal["market", "limit", "stop", "stop_limit"] = "market"
    tif: Literal["DAY", "FOK", "IOC", "GTC"] = "DAY"
    offset_bp: int = Field(50, ge=0, le=1500)
    fee: int = Field(100, ge=0, le=100000)
    slippage: int = Field(4, ge=0, le=100)
    spread: int = Field(1, ge=0, le=100)
    impact: float = Field(0.1, ge=0, le=3)
    participation: float = Field(0.001, gt=0, le=0.10)
    gross: float = Field(0.8, ge=0.01, le=0.92)
    drawdown: float = Field(0.25, ge=0.01, le=0.25)
    stop: int = Field(0, ge=0, le=5000)
    take: int = Field(0, ge=0, le=10000)
    trail: int = Field(0, ge=0, le=5000)
    step: int = Field(21, ge=5, le=63)
    train: int = Field(504, ge=126, le=2520)
    window: Literal["fixed", "expanding"] = "fixed"
    test: int = Field(252, ge=21, le=504)
    seed: int = Field(29, ge=0, le=2147483647)
    paths: int = Field(1000, ge=100, le=10000)
    stress: list[str] = Field(
        default_factory=lambda: ["double", "thin", "delay"], max_length=len(STRESS)
    )
    mode: Literal["audit", "research"] = "audit"

    @model_validator(mode="after")
    def valid(self):
        pattern = r"[A-Z][A-Z0-9.-]{0,14}" if room_context.get().market == "US" else room_context.get().pattern
        if self.symbol and not re.fullmatch(pattern, self.symbol):
            raise ValueError("回测代码与当前市场不符")
        for group, allowed in [(self.strategies, NAMES), (self.stress, STRESS)]:
            if len(group) != len(set(group)) or set(group) - set(allowed):
                raise ValueError("策略或压力方案重复或未注册")
        if self.period not in {*RANGES, "max", "custom"}:
            raise ValueError("未知时间范围")
        if self.period == "custom":
            from datetime import date

            if (
                not self.start
                or not self.end
                or date.fromisoformat(self.start) >= date.fromisoformat(self.end)
            ):
                raise ValueError("自定义起止日期无效")
        elif self.start or self.end:
            raise ValueError("请选择自定义区间")
        if self.tif in {"IOC", "FOK"} and self.execution.startswith("stop"):
            raise ValueError("日线无法验证触发后即时委托")
        return self


def code_id():
    here = Path(__file__).parent
    files = [
        here / (f + ".py")
        for f in (
            "backtest_data",
            "backtest_engine",
            "backtest_analysis",
            "backtest_jobs",
            "independent_ledger",
            "sim_ledger",
            "validation_protocol",
            "dynamic_data",
            "dynamic",
            "execution",
            "policy",
            "strategy_rules",
            "strategy_risk",
            "factor_engine",
            "outcomes",
            "validation",
            "data",
        )
    ]
    files.extend(sorted((here.parent / "crates" / "core").glob("*.rs")))
    return digest(b"".join(f.read_bytes().replace(b"\r\n", b"\n") for f in files))


def catalog(root):
    meta = load(root / "history/latest.json")
    sid = meta["snapshot"]
    if (
        not re.fullmatch("[a-f0-9]{20}", sid)
        or load(root / "history" / sid / "manifest.json") != meta
    ):
        raise ValueError("历史版本不一致")
    file = root / "history" / sid / "coverage-by-date.csv"
    if checksum(file) != meta["checksums"][file.name]:
        raise ValueError("历史覆盖摘要不匹配")
    counts = pd.read_csv(file, index_col="date")
    _, today = center.dates()
    good = counts[
        (counts.ohlcv == counts.expected)
        & (counts.expected > 0)
        & (counts.index < str(today))
    ]
    if good.empty:
        raise ValueError("尚无完整成分行情日")
    return meta, counts, today, good.index[-1]


def preflight(root, c):
    meta, counts, today, last = catalog(root)
    end = c.end or str((pd.Timestamp(today) - pd.Timedelta(days=1)).date())
    start = c.start or (
        counts.index[0]
        if c.period == "max"
        else str((pd.Timestamp(today) - pd.DateOffset(months=RANGES[c.period])).date())
    )
    if start >= end or end >= str(today):
        raise ValueError("目标区间无已结束交易日或数据已过期")
    dates = sessions(start, end).index.strftime("%Y-%m-%d")
    section = counts.reindex(dates)
    supported = counts[counts.ohlcv > 0]
    possible = section[
        (section.ohlcv > 0)
        & (section.index <= last)
        & (section.index >= supported.index[0])
    ]
    if len(possible) < 2:
        raise ValueError("区间内没有足够的日线开盘及成交量，拒绝虚构成交")
    gaps = section.ohlcv.isna() | (section.ohlcv < section.expected)
    runs = gaps.ne(gaps.shift()).cumsum()
    missing = [
        [g.index[0], g.index[-1], len(g)] for _, g in section[gaps].groupby(runs[gaps])
    ]
    calendar = sessions(supported.index[0], last).index
    warm = 60 + (c.train + 2 * HORIZON + 63 + 4 if AI.intersection(c.strategies) else 0)
    if len(calendar) <= warm or calendar[warm] >= pd.Timestamp(possible.index[-1]):
        raise ValueError("历史预热与训练隔离期不足，不能执行所选方案")
    earliest = max(str(calendar[warm].date()), possible.index[0])
    expected = int(section.expected.sum())
    leading = section.expected.isna()
    return dict(
        dataset=meta["snapshot"],
        requested=[start, end],
        latest_complete=last,
        earliest=earliest,
        available=[possible.index[0], possible.index[-1]],
        archive=[counts.index[0], counts.index[-1]],
        warmup=60,
        missing=missing,
        incomplete_days=int(gaps.sum()),
        days=len(section),
        expected=expected,
        uncovered_sessions=int(leading.sum()),
        membership_coverage=float(section.records.sum()/expected) if expected else None,
        price_coverage=float(section.observed.sum()/expected) if expected else None,
        ohlcv_coverage=float(section.ohlcv.sum()/expected) if expected else None,
        delisting_coverage=None,
        corporate_action_coverage=None,
        manifest=checksum(root / "history" / meta["snapshot"] / "manifest.json"),
        ohlcv=int(section.ohlcv.sum()),
        first_ohlcv=supported.index[0],
        tickers=meta["members"]["tickers"],
        precision="日线估算，开盘采用前一已知日的20日均量限额，非盘口成交",
        bias="历史成分按生效日还原。仅可核定单位的 Yahoo 子集可成交，缺失退市股及历史修订存在偏差。",
        calendar=room_context.get().exchange+"/" + xc.__version__,
        engine=ENGINE,
        code=code_id(),
    )


def prepare(root, plan, check=lambda: None):
    path = root / "history" / plan["dataset"] / "manifest.json"
    if plan.get("manifest") and checksum(path) != plan["manifest"]:
        raise ValueError("冻结后历史数据清单已变更")
    meta = load(path)
    first = max(
        pd.Timestamp(plan["first_ohlcv"]),
        pd.Timestamp(plan["available"][0])
        - pd.Timedelta(days=plan.get("lookback", 1200)),
    )
    p = dd.archive(
        root,
        meta,
        str(first.date()),
        until=plan["available"][1],
        execution_only=True,
        check=check,
    )
    return features(p, check)


def features(p, check=lambda: None):
    n, k = p.close.shape
    if n <= 60 or k <= 1:
        raise ValueError("历史交易日或可还原成分不足")
    x = np.empty((n, k, len(dd.FEATURES)), np.float32)
    y = np.empty((n, k))
    valid = np.empty((n, k), bool)
    opening = valid.copy()
    adv = np.empty((n, k))
    ma = np.empty((n, k), np.float32)
    daily = np.empty_like(ma)
    # Bound transient rolling-window allocations by slicing the security axis.
    for j in range(0, k, 48):
        check()
        ix = np.s_[:, j : j + 48]
        sub = dd.Panel(
            p.dates,
            p.symbols[j : j + 48],
            *(getattr(p, f.name)[ix] for f in fields(p)[2:]),
        )
        m = dd.samples(sub, rational_splits=True)
        x[ix], y[ix], adv[ix], valid[ix], opening[ix] = (
            m.x,
            m.y,
            m.adv,
            m.valid,
            m.openable,
        )
        prev = np.roll(sub.close, 1, axis=0) / sub.split
        r = np.where(m.valid, (sub.close + sub.dividend) / prev, np.nan)
        r[0] = np.nan
        daily[ix] = r - 1
        # The 60-session eligibility mask excludes every window crossing a gap.
        series = np.cumprod(np.where(np.isfinite(r), r, 1), axis=0)
        ma[ix] = series / dd._rolling(series, 20) - 1
    active = p.member & valid & np.isfinite(x).all(axis=2)
    active[:, -1] = False
    cal = sessions(p.dates[0], p.dates[-1])
    return SimpleNamespace(
        p=p,
        days=p.dates.strftime("%Y-%m-%d").tolist(),
        opens=cal.open.astype(str).tolist(),
        closes=(cal.close + pd.Timedelta(minutes=5)).astype(str).tolist(),
        x=x,
        y=y,
        adv=adv,
        valid=valid,
        opening=opening,
        ma=ma,
        daily=daily,
        eligible=active,
    )


def universe(t, c):
    active = t.eligible.copy()
    if c.symbol:
        if c.symbol not in t.p.symbols[:-1]:
            raise ValueError("指定证券没有可核定的历史成分行情")
        active &= np.array(t.p.symbols) == c.symbol
    elif c.pool:
        # Stable liquidity rank, no use of a later pool or of future labels.
        for i, row in enumerate(active):
            ids = np.flatnonzero(row)
            ranks = np.argsort(-t.x[i, ids, 6], kind="stable")
            row[ids[ranks[c.pool :]]] = False
    return active


def forecast(t, c, active, start, end, check=lambda: None):
    """Training, 63-session internal validation and an embargo before publication."""
    from scipy.special import expit, logit

    folds = []
    predictions = {}
    for a in range(start, end, c.test):
        check()
        b = min(a + c.test, end)
        validation_end = a - HORIZON - 2
        val = validation_end - 63
        cutoff = val - 2
        low = max(0, cutoff - HORIZON - c.train) if c.window == "fixed" else 0
        # Never present the fitter with prediction-period features or immature labels.
        if cutoff - HORIZON - low < 126:
            raise ValueError("滚动训练隔离窗口不足")
        train = slice(low, cutoff - HORIZON)
        mask = active[train] & np.isfinite(t.y[train])
        if mask.sum() < 100:
            raise ValueError("训练成熟标签不足")
        m = SimpleNamespace(x=t.x[train], y=t.y[train])
        model = dynamic.fit(m, active[train], len(m.y) + HORIZON)
        v = slice(val, validation_end)
        ok = active[v] & np.isfinite(t.y[v])
        if not ok.any():
            raise ValueError("缺少独立内部验证标签")
        _, prob = dynamic.predict(model, t.x[v][ok])
        truth = t.y[v][ok] > 0
        shift = float(
            logit(np.clip(truth.mean(), 0.01, 0.99))
            - logit(np.clip(prob.mean(), 0.01, 0.99))
        )
        model.update(calibration=shift, features=list(dd.FEATURES))
        key = digest(rules.encode(model).encode())[:20]
        folds.append(
            dict(
                id=key,
                training=[t.days[low + model["first"]], t.days[low + model["last"]]],
                maturity=t.days[low + model["last"] + HORIZON],
                validation=[t.days[val], t.days[validation_end - 1]],
                validation_maturity=t.days[validation_end - 1 + HORIZON],
                test=[t.days[a], t.days[b - 1]],
                published=t.opens[a],
                samples=model["samples"],
                validation_samples=int(ok.sum()),
                model=model,
            )
        )
        for i in range(a, b):
            if (i - start) % c.step:
                continue
            ids = np.flatnonzero(active[i])
            mu, pr = dynamic.predict(model, t.x[i, ids])
            predictions[i] = (
                key,
                mu,
                expit(logit(np.clip(pr, 1e-9, 1 - 1e-9)) + shift),
            )
    return folds, predictions


def causal_check(t, c, start, end, targets, check=lambda: None):
    """Reconstruct prefix features and retrain with no access to later observations."""
    from .backtest_engine import signals
    inspected = []
    # One early decision and a later, aligned rebalance. Keep allocations bounded.
    for i in sorted({start, start + ((end - start - 1) // (2 * c.step)) * c.step}):
        check()
        # Keep the original rolling origin for identical floating point accumulation.
        raw = dd.Panel(t.p.dates[:i+1], t.p.symbols,
                       *(getattr(t.p, f.name)[:i+1] for f in fields(t.p)[2:]))
        prefix = features(raw, check)
        active = universe(prefix, c)
        pred = {}
        if AI.intersection(c.strategies):
            # Labels whose exits would occur after the close are absent from this fit.
            _, pred = forecast(prefix, c, active, start, i+1, check)
        earlier = signals(prefix, c, active, pred, i, i+1)[i]
        if earlier != targets[i]:
            raise ValueError(t.days[i] + " · 截断未来行情后预测或历史决策变化")
        inspected.append(t.days[i])
        del prefix, active, raw
    return dict(prefix_dates=inspected, passed=True, scope="抽样截断未来行情并重算因子、预测与目标仓位")
