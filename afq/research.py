"""Chronological backtests, independent ledger reconstruction and paired inference."""

from __future__ import annotations
import numpy as np
from scipy.stats import rankdata
from .execution import Ledger, execute, intent, xirr

from .policy import (
    CAPITAL,
    SINGLE,
    FREEZE,
    GROSS,
    ADV,
    TOP_K,
    COST_BP,
    FEE,
    FORWARD_MIN,
)
from .data import symbol_axis


def gate(excess, lower, drawdown, days, reconciled, direction_ok=True):
    if not reconciled:
        return dict(status="quarantined", reason="账本不一致")
    if (
        not all(np.isfinite([excess, lower, drawdown, days]))
        or excess <= 0
        or drawdown >= FREEZE
    ):
        return dict(status="rejected", reason="净超额非正、指标缺失或回撤达到风险限制")
    if not direction_ok:
        return dict(
            status="rejected", reason="方向预测退化或未超过朴素基线，排名收益单独报告"
        )
    if lower <= 0 or days < FORWARD_MIN:
        return dict(status="candidate", reason="置信下界不足或真实前瞻样本不足")
    return dict(status="review_required", reason="仍需独立验证与人工审批")


def summarize(nav, dates, events, dividends):
    values = np.asarray(nav, dtype=float)
    returns = values[1:] / values[:-1] - 1
    drawdown = 1 - values / np.maximum.accumulate(values)
    days = (dates[-1] - dates[0]).days
    fills = [e for e in events if e.get("quantity")]
    fee = sum(e["fee_cents"] for e in fills)
    impact = sum(e["impact_cents"] for e in fills)
    traded = sum(abs(e["quantity"]) * e["price_cents"] for e in fills)
    vol = float(returns.std(ddof=1) * np.sqrt(252))
    ret = float(values[-1] / values[0] - 1)
    downside = float(np.sqrt(np.mean(np.minimum(returns, 0) ** 2) * 252))
    cagr = float((1 + ret) ** (365 / days) - 1) if days > 0 else None
    return dict(
        net_return=ret,
        twr=ret,
        annual=cagr,
        max_drawdown=float(drawdown.max()),
        xirr=xirr([(0, -float(values[0])), (days, float(values[-1]))]),
        volatility=vol,
        sharpe=float(returns.mean() * 252 / vol) if vol > 0 else None,
        sortino=float(returns.mean() * 252 / downside) if downside > 0 else None,
        calmar=cagr / float(drawdown.max())
        if drawdown.max() > 0 and cagr is not None
        else None,
        tail_05=float(np.quantile(returns, 0.05)),
        trades=len(fills),
        turnover=float(traded / values.mean()),
        fee_usd=fee / 100,
        impact_usd=impact / 100,
        before_costs=float(ret + (fee + impact) / values[0]),
        dividend_usd=dividends / 100,
        rejects=sum(e["status"] == "rejected" for e in events),
        final_usd=nav[-1] / 100,
    )


def weights(name, score, symbols, active=None, *, target=GROSS):
    if not 0 < target <= GROSS:
        raise ValueError("目标仓位越过硬风控上限")
    n = len(symbols)
    w = np.zeros(n)
    allowed = (
        np.ones(n - 1, dtype=bool) if active is None else np.asarray(active, dtype=bool)
    )
    if len(allowed) != n - 1:
        raise ValueError("成分维度不一致")
    indices = np.flatnonzero(allowed)
    if name == "spy":
        w[-1] = target
    elif name != "cash":
        if len(indices) < TOP_K:
            return None
        if name != "equal":
            if score is None or len(score) != n - 1 or not np.isfinite(score).all():
                raise ValueError("禁止使用无效分数交易")
            indices = indices[
                np.argsort(-np.asarray(score)[indices], kind="stable")[:TOP_K]
            ]
        w[indices] = target / len(indices)
    return w.tolist()


PREDICTION_STATES = ("可用","特征分布异常","校准样本不足","区间过宽","尾部风险偏高","方向不明确","预期净收益不足","模型分歧过大","近期模型退化","交易流动性不足")
PREDICTION_CODES = ("VALID","OUT_OF_DISTRIBUTION","INSUFFICIENT_DATA","HIGH_UNCERTAINTY","ABSTAIN","LOW_CONFIDENCE","ABSTAIN","MODEL_DISAGREEMENT","MODEL_DEGRADED","ABSTAIN")


def constrain_increases(order, states):
    """An abstention never prevents a reduction or reallocates the unused budget."""
    if order.rejected:
        return
    for j, state in enumerate(states):
        if state != 0 and order.quantity[j] > 0:
            order.quantity[j] = 0
            order.restriction = "预测弃权，限制新增风险"


