"""Sparse historical replay. A held security with missing valuation stops the ledger."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .dynamic_data import Masks, Panel
from .execution import Ledger, Order, execute, intent
from .policy import ADV, CAPITAL, COST_BP, FEE, FREEZE, SINGLE, TARGET, TOP_K


@dataclass
class Pending:
    day: str
    indices: np.ndarray
    order: Order
    limits: np.ndarray


def _place(p, m, i, day, book, nav, eligible, score):
    indices = np.flatnonzero(eligible)
    if len(indices) < TOP_K:
        return None
    if score is not None:
        if not np.isfinite(score[indices]).all():
            raise ValueError("活跃股票缺少有效预测")
        indices = indices[np.argsort(-score[indices], kind="stable")[:TOP_K]]
    # A departing security must remain in the quantity calculation until sold.
    subset = np.union1d(indices, np.flatnonzero(book.qty))
    weights = np.isin(subset, indices) * (TARGET / len(indices))
    prices = np.rint(p.close[i, subset] * 100).astype(int)
    order = intent(
        weights.tolist(),
        np.asarray(book.qty)[subset].tolist(),
        prices.tolist(),
        nav,
        SINGLE,
        bool(book.frozen_reason),
    )
    return Pending(day, subset, order, np.floor(m.adv[i, subset] * ADV).astype(int))


def _fill(p, m, i, day, book, pending):
    """Project the complete held + requested set into the shared execution engine."""
    axis = pending.indices
    qty = np.asarray(pending.order.quantity)
    fills = []
    if pending.order.rejected:
        return [dict(day=day, status="rejected", reason=pending.order.rejected)]
    denied = ~m.openable[i, axis] | ((qty > 0) & ~p.member[i, axis])
    for j in np.flatnonzero(denied & (qty != 0)):
        fills.append(
            dict(
                day=day,
                symbol=p.symbols[axis[j]],
                status="rejected",
                reason="开盘不可交易或已离池",
                requested=int(qty[j]),
            )
        )
    # A rejected increase never removes the current position from gross exposure.
    qty[denied] = 0
    take = ~denied | (np.asarray(book.qty)[axis] > 0)
    selected = axis[take]
    if len(selected) == 0:
        return fills
    splits = p.split[i, selected].astype(int)
    local = Ledger(book.cash, len(selected))
    local.qty = np.asarray(book.qty)[selected].tolist()
    # All prior dividends lack pay dates. They count towards NAV but are not cash.
    local.corporate = book.corporate
    events = execute(
        local,
        Order((qty[take] * splits).tolist()),
        np.rint(p.opening[i, selected] * 100).astype(int).tolist(),
        pending.limits[take] * splits,
        [p.symbols[k] for k in selected],
        day,
        pending.day,
        cost_bp=COST_BP,
        fee=FEE,
        limit=SINGLE,
    )
    for row in events:
        if row.get("quantity"):
            j = p.symbols.index(row["symbol"])
            if not book.fill(
                row["id"], j, row["quantity"], row["price_cents"], row["fee_cents"]
            ):
                raise ValueError("动态回放出现重复成交")
    if (
        book.cash != local.cash
        or local.reserved
        or local.qty != np.asarray(book.qty)[selected].tolist()
    ):
        raise ValueError("动态回放账户复算未通过")
    return fills + events


def replay(
    p: Panel, m: Masks, start: int, stop: int, active, scores=None, *, cash_exit=None
):
    """Monthly targets. Never infer a liquidation price, pay date, or successor asset."""
    if not 0 <= start < stop <= len(p.dates) or np.any(active & ~m.pool()):
        raise ValueError("交易时段或买入资格无效")
    book = Ledger(CAPITAL, len(p.symbols))
    nav = []
    days = []
    events = []
    departed = []
    pending = None
    blocked = ""
    peak = CAPITAL
    for i in range(start, stop):
        day = str(p.dates[i].date())
        if cash_exit is not None and day == cash_exit.day:
            j = p.symbols.index(cash_exit.symbol)
            if (
                p.member[i:, j].any()
                or p.observed[i:, j].any()
                or m.openable[i:, j].any()
            ):
                raise ValueError("证券注销日与后续成分或行情冲突")
            # A cancelled share cannot fill an outstanding order. _fill rejects
            # its leg as untradeable. No exchange print, commission or usable cash.
            if book.qty[j]:
                events.append(cash_exit.cancel(book, j))
        held = np.flatnonzero(book.qty)
        missing = held[~m.openable[i, held]]
        if len(missing):
            blocked = f"{day} {p.symbols[missing[0]]} 持仓缺少开盘或公司行动不可核定"
            break
        # Apply only known actions on existing shares. Do not manufacture data for
        # any absent security, even to run the vectorized order checks.
        if len(held):
            split = np.ones(len(book.qty), dtype=int)
            dividend = np.zeros(len(book.qty))
            split[held] = p.split[i, held]
            dividend[held] = p.dividend[i, held] * 100
            book.actions(split.tolist(), dividend.tolist(), day=day)
        if pending is not None:
            events.extend(_fill(p, m, i, day, book, pending))
            pending = None
        held = np.flatnonzero(book.qty)
        missing = held[~m.valid[i, held]]
        if len(missing):
            blocked = f"{day} {p.symbols[missing[0]]} 持仓缺少可核对收盘数据"
            break
        positions = np.asarray(book.qty)[held]
        closes = np.rint(p.close[i, held] * 100).astype(np.int64)
        value = book.cash + book.receivable + int(positions @ closes)
        if min(book.cash, book.receivable) < 0 or book.reserved or min(book.qty) < 0:
            raise ValueError("动态持仓或现金无效")
        nav.append(value)
        days.append(day)
        peak = max(value, peak)
        if value <= peak * (1 - FREEZE) and not book.frozen_reason:
            book.freeze("回撤达到风险上限")
        for j in held[~active[i, held]]:
            departed.append(
                dict(
                    day=day,
                    symbol=p.symbols[j],
                    held=book.qty[j],
                    member=bool(p.member[i, j]),
                    can_sell=bool(m.valid[i, j]),
                )
            )
        if i + 1 < stop and p.dates[i].month != p.dates[i + 1].month:
            pending = _place(
                p,
                m,
                i,
                day,
                book,
                value,
                active[i],
                scores[i] if scores is not None else None,
            )
    values = np.asarray(nav, dtype=float)
    return dict(
        complete=not blocked,
        blocked=blocked,
        net_return=values[-1] / CAPITAL - 1 if not blocked else None,
        max_drawdown=float((1 - values / np.maximum.accumulate(values)).max())
        if not blocked
        else None,
        frozen=bool(book.frozen_reason),
        dates=days,
        nav_cents=nav,
        events=events,
        trades=len(book.seen),
        held_outside_pool=departed,
        cash_cents=book.cash,
        fees_cents=book.fees,
        receivable_cents=book.receivable,
        positions={p.symbols[j]: book.qty[j] for j in np.flatnonzero(book.qty)},
    )