def replay(
    panel,
    preds,
    start,
    end,
    strategy,
    cost_bp=COST_BP,
    fee=FEE,
    *,
    restart=False,
    target=GROSS,
    participation=ADV,
    delay=0,
    gap_bps=0,
    capital=CAPITAL,
    exposures=False,
):
    """Decision after close, quantity frozen before next opening price."""
    if not 0 < participation <= ADV or delay not in (0, 1) or not 0 <= gap_bps <= 1000:
        raise ValueError("压力测试参数超限")
    symbols = symbol_axis(panel["close"].columns)
    if symbols != list(panel["close"].columns):
        raise ValueError("证券顺序错误")
    dates = panel["close"].index
    values = {k: v[symbols].to_numpy() for k, v in panel.items()}
    px = {k: np.rint(values[k] * 100).astype(np.int64) for k in ("open", "close")}
    volume = panel["volume"][symbols].rolling(20).mean().to_numpy()
    if type(capital) is not int or capital <= 0:
        raise ValueError("初始本金必须为正整数分")
    book = Ledger(capital, len(symbols))
    nav = [capital]
    exposure = [0.0]
    peak = capital
    frozen = False
    pending = None
    events = []
    decisions = []
    audit_cash = capital
    outstanding = {}
    audit_receivable = 0
    audit_qty = np.zeros(len(symbols), dtype=np.int64)
    limit = 1.0 if strategy == "spy" else SINGLE
    for i in range(start, end + 1):
        day = dates[i].strftime("%Y-%m-%d")
        if i > start:
            splits = values["split"][i].astype(int)
            div = values["dividend"][i] * 100
            pay = values["pay_date"][i] if "pay_date" in values else [""] * len(symbols)
            book.actions(splits, div, day=day, pay_dates=pay)
            audit_qty *= splits
            for q, d, payment in zip(audit_qty, div, pay, strict=True):
                amount = int(round(int(q) * float(d)))
                audit_receivable += amount
                if payment and amount:
                    outstanding[payment] = outstanding.get(payment, 0) + amount
            for due in list(outstanding):
                if due <= day:
                    paid = outstanding.pop(due)
                    audit_cash += paid
                    audit_receivable -= paid
            if pending is not None:
                order, capacity, source, due = pending
                pending = None
                order.quantity = [int(q * s) for q, s in zip(order.quantity, splits)]
                if i < due:
                    pending = (order, capacity * splits, source, due)
                else:
                    batch = execute(
                        book,
                        order,
                        np.rint(px["open"][i] * (1 + gap_bps / 10000))
                        .astype(int)
                        .tolist(),
                        capacity * splits,
                        symbols,
                        day,
                        source,
                        cost_bp=cost_bp,
                        fee=fee,
                        limit=limit,
                    )
                    events.extend(batch)
                    for row in batch:
                        if "quantity" in row:
                            audit_cash -= (
                                row["quantity"] * row["price_cents"] + row["fee_cents"]
                            )
                            audit_qty[symbols.index(row["symbol"])] += row["quantity"]
            current = book.nav(px["close"][i])
            if (
                book.cash != audit_cash
                or book.qty != audit_qty.tolist()
                or book.receivable != audit_receivable
                or book.reserved != 0
                or current
                != audit_cash
                + audit_receivable
                + int(np.dot(audit_qty, px["close"][i]))
            ):
                raise ValueError("逐日持仓与现金对账失败")
            nav.append(current)
            if exposures:
                exposure.append(float(np.dot(audit_qty, px["close"][i])) / current)
            peak = max(peak, current)
            if restart:
                book = Ledger.restore(book.dump())
        if strategy not in ("cash", "spy") and nav[-1] <= peak * (1 - FREEZE):
            book.freeze("最大回撤达到风险限制")
            frozen = True
        if i == end:
            break
        monthly = dates[i].month != dates[i + 1].month
        if (
            strategy == "cash"
            or (strategy == "spy" and i != start)
            or (strategy != "spy" and not monthly)
        ):
            continue
        name = "ensemble" if strategy == "incremental" else strategy
        score = preds[name][i] if name in preds else None
        active = values["member"][i, :-1] if "member" in values else None
        w = weights(name, score, symbols, active, target=target)
        if w is None:
            decisions.append(
                dict(
                    date=day,
                    weights={},
                    quantity=[0] * len(symbols),
                    reason="当日有效成分不足，维持持仓",
                )
            )
            continue
        order = intent(
            w,
            book.qty,
            px["close"][i].tolist(),
            nav[-1],
            limit,
            bool(book.frozen_reason),
        )
        capacity = np.floor(volume[i] * participation).astype(np.int64)
        if name=="ensemble" and "h20_state" in preds:
            constrain_increases(order,preds["h20_state"][i])
            if any(q>0 for q in order.quantity) and not order.rejected:
                from .signals import economic_veto
                order.rejected = economic_veto(order.quantity,px["close"][i].tolist(),preds["expected_return"][i])
        pending = (order, capacity, day, i + 1 + delay)
        decisions.append(
            dict(
                date=day,
                weights=dict(zip(symbols, w)),
                quantity=order.quantity.copy(),
                reason=order.rejected or order.restriction or "风险检查通过",
            )
        )
    performance = summarize(nav, dates[start : end + 1], events, book.dividends)
    return dict(
        strategy=strategy,
        **({"exposure": exposure} if exposures else {}),
        metrics=performance,
        nav=nav,
        events=events,
        frozen=frozen,
        decisions=decisions,
        positions=dict(zip(symbols, book.qty)),
        cash_usd=book.cash / 100,
        receivable_usd=book.receivable / 100,
        frozen_reason=book.frozen_reason,
        reconciled=True,
        ledger=book.dump(),
    )


def bootstrap(primary, benchmark, seed=42, reps=1000, block=20, *, alpha=0.05):
    """Resample paired contiguous sessions, not securities."""
    a = np.diff(np.log(primary))
    b = np.diff(np.log(benchmark))
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, len(a), size=(reps, int(np.ceil(len(a) / block))))
    idx = ((starts[:, :, None] + np.arange(block)) % len(a)).reshape(reps, -1)[
        :, : len(a)
    ]
    delta = np.exp(a[idx].sum(axis=1)) - np.exp(b[idx].sum(axis=1))
    lo, hi = np.quantile(delta, [alpha / 2, 1 - alpha / 2])
    return dict(
        reps=reps,
        block=block,
        seed=seed,
        low=float(lo),
        high=float(hi),
        excess=float(primary[-1] / primary[0] - benchmark[-1] / benchmark[0]),
    )


def diagnostic(pred, y, active=None):
    if active is not None and not active.all():
        if not active.any():
            raise ValueError("没有符合成分资格的成熟标签")
        # Flatten only for pointwise metrics. Spearman ranks stay within a decision day.
        selected = {k: v[active][None, :] for k, v in pred.items()}
        result = diagnostic(selected, y[active][None, :])
        for k in result["rank_ic"]:

            def centered(v):
                rank = rankdata(np.where(active, v, np.nan), axis=1, nan_policy="omit")
                return np.nan_to_num(rank - (active.sum(axis=1, keepdims=True) + 1) / 2)

            a, b = centered(pred[k]), centered(y)
            norm = np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1)
            use = norm > 0
            result["rank_ic"][k] = (
                float(np.mean((a * b).sum(axis=1)[use] / norm[use]))
                if use.any()
                else None
            )
        return result
    if not len(y):
        raise ValueError("没有成熟的预测")
    true = (y > 0).astype(float)
    prob = np.clip(pred["probability"].astype(float), 1e-7, 1 - 1e-7)
    actual = true.astype(bool).ravel()
    scores = prob.ravel()
    up = scores > 0.5
    positives = int(actual.sum())
    negatives = len(actual) - positives
    tp = int((up & actual).sum())
    tn = int((~up & ~actual).sum())
    fp, fn = negatives - tn, positives - tp
    denom = ((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn)) ** 0.5
    mcc = (tp * tn - fp * fn) / denom if denom else 0.0
    auc = balanced = None
    if positives and negatives:
        auc = float(
            (rankdata(scores)[actual].sum() - positives * (positives + 1) / 2)
            / (positives * negatives)
        )
        balanced = (tp / positives + tn / negatives) / 2
    naive = max(positives, negatives) / len(actual)
    ok = bool(
        denom
        and mcc > 0
        and auc is not None
        and auc > 0.5
        and (tp + tn) / len(actual) > naive
    )
    ic = {}
    ry = rankdata(y, axis=1)
    for model in ("ensemble", "tcn", "lightgbm"):
        x = rankdata(pred[model], axis=1)
        x = x - x.mean(1, keepdims=True)
        r = ry - ry.mean(1, keepdims=True)
        denom = np.linalg.norm(r, axis=1) * np.linalg.norm(x, axis=1)
        mask = denom > 0
        ic[model] = (
            float(np.mean((x * r).sum(axis=1)[mask] / denom[mask]))
            if mask.any()
            else None
        )
    return dict(
        rank_ic=ic,
        majority_accuracy=naive,
        predicted_up_share=float(up.mean()),
        balanced_accuracy=balanced,
        mcc=mcc,
        auc=auc,
        direction_ok=ok,
        count=int(y.size),
        up_share=float(true.mean()),
        brier=float(np.mean((prob - true) ** 2)),
        logloss=float(-np.mean(true * np.log(prob) + (1 - true) * np.log1p(-prob))),
        mae=float(np.mean(np.abs(pred["expected_return"] - y))),
        below_q10=float(np.mean(y < pred["q10"])),
        hit_rate=float(np.mean((prob > 0.5) == true)),
    )


def drift(x, train, test, active=None):
    a = x[train].reshape(-1, x.shape[-1])
    b = x[test].reshape(-1, x.shape[-1])
    if active is not None:
        a, b = x[train][active[train]], x[test][active[test]]
        if not len(a) or not len(b):
            raise ValueError("缺少漂移评估的有效样本")
    out = []
    for av, bv in zip(a.T, b.T):
        cuts = np.unique(np.quantile(av, np.arange(0.1, 1, 0.1)))
        bins = np.r_[-np.inf, cuts, np.inf]
        p = np.histogram(av, bins)[0] + 0.5
        q = np.histogram(bv, bins)[0] + 0.5
        p = p / p.sum()
        q = q / q.sum()
        out.append(float(np.sum((q - p) * np.log(q / p))))
    return out
